import pytest

from orders_inventory.domain.errors import (
    InsufficientStockError,
    InvalidOrderError,
    InvalidOrderTransitionError,
    ProductNotFoundError,
)
from orders_inventory.domain.order import Order, OrderId, OrderLine, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.services import cancel_order, place_order
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import raises_exactly

TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")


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


class TestPlaceOrder:
    def test_reserves_stock_and_freezes_prices(self):
        products = catalog()
        order = place_order(OrderId.new(), [(TSHIRT, Quantity(2)), (MUG, Quantity(1))], products)

        assert order.status is OrderStatus.PENDING
        assert order.total == Money.of("47.48", "USD")
        assert products[TSHIRT].available == Quantity(8)
        assert products[MUG].available == Quantity(4)

        products[TSHIRT].change_price(Money.of("25", "USD"))
        assert order.lines[0].unit_price == Money.of("19.99", "USD")

    def test_can_take_the_last_unit(self):
        products = catalog(tshirt_on_hand=1)
        place_order(OrderId.new(), [(TSHIRT, Quantity(1))], products)
        assert products[TSHIRT].available == Quantity(0)

    def test_is_all_or_nothing(self):
        products = catalog(tshirt_on_hand=10, mug_on_hand=1)
        with raises_exactly(
            InsufficientStockError, "Stock insuficiente para MUG-002: pedido 2, disponible 1"
        ):
            place_order(OrderId.new(), [(TSHIRT, Quantity(2)), (MUG, Quantity(2))], products)
        assert products[TSHIRT].stock.reserved == Quantity(0)
        assert products[MUG].stock.reserved == Quantity(0)

    def test_never_oversells_across_orders(self):
        products = catalog(tshirt_on_hand=3)
        place_order(OrderId.new(), [(TSHIRT, Quantity(2))], products)
        with raises_exactly(
            InsufficientStockError, "Stock insuficiente para TSH-001: pedido 2, disponible 1"
        ):
            place_order(OrderId.new(), [(TSHIRT, Quantity(2))], products)
        assert products[TSHIRT].available == Quantity(1)

    def test_unknown_product(self):
        with raises_exactly(ProductNotFoundError, "No existe el producto NOPE-1"):
            place_order(OrderId.new(), [(Sku("NOPE-1"), Quantity(1))], catalog())

    def test_unknown_second_product_reserves_nothing(self):
        products = catalog()
        with raises_exactly(ProductNotFoundError, "No existe el producto NOPE-1"):
            place_order(
                OrderId.new(), [(TSHIRT, Quantity(1)), (Sku("NOPE-1"), Quantity(1))], products
            )
        assert products[TSHIRT].stock.reserved == Quantity(0)

    def test_invalid_order_reserves_nothing(self):
        products = catalog()
        with pytest.raises(InvalidOrderError):
            place_order(OrderId.new(), [(TSHIRT, Quantity(1)), (TSHIRT, Quantity(1))], products)
        assert products[TSHIRT].stock.reserved == Quantity(0)


class TestCancelOrder:
    def test_releases_reserved_stock(self):
        products = catalog()
        order = place_order(OrderId.new(), [(TSHIRT, Quantity(4)), (MUG, Quantity(2))], products)
        cancel_order(order, products)
        assert order.status is OrderStatus.CANCELLED
        assert products[TSHIRT].available == Quantity(10)
        assert products[MUG].available == Quantity(5)

    def test_confirmed_order_can_be_cancelled(self):
        products = catalog()
        order = place_order(OrderId.new(), [(MUG, Quantity(5))], products)
        order.confirm()
        cancel_order(order, products)
        assert products[MUG].available == Quantity(5)

    def test_cancelling_twice_does_not_release_twice(self):
        products = catalog()
        order = place_order(OrderId.new(), [(MUG, Quantity(2))], products)
        cancel_order(order, products)
        with pytest.raises(InvalidOrderTransitionError):
            cancel_order(order, products)
        assert products[MUG].stock == Stock(on_hand=Quantity(5), reserved=Quantity(0))

    def test_missing_product_leaves_order_untouched(self):
        order = Order(OrderId.new(), [OrderLine(Sku("GONE-1"), Quantity(1), Money.of("1", "USD"))])
        with raises_exactly(ProductNotFoundError, "No existe el producto GONE-1"):
            cancel_order(order, catalog())
        assert order.status is OrderStatus.PENDING
