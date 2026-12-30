"""Seed de datos de ejemplo sobre la unidad de trabajo en memoria."""

import pytest

from orders_inventory.application.use_cases.products import (
    AdjustStock,
    ChangePrice,
    adjust_stock,
    change_price,
    get_product,
)
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure import seed as module
from orders_inventory.infrastructure.seed import CATALOG, SeedReport, seed
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork, open_store

TENANT = Tenant("CLP")
SKUS = tuple(product.sku for product in CATALOG)


def test_the_catalog_is_valid_and_has_edge_cases():
    assert len(set(SKUS)) == len(SKUS) == 11
    assert {product.currency for product in CATALOG} == {"CLP"}
    stocks = {product.sku: product.initial_stock for product in CATALOG}
    assert stocks["OUT-010"] == 0
    assert 0 < stocks["LMT-009"] <= 5


def test_the_first_run_creates_every_product_with_its_stock():
    store = InMemoryStore()

    report = seed(lambda: InMemoryUnitOfWork(store), TENANT)

    assert report == SeedReport(created=SKUS, existing=())
    for product in CATALOG:
        view = get_product(InMemoryUnitOfWork(store), product.sku)
        assert (view.name, view.price, view.currency, view.on_hand, view.available) == (
            product.name,
            product.price,
            "CLP",
            product.initial_stock,
            product.initial_stock,
        )
    # Un StockAdjusted por cada producto con stock inicial, como un alta desde la API.
    assert len(store.outbox) == sum(1 for product in CATALOG if product.initial_stock)


def test_running_it_again_changes_nothing():
    store = InMemoryStore()
    seed(lambda: InMemoryUnitOfWork(store), TENANT)
    events = len(store.outbox)

    report = seed(lambda: InMemoryUnitOfWork(store), TENANT)

    assert report == SeedReport(created=(), existing=SKUS)
    assert len(store.outbox) == events


def test_existing_products_are_not_overwritten():
    store = InMemoryStore()
    seed(lambda: InMemoryUnitOfWork(store), TENANT, CATALOG[:1])
    adjust_stock(
        InMemoryUnitOfWork(store),
        AdjustStock(idempotency_key="ajuste-1", sku="AND-CHA-001", change=-2),
    )
    change_price(InMemoryUnitOfWork(store), ChangePrice(sku="AND-CHA-001", price="79990"))

    report = seed(lambda: InMemoryUnitOfWork(store), TENANT)

    assert report.existing == ("AND-CHA-001",)
    assert report.created == SKUS[1:]
    view = get_product(InMemoryUnitOfWork(store), "AND-CHA-001")
    assert (view.on_hand, view.price) == (3, "79990")


def test_a_product_created_meanwhile_by_another_process_counts_as_existing(monkeypatch, json_logs):
    store = InMemoryStore()
    seed(lambda: InMemoryUnitOfWork(store), TENANT, CATALOG[:1])
    monkeypatch.setattr(module, "_exists", lambda new_uow, sku: False)

    report = seed(lambda: InMemoryUnitOfWork(store), TENANT, CATALOG[:1])

    assert report == SeedReport(created=(), existing=("AND-CHA-001",))


def test_a_second_run_leaves_no_warnings(json_logs):
    store = InMemoryStore()
    seed(lambda: InMemoryUnitOfWork(store), TENANT)
    json_logs()

    seed(lambda: InMemoryUnitOfWork(store), TENANT)

    assert [line for line in json_logs() if line["level"] != "INFO"] == []


class FakeEngine:
    disposed = False

    def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def engine(monkeypatch) -> FakeEngine:
    engine = FakeEngine()
    monkeypatch.setattr(module, "configure_logging", lambda: None)
    monkeypatch.setattr(module, "create_database_engine", lambda: engine)
    return engine


def use_store(monkeypatch, store: InMemoryStore) -> None:
    monkeypatch.setattr(module, "SqlAlchemyUnitOfWork", lambda _: InMemoryUnitOfWork(store))


def test_main_seeds_the_store_and_prints_a_summary(monkeypatch, capsys, engine):
    store = open_store()
    use_store(monkeypatch, store)
    seed(lambda: InMemoryUnitOfWork(store), TENANT, CATALOG[1:])

    module.main()

    assert engine.disposed
    assert capsys.readouterr().out.splitlines() == [
        "Seed: 1 productos creados, 10 ya existían (sin cambios).",
        "  + AND-CHA-001",
        *(f"  = {sku}" for sku in SKUS[1:]),
    ]


def test_main_explains_that_the_catalog_needs_a_clp_store(monkeypatch, engine):
    store = open_store(currency="USD")
    use_store(monkeypatch, store)

    with pytest.raises(SystemExit) as stop:
        module.main()

    assert stop.value.code == (
        "Seed: los productos de ejemplo están en CLP. "
        "La tienda vende solo en USD: no admite precios en CLP."
    )
    assert store.products == {}
    assert engine.disposed


def test_main_explains_that_the_tenant_must_be_created_first(monkeypatch, engine):
    store = InMemoryStore()
    use_store(monkeypatch, store)

    with pytest.raises(SystemExit) as stop:
        module.main()

    assert stop.value.code == (
        "Seed: No existe el tenant default. Créelo con orders-inventory-tenant."
    )
    assert store.products == {}
    assert engine.disposed
