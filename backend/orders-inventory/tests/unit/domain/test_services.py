from datetime import datetime, timedelta

import pytest

from orders_inventory.domain.cart import (
    Cart,
    CartItem,
    CartPolicy,
    CartStatus,
    PriceChange,
)
from orders_inventory.domain.errors import (
    CartExpiredError,
    CartPriceChangedError,
    InsufficientStockError,
    InvalidCartError,
    InvalidCartStateError,
    InvalidOrderError,
    InvalidOrderTransitionError,
    InvalidStockOperationError,
    ProductNotFoundError,
    RetractPeriodExpiredError,
)
from orders_inventory.domain.events import StockAdjusted
from orders_inventory.domain.order import CancelReason, Order, OrderId, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.services import (
    cancel_order,
    checkout_cart,
    dispatch_order,
    expire_order,
    place_order,
    reject_payment,
    retract_order,
)
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import (
    CART_ID,
    DELIVERED_AT,
    MUG,
    NOW,
    ORDER_ID,
    POLICY,
    SHIPMENT,
    TICK,
    TSHIRT,
    advance,
    order_in,
    order_line,
    raises_exactly,
    usd,
)

PAY_UNTIL = NOW + timedelta(minutes=20)


def catalog(tshirt_on_hand: int = 10, mug_on_hand: int = 5) -> dict[Sku, Product]:
    return {
        TSHIRT: Product(
            TSHIRT,
            "Camiseta",
            Money.of("19.99", "USD"),
            Stock(on_hand=Quantity(tshirt_on_hand), reserved=Quantity(0)),
        ),
        MUG: Product(
            MUG,
            "Taza",
            Money.of("7.50", "USD"),
            Stock(on_hand=Quantity(mug_on_hand), reserved=Quantity(0)),
        ),
    }


def place(products: dict[Sku, Product], *items: tuple[Sku, int]) -> Order:
    return place_order(
        OrderId.new(), [(sku, Quantity(units)) for sku, units in items], products, NOW, POLICY
    )


def stock(products: dict[Sku, Product]) -> dict[str, tuple[int, int]]:
    return {
        sku.value: (product.stock.on_hand.value, product.stock.reserved.value)
        for sku, product in products.items()
    }


def placed(status: OrderStatus, products: dict[Sku, Product]) -> Order:
    """Orden de 4 camisetas y 2 tazas llevada hasta ``status`` con el stock correspondiente."""
    order = place(products, (TSHIRT, 4), (MUG, 2))
    if status is OrderStatus.IN_DISPATCH:
        advance(order, OrderStatus.AWAITING_DISPATCH)
        dispatch_order(order, products, SHIPMENT)
        order.pull_events()
        for product in products.values():
            product.pull_events()
        return order
    return advance(order, status)


class TestPlaceOrder:
    def test_reserves_stock_and_freezes_prices(self):
        products = catalog()
        order = place(products, (TSHIRT, 2), (MUG, 1))

        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pay_until == PAY_UNTIL
        assert order.total == Money.of("47.48", "USD")
        assert stock(products) == {"TSH-001": (10, 2), "MUG-002": (5, 1)}

        products[TSHIRT].change_price(Money.of("25", "USD"))
        assert order.lines[0].unit_price == Money.of("19.99", "USD")

    def test_keeps_the_given_id(self):
        order_id = OrderId.new()
        order = place_order(order_id, [(TSHIRT, Quantity(1))], catalog(), NOW, POLICY)
        assert order.id == order_id

    def test_can_take_the_last_unit(self):
        products = catalog(tshirt_on_hand=1)
        place(products, (TSHIRT, 1))
        assert products[TSHIRT].available == Quantity(0)

    def test_is_all_or_nothing(self):
        products = catalog(tshirt_on_hand=10, mug_on_hand=1)
        with raises_exactly(
            InsufficientStockError, "Stock insuficiente para MUG-002: pedido 2, disponible 1"
        ):
            place(products, (TSHIRT, 2), (MUG, 2))
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (1, 0)}

    def test_never_oversells_across_orders(self):
        products = catalog(tshirt_on_hand=3)
        place(products, (TSHIRT, 2))
        with raises_exactly(
            InsufficientStockError, "Stock insuficiente para TSH-001: pedido 2, disponible 1"
        ):
            place(products, (TSHIRT, 2))
        assert products[TSHIRT].available == Quantity(1)

    def test_unknown_product(self):
        with raises_exactly(ProductNotFoundError, "No existe el producto NOPE-1"):
            place(catalog(), (Sku("NOPE-1"), 1))

    def test_unknown_second_product_reserves_nothing(self):
        products = catalog()
        with raises_exactly(ProductNotFoundError, "No existe el producto NOPE-1"):
            place(products, (TSHIRT, 1), (Sku("NOPE-1"), 1))
        assert products[TSHIRT].stock.reserved == Quantity(0)

    def test_invalid_order_reserves_nothing(self):
        products = catalog()
        with pytest.raises(InvalidOrderError):
            place(products, (TSHIRT, 1), (TSHIRT, 1))
        assert products[TSHIRT].stock.reserved == Quantity(0)


