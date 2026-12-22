"""Utilidades compartidas por las pruebas del dominio."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from orders_inventory.domain.cart import CartId
from orders_inventory.domain.order import (
    CancelReason,
    DeliveryFailureReason,
    Order,
    OrderId,
    OrderLine,
    OrderPolicy,
    OrderStatus,
    Shipment,
)
from orders_inventory.domain.value_objects import Money, Quantity, Sku

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy(retract_days=10)  # el mínimo legal chileno
ORDER_ID = OrderId.parse("12345678-1234-5678-1234-567812345678")
PAYMENT_REF = "WP-0001"
CART_ID = CartId.parse("87654321-4321-8765-4321-876543218765")
TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")
TICK = timedelta(microseconds=1)
SHIPMENT = Shipment(courier="Starken", tracking_number="ST-123")
DELIVERED_AT = NOW + timedelta(days=2)


def usd(amount: str) -> Money:
    return Money.of(amount, "USD")


def raises_exactly(error: type[Exception], message: str):
    """Exige el tipo de error y su mensaje completo.

    Los mensajes del dominio se tratan como contrato porque la API los devolverá al cliente
    en sus respuestas de error, así que se comparan enteros (anclados al inicio y al fin).
    """
    return pytest.raises(error, match=f"^{re.escape(message)}$")


def order_line(
    sku: str = "TSH-001", quantity: int = 1, price: str = "10", currency: str = "USD"
) -> OrderLine:
    return OrderLine(Sku(sku), Quantity(quantity), Money.of(price, currency))


def new_order(*lines: OrderLine, order_id: OrderId = ORDER_ID) -> Order:
    return Order.create(order_id, lines or (order_line(),), NOW, POLICY)


def pay(order: Order, payment_ref: str = PAYMENT_REF) -> None:
    """Paga la orden por su total: toma el pago y registra el cobro."""
    order.begin_payment("tbk-1", NOW)
    order.confirm_payment(payment_ref, order.total)


def advance(order: Order, status: OrderStatus) -> Order:
    """Lleva una orden recién creada hasta ``status`` usando las transiciones reales."""
    if status is OrderStatus.CANCELLED:
        order.cancel(CancelReason.CUSTOMER)
    if status is OrderStatus.DELIVERY_FAILED:
        advance(order, OrderStatus.IN_DISPATCH).fail_delivery(DeliveryFailureReason.REFUSED)
    steps: tuple[tuple[OrderStatus, Callable[[], object]], ...] = (
        (OrderStatus.AWAITING_DISPATCH, lambda: pay(order)),
        (OrderStatus.IN_DISPATCH, lambda: order.dispatch(SHIPMENT, POLICY)),
        (OrderStatus.DELIVERED, lambda: order.deliver(DELIVERED_AT, POLICY)),
        (OrderStatus.RETURN_PENDING, lambda: order.retract(DELIVERED_AT)),
        (OrderStatus.RETURNED, order.receive_return),
    )
    path = [reached for reached, _ in steps]
    if status in path:
        for _, step in steps[: path.index(status) + 1]:
            step()
    assert order.status is status
    order.pull_events()
    return order


def order_in(status: OrderStatus, *lines: OrderLine) -> Order:
    return advance(new_order(*lines), status)
