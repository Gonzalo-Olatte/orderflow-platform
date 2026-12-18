"""Seed contra PostgreSQL real: dos corridas dejan el mismo catálogo."""

from sqlalchemy import Engine, func, select

from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from orders_inventory.infrastructure.seed import CATALOG, seed

PRODUCTS = metadata.tables["products"]
OUTBOX = metadata.tables["outbox"]


def snapshot(engine: Engine) -> tuple[list[tuple[str, int, int]], int]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(PRODUCTS.c.sku, PRODUCTS.c.on_hand, PRODUCTS.c.reserved).order_by(PRODUCTS.c.sku)
        ).all()
        events = connection.scalar(select(func.count()).select_from(OUTBOX))
    return [tuple(row) for row in rows], int(events or 0)


def test_seeding_twice_leaves_the_same_catalog(clean_engine):
    first = seed(lambda: SqlAlchemyUnitOfWork(clean_engine), Tenant())
    after_first = snapshot(clean_engine)

    second = seed(lambda: SqlAlchemyUnitOfWork(clean_engine), Tenant())

    assert len(first.created) == len(CATALOG) == len(second.existing)
    assert second.created == ()
    assert snapshot(clean_engine) == after_first
    products, _ = after_first
    assert sorted(products) == sorted((p.sku, p.initial_stock, 0) for p in CATALOG)
