"""Comando que crea el tenant por defecto, sobre la unidad de trabajo en memoria."""

import pytest

from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.domain.value_objects import Money, Sku
from orders_inventory.infrastructure import create_tenant as module
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork


class FakeEngine:
    disposed = False

    def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


@pytest.fixture
def engine(monkeypatch, store) -> FakeEngine:
    engine = FakeEngine()
    monkeypatch.setattr(module, "configure_logging", lambda: None)
    monkeypatch.setattr(module, "create_database_engine", lambda: engine)
    monkeypatch.setattr(module, "SqlAlchemyUnitOfWork", lambda _: InMemoryUnitOfWork(store))
    return engine


def test_the_first_run_creates_the_tenant_with_the_configured_values(
    monkeypatch, capsys, store, engine
):
    monkeypatch.setenv("TENANT_CURRENCY", "USD")
    monkeypatch.setenv("ORDER_RETRACT_DAYS", "15")

    module.main()

    assert store.tenants == {"default": Tenant("USD", policies=TenantPolicies(retract_days=15))}
    assert capsys.readouterr().out == (
        "Tenant default: creado. Vende en USD, y no se puede cambiar.\n"
    )
    assert engine.disposed


@pytest.mark.parametrize("currency", ["USD", "pesos"], ids=["other", "invalid"])
def test_running_it_again_with_other_values_changes_nothing(
    monkeypatch, capsys, store, engine, json_logs, currency
):
    store.tenants["default"] = Tenant("CLP")
    monkeypatch.setenv("TENANT_CURRENCY", currency)

    module.main()

    assert store.tenants == {"default": Tenant("CLP")}
    assert capsys.readouterr().out == (
        "Tenant default: ya existía (sin cambios). Vende en CLP, y no se puede cambiar.\n"
    )
    assert json_logs() == []


def test_a_tenant_created_meanwhile_by_another_process_is_kept(store):
    stale = [InMemoryStore()]  # la primera consulta aún no lo ve
    store.tenants["default"] = Tenant("CLP")

    tenant, created = module.ensure_tenant(
        lambda: InMemoryUnitOfWork(stale.pop() if stale else store), lambda: Tenant("USD")
    )

    assert (tenant, created) == (Tenant("CLP"), False)


@pytest.mark.parametrize(
    ("currency", "message"),
    [
        ("pesos", "Tenant: TENANT_CURRENCY no es un código de moneda ISO 4217: 'pesos'"),
        ("USD", "Tenant: La tienda ya vende en CLP: no se puede crear en USD"),
    ],
)
def test_it_explains_why_the_tenant_cannot_be_created(
    monkeypatch, store, engine, currency, message
):
    store.products[Sku("MUG-002")] = Product(Sku("MUG-002"), "Taza", Money.of("1", "CLP"))
    monkeypatch.setenv("TENANT_CURRENCY", currency)

    with pytest.raises(SystemExit) as stop:
        module.main()

    assert stop.value.code == message
    assert store.tenants == {}
    assert engine.disposed
