"""Casos de uso del catálogo con el repositorio en memoria."""

import re

import pytest

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.catalog import (
    MAX_ATTEMPTS,
    PAUSE_STEP_SECONDS,
    NewImage,
    create_catalog_product,
    delete_catalog_product,
    get_catalog_product,
    jittered_pause,
    list_catalog_products,
    remove_catalog_attribute,
    remove_catalog_image,
    replace_catalog_attributes,
    set_catalog_image,
    update_catalog_attributes,
)
from audit_catalog.domain.catalog import ProductImage
from audit_catalog.domain.errors import (
    CatalogAttributeNotFoundError,
    CatalogProductAlreadyExistsError,
    CatalogProductNotFoundError,
    CatalogUpdateConflictError,
    InvalidCatalogProductError,
    InvalidTenantError,
)
from tests.contracts.catalog_repository_contract import CatalogRepositoryContract
from tests.unit.fakes import InMemoryCatalog

TENANT = "default"
IMAGE = NewImage("/assets/polera.webp", "Polera azul")


def exactly(error: type[Exception], message: str):
    return pytest.raises(error, match=f"^{re.escape(message)}$")


class TestInMemoryCatalog(CatalogRepositoryContract):
    @pytest.fixture
    def catalog(self):
        return InMemoryCatalog()


@pytest.fixture
def catalog() -> InMemoryCatalog:
    store = InMemoryCatalog()
    create_catalog_product(store, TENANT, "TSH-001", {"color": "azul", "talla": "M"})
    return store


def never_pause(attempt: int) -> None:
    pytest.fail(f"no debía esperar (intento {attempt})")


def stored(catalog: InMemoryCatalog, sku: str = "TSH-001") -> dict[str, object]:
    return dict(get_catalog_product(catalog, TENANT, sku).attributes)


def test_creating_normalizes_the_sku_and_validates_the_attributes():
    store = InMemoryCatalog()

    created = create_catalog_product(store, TENANT, " mug-002 ", {"capacidad_ml": 350})

    assert str(created.sku) == "MUG-002"
    assert stored(store, "MUG-002") == {"capacidad_ml": 350}


def test_creating_an_existing_product_conflicts(catalog):
    with exactly(CatalogProductAlreadyExistsError, "El producto TSH-001 ya está en el catálogo"):
        create_catalog_product(catalog, TENANT, "tsh-001", {})
    assert stored(catalog) == {"color": "azul", "talla": "M"}


@pytest.mark.parametrize(
    ("tenant", "sku", "error", "message"),
    [
        ("Mala", "TSH-001", InvalidTenantError, "Tenant inválido: 'Mala'"),
        (TENANT, "x", InvalidCatalogProductError, "SKU inválido: 'x'"),
    ],
)
def test_an_invalid_tenant_or_sku_is_rejected(tenant, sku, error, message):
    with exactly(error, message):
        create_catalog_product(InMemoryCatalog(), tenant, sku, {})


def test_getting_an_absent_product():
    with exactly(CatalogProductNotFoundError, "El producto ABC-1 no está en el catálogo"):
        get_catalog_product(InMemoryCatalog(), TENANT, "abc-1")


def test_listing_by_pages(catalog):
    create_catalog_product(catalog, TENANT, "BAG-005", {})
    create_catalog_product(catalog, TENANT, "CAP-004", {})

    first = list_catalog_products(catalog, TENANT, None, 2)
    rest = list_catalog_products(catalog, TENANT, "cap-004", 2)

    assert [str(p.sku) for p in first] == ["BAG-005", "CAP-004"]
    assert [str(p.sku) for p in rest] == ["TSH-001"]


def test_listing_after_an_invalid_sku():
    with exactly(InvalidCatalogProductError, "SKU inválido: '?'"):
        list_catalog_products(InMemoryCatalog(), TENANT, "?", 2)


def test_replacing_the_attributes(catalog):
    result = replace_catalog_attributes(catalog, TENANT, "TSH-001", {"garantia_meses": 12})

    assert dict(result.attributes) == {"garantia_meses": 12}
    assert stored(catalog) == {"garantia_meses": 12}


def test_updating_the_attributes(catalog):
    result = update_catalog_attributes(catalog, TENANT, "TSH-001", {"talla": None, "color": "rojo"})

    assert dict(result.attributes) == {"color": "rojo"}
    assert stored(catalog) == {"color": "rojo"}


def test_removing_an_attribute(catalog):
    remove_catalog_attribute(catalog, TENANT, "TSH-001", "talla")

    assert stored(catalog) == {"color": "azul"}


def test_removing_an_attribute_the_product_does_not_have(catalog):
    with exactly(CatalogAttributeNotFoundError, "El producto TSH-001 no tiene el atributo 'peso'"):
        remove_catalog_attribute(catalog, TENANT, "TSH-001", "peso")


