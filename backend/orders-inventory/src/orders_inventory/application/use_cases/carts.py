"""Casos de uso del carrito: armarlo, ver los cambios de precio y comprarlo.

Cada cambio bloquea primero el carrito (``SELECT ... FOR UPDATE``): dos cambios simultáneos
del mismo carrito se aplican de a uno y ninguno pisa al otro. Un producto nuevo se guarda con el
precio actual del catálogo. Para aceptar un cambio, el cliente envía el precio que vio: si ya no
es el actual, no se acepta (``CartPriceChangedError``).

``checkout_cart`` compra el carrito como ``create_order``: exige una ``Idempotency-Key`` que se
toma antes que nada (un reintento con la misma clave devuelve la misma orden; si la primera
petición sigue en curso, se rechaza sin esperarla), bloquea el
carrito y después sus productos en una sola consulta ordenada por SKU, y valida precio y stock
con las filas ya bloqueadas. Si algún precio cambió desde que el cliente lo vio, no se crea la
orden ni se reserva nada (``CartPriceChangedError``): el cliente acepta el precio nuevo y
vuelve a comprar. Dos compras simultáneas del mismo carrito se serializan en su fila y la
segunda lo encuentra ya comprado.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from orders_inventory.application.idempotency import request_hash, run_once, validated_key
from orders_inventory.application.ports import IdempotencyRecord, UnitOfWork
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.application.use_cases.orders import (
    ORDER_CREATED,
    Clock,
    OrderView,
    replayed_order,
    utc_now,
)
from orders_inventory.domain import services
from orders_inventory.domain.cart import Cart, CartId, CartPolicy, CartStatus
from orders_inventory.domain.errors import (
    CartExpiredError,
    CartNotFoundError,
    InvalidMoneyError,
    ProductNotFoundError,
)
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.domain.product import Product
from orders_inventory.domain.value_objects import Money, Quantity, Sku

PRICE_UP = "UP"
PRICE_DOWN = "DOWN"


def price_change(seen: Money, current: Money) -> str | None:
    """Cómo cambió el precio desde que el cliente lo vio: subió, bajó o ``None`` si sigue
    igual. Los dos están en la misma moneda: un producto nunca cambia de moneda."""
    if seen < current:
        return PRICE_UP
    if current < seen:
        return PRICE_DOWN
    return None


@dataclass(frozen=True, slots=True)
class CartItemView:
    sku: str
    name: str
    quantity: int
    unit_price: str
    currency: str
    current_price: str
    current_currency: str
    price_change: str | None
    subtotal: str


@dataclass(frozen=True, slots=True)
class CartView:
    """El carrito con el precio que vio el cliente y el actual de cada ítem.

    ``total`` suma los precios que vio el cliente: es lo que pagaría si ningún precio cambió.
    ``price_changes`` indica si debe aceptar algún precio antes de comprar; un carrito ya
    comprado no tiene nada que aceptar, aunque el catálogo cambie después.
    """

    cart_id: str
    status: str
    items: tuple[CartItemView, ...]
    total: str | None
    currency: str | None
    expires_at: datetime
    order_id: str | None
    price_changes: bool

    @classmethod
    def of(cls, cart: Cart, products: Mapping[Sku, Product]) -> "CartView":
        active = cart.status is CartStatus.ACTIVE
        items = tuple(
            CartItemView(
                sku=item.sku.value,
                name=products[item.sku].name,
                quantity=item.quantity.value,
                unit_price=str(item.unit_price.amount),
                currency=item.unit_price.currency,
                current_price=str(products[item.sku].price.amount),
                current_currency=products[item.sku].price.currency,
                price_change=(
                    price_change(item.unit_price, products[item.sku].price) if active else None
                ),
                subtotal=str(item.subtotal.amount),
            )
            for item in cart.items
        )
        total = cart.total
        return cls(
            cart_id=str(cart.id),
            status=cart.status.value,
            items=items,
            total=None if total is None else str(total.amount),
            currency=cart.currency,
            expires_at=cart.expires_at,
            order_id=None if cart.order_id is None else str(cart.order_id),
            price_changes=any(item.price_change is not None for item in items),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class CartItemChange:
    """Producto y cantidad que el cliente agrega o fija en su carrito."""

    cart_id: str
    sku: str
    quantity: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptPrice:
    """Precio nuevo que el cliente vio y acepta, en la moneda del producto."""

    cart_id: str
    sku: str
    price: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckoutCart:
    """Compra del carrito; ``idempotency_key`` es obligatoria, como al crear una orden."""

    cart_id: str
    idempotency_key: str

    def body(self) -> dict[str, str]:
        return {"cart_id": self.cart_id}


def _product(uow: UnitOfWork, sku: Sku) -> Product:
    product = uow.products.get(sku)
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return product


def _view(uow: UnitOfWork, cart: Cart) -> CartView:
    """Arma la vista con los precios actuales, leídos sin bloqueo en la misma transacción."""
    products = {item.sku: _product(uow, item.sku) for item in cart.items}
    return CartView.of(cart, products)


def _locked_cart(uow: UnitOfWork, cart_id: CartId) -> Cart:
    cart = uow.carts.get_for_update(cart_id)
    if cart is None:
        raise CartNotFoundError(f"No existe el carrito {cart_id}")
    return cart


@logged_use_case("create_cart")
def create_cart(uow: UnitOfWork, policy: CartPolicy, clock: Clock = utc_now) -> CartView:
    """Abre un carrito vacío que vence ``policy.ttl`` después de su último cambio."""
    cart = Cart.create(CartId.new(), clock(), policy)
    with uow:
        uow.carts.add(cart)
        uow.commit()
    return CartView.of(cart, {})


@logged_use_case("get_cart")
def get_cart(uow: UnitOfWork, cart_id: str, clock: Clock = utc_now) -> CartView:
    """El carrito con sus avisos de precio. Uno vencido ya no existe para el cliente
    (``CartExpiredError``); uno comprado se devuelve con la orden que generó."""
    parsed = CartId.parse(cart_id)
    now = clock()
    with uow:
        cart = uow.carts.get(parsed)
        if cart is None:
            raise CartNotFoundError(f"No existe el carrito {parsed}")
        if cart.status is CartStatus.EXPIRED or (
            cart.status is CartStatus.ACTIVE and cart.is_expired(now)
        ):
            raise CartExpiredError(f"El carrito {parsed} venció el {cart.expires_at.isoformat()}")
        return _view(uow, cart)


@logged_use_case("add_cart_item")
def add_item(
    uow: UnitOfWork, command: CartItemChange, policy: CartPolicy, clock: Clock = utc_now
) -> CartView:
    """Agrega el producto con su precio actual; si ya estaba, suma la cantidad.

    Un producto que ya estaba conserva el precio que vio el cliente: si cambió, el aviso sigue
    hasta que lo acepte (``accept_price``).
    """
    cart_id, sku = CartId.parse(command.cart_id), Sku(command.sku)
    with uow:
        cart = _locked_cart(uow, cart_id)
        price = _product(uow, sku).price
        cart.add_item(sku, Quantity(command.quantity), price, clock(), policy)
        view = _view(uow, cart)
        uow.commit()
    return view


@logged_use_case("change_cart_item_quantity")
def change_quantity(
    uow: UnitOfWork, command: CartItemChange, policy: CartPolicy, clock: Clock = utc_now
) -> CartView:
    """Fija la cantidad de un producto que ya está en el carrito (al menos una unidad)."""
    cart_id, sku = CartId.parse(command.cart_id), Sku(command.sku)
    with uow:
        cart = _locked_cart(uow, cart_id)
        cart.change_quantity(sku, Quantity(command.quantity), clock(), policy)
        view = _view(uow, cart)
        uow.commit()
    return view


@logged_use_case("remove_cart_item")
def remove_item(
    uow: UnitOfWork, cart_id: str, sku: str, policy: CartPolicy, clock: Clock = utc_now
) -> CartView:
    parsed, parsed_sku = CartId.parse(cart_id), Sku(sku)
    with uow:
        cart = _locked_cart(uow, parsed)
        cart.remove_item(parsed_sku, clock(), policy)
        view = _view(uow, cart)
        uow.commit()
    return view


@logged_use_case("accept_cart_price")
def accept_price(
    uow: UnitOfWork, command: AcceptPrice, policy: CartPolicy, clock: Clock = utc_now
) -> CartView:
    """El cliente acepta el precio que vio y el aviso desaparece.

    El producto se lee sin bloqueo: si su precio cambia justo después, el carrito guarda el que el
    cliente aceptó y la compra vuelve a pedirle que acepte el nuevo.
    """
    cart_id, sku = CartId.parse(command.cart_id), Sku(command.sku)
    with uow:
        cart = _locked_cart(uow, cart_id)
        current = _product(uow, sku).price
        seen = Money.of(command.price, current.currency)
        if seen.amount != Decimal(command.price):  # redondeado sería otro precio, no el que vio
            raise InvalidMoneyError(f"El precio aceptado tiene decimales de más: {command.price}")
        cart.accept_price(sku, seen, current, clock(), policy)
        view = _view(uow, cart)
        uow.commit()
    return view


@logged_use_case("checkout_cart")
def checkout_cart(
    uow: UnitOfWork, command: CheckoutCart, policy: OrderPolicy, clock: Clock = utc_now
) -> OrderView:
    """Crea la orden con los ítems del carrito y reserva su stock (todo o nada).

    Con una clave ya usada devuelve la misma orden con su estado actual, sin tocar el carrito ni
    el stock.
    """
    key = validated_key(command.idempotency_key)
    cart_id = CartId.parse(command.cart_id)
    body_hash = request_hash(command.body())  # con los datos ya validados

    def buy() -> tuple[OrderView, IdempotencyRecord]:
        cart = _locked_cart(uow, cart_id)
        products = uow.products.get_many_for_update(item.sku for item in cart.items)
        order = services.checkout_cart(cart, OrderId.new(), products, clock(), policy)
        uow.orders.add(order)
        view = OrderView.of(order)
        return view, IdempotencyRecord(key, body_hash, ORDER_CREATED, view.to_json(), view.order_id)

    return run_once(uow, key, body_hash, buy, lambda stored: replayed_order(uow, stored))
