"""Pago tardío con PostgreSQL o RabbitMQ caídos.

El pago tardío vence la orden y pide el reembolso en la misma transacción. Si la base se cae
antes o al confirmar esa transacción no queda nada a medias y el mismo pago se puede reintentar;
sin broker los dos eventos esperan en el outbox y salen en su orden cuando el broker vuelve.
"""

from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.use_cases.orders import ConfirmPayment, confirm_payment, get_order
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.payments import answered, webpay
from tests.integration.test_order_lifecycle_api import (
    PAY_UNTIL,
    due_order,
    order_events,
    pay_late,
    refund_reasons,
    reserved_units,
)
from tests.integration.test_outbox_relay import bodies, broker, pending, publisher

__all__ = ["broker", "publisher"]


def test_a_late_payment_without_database_leaves_nothing_and_can_be_retried(clean_engine):
    order_id = due_order(clean_engine)
    down = create_engine(clean_engine.url.set(port=1), connect_args={"connect_timeout": 2})
    payment = ConfirmPayment(order_id=order_id, token=answered(clean_engine, order_id))

    with pytest.raises(OperationalError):
        confirm_payment(
            SqlAlchemyUnitOfWork(down), webpay(clean_engine), payment, lambda: PAY_UNTIL
        )

    assert get_order(SqlAlchemyUnitOfWork(clean_engine), order_id).status == "PENDING_PAYMENT"
    assert order_events(clean_engine, order_id) == ["OrderCreated"]
    assert reserved_units(clean_engine) == 1

    # La base vuelve: el mismo pago vence la orden y pide su reembolso una sola vez.
    view = pay_late(clean_engine, order_id, payment.token)

    assert (view.result, view.order.status) == ("REFUND_REQUESTED", "CANCELLED")
    assert refund_reasons(clean_engine, order_id) == ["LATE_PAYMENT"]
    assert reserved_units(clean_engine) == 0


class CommitFails(SqlAlchemyUnitOfWork):
    """La conexión se corta justo al confirmar: todo lo hecho en la transacción se revierte."""

    def commit(self) -> None:
        raise OperationalError("COMMIT", {}, ConnectionError("server closed the connection"))


def payment_order(engine: Any, order_id: str) -> tuple[str, str | None]:
    order = get_order(SqlAlchemyUnitOfWork(engine), order_id)
    return order.status, order.cancel_reason


def test_a_late_payment_whose_commit_fails_leaves_nothing_and_can_be_retried(clean_engine):
    """La pasarela ya cobró y la transacción que vence la orden se pierde al confirmar."""
    order_id = due_order(clean_engine)
    payment = ConfirmPayment(order_id=order_id, token=answered(clean_engine, order_id))

    with pytest.raises(OperationalError):
        confirm_payment(CommitFails(clean_engine), webpay(clean_engine), payment, lambda: PAY_UNTIL)

    assert payment_order(clean_engine, order_id) == ("PENDING_PAYMENT", None)
    assert order_events(clean_engine, order_id) == ["OrderCreated"]
    assert reserved_units(clean_engine) == 1

    view = pay_late(clean_engine, order_id, payment.token)

    assert (view.result, view.order.cancel_reason) == ("REFUND_REQUESTED", "PAYMENT_EXPIRED")
    assert order_events(clean_engine, order_id) == [
        "OrderCreated",
        "OrderCancelled",
        "RefundRequested",
    ]
    assert reserved_units(clean_engine) == 0


def test_a_late_payment_with_rabbitmq_down_publishes_its_events_in_order_later(
    clean_engine, broker, publisher
):
    order_id = due_order(clean_engine)

    pay_late(clean_engine, order_id)

    down = RabbitMqPublisher(replace(broker.settings, port=1), timeout=2)
    try:
        assert relay_outbox(SqlOutbox(clean_engine), down) == 0
    finally:
        down.close()
    assert len(pending(clean_engine)) == 3

    # El broker vuelve: la cancelación sale antes que el reembolso, con posiciones crecientes.
    assert relay_outbox(SqlOutbox(clean_engine), publisher) == 3
    received = bodies(broker.received())
    assert [body["event_type"] for body in received] == [
        "OrderCreated",
        "OrderCancelled",
        "RefundRequested",
    ]
    assert received[1]["payload"]["reason"] == "PAYMENT_EXPIRED"
    assert received[2]["payload"]["reason"] == "LATE_PAYMENT"
    assert pending(clean_engine) == []
