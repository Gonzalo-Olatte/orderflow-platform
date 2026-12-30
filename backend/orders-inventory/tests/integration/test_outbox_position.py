"""La ``position`` del outbox sigue el orden en que ocurrieron los eventos de cada orden y de
cada producto.

audit-catalog ordena con ella la línea de tiempo de auditoría, porque ``occurred_at`` puede
empatar. Estas pruebas fijan la invariante de la que depende: los eventos de una orden se
guardan con la orden bloqueada, así que una transacción que espera ese bloqueo recibe
posiciones mayores que la que lo tenía. Lo mismo con los de un producto: la conexión en vivo de
audit-catalog descarta un aviso de precio o stock con una ``position`` menor que la del último que
repartió de ese SKU (3.8.1).
"""

import threading

from sqlalchemy import Engine

from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    ConfirmPayment,
    OrderView,
    PaymentView,
    cancel_order,
    confirm_payment,
)
from orders_inventory.application.use_cases.products import AdjustStock, ProductView, adjust_stock
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.value_objects import Quantity, Sku
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import wait_until_blocked
from tests.integration.payments import answered, webpay
from tests.integration.test_cancel_order import place
from tests.integration.test_create_order import clock, shop
from tests.integration.test_sql_unit_of_work import read_outbox
from tests.unit.domain.helpers import pay as pay_order

__all__ = ["shop"]  # fixture compartida con test_create_order


def events_of(engine: Engine, order_id: str) -> list[tuple[int, str]]:
    """``(position, event_type)`` de los eventos de la orden, ordenados por ``position``."""
    return [
        (row["position"], row["event_type"])
        for row in read_outbox(engine)
        if row["aggregate_id"] == order_id
    ]


def pay(engine: Engine, order_id: str, token: str) -> PaymentView:
    command = ConfirmPayment(order_id=order_id, token=token)
    return confirm_payment(SqlAlchemyUnitOfWork(engine), webpay(engine), command, clock)


def test_events_of_one_transaction_keep_the_order_they_were_recorded_in(shop):
    view = place(shop, ("MUG-002", 1))
    pay(shop, view.order_id, answered(shop, view.order_id))
    cancel_order(SqlAlchemyUnitOfWork(shop), CancelOrder(order_id=view.order_id, reason="CUSTOMER"))

    events = events_of(shop, view.order_id)

    assert [event_type for _, event_type in events] == [
        "OrderCreated",
        "OrderPaid",
        "OrderCancelled",
        "RefundRequested",
    ]
    # Cancelación y reembolso salen del mismo INSERT: posiciones contiguas.
    assert events[3][0] == events[2][0] + 1


def test_a_transaction_that_waited_for_the_order_gets_later_positions(shop):
    """La tienda cancela mientras se registra el pago: espera la orden y su evento queda después."""
    view = place(shop, ("TSH-001", 2))
    results: list[OrderView] = []
    command = CancelOrder(order_id=view.order_id, reason="STORE")
    canceller = threading.Thread(
        target=lambda: results.append(cancel_order(SqlAlchemyUnitOfWork(shop), command))
    )

    with SqlAlchemyUnitOfWork(shop) as uow:
        order = uow.orders.get_for_update(OrderId.parse(view.order_id))
        assert order is not None
        pay_order(order)
        canceller.start()
        wait_until_blocked(shop)
        uow.commit()
    canceller.join(timeout=10)

    assert results[0].status == "CANCELLED"
    events = events_of(shop, view.order_id)
    assert [event_type for _, event_type in events] == [
        "OrderCreated",
        "OrderPaid",
        "OrderCancelled",
        "RefundRequested",
    ]
    assert events[1][0] < events[2][0]


def test_a_stock_adjustment_that_waited_for_the_product_gets_a_later_position(shop):
    """Dos ajustes del mismo SKU a la vez: el que esperó el bloqueo queda después, con el
    disponible que dejó el primero ya sumado."""
    results: list[ProductView] = []
    command = AdjustStock(idempotency_key="ajuste-1", sku="MUG-002", change=5)
    adjuster = threading.Thread(
        target=lambda: results.append(adjust_stock(SqlAlchemyUnitOfWork(shop), command))
    )

    with SqlAlchemyUnitOfWork(shop) as uow:
        product = uow.products.get_for_update(Sku("MUG-002"))
        assert product is not None
        product.increase_stock(Quantity(1))
        adjuster.start()
        wait_until_blocked(shop)
        uow.commit()
    adjuster.join(timeout=10)

    assert results
    adjustments = [
        (row["position"], row["payload"]["on_hand"])
        for row in read_outbox(shop)
        if row["event_type"] == "StockAdjusted" and row["aggregate_id"] == "MUG-002"
    ]
    first, second = adjustments[-2:]
    assert first[0] < second[0]
    assert second[1] == first[1] + 5


def test_a_reservation_that_waited_for_the_product_gets_a_later_position(shop):
    """Una compra espera el ajuste de bodega que tiene el producto: su evento queda después y su
    disponible parte del que dejó el ajuste. Al cancelarla, la liberación queda al final."""
    results: list[OrderView] = []
    buyer = threading.Thread(target=lambda: results.append(place(shop, ("MUG-002", 1))))

    with SqlAlchemyUnitOfWork(shop) as uow:
        product = uow.products.get_for_update(Sku("MUG-002"))
        assert product is not None
        product.increase_stock(Quantity(4))
        buyer.start()
        wait_until_blocked(shop)
        uow.commit()
    buyer.join(timeout=10)
    cancel_order(
        SqlAlchemyUnitOfWork(shop), CancelOrder(order_id=results[0].order_id, reason="CUSTOMER")
    )

    # ``read_outbox`` devuelve las filas ordenadas por ``position``.
    assert [
        (row["event_type"], row["payload"]["available"])
        for row in read_outbox(shop)
        if row["aggregate_id"] == "MUG-002"
    ] == [("StockAdjusted", 5), ("StockReserved", 4), ("StockReleased", 5)]
