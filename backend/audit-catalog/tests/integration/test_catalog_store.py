"""El catálogo contra MongoDB real."""

import re
import threading
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.database import Database

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.catalog import (
    create_catalog_product,
    get_catalog_product,
    update_catalog_attributes,
)
from audit_catalog.domain.catalog import CatalogProduct, ProductImage, Sku
from audit_catalog.domain.tenant import TenantId
from audit_catalog.infrastructure.persistence.catalog_store import CATALOG, MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import create_client
from tests.contracts.catalog_repository_contract import CatalogRepositoryContract
from tests.integration.conftest import mongo_test_settings

type Db = Database[dict[str, Any]]


class TestMongoCatalog(CatalogRepositoryContract):
    @pytest.fixture
    def catalog(self, mongo_client: MongoClient[dict[str, Any]], test_db: Db) -> Any:
        return MongoCatalogRepository(mongo_client, test_db.name)


@pytest.fixture
def catalog(mongo_client: MongoClient[dict[str, Any]], test_db: Db) -> MongoCatalogRepository:
    return MongoCatalogRepository(mongo_client, test_db.name)


def test_the_document_keeps_the_attributes_without_a_schema(catalog, test_db):
    catalog.add(
        CatalogProduct(
            TenantId("default"),
            Sku("TSH-001"),
            {"talla": ["S"], "garantia_meses": 12},
            image=ProductImage("/polera.webp", "Polera azul"),
        )
    )

    document = test_db[CATALOG].find_one()
    assert document == {
        "_id": "default/TSH-001",
        "tenant_id": "default",
        "sku": "TSH-001",
        "revision": document["revision"],
        "attributes": {"garantia_meses": 12, "talla": ["S"]},
        "image": {"url": "/polera.webp", "alt": "Polera azul"},
    }
    assert re.fullmatch(r"[0-9a-f]{32}", document["revision"])


def test_a_document_from_before_the_images_is_read_without_one(catalog, test_db):
    test_db[CATALOG].insert_one(
        {
            "_id": "default/TSH-001",
            "tenant_id": "default",
            "sku": "TSH-001",
            "revision": "r1",
            "attributes": {"color": "azul"},
        }
    )

    product = catalog.get(TenantId("default"), Sku("TSH-001"))

    assert (product.image, dict(product.attributes)) == (None, {"color": "azul"})
    product.change_image(ProductImage("/polera.webp", "Polera azul"))
    assert catalog.update(product) is True


def test_uniqueness_needs_no_index_besides_the_id(catalog, test_db):
    """En una base recién creada el SKU ya es único: la API no tiene que preparar nada."""
    product = CatalogProduct(TenantId("default"), Sku("TSH-001"))

    assert catalog.add(product) is True
    assert catalog.add(product) is False
    assert list(test_db[CATALOG].index_information()) == ["_id_"]


def test_a_page_is_read_through_the_id_index(catalog, test_db):
    for sku in ["AAA", "BBB"]:
        catalog.add(CatalogProduct(TenantId("default"), Sku(sku)))

    plan = (
        test_db[CATALOG]
        .find({"_id": {"$gt": "default/", "$lt": "default0"}})
        .sort("_id", 1)
        .explain()["queryPlanner"]["winningPlan"]
    )

    assert "'indexName': '_id_'" in str(plan)
    assert "SORT" not in str(plan).replace("'sortPattern'", "")


def test_two_simultaneous_writers_do_not_overwrite_each_other(catalog):
    """Dos procesos cambian atributos distintos del mismo producto a la vez: no se pierde nada."""
    create_catalog_product(catalog, "default", "TSH-001", {})
    start = threading.Barrier(2)
    errors: list[BaseException] = []

    def write(prefix: str) -> None:
        try:
            start.wait()
            for index in range(10):
                update_catalog_attributes(
                    catalog, "default", "TSH-001", {f"{prefix}{index}": index}
                )
        except BaseException as error:
            errors.append(error)

    writers = [threading.Thread(target=write, args=(prefix,)) for prefix in ("a", "b")]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()

    assert errors == []
    product = get_catalog_product(catalog, "default", "TSH-001")
    assert sorted(product.attributes) == sorted(
        f"{prefix}{index}" for prefix in ("a", "b") for index in range(10)
    )
    assert product.revision is not None


@pytest.mark.parametrize(
    "operation",
    [
        lambda catalog: catalog.get(TenantId("default"), Sku("TSH-001")),
        lambda catalog: catalog.add(CatalogProduct(TenantId("default"), Sku("TSH-001"))),
        lambda catalog: catalog.update(CatalogProduct(TenantId("default"), Sku("TSH-001"))),
        lambda catalog: catalog.remove(TenantId("default"), Sku("TSH-001")),
        lambda catalog: catalog.page(TenantId("default"), None, 10),
    ],
)
def test_every_operation_reports_an_unavailable_store(operation):
    """Nadie escucha en el puerto: cada operación lanza ``StoreUnavailableError`` a tiempo."""
    with (
        create_client(mongo_test_settings(port=1), timeout=0.5) as client,
        pytest.raises(StoreUnavailableError, match=r"^MongoDB no "),
    ):
        operation(MongoCatalogRepository(client, "x"))