RELEASES = {
    "cliente": lambda order, products: cancel_order(order, products, CancelReason.CUSTOMER),
    "tienda": lambda order, products: cancel_order(order, products, CancelReason.STORE),
    "pago rechazado": reject_payment,
    "plazo vencido": lambda order, products: expire_order(order, products, PAY_UNTIL),
}


class TestReleasingServices:
    @pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES.keys())
    def test_releases_the_reservation(self, release):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        release(order, products)
        assert order.status is OrderStatus.CANCELLED
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}
        assert all(product.pull_events() == [] for product in products.values())

    @pytest.mark.parametrize("reason", [CancelReason.CUSTOMER, CancelReason.STORE])
    def test_cancel_reason_reaches_the_order(self, reason):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        cancel_order(order, products, reason)
        assert order.cancel_reason is reason

    def test_paid_order_releases_its_reservation_when_cancelled(self):
        products = catalog()
        order = placed(OrderStatus.AWAITING_DISPATCH, products)
        cancel_order(order, products, CancelReason.STORE)
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}

    @pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES.keys())
    def test_releasing_twice_does_not_release_twice(self, release):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        other = place(products, (TSHIRT, 1))
        release(order, products)
        with pytest.raises(InvalidOrderTransitionError, match=r"^La orden \S+ (está|no puede)"):
            release(order, products)
        assert other.holds_stock
        assert stock(products) == {"TSH-001": (10, 1), "MUG-002": (5, 0)}

    def test_expire_before_the_deadline_keeps_the_reservation(self):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        with pytest.raises(InvalidOrderTransitionError):
            expire_order(order, products, PAY_UNTIL - timedelta(seconds=1))
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert stock(products) == {"TSH-001": (10, 4), "MUG-002": (5, 2)}

    @pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES.keys())
    def test_missing_product_leaves_everything_untouched(self, release):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        del products[MUG]
        with raises_exactly(ProductNotFoundError, "No existe el producto MUG-002"):
            release(order, products)
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert products[TSHIRT].stock.reserved == Quantity(4)

    @pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES.keys())
    def test_inconsistent_reservation_leaves_everything_untouched(self, release):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        products[MUG].release(Quantity(1))
        with raises_exactly(
            InvalidStockOperationError, "No se pueden liberar 2 unidades: reservadas 1"
        ):
            release(order, products)
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert stock(products) == {"TSH-001": (10, 4), "MUG-002": (5, 1)}