@pytest.mark.parametrize(
    "change",
    [
        lambda store: replace_catalog_attributes(store, TENANT, "NO-EXISTE", {}),
        lambda store: update_catalog_attributes(store, TENANT, "NO-EXISTE", {}),
        lambda store: remove_catalog_attribute(store, TENANT, "NO-EXISTE", "color"),
        lambda store: delete_catalog_product(store, TENANT, "NO-EXISTE"),
    ],
)
def test_changing_an_absent_product(catalog, change):
    with exactly(CatalogProductNotFoundError, "El producto NO-EXISTE no está en el catálogo"):
        change(catalog)


def test_deleting_a_product(catalog):
    delete_catalog_product(catalog, TENANT, "tsh-001")

    with pytest.raises(CatalogProductNotFoundError):
        get_catalog_product(catalog, TENANT, "TSH-001")


def test_a_concurrent_change_is_read_again_and_kept(catalog):
    """Otro proceso guarda justo antes: se espera, se relee y el cambio se aplica sobre lo nuevo."""
    catalog.concurrent_writes = MAX_ATTEMPTS - 1
    pauses: list[int] = []

    update_catalog_attributes(catalog, TENANT, "TSH-001", {"material": "algodón"}, pauses.append)

    assert stored(catalog) == {"color": "azul", "material": "algodón", "talla": "M"}
    assert catalog.writes == 1 + MAX_ATTEMPTS
    assert pauses == list(range(1, MAX_ATTEMPTS))


def test_an_image_and_an_attribute_saved_at_the_same_time_are_both_kept(catalog):
    catalog.concurrent_writes = 1

    def another_person_saves(attempt: int) -> None:
        update_catalog_attributes(catalog, TENANT, "TSH-001", {"material": "algodón"}, never_pause)

    set_catalog_image(catalog, TENANT, "TSH-001", IMAGE, another_person_saves)

    product = get_catalog_product(catalog, TENANT, "TSH-001")
    assert dict(product.attributes) == {"color": "azul", "material": "algodón", "talla": "M"}
    assert product.image == ProductImage(IMAGE.url, IMAGE.alt)


def test_too_many_concurrent_changes_conflict_and_change_nothing(catalog):
    catalog.concurrent_writes = MAX_ATTEMPTS
    pauses: list[int] = []

    with exactly(
        CatalogUpdateConflictError,
        "El producto TSH-001 cambió 10 veces mientras se guardaba; reintentar",
    ):
        update_catalog_attributes(
            catalog, TENANT, "TSH-001", {"material": "algodón"}, pauses.append
        )

    assert stored(catalog) == {"color": "azul", "talla": "M"}
    assert pauses == list(range(1, MAX_ATTEMPTS))


@pytest.mark.parametrize(
    "change",
    [
        lambda store, pause: replace_catalog_attributes(store, TENANT, "TSH-001", {}, pause),
        lambda store, pause: remove_catalog_attribute(store, TENANT, "TSH-001", "color", pause),
        lambda store, pause: set_catalog_image(store, TENANT, "TSH-001", IMAGE, pause),
        lambda store, pause: remove_catalog_image(store, TENANT, "TSH-001", pause),
    ],
)
def test_every_change_waits_between_attempts(catalog, change):
    catalog.concurrent_writes = 1
    pauses: list[int] = []

    change(catalog, pauses.append)

    assert pauses == [1]


def test_the_pause_is_random_and_grows_with_each_attempt(monkeypatch):
    waits: list[object] = []
    monkeypatch.setattr("time.sleep", waits.append)
    monkeypatch.setattr("random.uniform", lambda low, high: (low, high))

    jittered_pause(3)

    assert waits == [(0, 3 * PAUSE_STEP_SECONDS)]
    assert PAUSE_STEP_SECONDS == 0.01


def test_an_invalid_change_is_not_retried(catalog):
    catalog.concurrent_writes = 1

    with pytest.raises(InvalidCatalogProductError):
        update_catalog_attributes(catalog, TENANT, "TSH-001", {"Color": "rojo"}, never_pause)

    assert catalog.concurrent_writes == 1


def test_an_unavailable_store_propagates():
    store = InMemoryCatalog(StoreUnavailableError("caído"))
    with pytest.raises(StoreUnavailableError):
        get_catalog_product(store, TENANT, "TSH-001")


def test_each_use_case_is_logged(json_logs, catalog):
    json_logs()
    update_catalog_attributes(catalog, TENANT, "TSH-001", {"color": "rojo"})

    assert [(line["message"], line["use_case"]) for line in json_logs()] == [
        ("use_case.invoked", "update_catalog_attributes"),
        ("use_case.succeeded", "update_catalog_attributes"),
    ]
