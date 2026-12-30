"""Evento de auditoría: el registro inmutable de algo que ocurrió en orders-inventory.

``ORDER_EVENTS`` son los eventos que forman la línea de tiempo de una orden: su agregado es la
orden. ``PRODUCT_EVENTS`` pertenecen a un producto (su agregado es el SKU) y se auditan sin
orden. Un tipo fuera de ambas listas no se registra: alguien debe decidir antes a qué línea de
tiempo pertenece.

``position`` es la posición del evento en el outbox de orders-inventory. Los eventos de una orden
se guardan con la orden bloqueada, así que su ``position`` sigue el orden en que ocurrieron;
``occurred_at`` no basta: dos eventos de la misma transacción (cancelación y reembolso) pueden
llevar el mismo instante (MongoDB lo guarda en milisegundos y el reloj puede repetirse o
retroceder). Los eventos publicados antes de que el mensaje trajera ``position`` no
la tienen.
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from audit_catalog.domain.errors import InvalidEventError

ORDER_EVENTS = frozenset(
    {
        "OrderCreated",
        "OrderPaid",
        "OrderCancelled",
        "OrderDispatched",
        "OrderDelivered",
        "OrderDeliveryFailed",
        "OrderRetracted",
        "OrderReturned",
        "RefundRequested",
    }
)
STOCK_EVENTS = frozenset({"StockAdjusted", "StockReserved", "StockReleased"})
"""Los de ``PRODUCT_EVENTS`` que cambian el stock; todos traen el ``available`` resultante."""
PRODUCT_EVENTS = STOCK_EVENTS | {"ProductPriceChanged"}
STOCK_SOURCE_ORDER = "source_order_id"
"""En el ``payload`` de los ``STOCK_EVENTS``, la orden que movió el stock (``None`` si fue un ajuste
manual). Se audita, pero no sale por la conexión en vivo."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEvent:
    """``event_id`` identifica al evento: dos entregas con el mismo son el mismo hecho."""

    event_id: uuid.UUID
    event_type: str
    event_version: int
    aggregate_id: str
    occurred_at: datetime
    position: int | None
    payload: Mapping[str, object]
    correlation_id: str | None

    def __post_init__(self) -> None:
        if self.event_type not in ORDER_EVENTS | PRODUCT_EVENTS:
            raise InvalidEventError(f"Tipo de evento desconocido: {self.event_type!r}")
        if self.event_version < 1:
            raise InvalidEventError(
                f"La versión del evento debe ser positiva: {self.event_version}"
            )
        if not self.aggregate_id.strip():
            raise InvalidEventError("El evento debe indicar su agregado")
        if self.occurred_at.utcoffset() is None:
            raise InvalidEventError("El instante del evento debe tener zona horaria")
        if self.position is not None and self.position < 1:
            raise InvalidEventError(f"La posición del evento debe ser positiva: {self.position}")

    @property
    def order_id(self) -> str | None:
        """La orden a cuya línea de tiempo pertenece, o ``None`` si es de un producto."""
        return self.aggregate_id if self.event_type in ORDER_EVENTS else None


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedEvent:
    """Un evento tal como quedó registrado: ``recorded_at`` es cuándo lo guardó la auditoría."""

    event: AuditEvent
    recorded_at: datetime


def canonical_order_id(raw: str) -> str:
    """El identificador como lo escribe orders-inventory: un UUID en minúsculas con guiones.

    Lo que no es un UUID se devuelve tal cual; simplemente no tendrá eventos.
    """
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return raw


def chronological(events: Iterable[RecordedEvent]) -> list[RecordedEvent]:
    """Los eventos en el orden en que ocurrieron.

    Primero los que no traen ``position`` (se publicaron antes de que existiera, así que son
    anteriores a todos los que sí la traen), por ``occurred_at``; después los demás por
    ``position``. ``event_id`` desempata a los antiguos con el mismo instante: el resultado
    siempre es el mismo, aunque en ese caso no se puede saber cuál ocurrió primero.
    ``recorded_at`` no sirve para ordenar: un evento que esperó un reintento se registra
    después que los siguientes.
    """

    def key(recorded: RecordedEvent) -> tuple[int, datetime, str]:
        event = recorded.event
        # Sin posición cuenta como 0: las posiciones del outbox empiezan en 1.
        return (event.position or 0, event.occurred_at, str(event.event_id))

    return sorted(events, key=key)
