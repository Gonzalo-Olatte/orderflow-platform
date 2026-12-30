"""Agregado Product y su value object Stock."""

from dataclasses import dataclass

from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InsufficientStockError,
    InvalidProductError,
    InvalidQuantityError,
    InvalidStockOperationError,
)
from orders_inventory.domain.events import (
    ProductPriceChanged,
    StockAdjusted,
    StockReleased,
    StockReserved,
)
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Quantity, Sku, has_control_characters

_MAX_NAME_LENGTH = 120


def _require_positive(quantity: Quantity, operation: str) -> None:
    if quantity.is_zero:
        raise InvalidQuantityError(f"La cantidad a {operation} debe ser mayor que cero")


@dataclass(frozen=True, slots=True)
class Stock:
    """Existencias de un producto.

    Invariante: ``reserved <= on_hand``, por lo que ``available`` nunca es negativo.
    Cada operación devuelve un nuevo Stock; nunca muta el actual.
    """

    on_hand: Quantity
    reserved: Quantity

    def __post_init__(self) -> None:
        if self.reserved > self.on_hand:
            raise InvalidStockOperationError(
                f"Lo reservado ({self.reserved}) supera las existencias ({self.on_hand})"
            )

    @classmethod
    def empty(cls) -> "Stock":
        return cls(on_hand=Quantity.zero(), reserved=Quantity.zero())

    @property
    def available(self) -> Quantity:
        return self.on_hand - self.reserved

    def increase(self, quantity: Quantity) -> "Stock":
        _require_positive(quantity, "ingresar")
        return Stock(on_hand=self.on_hand + quantity, reserved=self.reserved)

    def decrease(self, quantity: Quantity) -> "Stock":
        _require_positive(quantity, "retirar")
        if quantity > self.available:
            raise InsufficientStockError(
                f"No se pueden retirar {quantity} unidades: disponibles {self.available}"
            )
        return Stock(on_hand=self.on_hand - quantity, reserved=self.reserved)

    def reserve(self, quantity: Quantity) -> "Stock":
        _require_positive(quantity, "reservar")
        if quantity > self.available:
            raise InsufficientStockError(
                f"No se pueden reservar {quantity} unidades: disponibles {self.available}"
            )
        return Stock(on_hand=self.on_hand, reserved=self.reserved + quantity)

    def release(self, quantity: Quantity) -> "Stock":
        _require_positive(quantity, "liberar")
        if quantity > self.reserved:
            raise InvalidStockOperationError(
                f"No se pueden liberar {quantity} unidades: reservadas {self.reserved}"
            )
        return Stock(on_hand=self.on_hand, reserved=self.reserved - quantity)

    def consume(self, quantity: Quantity) -> "Stock":
        """Las unidades reservadas salen de la bodega: bajan on_hand y reserved."""
        _require_positive(quantity, "despachar")
        if quantity > self.reserved:
            raise InvalidStockOperationError(
                f"No se pueden despachar {quantity} unidades: reservadas {self.reserved}"
            )
        return Stock(on_hand=self.on_hand - quantity, reserved=self.reserved - quantity)


