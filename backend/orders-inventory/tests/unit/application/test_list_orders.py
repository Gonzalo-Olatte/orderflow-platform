"""Caso de uso list_orders: páginas de órdenes, de la más nueva a la más antigua."""

from datetime import timedelta

import pytest

from orders_inventory.application.use_cases.orders import ListOrders, OrderView, list_orders
from orders_inventory.domain.errors import InvalidOrderError
from orders_inventory.domain.order import CancelReason, Order, OrderId, OrderStatus
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork
from tests.unit.domain.helpers import NOW, POLICY, order_line


@pytest.fixture
def orders() -> list[Order]:
    """25 órdenes, de la más nueva a la más antigua."""
    return [
        Order.create(OrderId.new(), [order_line()], NOW - timedelta(minutes=n), POLICY)
        for n in range(25)
    ]


@pytest.fixture
def uow(orders: list[Order]) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(InMemoryStore(orders={order.id: order for order in orders}))


def views(orders: list[Order]) -> tuple[OrderView, ...]:
    return tuple(OrderView.of(order) for order in orders)


def test_pages_have_twenty_orders_and_the_last_one_has_no_next(uow, orders):
    first = list_orders(uow, ListOrders())
    second = list_orders(uow, ListOrders(after=first.next_after))

    assert (first.orders, first.next_after) == (views(orders[:20]), str(orders[19].id))
    assert (second.orders, second.next_after) == (views(orders[20:]), None)


def test_a_last_page_that_is_full_has_no_next(uow, orders):
    page = list_orders(uow, ListOrders(limit=25))

    assert (page.orders, page.next_after) == (views(orders), None)


def test_no_orders_is_an_empty_page():
    page = list_orders(InMemoryUnitOfWork(), ListOrders())

    assert (page.orders, page.next_after) == ((), None)


def test_only_the_wanted_statuses_are_listed_page_by_page(uow, orders):
    for order in orders[::2]:
        order.cancel(CancelReason.CUSTOMER)
    wanted = [OrderStatus.CANCELLED, OrderStatus.RETURNED]

    first = list_orders(uow, ListOrders(statuses=wanted, limit=10))
    second = list_orders(uow, ListOrders(statuses=wanted, limit=10, after=first.next_after))

    assert first.orders + second.orders == views(orders[::2])
    assert second.next_after is None


@pytest.mark.parametrize("after", ["no-es-un-id", "00000000-0000-4000-8000-000000000000"])
def test_a_page_after_an_unknown_order_is_refused(uow, after):
    with pytest.raises(InvalidOrderError):
        list_orders(uow, ListOrders(after=after))
