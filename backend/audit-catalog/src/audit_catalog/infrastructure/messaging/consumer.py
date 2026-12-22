"""Consumidor de los eventos de orders-inventory.

Topología (la declara el consumidor en cada conexión; declararla de nuevo no cambia nada):

- Exchange ``orderflow.events`` (``topic``, durable), el mismo que declara el publicador.
- Cola durable ``audit-catalog.events`` enlazada a ``orders-inventory.#``: recibe todos los tipos.
  Enlazar solo algunos detendría el relay, que publica con ``mandatory`` y no avanza si un evento
  no llega a ninguna cola. Es la única cola de audit-catalog en ese exchange: la conexión en vivo
  no se engancha ahí (si lo hiciera, el relay daría por publicado un evento que la auditoría
  nunca recibió cuando esta cola todavía no existe).
- Colas ``audit-catalog.events.retry.<ms>`` y ``audit-catalog.events.dead``: ver ``redelivery``.
- Exchange ``audit-catalog.events.recorded`` (``fanout``, durable): por aquí sale cada evento ya
  guardado hacia la conexión en vivo de las APIs (``RabbitMqSettings.recorded_exchange``).

Qué pasa con cada mensaje:

- Registrado o repetido: se anuncia en ``recorded_exchange`` y luego ack, siempre después de que
  MongoDB confirmó. Un repetido se anuncia otra vez porque el anuncio anterior pudo perderse si el
  proceso cayó entre guardar y anunciar; la API descarta los ``event_id`` que ya repartió. Si
  anunciar falla, no hay ack: el mensaje vuelve y se anuncia al reintentar.
- Malformado, de tipo desconocido o imposible de guardar: pasa directo a la cola ``.dead`` con la
  causa. Reintentarlo daría lo mismo.
- MongoDB no responde: pasa a una cola de reintento y vuelve tras una espera que se duplica. Al
  agotar los reintentos, pasa a ``.dead``. Mientras espera no bloquea a los siguientes, así que los
  eventos pueden quedar registrados en otro orden. La línea de tiempo no depende de eso: se
  ordena por ``position``, la del outbox de orders-inventory, que viaja en cada mensaje.
- RabbitMQ se cae antes del ack: vuelve a entregar el mensaje cuando el proceso reconecta.
- El mensaje corta la conexión o tumba el proceso antes de llegar a ``handle`` (por ejemplo, el
  cliente AMQP no puede leer sus propiedades): RabbitMQ cuenta cada entrega sin ack y, al pasar
  ``DELIVERY_LIMIT``, lo mueve a ``.dead``. Por eso la cola es quorum: una clásica no cuenta y lo
  entregaría para siempre, sin dejar pasar a los demás. Se recibe de a un mensaje
  (``PREFETCH = 1``) para que solo ese gaste entregas, y no los que venían detrás.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

import aio_pika
from aio_pika.abc import (
    AbstractChannel,
    AbstractConnection,
    AbstractExchange,
    AbstractIncomingMessage,
    AbstractQueue,
    AbstractQueueIterator,
)

from audit_catalog.application.correlation import bind_request_id, unbind_request_id
from audit_catalog.application.ports import EventStore, StoreUnavailableError
from audit_catalog.application.use_cases.events import record_event
from audit_catalog.domain.errors import DomainError
from audit_catalog.infrastructure.messaging.envelope import MalformedMessageError, decode_event
from audit_catalog.infrastructure.messaging.redelivery import (
    RETRIES_EXHAUSTED,
    UNPROCESSABLE,
    Redelivery,
    declare_redelivery_queues,
    retries_done,
)
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings

logger = logging.getLogger("audit_catalog.consumer")

BINDING_KEY = "orders-inventory.#"
PREFETCH = 1
DELIVERY_LIMIT = 10
"""Entregas fallidas que admite un mensaje. Un corte de red también cuenta para el mensaje en curso:
con menos, una racha de cortes apartaría un evento sano."""
DEFAULT_TIMEOUT_SECONDS = 10.0
HEARTBEAT_SECONDS = 20


class PreparableEventStore(EventStore, Protocol):
    def prepare(self) -> None:
        """Deja el almacén listo para deduplicar, o lanza ``StoreUnavailableError``."""
        ...


class BrokerConnectionLostError(ConnectionError):
    """RabbitMQ cerró la conexión o canceló al consumidor mientras se esperaban mensajes."""


async def connect(
    settings: RabbitMqSettings,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    name: str = "audit-catalog",
) -> AbstractConnection:
    return await aio_pika.connect(
        host=settings.host,
        port=settings.port,
        login=settings.login,
        password=settings.password,
        virtualhost=settings.virtualhost,
        timeout=timeout,
        heartbeat=HEARTBEAT_SECONDS,
        client_properties={"connection_name": name},
    )


async def declare_topology(channel: AbstractChannel, settings: RabbitMqSettings) -> AbstractQueue:
    exchange = await channel.declare_exchange(
        settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
    )
    await declare_redelivery_queues(channel, settings)
    queue = await channel.declare_queue(
        settings.queue,
        durable=True,
        arguments={
            # Declarada explícitamente: el tipo no se puede cambiar sin borrar y recrear la cola.
            "x-queue-type": "quorum",
            "x-delivery-limit": DELIVERY_LIMIT,
            # El mensaje sale de aquí solo cuando ``.dead`` lo confirmó (exige reject-publish).
            "x-dead-letter-strategy": "at-least-once",
            "x-overflow": "reject-publish",
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": settings.dead_letter_queue,
        },
    )
    await queue.bind(exchange, BINDING_KEY)
    return queue


async def declare_recorded_exchange(
    channel: AbstractChannel, settings: RabbitMqSettings
) -> AbstractExchange:
    """El exchange de los eventos ya guardados; lo declaran el consumidor y la API."""
    return await channel.declare_exchange(
        settings.recorded_exchange, aio_pika.ExchangeType.FANOUT, durable=True
    )


type Announce = Callable[[AbstractIncomingMessage], Awaitable[None]]


def recorded_announcer(exchange: AbstractExchange) -> Announce:
    """Anuncia un evento ya guardado, con el mismo cuerpo que publicó orders-inventory."""

    async def announce(message: AbstractIncomingMessage) -> None:
        await exchange.publish(
            aio_pika.Message(
                message.body,
                content_type="application/json",
                message_id=message.message_id,
                correlation_id=message.correlation_id,
                type=message.type,
            ),
            routing_key="",
            # Sin APIs conectadas nadie lo recibe, y está bien: el aviso en vivo es una ayuda.
            mandatory=False,
        )

    return announce


async def handle(
    message: AbstractIncomingMessage,
    store: EventStore,
    redelivery: Redelivery,
    announce: Announce,
) -> None:
    """Registra un mensaje o lo aparta, con su ``correlation_id`` en todos los logs."""
    token = bind_request_id(message.correlation_id) if message.correlation_id else None
    fields = {
        "event_id": message.message_id,
        "event_type": message.type,
        "correlation_id": message.correlation_id,
        "redelivered": message.redelivered,
        "retries": retries_done(message),
    }
    try:
        try:
            command = decode_event(message.body, message.correlation_id)
            # El cuerpo es la fuente de verdad: las propiedades solo sirven si no se pudo leer.
            fields |= {"event_id": str(command.event_id), "event_type": command.event_type}
            # En un hilo: el driver es síncrono y bloquearía los latidos de la conexión.
            is_new = await asyncio.to_thread(record_event, store, command)
        except StoreUnavailableError as error:
            cause = {"error_type": type(error).__name__, "error": str(error)}
            delay = await redelivery.retry_later(message)
            if delay is not None:
                logger.warning(
                    "events.message.retry_scheduled",
                    extra={**fields, **cause, "retry_in_seconds": delay},
                )
                return
            await redelivery.dead_letter(message, RETRIES_EXHAUSTED, error)
            logger.error("events.message.retries_exhausted", extra={**fields, **cause})
            return
        except Exception as error:
            await redelivery.dead_letter(message, UNPROCESSABLE, error)
            expected = isinstance(error, DomainError | MalformedMessageError)
            logger.error(
                "events.message.rejected",
                extra={**fields, "error_type": type(error).__name__, "error": str(error)},
                exc_info=not expected,
            )
            return
        # Fuera del try: si RabbitMQ falla al anunciar, el mensaje no se aparta; sin ack, vuelve.
        await announce(message)
        await message.ack()
        logger.info("events.event.recorded" if is_new else "events.event.duplicate", extra=fields)
    finally:
        if token is not None:
            unbind_request_id(token)


async def close_when_any(deliveries: AbstractQueueIterator, *events: asyncio.Event) -> None:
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
    """Conecta y procesa mensajes, de a uno, hasta ``stop`` o hasta una falla.

    La cola se declara antes de tocar MongoDB: aunque la base esté caída, los eventos que se
    publiquen mientras tanto quedan guardados en la cola.
    """
    async with await connect(settings) as connection:
        channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
        await channel.set_qos(prefetch_count=PREFETCH)
        queue = await declare_topology(channel, settings)
        announce = recorded_announcer(await declare_recorded_exchange(channel, settings))
        redelivery = Redelivery(channel, settings)
        # Si borran la cola, el broker cancela al consumidor sin cerrar la conexión, y el iterador
        # esperaría para siempre mensajes que no van a llegar.
        cancelled = asyncio.Event()
        underlay = await channel.get_underlay_channel()
        underlay.on_consumer_cancel_callbacks.add(lambda _: cancelled.set())
        await asyncio.to_thread(store.prepare)
        async with queue.iterator() as deliveries:
            on_ready()
            closer = asyncio.create_task(close_when_any(deliveries, stop, cancelled))
            try:
                async for message in deliveries:
                    await handle(message, store, redelivery, announce)
            finally:
                closer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await closer
    # El iterador termina igual si se pidió parar que si el broker dejó de entregar.
    if not stop.is_set():
        raise BrokerConnectionLostError("RabbitMQ cerró la conexión o canceló al consumidor")