class TestDispatchOrder:
    def test_consumes_the_reservation(self):
        products = catalog()
        order = placed(OrderStatus.AWAITING_DISPATCH, products)
        dispatch_order(order, products, SHIPMENT)

        assert order.status is OrderStatus.IN_DISPATCH
        assert stock(products) == {"TSH-001": (6, 0), "MUG-002": (3, 0)}
        (tshirt_event,) = products[TSHIRT].pull_events()
        assert isinstance(tshirt_event, StockAdjusted)
        assert (tshirt_event.change, tshirt_event.on_hand, tshirt_event.available) == (-4, 6, 6)

    def test_unpaid_order_cannot_be_dispatched(self):
        products = catalog()
        order = placed(OrderStatus.PENDING_PAYMENT, products)
        with pytest.raises(InvalidOrderTransitionError):
            dispatch_order(order, products, SHIPMENT)
        assert stock(products) == {"TSH-001": (10, 4), "MUG-002": (5, 2)}

    def test_dispatching_twice_does_not_consume_twice(self):
        products = catalog()
        order = placed(OrderStatus.IN_DISPATCH, products)
        message = f"La orden {order.id} no puede pasar de IN_DISPATCH a IN_DISPATCH"
        with raises_exactly(InvalidOrderTransitionError, message):
            dispatch_order(order, products, SHIPMENT)
        assert stock(products) == {"TSH-001": (6, 0), "MUG-002": (3, 0)}

    def test_missing_product_leaves_everything_untouched(self):
        products = catalog()
        order = placed(OrderStatus.AWAITING_DISPATCH, products)
        del products[MUG]
        with raises_exactly(ProductNotFoundError, "No existe el producto MUG-002"):
            dispatch_order(order, products, SHIPMENT)
        assert order.status is OrderStatus.AWAITING_DISPATCH
        assert products[TSHIRT].stock == Stock(Quantity(10), Quantity(4))

    def test_inconsistent_reservation_leaves_everything_untouched(self):
        products = catalog()
        order = placed(OrderStatus.AWAITING_DISPATCH, products)
        products[MUG].release(Quantity(1))
        with raises_exactly(
            InvalidStockOperationError, "No se pueden despachar 2 unidades: reservadas 1"
        ):
            dispatch_order(order, products, SHIPMENT)
        assert order.status is OrderStatus.AWAITING_DISPATCH
        assert stock(products) == {"TSH-001": (10, 4), "MUG-002": (5, 1)}
        assert all(product.pull_events() == [] for product in products.values())


class TestRetractOrder:
    def test_returns_the_units_to_the_warehouse(self):
        products = catalog()
        order = placed(OrderStatus.IN_DISPATCH, products)
        order.deliver(DELIVERED_AT, POLICY)
        retract_order(order, products, DELIVERED_AT)

        assert order.status is OrderStatus.RETURNED
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}
        (mug_event,) = products[MUG].pull_events()
        assert isinstance(mug_event, StockAdjusted)
        assert (mug_event.change, mug_event.on_hand) == (2, 5)

    def test_expired_retract_returns_nothing(self):
        products = catalog()
        order = order_in(OrderStatus.DELIVERED, order_line("MUG-002", 2, "7.50"))
        with pytest.raises(RetractPeriodExpiredError):
            retract_order(order, products, DELIVERED_AT + timedelta(days=11))
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}

    def test_missing_product_leaves_the_order_untouched(self):
        order = order_in(OrderStatus.DELIVERED, order_line("GONE-1"))
        with raises_exactly(ProductNotFoundError, "No existe el producto GONE-1"):
            retract_order(order, catalog(), DELIVERED_AT)
        assert order.status is OrderStatus.DELIVERED


CART_EXPIRES_AT = NOW + timedelta(hours=2)


def cart(*items: tuple[Sku, int, str]) -> Cart:
    """Carrito activo con (sku, unidades, precio visto en USD)."""
    lines = items or ((TSHIRT, 2, "19.99"), (MUG, 1, "7.50"))
    return Cart(
        CART_ID,
        [CartItem(sku, Quantity(units), usd(price)) for sku, units, price in lines],
        expires_at=CART_EXPIRES_AT,
    )


def checkout(the_cart: Cart, products: dict[Sku, Product], now: datetime = NOW) -> Order:
    return checkout_cart(the_cart, ORDER_ID, products, now, POLICY)


def assert_untouched(the_cart: Cart) -> None:
    """El carrito sigue activo, sin orden, con sus ítems y su vencimiento originales."""
    assert the_cart.status is CartStatus.ACTIVE
    assert the_cart.order_id is None
    assert the_cart.items == cart().items
    assert the_cart.expires_at == CART_EXPIRES_AT


