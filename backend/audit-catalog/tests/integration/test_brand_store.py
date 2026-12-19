"""Las marcas contra MongoDB real."""

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.database import Database

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.brand import Brand
from audit_catalog.domain.tenant import TenantId
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.persistence.brand_store import BRANDS, MongoBrandRepository
from audit_catalog.infrastructure.persistence.event_store import create_client
from tests.contracts.brand_repository_contract import RAW, TENANT, BrandRepositoryContract
from tests.integration.conftest import mongo_test_settings
from tests.unit.fakes import InMemoryCatalog, InMemoryEventStore, idle_feed

type Db = Database[dict[str, Any]]


class TestMongoBrands(BrandRepositoryContract):
    @pytest.fixture
    def brands(self, mongo_client: MongoClient[dict[str, Any]], test_db: Db) -> Any:
        return MongoBrandRepository(mongo_client, test_db.name)


@pytest.fixture
def brands(mongo_client: MongoClient[dict[str, Any]], test_db: Db) -> MongoBrandRepository:
    return MongoBrandRepository(mongo_client, test_db.name)


def test_the_document_groups_the_tokens_like_the_contract(brands, test_db):
    brands.save(Brand.create(TenantId("tienda-andes"), RAW))

    assert list(test_db[BRANDS].find()) == [{"_id": "tienda-andes", "tokens": RAW}]


def test_the_api_answers_a_brand_saved_under_older_rules(brands, test_db):
    """Sin contraste y con opciones y tokens retirados: el panel igual recibe su marca."""
    tokens = {
        "colors": {"text": "#FFFFFF", "primary": None, "retirado": "#000000"},
        "icons": {"set": "filled"},
        "radius": "huge",
        "antiguo": "x",
    }
    test_db[BRANDS].insert_one({"_id": "default", "tokens": tokens})
    app = create_app({}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=brands)

    response = TestClient(app).get("/tenants/default/brand")

    assert response.status_code == 200
    body = response.json()
    assert (body["colors"]["text"], body["colors"]["primary"]) == ("#FFFFFF", "#1F3A5F")
    assert (body["icons"]["set"], body["radius"]) == ("outlined", "medium")


def test_simultaneous_first_saves_leave_one_whole_brand(brands, test_db):
    """Ocho escritores crean a la vez la marca de un tenant: queda una, completa y sin errores."""
    start = threading.Barrier(8)
    errors: list[BaseException] = []

    def write(index: int) -> None:
        raw = {"display_name": f"Tienda {index}", "images": {"error": f"/assets/{index}.svg"}}
        try:
            start.wait()
            brands.save(Brand.create(TENANT, raw))
        except BaseException as error:
            errors.append(error)

    writers = [threading.Thread(target=write, args=(index,)) for index in range(8)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()

    assert errors == []
    assert test_db[BRANDS].count_documents({}) == 1
    own = brands.get(TENANT).own
    winner = own["display_name"].removeprefix("Tienda ")
    assert own["images.error"] == f"/assets/{winner}.svg"


@pytest.mark.parametrize(
    "operation",
    [lambda brands: brands.get(TENANT), lambda brands: brands.save(Brand.create(TENANT, {}))],
)
def test_every_operation_reports_an_unavailable_store(operation):
    with (
        create_client(mongo_test_settings(port=1), timeout=0.5) as client,
        pytest.raises(StoreUnavailableError, match=r"^MongoDB no "),
    ):
        operation(MongoBrandRepository(client, "x"))
