"""Consumidor de los eventos de orders-inventory.

Topología (la declara el consumidor en cada conexión; declararla de nuevo no cambia nada):

- Exchange ``orderflow.events`` (``topic``, durable), el mismo que declara el publicador.
- Cola durable ``audit-catalog.events`` enlazada a ``orders-inventory.#``: recibe todos los tipos.
  Enlazar solo algunos detendría el relay, que publica con ``mandatory`` y no avanza si un evento
  no llega a ninguna cola.
- Cola durable ``audit-catalog.events.dead``: los mensajes rechazados.

Qué pasa con cada mensaje:

- Registrado o repetido: ack, siempre después de que MongoDB confirmó.
- Malformado, de tipo desconocido o imposible de guardar: se rechaza sin reencolar y RabbitMQ lo
  pasa a la cola ``.dead``. No bloquea a los siguientes ni se pierde.
- MongoDB no responde: no hay ack ni rechazo. Se cierra la conexión, RabbitMQ devuelve el mensaje
  a la cola y el proceso vuelve a conectar más tarde.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Protocol

import aio_pika
from aio_pika.abc import (
    AbstractChannel,
    AbstractConnection,
    AbstractIncomingMessage,
    AbstractQueue,
    AbstractQueueIterator,
)

from audit_catalog.application.correlation import bind_request_id, unbind_request_id
from audit_catalog.application.ports import EventStore, StoreUnavailableError
from audit_catalog.application.use_cases.events import record_event
from audit_catalog.domain.errors import DomainError
from audit_catalog.infrastructure.messaging.envelope import MalformedMessageError, decode_event
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings

logger = logging.getLogger("audit_catalog.consumer")

BINDING_KEY = "orders-inventory.#"
PREFETCH = 20
DEFAULT_TIMEOUT_SECONDS = 10.0
HEARTBEAT_SECONDS = 20


class PreparableEventStore(EventStore, Protocol):
    def prepare(self) -> None:
        """Deja el almacén listo para deduplicar, o lanza ``StoreUnavailableError``."""
        ...


class BrokerConnectionLostError(ConnectionError):
    """RabbitMQ cerró la conexión o canceló al consumidor mientras se esperaban mensajes."""


async def connect(
    settings: RabbitMqSettings, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> AbstractConnection:
    return await aio_pika.connect(
        host=settings.host,
        port=settings.port,
        login=settings.login,
        password=settings.password,
        virtualhost=settings.virtualhost,
        timeout=timeout,
        heartbeat=HEARTBEAT_SECONDS,
        client_properties={"connection_name": "audit-catalog"},
    )


async def declare_topology(channel: AbstractChannel, settings: RabbitMqSettings) -> AbstractQueue:
    exchange = await channel.declare_exchange(
        settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
    )
    await channel.declare_queue(settings.dead_letter_queue, durable=True)
    queue = await channel.declare_queue(
        settings.queue,
        durable=True,
        arguments={
            # Clásica: una quorum descarta el mensaje tras 20 entregas, y una caída larga de
            # MongoDB las supera.
            "x-queue-type": "classic",
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": settings.dead_letter_queue,
        },
    )
    await queue.bind(exchange, BINDING_KEY)
    return queue


async def handle(message: AbstractIncomingMessage, store: EventStore) -> None:
    """Registra un mensaje y lo confirma, con su ``correlation_id`` en todos los logs."""
    token = bind_request_id(message.correlation_id) if message.correlation_id else None
    fields = {
        "event_id": message.message_id,
        "event_type": message.type,
        "correlation_id": message.correlation_id,
        "redelivered": message.redelivered,
    }
    try:
        try:
            command = decode_event(message.body, message.correlation_id)
            # El cuerpo es la fuente de verdad: las propiedades solo sirven si no se pudo leer.
            fields |= {"event_id": str(command.event_id), "event_type": command.event_type}
            # En un hilo: el driver es síncrono y bloquearía los latidos de la conexión.
            is_new = await asyncio.to_thread(record_event, store, command)
        except StoreUnavailableError:
            raise
        except Exception as error:
            expected = isinstance(error, DomainError | MalformedMessageError)
            logger.error(
                "events.message.rejected",
                extra={**fields, "error_type": type(error).__name__, "error": str(error)},
                exc_info=not expected,
            )
            await message.reject(requeue=False)
            return
        await message.ack()
        logger.info("events.event.recorded" if is_new else "events.event.duplicate", extra=fields)
    finally:
        if token is not None:
            unbind_request_id(token)


async def _close_when_any(deliveries: AbstractQueueIterator, *events: asyncio.Event) -> None:
    """Termina la iteración al primer evento; los mensajes en espera vuelven a la cola."""
    waiting = [asyncio.create_task(event.wait()) for event in events]
    try:
        await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiting:
            task.cancel()
    await deliveries.close()


async def consume(
    settings: RabbitMqSettings,
    store: PreparableEventStore,
    stop: asyncio.Event,
    on_ready: Callable[[], None],
) -> None:
    """Conecta y procesa mensajes, de a uno y en orden, hasta ``stop`` o hasta una falla.

    La cola se declara antes de tocar MongoDB: aunque la base esté caída, los eventos que se
    publiquen mientras tanto quedan guardados en la cola.
    """
    async with await connect(settings) as connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=PREFETCH)
        queue = await declare_topology(channel, settings)
        # Si borran la cola, el broker cancela al consumidor sin cerrar la conexión, y el iterador
        # esperaría para siempre mensajes que no van a llegar.
        cancelled = asyncio.Event()
        underlay = await channel.get_underlay_channel()
        underlay.on_consumer_cancel_callbacks.add(lambda _: cancelled.set())
        await asyncio.to_thread(store.prepare)
        async with queue.iterator() as deliveries:
            on_ready()
            closer = asyncio.create_task(_close_when_any(deliveries, stop, cancelled))
            try:
                async for message in deliveries:
                    await handle(message, store)
            finally:
                closer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await closer
    # El iterador termina igual si se pidió parar que si el broker dejó de entregar.
    if not stop.is_set():
        raise BrokerConnectionLostError("RabbitMQ cerró la conexión o canceló al consumidor")
