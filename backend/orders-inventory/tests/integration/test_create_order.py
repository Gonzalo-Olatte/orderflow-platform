"""create_order contra PostgreSQL real: reserva bloqueante, todo o nada y concurrencia."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine

from orders_inventory.application.use_cases.orders import CreateOrder, OrderItem, create_order
from orders_inventory.domain.errors import InsufficientStockError
from orders_inventory.domain.order import OrderId, OrderPolicy, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.test_sql_unit_of_work import read_outbox

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy()
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")


def clock() -> datetime:
    return NOW


def order(*items: tuple[str, int]) -> CreateOrder:
    return CreateOrder(items=[OrderItem(sku=sku, quantity=quantity) for sku, quantity in items])


def stock(engine: Engine) -> dict[str, tuple[int, int]]:
    with SqlAlchemyUnitOfWork(engine) as uow:
        return {
            product.sku.value: (product.stock.on_hand.value, product.stock.reserved.value)
            for product in uow.products.list()
        }


@pytest.fixture
def shop(clean_engine: Engine) -> Engine:
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.products.add(
            Product(TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(10), Quantity(0)))
        )
        uow.products.add(
            Product(MUG, "Taza", Money.of("4990", "CLP"), Stock(Quantity(1), Quantity(0)))
        )
        uow.commit()
    return clean_engine


def test_the_order_and_its_reservation_are_saved_together(shop):
    view = create_order(
        SqlAlchemyUnitOfWork(shop), order(("TSH-001", 3), ("MUG-002", 1)), POLICY, clock
    )

    assert stock(shop) == {"MUG-002": (1, 1), "TSH-001": (10, 3)}
    with SqlAlchemyUnitOfWork(shop) as uow:
        saved = uow.orders.get(OrderId.parse(view.order_id))
    assert saved is not None
    assert saved.status is OrderStatus.PENDING_PAYMENT
    assert saved.pay_until == NOW + timedelta(minutes=20)
    assert [row["event_type"] for row in read_outbox(shop)] == ["OrderCreated"]


def test_insufficient_stock_leaves_no_partial_changes(shop):
    with pytest.raises(InsufficientStockError):
        create_order(
            SqlAlchemyUnitOfWork(shop), order(("TSH-001", 3), ("MUG-002", 2)), POLICY, clock
        )

    assert stock(shop) == {"MUG-002": (1, 0), "TSH-001": (10, 0)}
    assert read_outbox(shop) == []


def run_together(buyers: list[CreateOrder], engine: Engine) -> list[str]:
    """Lanza todas las órdenes a la vez y devuelve el resultado de cada una."""
    start = threading.Barrier(len(buyers))
    outcomes = [""] * len(buyers)

    def buy(index: int, command: CreateOrder) -> None:
        start.wait(timeout=5)
        try:
            create_order(SqlAlchemyUnitOfWork(engine), command, POLICY, clock)
            outcomes[index] = "ok"
        except InsufficientStockError:
            outcomes[index] = "sin stock"
        except Exception as error:
            outcomes[index] = repr(error)

    threads = [
        threading.Thread(target=buy, args=(index, command)) for index, command in enumerate(buyers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return outcomes


def test_concurrent_buyers_of_the_last_unit_never_oversell(shop):
    outcomes = run_together([order(("MUG-002", 1)) for _ in range(6)], shop)

    assert sorted(outcomes) == ["ok"] + ["sin stock"] * 5
    assert stock(shop)["MUG-002"] == (1, 1)


def test_orders_listing_the_same_skus_in_opposite_order_do_not_deadlock(shop):
    """Cada orden pide los SKU en distinto orden; el bloqueo ordenado por SKU las serializa."""
    with SqlAlchemyUnitOfWork(shop) as uow:
        mug = uow.products.get_for_update(MUG)
        assert mug is not None
        mug.increase_stock(Quantity(9))
        uow.commit()
    buyers = [
        order(("TSH-001", 1), ("MUG-002", 1))
        if index % 2
        else order(("MUG-002", 1), ("TSH-001", 1))
        for index in range(8)
    ]

    outcomes = run_together(buyers, shop)

    assert outcomes == ["ok"] * 8
    assert stock(shop) == {"MUG-002": (10, 8), "TSH-001": (10, 8)}
