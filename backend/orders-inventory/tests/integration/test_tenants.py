"""Tenants sobre PostgreSQL real: moneda definitiva, creación única y base caída."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, delete, text
from sqlalchemy.exc import IntegrityError

from orders_inventory.application.use_cases.tenants import (
    change_policies,
    create_tenant,
    find_tenant,
)
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.infrastructure import create_tenant as command
from orders_inventory.infrastructure import seed
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.create_tenant import ensure_tenant
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

PROCESSES = 6


@pytest.fixture
def without_tenant(clean_engine: Engine) -> Engine:
    """Como queda la base tras migrar y antes de crear el tenant."""
    with clean_engine.begin() as connection:
        connection.execute(delete(metadata.tables["tenants"]))
    return clean_engine


@pytest.fixture
def down(clean_engine: Engine) -> Engine:
    return create_engine(clean_engine.url.set(port=1), connect_args={"connect_timeout": 2})


def stored(engine: Engine) -> Tenant:
    return find_tenant(SqlAlchemyUnitOfWork(engine), "default")


def rejected_update(engine: Engine, change: str) -> psycopg.errors.IntegrityError:
    with pytest.raises(IntegrityError) as raised, engine.begin() as connection:
        connection.execute(text(f"UPDATE tenants SET {change} WHERE id = 'default'"))
    original = raised.value.orig
    assert isinstance(original, psycopg.errors.IntegrityError)
    return original


def test_the_database_refuses_to_change_the_currency(clean_engine):
    error = rejected_update(clean_engine, "currency = 'USD'")

    assert error.diag.constraint_name == "tenants_currency_is_fixed"
    assert error.diag.message_primary == "La moneda del tenant default es CLP y no se puede cambiar"
    assert stored(clean_engine).currency == "CLP"


def test_the_database_enforces_the_platform_limit(clean_engine):
    error = rejected_update(clean_engine, "max_order_lines = 151")

    assert error.diag.constraint_name == "ck_tenants_max_order_lines_within_platform"


def test_processes_that_start_together_create_a_single_tenant(without_tenant):
    def create(currency: str) -> tuple[Tenant, bool]:
        return ensure_tenant(lambda: SqlAlchemyUnitOfWork(without_tenant), lambda: Tenant(currency))

    with ThreadPoolExecutor(max_workers=PROCESSES) as pool:
        results = list(pool.map(create, ["CLP", "USD"] * (PROCESSES // 2)))

    assert [created for _, created in results].count(True) == 1
    assert {tenant for tenant, _ in results} == {stored(without_tenant)}


def test_a_change_reaches_every_instance_of_the_api(clean_engine):
    """Dos aplicaciones, como dos procesos: ninguna se queda con las políticas anteriores."""
    first, second = (
        TestClient(create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(clean_engine)))
        for _ in range(2)
    )
    for sku in ("SKU-1", "SKU-2"):
        product = {"sku": sku, "name": sku, "price": "1000", "currency": "CLP", "initial_stock": 9}
        assert second.post("/products", json=product).status_code == 201
    policies = first.get("/tenants/default").json()["policies"]

    changed = first.put("/tenants/default/policies", json={**policies, "max_order_lines": 1})
    items = [{"sku": sku, "quantity": 1} for sku in ("SKU-1", "SKU-2")]
    rejected = second.post("/orders", json={"items": items}, headers={"Idempotency-Key": "k"})

    assert changed.status_code == 200
    assert (rejected.status_code, rejected.json()["detail"]) == (
        422,
        "La orden admite hasta 1 líneas: tiene 2",
    )


def test_changing_policies_updates_only_that_tenant(clean_engine):
    create_tenant(SqlAlchemyUnitOfWork(clean_engine), Tenant("CLP", "tienda-b"))
    policies = TenantPolicies(couriers=("Chilexpress", "Blue Express"), max_order_lines=9)

    change_policies(SqlAlchemyUnitOfWork(clean_engine), "tienda-b", policies)

    assert find_tenant(SqlAlchemyUnitOfWork(clean_engine), "tienda-b").policies == policies
    assert stored(clean_engine).policies == TenantPolicies()


def use_engine(monkeypatch: pytest.MonkeyPatch, module: Any, engine: Engine) -> None:
    monkeypatch.setattr(module, "configure_logging", lambda: None)
    monkeypatch.setattr(module, "create_database_engine", lambda: engine)


def test_the_command_without_database_explains_it_and_can_be_retried(
    monkeypatch, without_tenant, down
):
    use_engine(monkeypatch, command, down)
    with pytest.raises(SystemExit, match="Tenant: PostgreSQL no responde"):
        command.main()

    use_engine(monkeypatch, command, without_tenant)
    command.main()
    assert stored(without_tenant) == Tenant("CLP")


def test_the_command_before_migrating_explains_it(monkeypatch, clean_engine):
    empty = create_engine(clean_engine.url, connect_args={"options": "-c search_path=pg_catalog"})
    use_engine(monkeypatch, command, empty)
    with pytest.raises(SystemExit, match="Tenant: falta migrar la base"):
        command.main()


def test_the_seed_without_database_explains_it(monkeypatch, down):
    use_engine(monkeypatch, seed, down)
    with pytest.raises(SystemExit, match="Seed: PostgreSQL no responde"):
        seed.main()


def test_the_api_without_database_sells_nothing_and_recovers(clean_engine, down):
    """Si no se pueden leer las políticas la petición falla: nunca se vende con otras."""
    engines = [clean_engine, down]
    app = create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engines[-1]))
    client = TestClient(app, raise_server_exceptions=False)

    assert client.get("/health").status_code == 200
    assert client.post("/carts").status_code == 500

    engines.pop()  # la base vuelve
    assert client.post("/carts").status_code == 201
