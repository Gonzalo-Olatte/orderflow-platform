"""Agregado Cart: el carrito de compras previo a la orden.

ACTIVE -> CHECKED_OUT (se convirtió en orden) o EXPIRED (venció sin comprarse). El carrito no
reserva stock: la reserva ocurre al crear la orden. Cada ítem guarda el precio que vio el
cliente, para detectar al comprar si cambió. El carrito dura ``CartPolicy.ttl`` desde el
último cambio del cliente; el instante actual llega como parámetro, igual que en Order.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.errors import (
    CartExpiredError,
    InvalidCartError,
    InvalidCartStateError,
)
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.value_objects import Money, Quantity, Sku


@dataclass(frozen=True, slots=True)
class CartId:
    """Identificador de carrito basado en UUID."""

    value: uuid.UUID

    @classmethod
    def new(cls) -> "CartId":
        return cls(uuid.uuid4())

    @classmethod
    def parse(cls, raw: str) -> "CartId":
        try:
            return cls(uuid.UUID(raw))
        except ValueError as exc:
            raise InvalidCartError(f"Identificador de carrito inválido: {raw!r}") from exc

    def __str__(self) -> str:
        return str(self.value)


def _require_aware(moment: datetime) -> None:
    if moment.utcoffset() is None:
        raise InvalidCartError(f"El instante debe tener zona horaria: {moment.isoformat()}")


@dataclass(frozen=True, slots=True)
class CartPolicy:
    """Duración del carrito, configurable por cliente (2 horas por defecto).

    El plazo se renueva con cada cambio del cliente: vence ``ttl`` después del último.
    """

    ttl: timedelta = timedelta(hours=2)

    def __post_init__(self) -> None:
        if not isinstance(self.ttl, timedelta) or self.ttl <= timedelta(0):
            raise InvalidCartError(f"La duración del carrito debe ser positiva: {self.ttl!r}")


@dataclass(frozen=True, slots=True)
class CartItem:
    """Producto en el carrito con el precio que vio el cliente al agregarlo."""

    sku: Sku
    quantity: Quantity
    unit_price: Money

    def __post_init__(self) -> None:
        if self.quantity.is_zero:
            raise InvalidCartError(f"El ítem {self.sku} debe tener al menos una unidad")

    @property
    def subtotal(self) -> Money:
        return self.unit_price * self.quantity


@dataclass(frozen=True, slots=True)
class PriceChange:
    """Diferencia entre el precio que vio el cliente y el precio actual del producto."""

    sku: Sku
    seen: Money
    current: Money

    def __str__(self) -> str:
        return f"{self.sku} de {self.seen} a {self.current}"


class CartStatus(StrEnum):
    ACTIVE = "ACTIVE"
    CHECKED_OUT = "CHECKED_OUT"
    EXPIRED = "EXPIRED"


class Cart(AggregateRoot):
    """Raíz de agregado del carrito.

    Reglas: un SKU por ítem, una sola moneda y cantidades mayores que cero. Solo un carrito
    ACTIVE y vigente acepta cambios, y cada cambio renueva su vencimiento. Un carrito
    CHECKED_OUT guarda la orden que generó y no se puede volver a comprar.

    El constructor reconstruye un carrito existente sin emitir eventos; ``Cart.create`` abre
    uno nuevo y vacío. Por ahora el carrito no registra eventos de dominio.
    """

    __slots__ = ("_expires_at", "_id", "_items", "_order_id", "_status")

    def __init__(
        self,
        cart_id: CartId,
        items: Iterable[CartItem] = (),
        *,
        expires_at: datetime,
        status: CartStatus = CartStatus.ACTIVE,
        order_id: OrderId | None = None,
    ) -> None:
        super().__init__()
        _require_aware(expires_at)
        self._id = cart_id
        self._items = self._validate_items(tuple(items))
        self._expires_at = expires_at
        self._status = status
        self._order_id = order_id
        if (status is CartStatus.CHECKED_OUT) != (order_id is not None):
            raise InvalidCartError(
                f"El carrito {cart_id} en estado {status}: solo un carrito comprado "
                "tiene order_id, y siempre lo tiene"
            )

    @classmethod
    def create(cls, cart_id: CartId, now: datetime, policy: CartPolicy) -> "Cart":
        _require_aware(now)
        return cls(cart_id, expires_at=now + policy.ttl)

    @staticmethod
    def _validate_items(items: tuple[CartItem, ...]) -> dict[Sku, CartItem]:
        by_sku = {item.sku: item for item in items}
        if len(by_sku) != len(items):
            raise InvalidCartError("Cada SKU puede aparecer en un solo ítem del carrito")
        currencies = {item.unit_price.currency for item in items}
        if len(currencies) > 1:
            raise InvalidCartError(
                f"Todos los ítems deben usar la misma moneda: {sorted(currencies)}"
            )
        return by_sku

    @property
    def id(self) -> CartId:
        return self._id

    @property
    def items(self) -> tuple[CartItem, ...]:
        return tuple(self._items.values())

    @property
    def status(self) -> CartStatus:
        return self._status

    @property
    def expires_at(self) -> datetime:
        return self._expires_at

    @property
    def order_id(self) -> OrderId | None:
        return self._order_id

    @property
    def currency(self) -> str | None:
        """Moneda de los ítems; un carrito vacío todavía no tiene moneda."""
        for item in self._items.values():
            return item.unit_price.currency
        return None

    @property
    def total(self) -> Money | None:
        """Suma de los subtotales con los precios que vio el cliente; None si está vacío."""
        if self.currency is None:
            return None
        total = Money.zero(self.currency)
        for item in self._items.values():
            total = total + item.subtotal
        return total

    def is_expired(self, now: datetime) -> bool:
        _require_aware(now)
        return now >= self._expires_at

    def add_item(
        self, sku: Sku, quantity: Quantity, unit_price: Money, now: datetime, policy: CartPolicy
    ) -> None:
        """Agrega un producto; si ya estaba, suma la cantidad y toma el precio nuevo."""
        self._require_open(now, "agregar productos")
        current = self.currency
        if current is not None and unit_price.currency != current:
            raise InvalidCartError(
                f"El carrito {self._id} usa {current}: no se puede agregar {sku} "
                f"en {unit_price.currency}"
            )
        existing = self._items.get(sku)
        total = quantity if existing is None else existing.quantity + quantity
        self._items[sku] = CartItem(sku, total, unit_price)
        self._renew(now, policy)

    def change_quantity(
        self, sku: Sku, quantity: Quantity, now: datetime, policy: CartPolicy
    ) -> None:
        """Fija la cantidad de un ítem; para sacarlo del carrito se usa ``remove_item``."""
        self._require_open(now, "cambiar cantidades")
        item = self._item(sku)
        self._items[sku] = CartItem(sku, quantity, item.unit_price)
        self._renew(now, policy)

    def remove_item(self, sku: Sku, now: datetime, policy: CartPolicy) -> None:
        self._require_open(now, "quitar productos")
        self._item(sku)
        del self._items[sku]
        self._renew(now, policy)

    def accept_price(self, sku: Sku, unit_price: Money, now: datetime, policy: CartPolicy) -> None:
        """El cliente acepta el precio actual de un producto cuyo precio cambió."""
        self._require_open(now, "aceptar precios")
        item = self._item(sku)
        if unit_price.currency != item.unit_price.currency:
            raise InvalidCartError(
                f"El precio de {sku} debe seguir en {item.unit_price.currency}: "
                f"se recibió {unit_price.currency}"
            )
        self._items[sku] = CartItem(sku, item.quantity, unit_price)
        self._renew(now, policy)

    def require_checkout_ready(self, now: datetime) -> None:
        """Comprueba que el carrito se pueda comprar: activo, vigente y con ítems."""
        self._require_open(now, "comprar")
        if not self._items:
            raise InvalidCartError(f"El carrito {self._id} está vacío: no se puede comprar")

    def check_out(self, order_id: OrderId, now: datetime) -> None:
        """Marca el carrito como comprado por la orden ``order_id``."""
        self.require_checkout_ready(now)
        self._status = CartStatus.CHECKED_OUT
        self._order_id = order_id

    def expire(self, now: datetime) -> None:
        """Cierra un carrito activo cuyo plazo ya venció."""
        _require_aware(now)
        self._require_active("vencer")
        if not self.is_expired(now):
            raise InvalidCartStateError(
                f"El carrito {self._id} sigue vigente hasta {self._expires_at.isoformat()}"
            )
        self._status = CartStatus.EXPIRED

    def _require_active(self, action: str) -> None:
        if self._status is not CartStatus.ACTIVE:
            raise InvalidCartStateError(
                f"El carrito {self._id} está {self._status}: no se puede {action}"
            )

    def _require_open(self, now: datetime, action: str) -> None:
        _require_aware(now)
        self._require_active(action)
        if self.is_expired(now):
            raise CartExpiredError(
                f"El carrito {self._id} venció el {self._expires_at.isoformat()}"
            )

    def _item(self, sku: Sku) -> CartItem:
        item = self._items.get(sku)
        if item is None:
            raise InvalidCartError(f"El carrito {self._id} no tiene el producto {sku}")
        return item

    def _renew(self, now: datetime, policy: CartPolicy) -> None:
        self._expires_at = now + policy.ttl

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Cart):
            return NotImplemented
        return self._id == other._id

    def __hash__(self) -> int:
        return hash(self._id)

    def __repr__(self) -> str:
        return f"Cart(id={self._id}, status={self._status}, items={len(self._items)})"
