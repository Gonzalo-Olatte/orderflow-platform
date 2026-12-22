"""Casos de uso del tenant sobre la unidad de trabajo en memoria."""

import pytest

from orders_inventory.application.use_cases.products import CreateProduct, create_product
from orders_inventory.application.use_cases.tenants import (
    change_policies,
    create_tenant,
    find_tenant,
    get_tenant,
)
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InvalidTenantError,
    TenantAlreadyExistsError,
    TenantNotFoundError,
)
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork

MUG = CreateProduct(sku="MUG-002", name="Taza", price="4990", currency="CLP")


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


@pytest.fixture
def uow(store) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


def test_a_created_tenant_can_be_read(uow):
    tenant = Tenant("USD", "tienda-b", TenantPolicies(retract_days=15))

    assert create_tenant(uow, tenant) == tenant
    assert get_tenant(uow, "tienda-b") == find_tenant(uow, "tienda-b") == tenant


def test_a_tenant_is_created_only_once(uow):
    create_tenant(uow, Tenant("CLP"))
    with pytest.raises(TenantAlreadyExistsError, match="Ya existe el tenant default"):
        create_tenant(uow, Tenant("USD"))
    assert get_tenant(uow, "default").currency == "CLP"


def test_a_tenant_created_meanwhile_by_another_process_is_not_replaced(uow, store, monkeypatch):
    store.tenants["default"] = Tenant("CLP")
    start = uow._start

    def without_seeing_it() -> None:
        start()
        uow.tenants.get = lambda tenant_id: None

    monkeypatch.setattr(uow, "_start", without_seeing_it)

    with pytest.raises(TenantAlreadyExistsError, match="Ya existe el tenant default"):
        create_tenant(uow, Tenant("USD"))
    assert store.tenants["default"].currency == "CLP"


def test_a_store_with_products_is_created_in_their_currency(uow, store):
    """Una instalación anterior a los tenants: sus productos ya fijaron la moneda."""
    create_product(uow, MUG, Tenant("CLP"))

    with pytest.raises(CurrencyMismatchError):
        create_tenant(uow, Tenant("USD"))
    assert store.tenants == {}

    create_tenant(uow, Tenant("CLP"))
    assert list(store.tenants) == ["default"]


def test_each_tenant_has_its_own_policies(uow):
    create_tenant(uow, Tenant("CLP", "tienda-a"))
    create_tenant(uow, Tenant("CLP", "tienda-b"))

    changed = change_policies(uow, "tienda-b", TenantPolicies(max_order_lines=3))

    assert changed == get_tenant(uow, "tienda-b")
    assert get_tenant(uow, "tienda-a").policies.effective_max_lines == 150
    assert get_tenant(uow, "tienda-b").policies.effective_max_lines == 3


@pytest.mark.parametrize(
    "run",
    [
        find_tenant,
        get_tenant,
        lambda uow, tenant_id: change_policies(uow, tenant_id, TenantPolicies()),
    ],
    ids=["find", "get", "change"],
)
def test_an_unknown_or_invalid_tenant_is_refused(uow, run):
    with pytest.raises(TenantNotFoundError, match="No existe el tenant tienda-x"):
        run(uow, "tienda-x")
    with pytest.raises(InvalidTenantError):
        run(uow, "\x00")
    assert uow.commits == 0