class Product(AggregateRoot):
    """Raíz de agregado: un producto vendible con su precio y existencias.

    Toda modificación de stock pasa por este agregado para que las reglas
    (nunca negativo, no reservar más de lo disponible) se apliquen en un solo lugar.
    Todo cambio de stock registra un evento con el disponible resultante: ``StockAdjusted`` si
    cambian las existencias (ingreso, retiro y despacho de una reserva), ``StockReserved`` y
    ``StockReleased`` si solo cambia lo reservado. El evento dice qué orden lo causó; un ingreso o
    retiro manual no tiene orden. Un cambio de precio registra ``ProductPriceChanged``.

    El constructor reconstruye un producto existente; ``Product.create`` da de alta uno nuevo y
    exige la moneda del tenant. Desde entonces el producto conserva siempre su moneda.
    """

    __slots__ = ("_name", "_price", "_sku", "_stock")

    def __init__(self, sku: Sku, name: str, price: Money, stock: Stock | None = None) -> None:
        super().__init__()
        self._sku = sku
        self._name = self._validate_name(name)
        self._price = price
        self._stock = stock if stock is not None else Stock.empty()

    @classmethod
    def create(cls, tenant: Tenant, sku: Sku, name: str, price: Money) -> "Product":
        tenant.require_own_currency(price)
        return cls(sku, name, price)

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str):
            raise InvalidProductError(f"El nombre del producto debe ser texto: {name!r}")
        cleaned = name.strip()
        if not cleaned:
            raise InvalidProductError("El nombre del producto no puede estar vacío")
        if len(cleaned) > _MAX_NAME_LENGTH:
            raise InvalidProductError(
                f"El nombre del producto supera {_MAX_NAME_LENGTH} caracteres"
            )
        if has_control_characters(cleaned):
            raise InvalidProductError("El nombre del producto tiene caracteres de control")
        return cleaned

    @property
    def sku(self) -> Sku:
        return self._sku

    @property
    def name(self) -> str:
        return self._name

    @property
    def price(self) -> Money:
        return self._price

    @property
    def stock(self) -> Stock:
        return self._stock

    @property
    def available(self) -> Quantity:
        return self._stock.available

    def rename(self, name: str) -> None:
        self._name = self._validate_name(name)

    def change_price(self, price: Money) -> None:
        """Fija un precio nuevo; repetir el precio actual no hace nada.

        Un producto nunca cambia de moneda: un precio en otra se rechaza.
        """
        if price.currency != self._price.currency:
            raise CurrencyMismatchError(
                f"El producto {self._sku} se vende en {self._price.currency}: "
                f"no puede pasar a {price.currency}"
            )
        if price == self._price:
            return
        previous, self._price = self._price, price
        self._record(
            ProductPriceChanged(
                sku=self._sku.value,
                old_price=str(previous.amount),
                old_currency=previous.currency,
                new_price=str(price.amount),
                new_currency=price.currency,
            )
        )

    def increase_stock(self, quantity: Quantity) -> None:
        """Ingreso manual a la bodega."""
        self._stock = self._stock.increase(quantity)
        self._record_adjustment(quantity.value, None)

    def decrease_stock(self, quantity: Quantity) -> None:
        """Retiro manual de la bodega."""
        self._stock = self._stock.decrease(quantity)
        self._record_adjustment(-quantity.value, None)

    def _record_adjustment(self, change: int, order_id: OrderId | None) -> None:
        self._record(
            StockAdjusted(
                sku=self._sku.value,
                change=change,
                on_hand=self._stock.on_hand.value,
                reserved=self._stock.reserved.value,
                available=self._stock.available.value,
                source_order_id=None if order_id is None else str(order_id),
            )
        )

    def reserve(self, quantity: Quantity, order_id: OrderId) -> None:
        self._stock = self._stock.reserve(quantity)
        self._record(
            StockReserved(
                sku=self._sku.value,
                quantity=quantity.value,
                on_hand=self._stock.on_hand.value,
                reserved=self._stock.reserved.value,
                available=self._stock.available.value,
                source_order_id=str(order_id),
            )
        )

    def release(self, quantity: Quantity, order_id: OrderId) -> None:
        self._stock = self._stock.release(quantity)
        self._record(
            StockReleased(
                sku=self._sku.value,
                quantity=quantity.value,
                on_hand=self._stock.on_hand.value,
                reserved=self._stock.reserved.value,
                available=self._stock.available.value,
                source_order_id=str(order_id),
            )
        )

    def consume_reservation(self, quantity: Quantity, order_id: OrderId) -> None:
        self._stock = self._stock.consume(quantity)
        self._record_adjustment(-quantity.value, order_id)

    def take_back(self, quantity: Quantity, order_id: OrderId) -> None:
        """Reingresa las unidades que devolvió una orden."""
        self._stock = self._stock.increase(quantity)
        self._record_adjustment(quantity.value, order_id)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Product):
            return NotImplemented
        return self._sku == other._sku

    def __hash__(self) -> int:
        return hash(self._sku)

    def __repr__(self) -> str:
        return f"Product(sku={self._sku.value!r}, available={self.available.value})"
