"""Eventos de dominio publicados por orders-inventory.

Son contratos hacia otros servicios: sus campos usan tipos primitivos (texto, enteros e
instantes con zona horaria) para que el formato publicado no dependa de las clases internas
del dominio. Los importes viajan como texto con los decimales de su moneda.
``version`` identifica la versión del esquema de cada tipo de evento.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import ClassVar


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainEvent:
    """Base de todos los eventos: identificador único, instante y versión del esquema."""

    version: ClassVar[int] = 1

    event_id: uuid.UUID = field(default_factory=uuid.uuid4)
    occurred_at: datetime = field(default_factory=_now)

    @property
    def event_type(self) -> str:
        return type(self).__name__


@dataclass(frozen=True, slots=True)
class OrderLineSnapshot:
    sku: str
    quantity: int
    unit_price: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderCreated(DomainEvent):
    order_id: str
    lines: tuple[OrderLineSnapshot, ...]
    total: str
    currency: str
    pay_until: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderPaid(DomainEvent):
    order_id: str
    payment_ref: str
    total: str
    currency: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderCancelled(DomainEvent):
    """Orden cancelada; ``released`` son las unidades que vuelven a quedar disponibles."""

    order_id: str
    reason: str
    released: tuple[OrderLineSnapshot, ...]
    currency: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderDispatched(DomainEvent):
    order_id: str
    courier: str
    tracking_number: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderDelivered(DomainEvent):
    order_id: str
    delivered_at: datetime
    retract_until: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderDeliveryFailed(DomainEvent):
    """El courier dio la entrega por fallida: ``reason`` es LOST, REFUSED o UNREACHABLE."""

    order_id: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderRetracted(DomainEvent):
    """Se aceptó el retracto: el cliente debe devolver el producto. Dinero y stock no cambian."""

    order_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderReturned(DomainEvent):
    """El producto volvió a la bodega; ``returned`` vuelve al stock.

    Sigue a un retracto (``OrderRetracted``) o a una entrega fallida (``OrderDeliveryFailed``).
    """

    order_id: str
    returned: tuple[OrderLineSnapshot, ...]
    currency: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RefundRequested(DomainEvent):
    """Hay que devolver un pago de la orden. Se pide una sola vez, con el producto en la bodega
    o cuando el courier confirma que lo perdió.

    ``reason`` dice por qué: ``CANCELLED_<motivo>`` (se canceló una orden pagada),
    ``RETRACT`` (retracto) o ``DELIVERY_FAILED`` (no se logró entregar).
    ``amount`` es el total pagado.
    """

    order_id: str
    payment_ref: str
    amount: str
    currency: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class StockAdjusted(DomainEvent):
    """Cambiaron las existencias de la bodega (``on_hand``): ingreso, retiro, despacho o
    devolución. ``change`` es la diferencia; lo demás, cómo quedó el stock.

    ``source_order_id`` es la orden que se despachó o devolvió; ``None`` en un ajuste manual.
    """

    sku: str
    change: int
    on_hand: int
    reserved: int
    available: int
    source_order_id: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class StockReserved(DomainEvent):
    """Una orden apartó ``quantity`` unidades: baja lo disponible, no las existencias.

    ``on_hand``, ``reserved`` y ``available`` son cómo quedó el stock. El evento es del producto;
    ``source_order_id`` es la orden que lo causó.
    """

    sku: str
    quantity: int
    on_hand: int
    reserved: int
    available: int
    source_order_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class StockReleased(DomainEvent):
    """Una orden cancelada (también por pago rechazado o vencido) devolvió ``quantity`` unidades
    apartadas: sube lo disponible, no las existencias. Mismos campos que ``StockReserved``."""

    sku: str
    quantity: int
    on_hand: int
    reserved: int
    available: int
    source_order_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ProductPriceChanged(DomainEvent):
    """Nuevo precio de un producto; los carritos que lo contienen avisan al cliente (3.8)."""

    sku: str
    old_price: str
    old_currency: str
    new_price: str
    new_currency: str
