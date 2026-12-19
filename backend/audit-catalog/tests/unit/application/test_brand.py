"""Casos de uso de la marca con el repositorio en memoria."""

import pytest

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.brand import get_brand, save_brand
from audit_catalog.domain.brand import DEFAULT_TOKENS
from audit_catalog.domain.errors import InvalidBrandError, InvalidTenantError
from tests.contracts.brand_repository_contract import BrandRepositoryContract
from tests.unit.fakes import InMemoryBrands


class TestInMemoryBrands(BrandRepositoryContract):
    @pytest.fixture
    def brands(self):
        return InMemoryBrands()


def test_a_tenant_without_a_brand_gets_the_default_one():
    brand = get_brand(InMemoryBrands(), "tienda-andes")

    assert (str(brand.tenant), dict(brand.own)) == ("tienda-andes", {})
    assert brand.tokens == DEFAULT_TOKENS


def test_saving_and_reading():
    brands = InMemoryBrands()

    saved = save_brand(brands, "tienda-andes", {"display_name": "Tienda Andes"})

    assert get_brand(brands, "tienda-andes") == saved
    assert get_brand(brands, "default").tokens["display_name"] == "OrderFlow"


def test_saving_an_empty_brand_returns_to_the_default_one():
    brands = InMemoryBrands()
    save_brand(brands, "default", {"radius": "none"})

    save_brand(brands, "default", {})

    assert get_brand(brands, "default").tokens == DEFAULT_TOKENS


def test_an_invalid_brand_changes_nothing():
    brands = InMemoryBrands()
    save_brand(brands, "default", {"radius": "none"})

    with pytest.raises(InvalidBrandError):
        save_brand(brands, "default", {"radius": "enorme"})

    assert brands.brands == {"default": {"radius": "none"}}


@pytest.mark.parametrize(
    "use_case", [get_brand, lambda brands, tenant: save_brand(brands, tenant, {})]
)
def test_an_invalid_tenant_is_rejected(use_case):
    with pytest.raises(InvalidTenantError, match=r"^Tenant inválido: 'Mala'$"):
        use_case(InMemoryBrands(), "Mala")


def test_an_unavailable_store_is_not_confused_with_a_missing_brand():
    with pytest.raises(StoreUnavailableError):
        get_brand(InMemoryBrands(StoreUnavailableError("caído")), "default")


def test_each_use_case_is_logged(json_logs):
    brands = InMemoryBrands()
    save_brand(brands, "default", {})
    get_brand(brands, "default")

    assert [(line["message"], line["use_case"]) for line in json_logs()] == [
        ("use_case.invoked", "save_brand"),
        ("use_case.succeeded", "save_brand"),
        ("use_case.invoked", "get_brand"),
        ("use_case.succeeded", "get_brand"),
    ]
