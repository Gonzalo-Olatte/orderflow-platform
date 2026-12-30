"""Caso de uso expire_unpaid_orders sobre la unidad de trabajo en memoria."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from orders_inventory.application.use_cases.orders import (
    DEFAULT_EXPIRATION_BATCH_SIZE,
    CreateOrder,
    OrderItem,
    OrderView,
    create_order,
    expire_unpaid_orders,
)
from orders_inventory.domain.order import CancelReason, OrderId, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.application import fakes
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork
from tests.unit.application.test_order_use_cases import (
    NOW,
    POLICY,
    advance,
    events,
    item,
    new_key,
    order_for,
    stock,
)

# order_for crea las órdenes a las NOW con 30 minutos para pagar.
DEADLINE = NOW + POLICY.payment_window
AFTER = DEADLINE + timedelta(seconds=1)


@pytest.fixture
def store() -> InMemoryStore:
    tshirt, mug = Sku("TSH-001"), Sku("MUG-002")
    return InMemoryStore(
        products={
            tshirt: Product(
                tshirt, "Polera", Money.of("9990", "CLP"), Stock(Quantity(5), Quantity(1))
            ),
            mug: Product(mug, "Taza", Money.of("4990", "CLP"), Stock(Quantity(2), Quantity(0))),
        }
    )


@pytest.fixture
def uow(store: InMemoryStore) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


def at(moment: datetime) -> Callable[[], datetime]:
    return lambda: moment


def order_at(store: InMemoryStore, moment: datetime, *items: OrderItem) -> OrderView:
    """Orden creada en ``moment``: vence a los 30 minutos de ese momento."""
    command = CreateOrder(idempotency_key=new_key(), items=items)
    return create_order(InMemoryUnitOfWork(store), command, POLICY, at(moment))


def expire(
    store: InMemoryStore, moment: datetime = AFTER, batch_size: int = 100
) -> tuple[str, ...]:
    return expire_unpaid_orders(InMemoryUnitOfWork(store), batch_size, at(moment))


def status(store: InMemoryStore, order_id: str) -> OrderStatus:
    return store.orders[OrderId.parse(order_id)].status


def test_an_unpaid_order_past_its_deadline_is_cancelled_and_its_stock_released(uow, store):
    view = order_for(uow, item("TSH-001", 2), item("MUG-002", 1))
    assert stock(store) == {"TSH-001": (5, 3), "MUG-002": (2, 1)}
    placed = len(store.outbox)

    expired = expire(store)

    assert expired == (view.order_id,)
    assert status(store, view.order_id) is OrderStatus.CANCELLED
    assert store.orders[OrderId.parse(view.order_id)].cancel_reason is CancelReason.PAYMENT_EXPIRED
    assert stock(store) == {"TSH-001": (5, 1), "MUG-002": (2, 0)}
    assert events(store)[placed:] == ["StockReleased", "StockReleased", "OrderCancelled"]
    assert [row["payload"] for row in store.outbox[placed:-1]] == [
        {
            "sku": "MUG-002",
            "quantity": 1,
            "on_hand": 2,
            "reserved": 0,
            "available": 2,
            "source_order_id": view.order_id,
        },
        {
            "sku": "TSH-001",
            "quantity": 2,
            "on_hand": 5,
            "reserved": 1,
            "available": 4,
            "source_order_id": view.order_id,
        },
    ]
    assert store.outbox[-1]["payload"]["reason"] == "PAYMENT_EXPIRED"


def test_the_deadline_itself_already_counts_as_expired(uow, store):
    view = order_for(uow, item("MUG-002", 1))

    assert expire(store, DEADLINE - timedelta(microseconds=1)) == ()
    assert expire(store, DEADLINE) == (view.order_id,)


def test_orders_still_in_time_or_already_paid_are_left_alone(uow, store):
    in_time = order_at(store, NOW + timedelta(minutes=5), item("MUG-002", 1))
    paid = order_for(uow, item("TSH-001", 1))
    advance(uow, paid.order_id, "pay")
    before = (stock(store), len(store.outbox))

    assert expire(store) == ()

    assert status(store, in_time.order_id) is OrderStatus.PENDING_PAYMENT
    assert status(store, paid.order_id) is OrderStatus.AWAITING_DISPATCH
    assert (stock(store), len(store.outbox)) == before


def test_nothing_due_commits_nothing(store, monkeypatch):
    commits: list[int] = []
    monkeypatch.setattr(InMemoryUnitOfWork, "commit", lambda self: commits.append(1))

    assert expire(store) == ()
    assert commits == []


def test_the_batch_size_limits_each_pass_and_the_oldest_go_first(store):
    # La última creada vence primero: el orden es por pay_until, no por creación.
    views = [order_at(store, NOW - timedelta(minutes=m), item("TSH-001", 1)) for m in (1, 2, 3)]

    first = expire(store, batch_size=2)
    second = expire(store, batch_size=2)

    assert first == (views[2].order_id, views[1].order_id)
    assert second == (views[0].order_id,)
    assert expire(store, batch_size=2) == ()
    assert stock(store)["TSH-001"] == (5, 1)
    assert events(store).count("OrderCancelled") == 3


def test_an_expired_order_is_not_expired_again(uow, store):
    order_for(uow, item("MUG-002", 2))
    expire(store)
    before = (stock(store), len(store.outbox))

    assert expire(store, AFTER + timedelta(hours=1)) == ()
    assert (stock(store), len(store.outbox)) == before


def test_an_order_with_a_payment_in_progress_does_not_expire_until_it_is_released(uow, store):
    view = order_for(uow, item("MUG-002", 1))
    with uow:
        order = uow.orders.get_for_update(OrderId.parse(view.order_id))
        assert order is not None
        order.begin_payment("tbk-1", NOW)
        uow.commit()

    assert expire(store) == ()
    assert status(store, view.order_id) is OrderStatus.PENDING_PAYMENT

    with uow:
        order = uow.orders.get_for_update(OrderId.parse(view.order_id))
        assert order is not None
        order.release_payment("tbk-1")
        uow.commit()
    assert expire(store) == (view.order_id,)


def test_products_shared_by_the_batch_are_locked_once_in_sku_order(uow, store, monkeypatch):
    order_for(uow, item("TSH-001", 1), item("MUG-002", 1))
    order_for(uow, item("MUG-002", 1))
    calls: list[tuple[str, Any]] = []
    original_orders = fakes.InMemoryOrderRepository.lock_expired_unpaid
    original_products = fakes.InMemoryProductRepository.get_many_for_update

    def orders(self: Any, now: datetime, limit: int) -> Any:
        calls.append(("órdenes", limit))
        return original_orders(self, now, limit)

    def products(self: Any, skus: Any) -> Any:
        wanted = list(skus)
        calls.append(("productos", sorted(sku.value for sku in wanted)))
        return original_products(self, wanted)

    monkeypatch.setattr(fakes.InMemoryOrderRepository, "lock_expired_unpaid", orders)
    monkeypatch.setattr(fakes.InMemoryProductRepository, "get_many_for_update", products)

    assert len(expire(store, batch_size=5)) == 2

    # Primero las órdenes, después todos los productos del lote en una sola llamada.
    assert calls == [("órdenes", 5), ("productos", ["MUG-002", "MUG-002", "TSH-001"])]
    assert stock(store) == {"TSH-001": (5, 1), "MUG-002": (2, 0)}


def test_the_default_batch_and_clock(uow, store):
    view: OrderView = order_for(uow, item("MUG-002", 1))
    # order_for usa NOW (2026-12-09), así que con el reloj real la orden ya venció.
    assert DEFAULT_EXPIRATION_BATCH_SIZE == 100
    assert expire_unpaid_orders(InMemoryUnitOfWork(store)) == (view.order_id,)


def test_is_logged_as_expire_unpaid_orders(store, json_logs):
    expire(store)

    names = {line.get("use_case") for line in json_logs()}
    assert "expire_unpaid_orders" in names


@pytest.mark.parametrize("batch_size", [1, 3])
def test_each_order_is_expired_exactly_once_across_passes(uow, store, batch_size):
    views = [order_for(uow, item("TSH-001", 1)) for _ in range(4)]

    expired: list[str] = []
    while batch := expire(store, batch_size=batch_size):
        expired.extend(batch)

    assert sorted(expired) == sorted(view.order_id for view in views)
    assert stock(store)["TSH-001"] == (5, 1)
