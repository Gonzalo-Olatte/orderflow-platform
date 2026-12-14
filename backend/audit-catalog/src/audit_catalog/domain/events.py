"""Evento de auditoría: el registro inmutable de algo que ocurrió en orders-inventory.

``ORDER_EVENTS`` son los eventos que forman la línea de tiempo de una orden: su agregado es la
orden. ``PRODUCT_EVENTS`` pertenecen a un producto (su agregado es el SKU) y se auditan sin
orden. Un tipo fuera de ambas listas no se registra: alguien debe decidir antes a qué línea de
tiempo pertenece.
"""

import uuid
from collections.abc import Mapping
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
        "OrderReturned",
        "RefundRequested",
    }
)
PRODUCT_EVENTS = frozenset({"StockAdjusted", "ProductPriceChanged"})


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEvent:
    """``event_id`` identifica al evento: dos entregas con el mismo son el mismo hecho."""

    event_id: uuid.UUID
    event_type: str
    event_version: int
    aggregate_id: str
    occurred_at: datetime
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

    @property
    def order_id(self) -> str | None:
        """La orden a cuya línea de tiempo pertenece, o ``None`` si es de un producto."""
        return self.aggregate_id if self.event_type in ORDER_EVENTS else None
