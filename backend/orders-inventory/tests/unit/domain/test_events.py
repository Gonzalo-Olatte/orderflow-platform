import uuid
from datetime import UTC, datetime

import pytest

from orders_inventory.domain.errors import InsufficientStockError, InvalidOrderTransitionError
from orders_inventory.domain.events import (
    DomainEvent,
    OrderCancelled,
    OrderCreated,
    OrderLineSnapshot,
    StockAdjusted,
)
from orders_inventory.domain.order import Order, OrderId, OrderLine, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.services import cancel_order, place_order
from orders_inventory.domain.value_objects import Money, Quantity, Sku

TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")


def tshirt(on_hand: int = 10) -> Product:
    return Product(
        TSHIRT,
        "Camiseta",
        Money.of("19.99", "USD"),
        Stock(on_hand=Quantity(on_hand), reserved=Quantity(0)),
    )


def mug() -> Product:
    return Product(MUG, "Taza", Money.of("7.50", "USD"), Stock(Quantity(5), Quantity(0)))


class TestDomainEventBase:
    def test_has_unique_id_utc_timestamp_and_version(self):
        a = StockAdjusted(sku="A", change=1, on_hand=1, reserved=0, available=1)
        b = StockAdjusted(sku="A", change=1, on_hand=1, reserved=0, available=1)
        assert isinstance(a.event_id, uuid.UUID)
        assert a.event_id != b.event_id
        assert a.occurred_at.tzinfo is UTC
        assert a.occurred_at <= datetime.now(UTC)
        assert a.version == 1
        assert a.event_type == "StockAdjusted"

    def test_events_are_immutable(self):
        event = StockAdjusted(sku="A", change=1, on_hand=1, reserved=0, available=1)
        with pytest.raises(AttributeError):
            event.sku = "B"  # type: ignore[misc]

    @pytest.mark.parametrize("event_type", [OrderCreated, OrderCancelled, StockAdjusted])
    def test_all_events_share_the_base(self, event_type):
        assert issubclass(event_type, DomainEvent)


class TestProductEvents:
    def test_increase_and_decrease_record_stock_adjusted(self):
        product = tshirt(on_hand=10)
        product.reserve(Quantity(3))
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

    def test_reserve_and_release_do_not_record_stock_adjusted(self):
        product = tshirt()
        product.reserve(Quantity(2))
        product.release(Quantity(2))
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


class TestOrderEvents:
    def test_place_order_records_order_created(self):
        order_id = OrderId.new()
        order = place_order(order_id, [(TSHIRT, Quantity(2))], {TSHIRT: tshirt()})

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.order_id == str(order_id)
        assert event.lines == (OrderLineSnapshot(sku="TSH-001", quantity=2, unit_price="19.99"),)
        assert (event.total, event.currency) == ("39.98", "USD")

    def test_order_created_in_clp_has_no_decimals(self):
        sofa = Product(
            Sku("SOF-1"), "Sofá", Money.of("249990", "CLP"), Stock(Quantity(3), Quantity(0))
        )
        order = place_order(OrderId.new(), [(sofa.sku, Quantity(2))], {sofa.sku: sofa})

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.lines == (OrderLineSnapshot(sku="SOF-1", quantity=2, unit_price="249990"),)
        assert (event.total, event.currency) == ("499980", "CLP")

    def test_rehydrating_an_order_records_nothing(self):
        line = OrderLine(TSHIRT, Quantity(1), Money.of("1", "USD"))
        assert Order(OrderId.new(), [line]).pull_events() == []

    def test_cancel_records_order_cancelled_with_released_lines(self):
        products = {TSHIRT: tshirt(), MUG: mug()}
        order = place_order(OrderId.new(), [(TSHIRT, Quantity(3)), (MUG, Quantity(1))], products)
        order.pull_events()

        cancel_order(order, products)

        (event,) = order.pull_events()
        assert isinstance(event, OrderCancelled)
        assert event.order_id == str(order.id)
        assert event.released == (
            OrderLineSnapshot(sku="TSH-001", quantity=3, unit_price="19.99"),
            OrderLineSnapshot(sku="MUG-002", quantity=1, unit_price="7.50"),
        )

    def test_order_created_lists_every_line(self):
        products = {TSHIRT: tshirt(), MUG: mug()}
        order = place_order(OrderId.new(), [(TSHIRT, Quantity(1)), (MUG, Quantity(2))], products)

        (event,) = order.pull_events()
        assert isinstance(event, OrderCreated)
        assert event.lines == (
            OrderLineSnapshot(sku="TSH-001", quantity=1, unit_price="19.99"),
            OrderLineSnapshot(sku="MUG-002", quantity=2, unit_price="7.50"),
        )
        assert event.total == "34.99"

    @pytest.mark.parametrize("action", ["confirm", "cancel"])
    def test_rejected_transition_records_nothing(self, action):
        line = OrderLine(TSHIRT, Quantity(1), Money.of("1", "USD"))
        order = Order(OrderId.new(), [line], status=OrderStatus.CANCELLED)
        with pytest.raises(InvalidOrderTransitionError):
            getattr(order, action)()
        assert order.pull_events() == []
