"""Eventos de dominio publicados por orders-inventory.

Son contratos hacia otros servicios: sus campos usan tipos primitivos (texto y enteros)
para que el formato publicado no dependa de las clases internas del dominio.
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


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderCancelled(DomainEvent):
    order_id: str
    released: tuple[OrderLineSnapshot, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class StockAdjusted(DomainEvent):
    sku: str
    change: int
    on_hand: int
    reserved: int
    available: int
