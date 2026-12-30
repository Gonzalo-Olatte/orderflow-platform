import uuid
from datetime import UTC, datetime, timedelta

import pytest

from orders_inventory.domain.errors import InsufficientStockError, InvalidStockOperationError
from orders_inventory.domain.events import (
    DomainEvent,
    OrderCancelled,
    OrderCreated,
    OrderDelivered,
    OrderDeliveryFailed,
    OrderDispatched,
    OrderLineSnapshot,
    OrderPaid,
    OrderRetracted,
    OrderReturned,
    ProductPriceChanged,
    RefundRequested,
    StockAdjusted,
    StockReleased,
    StockReserved,
)
from orders_inventory.domain.order import CancelReason, Order, OrderId, OrderLine
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.services import cancel_order, place_order
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import NOW, POLICY

TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")
ORDER = OrderId.new()


def tshirt(on_hand: int = 10) -> Product:
    return Product(
        TSHIRT,
        "Camiseta",
        Money.of("19.99", "USD"),
        Stock(on_hand=Quantity(on_hand), reserved=Quantity(0)),
    )


def mug() -> Product:
    return Product(MUG, "Taza", Money.of("7.50", "USD"), Stock(Quantity(5), Quantity(0)))


def place(products: dict[Sku, Product], *items: tuple[Sku, int]) -> Order:
    return place_order(
        OrderId.new(), [(sku, Quantity(units)) for sku, units in items], products, NOW, POLICY
    )


class TestDomainEventBase:
    def test_has_unique_id_utc_timestamp_and_version(self):
        a = StockAdjusted(
            sku="A", change=1, on_hand=1, reserved=0, available=1, source_order_id=None
        )
        b = StockAdjusted(
            sku="A", change=1, on_hand=1, reserved=0, available=1, source_order_id=None
        )
        assert isinstance(a.event_id, uuid.UUID)
        assert a.event_id != b.event_id
        assert a.occurred_at.tzinfo is UTC
        assert a.occurred_at <= datetime.now(UTC)
        assert a.version == 1
        assert a.event_type == "StockAdjusted"

    def test_events_are_immutable(self):
        event = StockAdjusted(
            sku="A", change=1, on_hand=1, reserved=0, available=1, source_order_id=None
        )
        with pytest.raises(AttributeError):
            event.sku = "B"  # type: ignore[misc]

    @pytest.mark.parametrize(
        "event_type",
        [
            OrderCreated,
            OrderPaid,
            OrderCancelled,
            OrderDispatched,
            OrderDelivered,
            OrderDeliveryFailed,
            OrderRetracted,
            OrderReturned,
            RefundRequested,
            StockAdjusted,
            StockReserved,
            StockReleased,
            ProductPriceChanged,
        ],
    )
    def test_all_events_share_the_base(self, event_type):
        assert issubclass(event_type, DomainEvent)


