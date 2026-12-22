"""Contrato del repositorio de marcas, compartido por el doble en memoria y MongoDB.

Cada clase que lo hereda entrega en ``brands`` un repositorio vacío que implementa
``BrandRepository``.
"""

from typing import Any

import pytest

from audit_catalog.domain.brand import Brand
from audit_catalog.domain.tenant import TenantId

TENANT = TenantId("default")
OTHER_TENANT = TenantId("tienda-andes")
RAW = {
    "display_name": "Tienda Andes",
    "colors": {"primary": "#7A1F3D", "accent": "#C2410C"},
    "icons": {"logo": "https://cdn.example.com/logo.svg"},
    "images": {"empty_cart": "/assets/vacio.svg"},
    "radius": "large",
}


class BrandRepositoryContract:
    @pytest.fixture
    def brands(self) -> Any:
        raise NotImplementedError

    def test_a_tenant_without_a_brand_has_none(self, brands):
        assert brands.get(TENANT) is None

    def test_a_brand_is_read_back_with_only_its_own_tokens(self, brands):
        brand = Brand.create(OTHER_TENANT, RAW)
        brands.save(brand)

        stored = brands.get(OTHER_TENANT)

        assert (stored.tenant, dict(stored.own)) == (OTHER_TENANT, dict(brand.own))
        assert stored.tokens == brand.tokens

    def test_saving_again_replaces_the_whole_brand(self, brands):
        brands.save(Brand.create(TENANT, RAW))
        brands.save(Brand.create(TENANT, {"scheme": "dark"}))

        assert dict(brands.get(TENANT).own) == {"scheme": "dark"}

    def test_an_empty_brand_is_stored(self, brands):
        brands.save(Brand.create(TENANT, {}))

        assert dict(brands.get(TENANT).own) == {}

    def test_each_tenant_has_its_own_brand(self, brands):
        brands.save(Brand.create(TENANT, {"display_name": "Una"}))
        brands.save(Brand.create(OTHER_TENANT, {"display_name": "Otra"}))

        assert brands.get(TENANT).own["display_name"] == "Una"
        assert brands.get(OTHER_TENANT).own["display_name"] == "Otra"
