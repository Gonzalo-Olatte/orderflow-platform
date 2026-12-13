"""Relay del outbox: publica los eventos guardados y los marca como publicados.

Los eventos llegan al outbox en la misma transacción que el cambio de negocio (2.2); este
relay los publica después, en orden de ``position``, y marca cada uno solo cuando el broker
confirmó su recepción. Si el broker falla, la pasada se detiene en ese evento (los
siguientes no se adelantan, así no se altera el orden) y todo lo no confirmado queda
pendiente para la próxima. Si el proceso cae entre la confirmación y la marca, el evento se
vuelve a publicar con el mismo ``event_id``: la entrega es al menos una vez y el consumidor
deduplica por ``event_id``.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.application.ports import (
    EventPublisher,
    Outbox,
    OutboxMessage,
    PublishError,
)

logger = logging.getLogger("orders_inventory.outbox")

DEFAULT_BATCH_SIZE = 100


def utc_now() -> datetime:
    return datetime.now(UTC)


def _publish(publisher: EventPublisher, message: OutboxMessage) -> None:
    """Publica con el ``correlation_id`` del evento como contexto de sus logs."""
    token = bind_request_id(message.correlation_id) if message.correlation_id else None
    fields = {
        "event_id": message.event_id,
        "event_type": message.event_type,
        "correlation_id": message.correlation_id,
    }
    try:
        publisher.publish(message)
    except PublishError as error:
        logger.warning("outbox.event.publish_failed", extra={**fields, "error": str(error)})
        raise
    else:
        logger.info("outbox.event.published", extra=fields)
    finally:
        if token is not None:
            unbind_request_id(token)


def relay_outbox(
    outbox: Outbox,
    publisher: EventPublisher,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    clock: Callable[[], datetime] = utc_now,
) -> int:
    """Una pasada: publica hasta ``batch_size`` eventos pendientes y devuelve cuántos.

    Devuelve menos que ``batch_size`` cuando no quedan pendientes, cuando otro relay tiene
    el turno o cuando el broker falló.
    """
    published: list[str] = []
    with outbox:
        for message in outbox.claim(batch_size):
            try:
                _publish(publisher, message)
            except PublishError:
                break
            published.append(message.event_id)
        if published:
            outbox.mark_published(published, clock())
            outbox.commit()
    return len(published)
