"""Contrato del repositorio del catálogo, compartido por el doble en memoria y MongoDB.

Cada clase que lo hereda entrega en ``catalog`` un repositorio vacío que implementa
``CatalogRepository``.
"""

from typing import Any

import pytest

from audit_catalog.domain.catalog import CatalogProduct, ProductImage, Sku
from audit_catalog.domain.tenant import TenantId

TENANT = TenantId("default")
OTHER_TENANT = TenantId("otra-tienda")
SKU = Sku("TSH-001")
# Valores que se parecen pero son de tipos distintos: cada uno debe volver con el suyo.
ATTRIBUTES = {
    "booleano": True,
    "entero": 1,
    "decimal": 1.0,
    "texto": "1",
    "talla": ["S", "M"],
    "grande": 2**53 - 1,
    "negativo": -2.5,
}

IMAGE = ProductImage("/assets/products/jacket.webp", "Chaqueta azul y naranja")


def new(tenant: TenantId = TENANT, sku: Sku = SKU, **attributes: object) -> CatalogProduct:
    return CatalogProduct(tenant, sku, attributes)


def typed(attributes: Any) -> dict[str, tuple[type, object]]:
    return {name: (type(value), value) for name, value in attributes.items()}


class CatalogRepositoryContract:
    @pytest.fixture
    def catalog(self) -> Any:
        raise NotImplementedError

    def test_an_absent_product_is_none(self, catalog):
        assert catalog.get(TENANT, SKU) is None

    def test_a_product_is_read_back_with_the_same_types(self, catalog):
        assert catalog.add(CatalogProduct(TENANT, SKU, ATTRIBUTES)) is True

        stored = catalog.get(TENANT, SKU)

        assert (stored.tenant, stored.sku) == (TENANT, SKU)
        assert isinstance(stored.revision, str)
        assert typed(stored.attributes) == typed(CatalogProduct(TENANT, SKU, ATTRIBUTES).attributes)
        assert stored.attributes["talla"] == ("S", "M")

    def test_the_same_sku_cannot_be_added_twice_to_a_tenant(self, catalog):
        catalog.add(new(color="azul"))

        assert catalog.add(new(color="rojo")) is False
        assert dict(catalog.get(TENANT, SKU).attributes) == {"color": "azul"}

    def test_each_tenant_has_its_own_catalog(self, catalog):
        assert catalog.add(new(color="azul")) is True
        assert catalog.add(new(OTHER_TENANT, color="rojo")) is True

        assert dict(catalog.get(TENANT, SKU).attributes) == {"color": "azul"}
        assert dict(catalog.get(OTHER_TENANT, SKU).attributes) == {"color": "rojo"}
        assert catalog.remove(OTHER_TENANT, SKU) is True
        assert catalog.get(TENANT, SKU) is not None

    def test_an_update_saves_the_attributes_and_renews_the_revision(self, catalog):
        catalog.add(new(color="azul"))
        product = catalog.get(TENANT, SKU)
        product.update_attributes({"talla": "M"})

        assert catalog.update(product) is True

        stored = catalog.get(TENANT, SKU)
        assert dict(stored.attributes) == {"color": "azul", "talla": "M"}
        assert isinstance(stored.revision, str)
        assert stored.revision != product.revision

    def test_the_image_is_read_back_on_its_own_and_in_the_page(self, catalog):
        catalog.add(CatalogProduct(TENANT, SKU, {"color": "azul"}, image=IMAGE))
        catalog.add(new(sku=Sku("TSH-002")))

        assert catalog.get(TENANT, SKU).image == IMAGE
        assert [product.image for product in catalog.page(TENANT, None, 10)] == [IMAGE, None]

    def test_an_update_saves_the_image_and_can_remove_it(self, catalog):
        catalog.add(new(color="azul"))
        for image in (IMAGE, None):
            product = catalog.get(TENANT, SKU)
            product.change_image(image)
            assert catalog.update(product) is True
            stored = catalog.get(TENANT, SKU)
            assert (stored.image, dict(stored.attributes)) == (image, {"color": "azul"})

    def test_an_update_over_a_newer_revision_changes_nothing(self, catalog):
        catalog.add(new(color="azul"))
        first, second = catalog.get(TENANT, SKU), catalog.get(TENANT, SKU)
        first.update_attributes({"color": "rojo"})
        second.update_attributes({"talla": "M"})

        assert catalog.update(first) is True
        assert catalog.update(second) is False

        assert dict(catalog.get(TENANT, SKU).attributes) == {"color": "rojo"}

    def test_an_update_of_a_removed_product_changes_nothing(self, catalog):
        catalog.add(new(color="azul"))
        product = catalog.get(TENANT, SKU)
        catalog.remove(TENANT, SKU)

        assert catalog.update(product) is False
        assert catalog.get(TENANT, SKU) is None

    def test_an_update_never_overwrites_a_product_created_again(self, catalog):
        """Se lee, se borra y se crea de nuevo: el cambio de lo leído no pisa al producto nuevo."""
        catalog.add(new(color="azul"))
        stale = catalog.get(TENANT, SKU)
        catalog.remove(TENANT, SKU)
        catalog.add(new(talla="M"))
        stale.update_attributes({"color": "rojo"})

        assert catalog.update(stale) is False
        assert dict(catalog.get(TENANT, SKU).attributes) == {"talla": "M"}

    def test_removing(self, catalog):
        catalog.add(new())

        assert catalog.remove(TENANT, SKU) is True
        assert catalog.get(TENANT, SKU) is None
        assert catalog.remove(TENANT, SKU) is False

    def test_a_page_lists_the_products_of_the_tenant_by_sku(self, catalog):
        for sku in ["CAP-004", "BAG-005", "TSH-001", "MUG-002"]:
            catalog.add(new(sku=Sku(sku), color=sku.lower()))

        page = catalog.page(TENANT, None, 10)

        assert [str(p.sku) for p in page] == ["BAG-005", "CAP-004", "MUG-002", "TSH-001"]
        assert page[0].attributes["color"] == "bag-005"
        assert all(isinstance(p.revision, str) for p in page)

    def test_pages_continue_after_the_last_sku(self, catalog):
        for sku in ["AAA", "BBB", "CCC", "DDD", "EEE"]:
            catalog.add(new(sku=Sku(sku)))

        first = catalog.page(TENANT, None, 2)
        second = catalog.page(TENANT, first[-1].sku, 2)
        last = catalog.page(TENANT, second[-1].sku, 2)

        assert [[str(p.sku) for p in page] for page in (first, second, last)] == [
            ["AAA", "BBB"],
            ["CCC", "DDD"],
            ["EEE"],
        ]
        assert catalog.page(TENANT, Sku("EEE"), 2) == []
        assert [str(p.sku) for p in catalog.page(TENANT, Sku("BB0"), 1)] == ["BBB"]

    def test_a_page_never_mixes_tenants_with_similar_names(self, catalog):
        for tenant in ["t", "t-b", "t0", "tb", "a", "u"]:
            catalog.add(new(TenantId(tenant), Sku(f"SKU-{tenant.upper()}")))

        assert [str(p.sku) for p in catalog.page(TenantId("t"), None, 10)] == ["SKU-T"]
        assert [str(p.tenant) for p in catalog.page(TenantId("t-b"), None, 10)] == ["t-b"]
        assert catalog.page(TenantId("vacio"), None, 10) == []
