from datetime import timedelta

import pytest

from orders_inventory.domain.errors import (
    InsufficientStockError,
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
    dispatch_order,
    expire_order,
    place_order,
    reject_payment,
    retract_order,
)
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import (
    DELIVERED_AT,
    NOW,
    POLICY,
    SHIPMENT,
    advance,
    order_in,
    order_line,
    raises_exactly,
)

TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")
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
