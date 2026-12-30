"""Los adaptadores SQLAlchemy cumplen el contrato, más lo que solo PostgreSQL puede probar."""

import threading
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError

from orders_inventory.domain.errors import InsufficientStockError
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.value_objects import Quantity
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.contracts.unit_of_work_contract import UnitOfWorkContract, mug, new_order, tshirt
from tests.unit.domain.helpers import TSHIRT

OUTBOX = metadata.tables["outbox"]


def read_outbox(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(select(OUTBOX).order_by(OUTBOX.c.position)).mappings()
        return [dict(row) for row in rows]


class TestSqlAlchemyUnitOfWork(UnitOfWorkContract):
    @pytest.fixture
    def new_uow(self, clean_engine):
        return lambda: SqlAlchemyUnitOfWork(clean_engine)

    @pytest.fixture
    def outbox(self, clean_engine):
        return lambda: read_outbox(clean_engine)


@pytest.fixture
def stocked(clean_engine: Engine) -> Engine:
    """Una sola polera disponible."""
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.products.add(tshirt(on_hand=1))
        uow.commit()
    return clean_engine


def test_two_buyers_of_the_last_unit_only_one_reserves(stocked):
    """Sin sobreventa: el segundo comprador espera el bloqueo y lee el stock ya reservado."""
    first_locked = threading.Event()
    outcomes: dict[str, str] = {}

    def buy(name: str, hold: bool) -> None:
        try:
            with SqlAlchemyUnitOfWork(stocked) as uow:
                if not hold:
                    first_locked.wait(timeout=5)
                product = uow.products.get_many_for_update([TSHIRT])[TSHIRT]
                if hold:
                    first_locked.set()
                    threading.Event().wait(0.3)  # el otro comprador queda esperando el bloqueo
                product.reserve(Quantity(1), OrderId.new())
                uow.commit()
            outcomes[name] = "reservó"
        except InsufficientStockError:
            outcomes[name] = "sin stock"

    threads = [
        threading.Thread(target=buy, args=("primero", True)),
        threading.Thread(target=buy, args=("segundo", False)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert outcomes == {"primero": "reservó", "segundo": "sin stock"}

    with SqlAlchemyUnitOfWork(stocked) as uow:
        product = uow.products.get(TSHIRT)
        assert product is not None
        assert (product.stock.on_hand, product.stock.reserved) == (Quantity(1), Quantity(1))


def test_an_unchanged_read_never_overwrites_another_transaction(stocked):
    with SqlAlchemyUnitOfWork(stocked) as reader:
        assert reader.products.get(TSHIRT) is not None
        with SqlAlchemyUnitOfWork(stocked) as writer:
            product = writer.products.get_for_update(TSHIRT)
            assert product is not None
            product.reserve(Quantity(1), OrderId.new())
            writer.commit()
        reader.commit()

    with SqlAlchemyUnitOfWork(stocked) as uow:
        product = uow.products.get(TSHIRT)
        assert product is not None
        assert product.stock.reserved == Quantity(1)


def test_get_many_for_update_locks_the_rows(stocked):
    with SqlAlchemyUnitOfWork(stocked) as holder:
        holder.products.get_many_for_update([TSHIRT])
        with stocked.connect() as competitor:
            competitor.execute(text("SET lock_timeout = '100ms'"))
            with pytest.raises(Exception, match="lock timeout"):
                competitor.execute(text("SELECT 1 FROM products WHERE sku = 'TSH-001' FOR UPDATE"))


def test_other_integrity_errors_are_not_reported_as_duplicates(clean_engine):
    """Solo la clave primaria de un agregado es un duplicado; una orden con un SKU que no
    existe viola una clave foránea y llega como el error original de la base."""
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.orders.add(new_order())
        with pytest.raises(IntegrityError, match="fk_order_lines_sku_products"):
            uow.commit()


def test_the_outbox_numbers_events_and_stores_their_version(stocked):
    with SqlAlchemyUnitOfWork(stocked, correlation_id=lambda: "corr-1") as uow:
        product = uow.products.get_for_update(TSHIRT)
        assert product is not None
        product.increase_stock(Quantity(2))
        product.decrease_stock(Quantity(1))
        uow.commit()
    rows = read_outbox(stocked)
    assert [(row["position"], row["event_type"]) for row in rows] == [
        (1, "StockAdjusted"),
        (2, "StockAdjusted"),
    ]
    assert [row["payload"]["change"] for row in rows] == [2, -1]
    assert rows[0]["correlation_id"] == "corr-1"
    assert rows[0]["published_at"] is None


def test_the_shared_connection_belongs_to_the_open_transaction(stocked):
    with SqlAlchemyUnitOfWork(stocked) as uow:
        uow.products.add(mug())
        uow.products.flush()
        count = uow.connection.execute(text("SELECT count(*) FROM products")).scalar_one()
        assert count == 2  # la fila nueva se ve dentro de la misma transacción


def test_repositories_are_only_available_inside_with(clean_engine):
    uow = SqlAlchemyUnitOfWork(clean_engine)
    for attribute in ("products", "orders", "carts", "idempotency_keys", "connection"):
        with pytest.raises(PersistenceUsageError, match="no está abierta"):
            getattr(uow, attribute)


def test_a_unit_of_work_cannot_be_opened_twice(clean_engine):
    uow = SqlAlchemyUnitOfWork(clean_engine)
    with uow, pytest.raises(PersistenceUsageError, match="ya está abierta"), uow:
        pass
