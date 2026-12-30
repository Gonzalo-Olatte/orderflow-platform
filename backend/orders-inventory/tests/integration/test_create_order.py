"""create_order contra PostgreSQL real: reserva bloqueante, todo o nada y concurrencia."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, func, select

from orders_inventory.application.idempotency import (
    IdempotencyKeyInProgressError,
    IdempotencyKeyReusedError,
)
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    CreateOrder,
    OrderItem,
    OrderView,
    cancel_order,
    create_order,
)
from orders_inventory.domain.errors import InsufficientStockError
from orders_inventory.domain.order import OrderId, OrderPolicy, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.repositories import IDEMPOTENCY_KEYS, ORDERS
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import wait_until_blocked
from tests.integration.test_sql_unit_of_work import read_outbox

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy()
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")


def new_key() -> str:
    return uuid.uuid4().hex


def clock() -> datetime:
    return NOW


def order(*items: tuple[str, int], key: str | None = None) -> CreateOrder:
    return CreateOrder(
        idempotency_key=key or new_key(),
        items=[OrderItem(sku=sku, quantity=quantity) for sku, quantity in items],
    )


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
    *reservations, created = read_outbox(shop)
    assert created["event_type"] == "OrderCreated"
    assert {row["event_type"] for row in reservations} == {"StockReserved"}
    assert {row["aggregate_id"]: row["payload"]["available"] for row in reservations} == {
        "MUG-002": 0,
        "TSH-001": 7,
    }
    assert {row["payload"]["source_order_id"] for row in reservations} == {view.order_id}


def test_insufficient_stock_leaves_no_partial_changes(shop):
    with pytest.raises(InsufficientStockError):
        create_order(
            SqlAlchemyUnitOfWork(shop), order(("TSH-001", 3), ("MUG-002", 2)), POLICY, clock
        )

    assert stock(shop) == {"MUG-002": (1, 0), "TSH-001": (10, 0)}
    assert read_outbox(shop) == []


def run_together(
    buyers: list[CreateOrder], engine: Engine, views: list[OrderView] | None = None
) -> list[str]:
    """Lanza todas las órdenes a la vez y devuelve el resultado de cada una.

    Si se pasa ``views``, agrega ahí la respuesta de cada orden que terminó bien.
    """
    start = threading.Barrier(len(buyers))
    outcomes = [""] * len(buyers)

    def buy(index: int, command: CreateOrder) -> None:
        start.wait(timeout=5)
        try:
            view = create_order(SqlAlchemyUnitOfWork(engine), command, POLICY, clock)
            outcomes[index] = "ok"
            if views is not None:
                views.append(view)
        except InsufficientStockError:
            outcomes[index] = "sin stock"
        except IdempotencyKeyInProgressError:
            outcomes[index] = "en curso"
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


def test_products_are_locked_by_sku_whatever_the_request_order(shop):
    """Quien espera el primer SKU todavía no tiene bloqueado el segundo.

    La fila de TSH se guardó antes que la de MUG: sin ORDER BY se bloquearía primero TSH y,
    con otra transacción que tiene MUG y quiere TSH, las dos se esperarían para siempre.
    """
    found: list[dict[Sku, Product]] = []

    def lock_both() -> None:
        with SqlAlchemyUnitOfWork(shop) as waiting:
            found.append(waiting.products.get_many_for_update([TSHIRT, MUG]))

    with SqlAlchemyUnitOfWork(shop) as first:
        first.products.get_for_update(MUG)
        waiter = threading.Thread(target=lock_both)
        waiter.start()
        wait_until_blocked(shop)
        # Si la otra ya tuviera TSH, esto sería un interbloqueo.
        assert first.products.get_for_update(TSHIRT) is not None
    waiter.join(timeout=10)

    assert [list(products) for products in found] == [[MUG, TSHIRT]]


def test_orders_listing_the_same_skus_in_opposite_order_all_finish(shop):
    """Ocho órdenes a la vez, la mitad con los SKU al revés: ninguna falla y el stock cuadra."""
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


# Idempotency-Key


def count(engine: Engine, table) -> int:
    with engine.connect() as connection:
        return connection.execute(select(func.count()).select_from(table)).scalar_one()


def test_a_repeated_request_returns_the_same_order_from_postgres(shop):
    first = create_order(
        SqlAlchemyUnitOfWork(shop), order(("MUG-002", 1), key="k-1"), POLICY, clock
    )
    again = create_order(
        SqlAlchemyUnitOfWork(shop), order(("MUG-002", 1), key="k-1"), POLICY, clock
    )

    assert again == first
    assert again.replayed
    assert stock(shop)["MUG-002"] == (1, 1)
    assert (count(shop, ORDERS), count(shop, IDEMPOTENCY_KEYS)) == (1, 1)
    assert [row["event_type"] for row in read_outbox(shop)] == ["StockReserved", "OrderCreated"]


def test_a_repeated_request_reads_the_order_as_it_is_now(shop):
    first = create_order(
        SqlAlchemyUnitOfWork(shop), order(("MUG-002", 1), key="k-1"), POLICY, clock
    )
    cancel_order(
        SqlAlchemyUnitOfWork(shop), CancelOrder(order_id=first.order_id, reason="CUSTOMER")
    )

    again = create_order(
        SqlAlchemyUnitOfWork(shop), order(("MUG-002", 1), key="k-1"), POLICY, clock
    )

    assert (again.order_id, again.status, again.replayed) == (first.order_id, "CANCELLED", True)
    assert stock(shop)["MUG-002"] == (1, 0)  # el reintento no vuelve a reservar
    assert (count(shop, ORDERS), count(shop, IDEMPOTENCY_KEYS)) == (1, 1)


def test_the_same_key_with_another_body_changes_nothing(shop):
    create_order(SqlAlchemyUnitOfWork(shop), order(("TSH-001", 1), key="k-1"), POLICY, clock)

    with pytest.raises(IdempotencyKeyReusedError):
        create_order(SqlAlchemyUnitOfWork(shop), order(("TSH-001", 2), key="k-1"), POLICY, clock)

    assert stock(shop)["TSH-001"] == (10, 1)
    assert (count(shop, ORDERS), count(shop, IDEMPOTENCY_KEYS)) == (1, 1)


def test_simultaneous_requests_with_the_same_key_create_one_order(shop):
    """Seis envíos simultáneos por la última taza: una orden, y nadie recibe "sin stock".

    Cada repetición recibe esa misma orden o el aviso de que la primera sigue en curso, según
    cuándo llegue; el reparto depende del reloj y no se comprueba.
    """
    views: list[OrderView] = []
    outcomes = run_together([order(("MUG-002", 1), key="k-1") for _ in range(6)], shop, views)

    assert "ok" in outcomes
    assert set(outcomes) <= {"ok", "en curso"}
    assert len(views) == outcomes.count("ok")
    assert all(view == views[0] for view in views)  # la misma respuesta completa
    assert stock(shop)["MUG-002"] == (1, 1)
    assert (count(shop, ORDERS), count(shop, IDEMPOTENCY_KEYS)) == (1, 1)
    assert [row["event_type"] for row in read_outbox(shop)] == ["StockReserved", "OrderCreated"]
