"""Casos de uso del catálogo y el stock de productos.

Cada caso de uso trabaja en una sola unidad de trabajo (una transacción): lee lo que necesita,
deja que el agregado aplique sus reglas y confirma; los eventos que registró el producto
(``StockAdjusted``, ``ProductPriceChanged``) quedan en el outbox en el mismo commit. Los que
modifican un producto lo leen bloqueado, así dos ajustes simultáneos nunca se pisan.

Reciben y devuelven tipos primitivos (``ProductView``), para que la API no conozca los
agregados del dominio.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from orders_inventory.application.ports import DuplicateAggregateError, UnitOfWork
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.errors import (
    InvalidQuantityError,
    ProductAlreadyExistsError,
    ProductNotFoundError,
)
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Quantity, Sku


@dataclass(frozen=True, slots=True)
class ProductView:
    """Un producto con su precio y sus existencias, listo para responder una consulta."""

    sku: str
    name: str
    price: str
    currency: str
    on_hand: int
    reserved: int
    available: int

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
    """Ingreso (``change`` positivo) o retiro (negativo) de unidades de la bodega."""

    sku: str
    change: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangePrice:
    """Precio nuevo en la moneda en que ya se vende el producto."""

    sku: str
    price: str


def _locked(uow: UnitOfWork, sku: str) -> Product:
    product = uow.products.get_for_update(Sku(sku))
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return product


@logged_use_case("create_product")
def create_product(uow: UnitOfWork, command: CreateProduct, tenant: Tenant) -> ProductView:
    """Da de alta el producto; su precio debe estar en la moneda de ``tenant``, que no puede ser
    otra que la de los productos que la tienda ya tiene."""
    price = Money.of(command.price, command.currency)
    product = Product.create(tenant, Sku(command.sku), command.name, price)
    if command.initial_stock:
        product.increase_stock(Quantity(command.initial_stock))
    with uow:
        tenant.require_unchanged_currency(uow.products.other_currency_in_use(tenant.currency))
        uow.products.add(product)
        try:
            uow.commit()
        except DuplicateAggregateError as error:
            raise ProductAlreadyExistsError(f"Ya existe el producto {product.sku}") from error
    return ProductView.of(product)


@logged_use_case("adjust_stock")
def adjust_stock(uow: UnitOfWork, command: AdjustStock) -> ProductView:
    if command.change == 0:
        raise InvalidQuantityError("El ajuste de stock no puede ser cero")
    with uow:
        product = _locked(uow, command.sku)
        if command.change > 0:
            product.increase_stock(Quantity(command.change))
        else:
            product.decrease_stock(Quantity(-command.change))
        uow.commit()
    return ProductView.of(product)


@logged_use_case("change_price")
def change_price(uow: UnitOfWork, command: ChangePrice) -> ProductView:
    with uow:
        product = _locked(uow, command.sku)
        product.change_price(Money.of(command.price, product.price.currency))
        uow.commit()
    return ProductView.of(product)


@logged_use_case("get_product")
def get_product(uow: UnitOfWork, sku: str) -> ProductView:
    with uow:
        product = uow.products.get(Sku(sku))
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return ProductView.of(product)


@logged_use_case("list_products")
def list_products(uow: UnitOfWork) -> Sequence[ProductView]:
    with uow:
        return [ProductView.of(product) for product in uow.products.list()]
