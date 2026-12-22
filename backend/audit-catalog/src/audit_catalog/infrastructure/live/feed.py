"""Los eventos que reparte ``/ws``, leídos de RabbitMQ.

Cada instancia de la API declara su propia cola ``audit-catalog.live.<id>``: exclusiva, sin
durabilidad y enlazada a ``orders-inventory.#`` en el mismo exchange que la cola de auditoría.
RabbitMQ la borra cuando la conexión se cierra. Así la conexión en vivo no le quita mensajes a la
cola durable ``audit-catalog.events``: cada evento llega a las dos.

Antes de enlazar su cola declara la topología de auditoría (``consumer.declare_topology``): la
cola en vivo nunca existe sin la durable, así que todo evento que el relay da por publicado
queda guardado para el consumidor, arranque este antes o después que la API.

Cada mensaje se confirma (ack) apenas se reparte, y el broker no entrega más de ``PREFETCH`` sin
confirmar: si la instancia se atrasa, lo pendiente espera en RabbitMQ y no en la memoria del
proceso. La cola guarda como máximo ``MAX_LIVE_BACKLOG`` mensajes y descarta los más antiguos: la
conexión en vivo es una ayuda, la fuente de verdad sigue siendo la línea de tiempo por REST. Un
mensaje que no es un evento válido se descarta con un log; la cola de auditoría se encarga de
apartarlo en ``.dead``.

Si RabbitMQ se cae, ``run`` vuelve a conectar con una espera creciente. Los eventos publicados
mientras tanto no llegan a esta instancia: al cortarse olvida sus eventos recientes, y un
``resume`` durante el corte o desde antes de él responde que no puede reanudar (el cliente vuelve
a leer por REST).
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable

from audit_catalog.application.live import LiveHub
from audit_catalog.domain.errors import DomainError
from audit_catalog.infrastructure.messaging.consumer import (
    BINDING_KEY,
    BrokerConnectionLostError,
    close_when_any,
    connect,
    declare_topology,
)
from audit_catalog.infrastructure.messaging.envelope import MalformedMessageError, decode_event
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings

logger = logging.getLogger("audit_catalog.live")

LIVE_QUEUE_PREFIX = "audit-catalog.live"
MAX_LIVE_BACKLOG = 10_000
PREFETCH = 100

type LiveFeed = Callable[[LiveHub, asyncio.Event, Callable[[], None]], Awaitable[None]]


def publish_message(hub: LiveHub, body: bytes, correlation_id: str | None) -> None:
    """Reparte el evento del mensaje entre los suscriptores de su canal."""
    try:
        event = decode_event(body, correlation_id).to_event()
    except (MalformedMessageError, DomainError) as error:
        logger.warning(
            "live.message.ignored",
            extra={"error_type": type(error).__name__, "error": str(error)},
        )
        return
    delivered = hub.publish(event)
    logger.debug(
        "live.event.published",
        extra={
            "event_id": str(event.event_id),
            "event_type": event.event_type,
            "subscribers": delivered,
        },
    )


def rabbitmq_feed(settings: RabbitMqSettings, instance: str | None = None) -> LiveFeed:
    """Una sesión de lectura de RabbitMQ para ``run``: termina con ``stop`` o con una falla.

    ``instance`` nombra la cola de esta instancia; por defecto es aleatorio en cada conexión.
    """

    async def follow(hub: LiveHub, stop: asyncio.Event, on_ready: Callable[[], None]) -> None:
        queue_name = f"{LIVE_QUEUE_PREFIX}.{instance or uuid.uuid4().hex[:12]}"
        async with await connect(settings, name="audit-catalog.live") as connection:
            channel = await connection.channel()
            await channel.set_qos(prefetch_count=PREFETCH)
            # Primero la cola durable de auditoría, igual que la declara el consumidor. El relay da
            # un evento por publicado si llega a alguna cola, y la cola en vivo cuenta como una:
            # sin la durable, en una instalación nueva con la API arriba y el consumidor sin
            # arrancar, los eventos quedarían publicados sin que la auditoría los reciba.
            await declare_topology(channel, settings)
            exchange = await channel.get_exchange(settings.exchange)
            queue = await channel.declare_queue(
                queue_name,
                exclusive=True,
                auto_delete=True,
                arguments={"x-max-length": MAX_LIVE_BACKLOG, "x-overflow": "drop-head"},
            )
            await queue.bind(exchange, BINDING_KEY)
            # La cola es exclusiva: nadie más puede borrarla, así que el broker no cancela al
            # consumidor sin cerrar también la conexión.
            async with queue.iterator() as deliveries:
                # Lo anterior a esta cola nueva tiene un hueco: no sirve para reanudar.
                hub.start_reading()
                on_ready()
                closer = asyncio.create_task(close_when_any(deliveries, stop))
                try:
                    async for message in deliveries:
                        publish_message(hub, message.body, message.correlation_id)
                        await message.ack()
                finally:
                    # Desde aquí hasta la próxima cola no sabe qué eventos se pierden.
                    hub.stop_reading()
                    closer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await closer
        if not stop.is_set():
            raise BrokerConnectionLostError("RabbitMQ cerró la conexión o canceló la cola en vivo")

    return follow
