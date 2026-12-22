"""Los eventos que reparte ``/ws``: los que el consumidor ya guardó en MongoDB.

El consumidor anuncia cada evento registrado en el exchange ``fanout``
``RabbitMqSettings.recorded_exchange`` (``audit-catalog.events.recorded``). Cada instancia de la API
declara ahí su propia cola ``audit-catalog.live.<id>``: exclusiva, sin durabilidad, borrada por
RabbitMQ cuando la conexión se cierra. La API nunca se engancha al exchange de dominio
(``orderflow.events``): así no le cambia al relay de orders-inventory la respuesta a "¿llegó el
evento a alguna cola?", que debe depender solo de la cola de auditoría (3.8.1, ADR 0005).

Un evento llega en vivo después de estar guardado: lo que el panel recibe por ``/ws`` ya está en la
línea de tiempo REST. Sin el consumidor arriba no hay avisos en vivo. Un evento puede anunciarse
más de una vez (reentregas al consumidor); ``LiveHub`` descarta los ``event_id`` que ya repartió.

Cada mensaje se confirma (ack) apenas se reparte, y el broker no entrega más de ``PREFETCH`` sin
confirmar: si la instancia se atrasa, lo pendiente espera en RabbitMQ y no en la memoria del
proceso. La cola guarda como máximo ``MAX_LIVE_BACKLOG`` mensajes y descarta los más antiguos: la
conexión en vivo es una ayuda, la fuente de verdad sigue siendo la línea de tiempo por REST. Un
mensaje que no es un evento válido se descarta con un log.

Si RabbitMQ se cae, ``run`` vuelve a conectar con una espera creciente. Los eventos anunciados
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
    BrokerConnectionLostError,
    close_when_any,
    connect,
    declare_recorded_exchange,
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
            # Solo el exchange de lo ya guardado: nunca el de dominio. Una cola en vivo enlazada ahí
            # haría que el relay diera por publicado un evento sin cola de auditoría (3.8.1).
            exchange = await declare_recorded_exchange(channel, settings)
            queue = await channel.declare_queue(
                queue_name,
                exclusive=True,
                auto_delete=True,
                arguments={"x-max-length": MAX_LIVE_BACKLOG, "x-overflow": "drop-head"},
            )
            await queue.bind(exchange)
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
