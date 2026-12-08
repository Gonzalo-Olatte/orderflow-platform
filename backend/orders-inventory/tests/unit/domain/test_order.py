import uuid

import pytest

from orders_inventory.domain.errors import InvalidOrderError, InvalidOrderTransitionError
from orders_inventory.domain.order import Order, OrderId, OrderLine, OrderStatus
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import raises_exactly


def line(sku: str = "TSH-001", quantity: int = 1, price: str = "10", currency: str = "USD"):
    return OrderLine(Sku(sku), Quantity(quantity), Money.of(price, currency))


def make_order(*lines: OrderLine) -> Order:
    return Order(OrderId.new(), lines or (line(),))


class TestOrderId:
    def test_new_ids_are_unique(self):
        assert OrderId.new() != OrderId.new()

    def test_parse_round_trip(self):
        raw = str(uuid.uuid4())
        assert str(OrderId.parse(raw)) == raw

    def test_parse_rejects_invalid(self):
        with raises_exactly(InvalidOrderError, "Identificador de orden inválido: 'no-es-un-uuid'"):
            OrderId.parse("no-es-un-uuid")


class TestOrderLine:
    def test_subtotal(self):
        assert line(quantity=3, price="19.99").subtotal == Money.of("59.97", "USD")

    def test_requires_at_least_one_unit(self):
        with raises_exactly(
            InvalidOrderError, "La línea de TSH-001 debe tener al menos una unidad"
        ):
            line(quantity=0)


class TestOrderCreation:
    def test_new_order_is_pending(self):
        order = make_order()
        assert order.status is OrderStatus.PENDING
        assert order.holds_stock

    def test_exposes_id_lines_and_currency(self):
        order_id = OrderId.new()
        first, second = line("AAA-1"), line("BBB-2")
        order = Order(order_id, [first, second])
        assert order.id == order_id
        assert order.lines == (first, second)
        assert order.currency == "USD"

    def test_create_keeps_the_given_id(self):
        order_id = OrderId.new()
        order = Order.create(order_id, [line()])
        assert order.id == order_id
        assert order.status is OrderStatus.PENDING

    def test_total_sums_subtotals(self):
        order = make_order(line("AAA-1", 2, "10.50"), line("BBB-2", 1, "4.00"))
        assert order.total == Money.of("25.00", "USD")

    def test_requires_lines(self):
        with raises_exactly(InvalidOrderError, "La orden debe tener al menos una línea"):
            Order(OrderId.new(), [])

    def test_rejects_repeated_sku(self):
        with raises_exactly(
            InvalidOrderError, "Cada SKU puede aparecer en una sola línea de la orden"
        ):
            make_order(line("AAA-1"), line("aaa-1"))

    def test_rejects_mixed_currencies(self):
        with raises_exactly(
            InvalidOrderError, "Todas las líneas deben usar la misma moneda: ['EUR', 'USD']"
        ):
            make_order(line("AAA-1", currency="USD"), line("BBB-2", currency="EUR"))

    def test_accepts_any_iterable_of_lines(self):
        order = Order(OrderId.new(), (item for item in [line()]))
        assert len(order.lines) == 1


class TestOrderTransitions:
    def test_pending_to_confirmed(self):
        order = make_order()
        order.confirm()
        assert order.status is OrderStatus.CONFIRMED
        assert order.holds_stock

    def test_pending_to_cancelled(self):
        order = make_order()
        order.cancel()
        assert order.status is OrderStatus.CANCELLED
        assert not order.holds_stock

    def test_confirmed_to_cancelled(self):
        order = make_order()
        order.confirm()
        order.cancel()
        assert order.status is OrderStatus.CANCELLED

    @pytest.mark.parametrize(
        ("start", "action", "target"),
        [
            (OrderStatus.CONFIRMED, "confirm", "CONFIRMED"),
            (OrderStatus.CANCELLED, "confirm", "CONFIRMED"),
            (OrderStatus.CANCELLED, "cancel", "CANCELLED"),
        ],
    )
    def test_invalid_transitions_are_rejected(self, start, action, target):
        order_id = OrderId.parse("12345678-1234-5678-1234-567812345678")
        order = Order(order_id, [line()], status=start)
        message = f"La orden {order_id} no puede pasar de {start.value} a {target}"
        with raises_exactly(InvalidOrderTransitionError, message):
            getattr(order, action)()
        assert order.status is start


class TestOrderIdentity:
    def test_equal_by_id(self):
        order_id = OrderId.new()
        a = Order(order_id, [line("AAA-1")])
        b = Order(order_id, [line("BBB-2")])
        assert a == b
        assert hash(a) == hash(b)
        assert a != make_order()
        assert a != "orden"

    def test_hash_depends_on_the_id(self):
        first = Order(OrderId.parse("00000000-0000-4000-8000-000000000001"), [line()])
        second = Order(OrderId.parse("00000000-0000-4000-8000-000000000002"), [line()])
        assert hash(first) != hash(second)

    def test_repr(self):
        order_id = OrderId.parse("12345678-1234-5678-1234-567812345678")
        order = Order(order_id, [line()])
        assert repr(order) == (
            "Order(id=12345678-1234-5678-1234-567812345678, status=PENDING, lines=1)"
        )
