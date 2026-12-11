"""Proceso del relay del outbox.

Se levanta con ``uv run orders-inventory-relay`` (``make relay`` desde la raíz).

Publica en pasadas continuas; cuando una pasada no llena el lote (no quedan pendientes, otro
relay tiene el turno o RabbitMQ falló) espera ``OUTBOX_RELAY_INTERVAL_SECONDS`` (1 por
defecto) antes de la siguiente. Se detiene con Ctrl+C o SIGTERM al terminar la pasada en curso.
"""

import logging
import os
import signal
import threading
from collections.abc import Callable, Mapping

from orders_inventory.application.outbox_relay import DEFAULT_BATCH_SIZE, relay_outbox
from orders_inventory.application.ports import EventPublisher, Outbox
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.messaging.settings import (
    MessagingConfigError,
    rabbitmq_settings,
)
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import create_database_engine
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox

logger = logging.getLogger("orders_inventory.outbox")

INTERVAL = "OUTBOX_RELAY_INTERVAL_SECONDS"
DEFAULT_INTERVAL_SECONDS = 1.0


def relay_interval(environ: Mapping[str, str] | None = None) -> float:
    env = os.environ if environ is None else environ
    raw = env.get(INTERVAL, "").strip()
    if not raw:
        return DEFAULT_INTERVAL_SECONDS
    try:
        interval = float(raw)
    except ValueError as exc:
        raise MessagingConfigError(f"{INTERVAL} debe ser un número: {raw!r}") from exc
    if interval <= 0:
        raise MessagingConfigError(f"{INTERVAL} debe ser mayor que cero: {interval}")
    return interval


def run(
    new_outbox: Callable[[], Outbox],
    publisher: EventPublisher,
    stop: threading.Event,
    interval: float,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> None:
    """Pasadas hasta que se pida detenerse; un lote lleno sigue sin esperar."""
    logger.info("outbox.relay.started", extra={"interval_seconds": interval})
    while not stop.is_set():
        if relay_outbox(new_outbox(), publisher, batch_size=batch_size) < batch_size:
            stop.wait(interval)
    logger.info("outbox.relay.stopped")


def main(stop: threading.Event | None = None) -> None:
    configure_logging()
    interval = relay_interval()
    engine = create_database_engine()
    publisher = RabbitMqPublisher(rabbitmq_settings())
    if stop is None:
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        run(lambda: SqlOutbox(engine), publisher, stop, interval)
    finally:
        publisher.close()
        engine.dispose()
