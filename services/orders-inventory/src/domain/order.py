"""Agregado Order: líneas, total y ciclo de vida PENDING -> CONFIRMED -> CANCELLED."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from src.domain.errors import InvalidOrderError, InvalidOrderTransitionError
from src.domain.value_objects import Money, Quantity, Sku


@dataclass(frozen=True, slots=True)
class OrderId:
    """Identificador de orden basado en UUID."""

    value: uuid.UUID

    @classmethod
    def new(cls) -> "OrderId":
        return cls(uuid.uuid4())

    @classmethod
    def parse(cls, raw: str) -> "OrderId":
        try:
            return cls(uuid.UUID(raw))
        except ValueError as exc:
            raise InvalidOrderError(f"Identificador de orden inválido: {raw!r}") from exc

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class OrderLine:
    """Línea de orden con el precio unitario congelado al momento de la compra."""

    sku: Sku
    quantity: Quantity
    unit_price: Money

    def __post_init__(self) -> None:
        if self.quantity.is_zero:
            raise InvalidOrderError(f"La línea de {self.sku} debe tener al menos una unidad")

    @property
    def subtotal(self) -> Money:
        return self.unit_price * self.quantity


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


_ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({OrderStatus.CONFIRMED, OrderStatus.CANCELLED}),
    OrderStatus.CONFIRMED: frozenset({OrderStatus.CANCELLED}),
    OrderStatus.CANCELLED: frozenset(),
}


class Order:
    """Raíz de agregado de una orden.

    Reglas: al menos una línea, un SKU por línea, una sola moneda y solo transiciones
    PENDING -> CONFIRMED, PENDING -> CANCELLED y CONFIRMED -> CANCELLED.
    """

    __slots__ = ("_id", "_lines", "_status")

    def __init__(
        self,
        order_id: OrderId,
        lines: Iterable[OrderLine],
        status: OrderStatus = OrderStatus.PENDING,
    ) -> None:
        self._id = order_id
        self._lines = self._validate_lines(tuple(lines))
        self._status = status

    @staticmethod
    def _validate_lines(lines: tuple[OrderLine, ...]) -> tuple[OrderLine, ...]:
        if not lines:
            raise InvalidOrderError("La orden debe tener al menos una línea")
        skus = [line.sku for line in lines]
        if len(set(skus)) != len(skus):
            raise InvalidOrderError("Cada SKU puede aparecer en una sola línea de la orden")
        currencies = {line.unit_price.currency for line in lines}
        if len(currencies) > 1:
            raise InvalidOrderError(
                f"Todas las líneas deben usar la misma moneda: {sorted(currencies)}"
            )
        return lines

    @property
    def id(self) -> OrderId:
        return self._id

    @property
    def lines(self) -> tuple[OrderLine, ...]:
        return self._lines

    @property
    def status(self) -> OrderStatus:
        return self._status

    @property
    def currency(self) -> str:
        return self._lines[0].unit_price.currency

    @property
    def total(self) -> Money:
        total = Money.zero(self.currency)
        for line in self._lines:
            total = total + line.subtotal
        return total

    @property
    def holds_stock(self) -> bool:
        """Una orden no cancelada mantiene reservadas sus unidades."""
        return self._status is not OrderStatus.CANCELLED

    def confirm(self) -> None:
        self._transition_to(OrderStatus.CONFIRMED)

    def cancel(self) -> None:
        self._transition_to(OrderStatus.CANCELLED)

    def _transition_to(self, target: OrderStatus) -> None:
        if target not in _ALLOWED_TRANSITIONS[self._status]:
            raise InvalidOrderTransitionError(
                f"La orden {self._id} no puede pasar de {self._status} a {target}"
            )
        self._status = target

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Order):
            return NotImplemented
        return self._id == other._id

    def __hash__(self) -> int:
        return hash(self._id)

    def __repr__(self) -> str:
        return f"Order(id={self._id}, status={self._status}, lines={len(self._lines)})"
