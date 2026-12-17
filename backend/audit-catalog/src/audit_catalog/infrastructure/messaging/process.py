"""Proceso del consumidor de eventos.

Se levanta con ``uv run audit-catalog-consumer`` (``make consume`` desde la raíz).

Si RabbitMQ o MongoDB no responden, al arrancar o en marcha, registra
``events.consumer.unavailable`` y vuelve a conectar tras una espera que se duplica de 1 a 30
segundos; cuando logra conectar, la espera vuelve a 1. El proceso no se cae y los mensajes sin
ack siguen en la cola. Si MongoDB cae con la conexión ya lista, se reintenta cada mensaje por
separado (ver ``consumer``). Se detiene con Ctrl+C o SIGTERM al terminar el mensaje en curso.
"""

import asyncio
import contextlib
import logging
import signal
from collections.abc import Awaitable, Callable

from aio_pika.exceptions import AMQPError, ChannelInvalidStateError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.infrastructure.messaging.consumer import consume
from audit_catalog.infrastructure.messaging.settings import rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings

logger = logging.getLogger("audit_catalog.consumer")

FIRST_DELAY_SECONDS = 1.0
MAX_DELAY_SECONDS = 30.0
BROKER_UNAVAILABLE = (AMQPError, ChannelInvalidStateError, OSError)

type Session = Callable[[asyncio.Event, Callable[[], None]], Awaitable[None]]


async def run(
    session: Session,
    stop: asyncio.Event,
    first_delay: float = FIRST_DELAY_SECONDS,
    log: logging.Logger = logger,
    prefix: str = "events.consumer",
) -> None:
    """Repite ``session`` hasta que se pida parar, esperando entre una falla y la siguiente.

    Los logs son ``<prefix>.started``, ``.ready``, ``.unavailable`` y ``.stopped``.
    """
    delay = first_delay

    def ready() -> None:
        nonlocal delay
        delay = first_delay
        log.info(f"{prefix}.ready")

    log.info(f"{prefix}.started")
    while not stop.is_set():
        try:
            await session(stop, ready)
        except (StoreUnavailableError, *BROKER_UNAVAILABLE) as error:
            log.error(
                f"{prefix}.unavailable",
                extra={
                    "dependency": "mongodb"
                    if isinstance(error, StoreUnavailableError)
                    else "rabbitmq",
                    "error": str(error) or type(error).__name__,
                    "retry_in_seconds": delay,
                },
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)
            delay = min(delay * 2, MAX_DELAY_SECONDS)
    log.info(f"{prefix}.stopped")


async def _serve(session: Session) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    # signal.signal y no loop.add_signal_handler, que no existe en Windows.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run(session, stop)


def main() -> None:
    configure_logging()
    broker, mongo = rabbitmq_settings(), mongo_settings()
    with create_client(mongo) as client:
        store = MongoEventStore(client, mongo.database)
        asyncio.run(_serve(lambda stop, ready: consume(broker, store, stop, ready)))