class TestProductEvents:
    def test_increase_and_decrease_record_stock_adjusted(self):
        product = tshirt(on_hand=10)
        product.reserve(Quantity(3), ORDER)
        product.pull_events()
        product.increase_stock(Quantity(5))
        product.decrease_stock(Quantity(2))

        first, second = product.pull_events()
        assert isinstance(first, StockAdjusted)
        assert (first.sku, first.change, first.on_hand, first.reserved, first.available) == (
            "TSH-001",
            5,
            15,
            3,
            12,
        )
        assert isinstance(second, StockAdjusted)
        assert (second.change, second.on_hand, second.available) == (-2, 13, 10)
        assert (first.source_order_id, second.source_order_id) == (None, None)

    def test_consuming_a_reservation_records_stock_adjusted(self):
        product = tshirt(on_hand=10)
        product.reserve(Quantity(4), ORDER)
        product.pull_events()
        product.consume_reservation(Quantity(3), ORDER)

        (event,) = product.pull_events()
        assert isinstance(event, StockAdjusted)
        assert (event.sku, event.change, event.on_hand, event.reserved, event.available) == (
            "TSH-001",
            -3,
            7,
            1,
            6,
        )
        assert event.source_order_id == str(ORDER)

    def test_taking_back_returned_units_records_stock_adjusted(self):
        product = tshirt(on_hand=10)
        product.take_back(Quantity(2), ORDER)

        (event,) = product.pull_events()
        assert isinstance(event, StockAdjusted)
        assert (event.change, event.on_hand, event.available) == (2, 12, 12)
        assert event.source_order_id == str(ORDER)

    def test_reserve_and_release_record_the_available_units(self):
        product = tshirt(on_hand=10)
        product.reserve(Quantity(4), ORDER)
        product.release(Quantity(3), ORDER)

        reserved, released = product.pull_events()
        assert isinstance(reserved, StockReserved)
        assert (reserved.sku, reserved.quantity) == ("TSH-001", 4)
        assert (reserved.on_hand, reserved.reserved, reserved.available) == (10, 4, 6)
        assert isinstance(released, StockReleased)
        assert (released.sku, released.quantity) == ("TSH-001", 3)
        assert (released.on_hand, released.reserved, released.available) == (10, 1, 9)
        assert reserved.source_order_id == released.source_order_id == str(ORDER)

    def test_failed_reserve_and_release_record_nothing(self):
        product = tshirt(on_hand=1)
        with pytest.raises(InsufficientStockError):
            product.reserve(Quantity(2), ORDER)
        with pytest.raises(InvalidStockOperationError):
            product.release(Quantity(1), ORDER)
        assert product.pull_events() == []

    def test_pull_events_empties_the_list(self):
        product = tshirt()
        product.increase_stock(Quantity(1))
        assert len(product.pull_events()) == 1
        assert product.pull_events() == []

    def test_failed_adjustment_records_nothing(self):
        product = tshirt(on_hand=1)
        with pytest.raises(InsufficientStockError):
            product.decrease_stock(Quantity(2))
        assert product.pull_events() == []

    def test_failed_consumption_records_nothing(self):
        product = tshirt(on_hand=5)
        product.reserve(Quantity(1), ORDER)
        product.pull_events()
        with pytest.raises(InvalidStockOperationError):
            product.consume_reservation(Quantity(2), ORDER)
        assert product.pull_events() == []
        assert product.stock == Stock(Quantity(5), Quantity(1))


class TestOrderEvents:
    def test_place_order_records_order_created(self):
        order = place({TSHIRT: tshirt()}, (TSHIRT, 2))

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.order_id == str(order.id)
        assert event.lines == (OrderLineSnapshot(sku="TSH-001", quantity=2, unit_price="19.99"),)
        assert (event.total, event.currency) == ("39.98", "USD")
        assert event.pay_until == NOW + timedelta(minutes=20)

    def test_order_created_in_clp_has_no_decimals(self):
        sofa = Product(
            Sku("SOF-1"), "Sofá", Money.of("249990", "CLP"), Stock(Quantity(3), Quantity(0))
        )
        order = place({sofa.sku: sofa}, (sofa.sku, 2))

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.lines == (OrderLineSnapshot(sku="SOF-1", quantity=2, unit_price="249990"),)
        assert (event.total, event.currency) == ("499980", "CLP")

    def test_rehydrating_an_order_records_nothing(self):
        line = OrderLine(TSHIRT, Quantity(1), Money.of("1", "USD"))
        assert Order(OrderId.new(), [line], created_at=NOW, pay_until=NOW).pull_events() == []

    def test_cancel_records_order_cancelled_with_released_lines(self):
        products = {TSHIRT: tshirt(), MUG: mug()}
        order = place(products, (TSHIRT, 3), (MUG, 1))
        order.pull_events()

        cancel_order(order, products, CancelReason.CUSTOMER)

        (event,) = order.pull_events()
        assert isinstance(event, OrderCancelled)
        assert (event.order_id, event.reason, event.currency) == (str(order.id), "CUSTOMER", "USD")
        assert event.released == (
            OrderLineSnapshot(sku="TSH-001", quantity=3, unit_price="19.99"),
            OrderLineSnapshot(sku="MUG-002", quantity=1, unit_price="7.50"),
        )

    def test_order_created_lists_every_line(self):
        order = place({TSHIRT: tshirt(), MUG: mug()}, (TSHIRT, 1), (MUG, 2))

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.lines == (
            OrderLineSnapshot(sku="TSH-001", quantity=1, unit_price="19.99"),
            OrderLineSnapshot(sku="MUG-002", quantity=2, unit_price="7.50"),
        )
        assert event.total == "34.99"
