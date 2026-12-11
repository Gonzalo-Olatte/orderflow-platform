"""Rutas de productos sobre PostgreSQL real: la transacción de cada petición y el outbox."""

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.test_sql_unit_of_work import read_outbox

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}


def api(engine: Engine) -> TestClient:
    return TestClient(
        create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine), policy=OrderPolicy())
    )


def test_the_catalog_and_stock_persist_between_requests(clean_engine):
    client = api(clean_engine)

    assert client.post("/products", json={**TSHIRT, "initial_stock": 5}).status_code == 201
    assert (
        client.post("/products/TSH-001/stock-adjustments", json={"change": -2}).status_code == 200
    )
    assert client.put("/products/TSH-001/price", json={"price": "8990"}).status_code == 200

    product = api(clean_engine).get("/products/TSH-001").json()
    assert (product["on_hand"], product["price"]) == (3, "8990")
    assert [row["event_type"] for row in read_outbox(clean_engine)] == [
        "StockAdjusted",
        "StockAdjusted",
        "ProductPriceChanged",
    ]


def test_a_rejected_request_leaves_the_database_untouched(clean_engine):
    client = api(clean_engine)
    client.post("/products", json={**TSHIRT, "initial_stock": 2})

    duplicate = client.post("/products", json=TSHIRT)
    too_many = client.post("/products/TSH-001/stock-adjustments", json={"change": -3})

    assert (duplicate.status_code, too_many.status_code) == (409, 409)
    assert client.get("/products/TSH-001").json()["on_hand"] == 2
    assert len(read_outbox(clean_engine)) == 1