class TestCheckoutCart:
    def test_creates_the_order_reserves_stock_and_closes_the_cart(self):
        products = catalog()
        the_cart = cart()
        order = checkout(the_cart, products)

        assert order.id == ORDER_ID
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pay_until == PAY_UNTIL
        assert [(line.sku, line.quantity.value) for line in order.lines] == [
            (TSHIRT, 2),
            (MUG, 1),
        ]
        assert order.total == usd("47.48")
        assert stock(products) == {"TSH-001": (10, 2), "MUG-002": (5, 1)}
        assert the_cart.status is CartStatus.CHECKED_OUT
        assert the_cart.order_id == ORDER_ID

    def test_a_changed_price_stops_the_purchase_without_touching_anything(self):
        products = catalog()
        products[TSHIRT].change_price(usd("21"))
        the_cart = cart()

        with raises_exactly(
            CartPriceChangedError,
            f"Cambió el precio en el carrito {CART_ID}: TSH-001 de 19.99 USD a 21.00 USD",
        ) as error:
            checkout(the_cart, products)

        assert error.value.cart_id == str(CART_ID)
        assert error.value.changes == (PriceChange(TSHIRT, seen=usd("19.99"), current=usd("21")),)
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}
        assert_untouched(the_cart)

    def test_a_price_in_another_currency_stops_the_purchase(self):
        products = catalog()
        products[TSHIRT].change_price(Money.of("20000", "CLP"))
        the_cart = cart()
        with raises_exactly(
            CartPriceChangedError,
            f"Cambió el precio en el carrito {CART_ID}: TSH-001 de 19.99 USD a 20000 CLP",
        ):
            checkout(the_cart, products)
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (5, 0)}
        assert_untouched(the_cart)

    def test_a_single_product_cart_buys_after_accepting_the_new_currency(self):
        products = catalog()
        clp = Money.of("20000", "CLP")
        products[TSHIRT].change_price(clp)
        the_cart = cart((TSHIRT, 2, "19.99"))
        with pytest.raises(CartPriceChangedError):
            checkout(the_cart, products)

        the_cart.accept_price(TSHIRT, clp, NOW, CartPolicy())
        order = checkout(the_cart, products)
        assert order.total == Money.of("40000", "CLP")
        assert stock(products) == {"TSH-001": (10, 2), "MUG-002": (5, 0)}

    def test_buys_one_microsecond_before_the_cart_expires(self):
        products = catalog()
        the_cart = cart()
        checkout(the_cart, products, now=CART_EXPIRES_AT - TICK)
        assert the_cart.status is CartStatus.CHECKED_OUT
        assert stock(products) == {"TSH-001": (10, 2), "MUG-002": (5, 1)}

    def test_reports_every_changed_price_in_cart_order(self):
        products = catalog()
        products[TSHIRT].change_price(usd("18"))
        products[MUG].change_price(usd("8"))
        with pytest.raises(CartPriceChangedError) as error:
            checkout(cart(), products)
        assert [change.sku for change in error.value.changes] == [TSHIRT, MUG]

    def test_buys_after_the_customer_accepts_the_new_price(self):
        products = catalog()
        products[TSHIRT].change_price(usd("21"))
        the_cart = cart()
        with pytest.raises(CartPriceChangedError):
            checkout(the_cart, products)

        the_cart.accept_price(TSHIRT, usd("21"), NOW, CartPolicy())
        order = checkout(the_cart, products)
        assert order.total == usd("49.50")

    def test_not_enough_stock_leaves_the_cart_active(self):
        products = catalog(tshirt_on_hand=10, mug_on_hand=0)
        the_cart = cart()
        with raises_exactly(
            InsufficientStockError, "Stock insuficiente para MUG-002: pedido 1, disponible 0"
        ):
            checkout(the_cart, products)
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (0, 0)}
        assert_untouched(the_cart)

    def test_an_unknown_product_stops_the_purchase(self):
        products = catalog()
        del products[MUG]
        the_cart = cart()
        with raises_exactly(ProductNotFoundError, "No existe el producto MUG-002"):
            checkout(the_cart, products)
        assert stock(products) == {"TSH-001": (10, 0)}
        assert_untouched(the_cart)

    def test_an_expired_cart_is_checked_before_prices_and_stock(self):
        products = catalog(mug_on_hand=0)
        products[TSHIRT].change_price(usd("21"))
        the_cart = cart()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {CART_EXPIRES_AT.isoformat()}"
        ):
            checkout(the_cart, products, now=CART_EXPIRES_AT)
        assert stock(products) == {"TSH-001": (10, 0), "MUG-002": (0, 0)}
        assert_untouched(the_cart)

    def test_an_empty_cart_cannot_be_bought(self):
        empty = Cart(CART_ID, expires_at=CART_EXPIRES_AT)
        with raises_exactly(
            InvalidCartError, f"El carrito {CART_ID} está vacío: no se puede comprar"
        ):
            checkout(empty, catalog())

    def test_the_same_cart_cannot_be_bought_twice(self):
        products = catalog()
        the_cart = cart()
        checkout(the_cart, products)
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está CHECKED_OUT: no se puede comprar"
        ):
            checkout_cart(the_cart, OrderId.new(), products, NOW, POLICY)
        assert stock(products) == {"TSH-001": (10, 2), "MUG-002": (5, 1)}
