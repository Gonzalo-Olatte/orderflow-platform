"""cancel_order contra PostgreSQL real: libera el stock una sola vez, también en paralelo."""

import threading

import pytest
from sqlalchemy import Engine

from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    OrderView,
    cancel_order,
    create_order,
)
from orders_inventory.domain import services
from orders_inventory.domain.errors import InvalidOrderTransitionError
from orders_inventory.domain.order import CancelReason, OrderId, OrderPolicy, OrderStatus
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import wait_until_blocked
from tests.integration.test_create_order import clock, order, shop, stock
from tests.integration.test_sql_unit_of_work import read_outbox
from tests.unit.domain.helpers import pay

__all__ = ["shop"]  # fixture compartida con test_create_order

POLICY = OrderPolicy()


def place(engine: Engine, *items: tuple[str, int]) -> OrderView:
    return create_order(SqlAlchemyUnitOfWork(engine), order(*items), POLICY, clock)


def cancel(engine: Engine, order_id: str, reason: str = "CUSTOMER") -> OrderView:
    return cancel_order(SqlAlchemyUnitOfWork(engine), CancelOrder(order_id=order_id, reason=reason))


def events(engine: Engine) -> list[str]:
    return [row["event_type"] for row in read_outbox(engine)]


def test_cancelling_releases_the_stock_and_saves_order_cancelled(shop):
    view = place(shop, ("TSH-001", 3), ("MUG-002", 1))

    cancel(shop, view.order_id, "STORE")

    assert stock(shop) == {"MUG-002": (1, 0), "TSH-001": (10, 0)}
    with SqlAlchemyUnitOfWork(shop) as uow:
        saved = uow.orders.get(OrderId.parse(view.order_id))
    assert saved is not None
    assert saved.status is OrderStatus.CANCELLED
    released = {
        row["aggregate_id"]: row["payload"]
        for row in read_outbox(shop)
        if row["event_type"] == "StockReleased"
    }
    assert released == {
        "TSH-001": {
            "sku": "TSH-001",
            "quantity": 3,
            "on_hand": 10,
            "reserved": 0,
            "available": 10,
            "source_order_id": view.order_id,
        },
        "MUG-002": {
            "sku": "MUG-002",
            "quantity": 1,
            "on_hand": 1,
            "reserved": 0,
            "available": 1,
            "source_order_id": view.order_id,
        },
    }
    assert events(shop) == [
        "StockReserved",
        "StockReserved",
        "OrderCreated",
        "StockReleased",
        "StockReleased",
        "OrderCancelled",
    ]


def test_cancelling_a_paid_order_saves_the_refund_request(shop):
    view = place(shop, ("MUG-002", 1))
    with SqlAlchemyUnitOfWork(shop) as uow:
        paid = uow.orders.get_for_update(OrderId.parse(view.order_id))
        assert paid is not None
        pay(paid)
        uow.commit()

    cancel(shop, view.order_id)

    assert stock(shop)["MUG-002"] == (1, 0)
    assert events(shop) == [
        "StockReserved",
        "OrderCreated",
        "OrderPaid",
        "StockReleased",
        "OrderCancelled",
        "RefundRequested",
    ]


def test_cancelling_twice_changes_nothing_the_second_time(shop):
    view = place(shop, ("TSH-001", 2))
    cancel(shop, view.order_id)

    with pytest.raises(InvalidOrderTransitionError):
        cancel(shop, view.order_id)

    assert stock(shop)["TSH-001"] == (10, 0)
    assert events(shop) == ["StockReserved", "OrderCreated", "StockReleased", "OrderCancelled"]


def test_a_cancellation_waits_for_the_one_in_progress(shop):
    """La segunda espera la fila de la orden y, al leerla, ya la ve cancelada.

    Si leyera la orden sin bloquearla, la vería pendiente y liberaría el stock otra vez: se
    llevaría la reserva de la otra orden.
    """
    view = place(shop, ("TSH-001", 2))
    place(shop, ("TSH-001", 3))
    outcomes: list[str] = []

    def cancel_again() -> None:
        try:
            cancel(shop, view.order_id)
            outcomes.append("cancelada dos veces")
        except InvalidOrderTransitionError:
            outcomes.append("ya estaba cancelada")

    with SqlAlchemyUnitOfWork(shop) as uow:
        order_in_progress = uow.orders.get_for_update(OrderId.parse(view.order_id))
        assert order_in_progress is not None
        products = uow.products.get_many_for_update(line.sku for line in order_in_progress.lines)
        services.cancel_order(order_in_progress, products, CancelReason.STORE)
        second = threading.Thread(target=cancel_again)
        second.start()
        wait_until_blocked(shop)
        uow.commit()
    second.join(timeout=10)

    assert outcomes == ["ya estaba cancelada"]
    assert stock(shop)["TSH-001"] == (10, 3)
    assert events(shop).count("OrderCancelled") == 1


def test_simultaneous_cancellations_release_the_stock_once(shop):
    """Seis cancelaciones a la vez de la misma orden, con otra orden reservando el mismo SKU.

    Si dos liberaran la reserva, la de la otra orden también se perdería (reservado 0).
    """
    target = place(shop, ("TSH-001", 3))
    place(shop, ("TSH-001", 3))
    start = threading.Barrier(6)
    outcomes: list[str] = []

    def attempt() -> None:
        start.wait(timeout=5)
        try:
            cancel(shop, target.order_id)
            outcomes.append("cancelada")
        except InvalidOrderTransitionError:
            outcomes.append("ya cancelada")
        except Exception as error:
            outcomes.append(repr(error))

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcomes) == ["cancelada"] + ["ya cancelada"] * 5
    assert stock(shop)["TSH-001"] == (10, 3)
    assert events(shop).count("OrderCancelled") == 1
