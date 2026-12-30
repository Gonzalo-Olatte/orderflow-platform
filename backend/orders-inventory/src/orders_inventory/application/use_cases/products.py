"""Casos de uso del catálogo y el stock de productos.

Cada caso de uso trabaja en una sola unidad de trabajo (una transacción): lee lo que necesita,
deja que el agregado aplique sus reglas y confirma; los eventos que registró el producto
(``StockAdjusted``, ``ProductPriceChanged``) quedan en el outbox en el mismo commit. Los que
modifican un producto lo leen bloqueado, así dos ajustes simultáneos nunca se pisan.

``adjust_stock`` exige una ``Idempotency-Key`` (ver ``application.idempotency``), que se guarda en
la misma transacción que el stock y su evento: el mismo ajuste repetido se aplica una sola vez.

Reciben y devuelven tipos primitivos (``ProductView``), para que la API no conozca los
agregados del dominio.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from orders_inventory.application.idempotency import request_hash, run_once, validated_key
from orders_inventory.application.ports import (
    DuplicateAggregateError,
    IdempotencyRecord,
    UnitOfWork,
)
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.errors import (
    InvalidQuantityError,
    ProductAlreadyExistsError,
    ProductNotFoundError,
)
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Quantity, Sku

STOCK_ADJUSTED = 200
"""Estado HTTP con que la API responde un ajuste; se guarda con la clave."""


@dataclass(frozen=True, slots=True)
class ProductView:
    """Un producto con su precio y sus existencias, listo para responder una consulta.

    ``replayed`` marca la respuesta a un ajuste repetido con la misma ``Idempotency-Key`` (la API
    lo indica con el encabezado ``Idempotent-Replayed``).
    """

    sku: str
    name: str
    price: str
    currency: str
    on_hand: int
    reserved: int
    available: int
    replayed: bool = field(default=False, compare=False)

    @classmethod
    def of(cls, product: Product) -> "ProductView":
        return cls(
            sku=product.sku.value,
            name=product.name,
            price=str(product.price.amount),
            currency=product.price.currency,
            on_hand=product.stock.on_hand.value,
            reserved=product.stock.reserved.value,
            available=product.available.value,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "price": self.price,
            "currency": self.currency,
            "on_hand": self.on_hand,
            "reserved": self.reserved,
            "available": self.available,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateProduct:
    """Alta de un producto; ``initial_stock`` mayor que cero se registra como un ajuste."""

    sku: str
    name: str
    price: str
    currency: str
    initial_stock: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class AdjustStock:
    """Ingreso (``change`` positivo) o retiro (negativo) de unidades de la bodega.

    ``idempotency_key`` es obligatoria: una por ajuste, la misma al repetirlo.
    """

    idempotency_key: str
    sku: str
    change: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangePrice:
    """Precio nuevo en la moneda en que ya se vende el producto."""

    sku: str
    price: str


def _found(product: Product | None, sku: Sku) -> Product:
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return product


def _locked(uow: UnitOfWork, sku: Sku) -> Product:
    return _found(uow.products.get_for_update(sku), sku)


def _current(uow: UnitOfWork, sku: Sku) -> ProductView:
    return ProductView.of(_found(uow.products.get(sku), sku))


@logged_use_case("create_product")
def create_product(uow: UnitOfWork, command: CreateProduct, tenant: Tenant) -> ProductView:
    """Da de alta el producto; su precio debe estar en la moneda de ``tenant``."""
    price = Money.of(command.price, command.currency)
    product = Product.create(tenant, Sku(command.sku), command.name, price)
    if command.initial_stock:
        product.increase_stock(Quantity(command.initial_stock))
    with uow:
        uow.products.add(product)
        try:
            uow.commit()
        except DuplicateAggregateError as error:
            raise ProductAlreadyExistsError(f"Ya existe el producto {product.sku}") from error
    return ProductView.of(product)


@logged_use_case("adjust_stock")
def adjust_stock(uow: UnitOfWork, command: AdjustStock) -> ProductView:
    """Suma o retira unidades una sola vez por clave.

    Con una clave ya usada devuelve el producto con su stock actual, que puede haber cambiado
    desde el ajuste, sin mover unidades ni registrar otro evento.
    """
    key = validated_key(command.idempotency_key)
    if command.change == 0:
        raise InvalidQuantityError("El ajuste de stock no puede ser cero")
    sku = Sku(command.sku)
    body_hash = request_hash({"sku": sku.value, "change": command.change})

    def adjust() -> tuple[ProductView, IdempotencyRecord]:
        product = _locked(uow, sku)
        if command.change > 0:
            product.increase_stock(Quantity(command.change))
        else:
            product.decrease_stock(Quantity(-command.change))
        view = ProductView.of(product)
        return view, IdempotencyRecord(key, body_hash, STOCK_ADJUSTED, view.to_json())

    return run_once(
        uow, key, body_hash, adjust, lambda _: replace(_current(uow, sku), replayed=True)
    )


@logged_use_case("change_price")
def change_price(uow: UnitOfWork, command: ChangePrice) -> ProductView:
    with uow:
        product = _locked(uow, Sku(command.sku))
        product.change_price(Money.of(command.price, product.price.currency))
        uow.commit()
    return ProductView.of(product)


@logged_use_case("get_product")
def get_product(uow: UnitOfWork, sku: str) -> ProductView:
    with uow:
        return _current(uow, Sku(sku))


@logged_use_case("list_products")
def list_products(uow: UnitOfWork) -> Sequence[ProductView]:
    with uow:
        return [ProductView.of(product) for product in uow.products.list()]
