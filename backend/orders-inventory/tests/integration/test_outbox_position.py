"""La ``position`` del outbox sigue el orden en que ocurrieron los eventos de cada orden.

audit-catalog ordena con ella la línea de tiempo de auditoría, porque ``occurred_at`` puede
empatar. Estas pruebas fijan la invariante de la que depende: los eventos de una orden se
guardan con la orden bloqueada, así que una transacción que espera ese bloqueo recibe
posiciones mayores que la que lo tenía.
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
from orders_inventory.domain.order import OrderId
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
