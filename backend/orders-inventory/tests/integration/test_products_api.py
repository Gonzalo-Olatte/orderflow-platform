"""Rutas de productos sobre PostgreSQL real: la transacción de cada petición y el outbox."""

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Sku
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import wait_until_blocked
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


def test_the_first_product_in_another_currency_waits_for_the_one_in_progress(clean_engine):
    in_dollars = TestClient(
        create_app(
            unit_of_work=lambda: SqlAlchemyUnitOfWork(clean_engine),
            policy=OrderPolicy(),
            tenant=Tenant("USD"),
        )
    )
    cap = {"sku": "CAP-001", "name": "Gorro", "price": "9.99", "currency": "USD"}

    with ThreadPoolExecutor(max_workers=1) as pool:
        with SqlAlchemyUnitOfWork(clean_engine) as uow:
            assert uow.products.other_currency_in_use("CLP") is None
            uow.products.add(Product(Sku("TSH-001"), "Polera", Money.of("9990", "CLP")))
            second = pool.submit(in_dollars.post, "/products", json=cap)
            wait_until_blocked(clean_engine)
            uow.commit()
        response = second.result(timeout=5)

    assert response.status_code == 422
    assert [product["sku"] for product in in_dollars.get("/products").json()] == ["TSH-001"]
