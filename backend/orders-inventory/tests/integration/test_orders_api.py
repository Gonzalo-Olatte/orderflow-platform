"""Rutas de órdenes sobre PostgreSQL real: sin sobreventa ni órdenes duplicadas por HTTP."""

import threading
import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.test_sql_unit_of_work import read_outbox

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
ONE_SHIRT = {"items": [{"sku": "TSH-001", "quantity": 1}]}


def api(engine: Engine) -> TestClient:
    return TestClient(
        create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine), policy=OrderPolicy())
    )


def with_stock(engine: Engine, units: int) -> TestClient:
    client = api(engine)
    assert client.post("/products", json={**TSHIRT, "initial_stock": units}).status_code == 201
    return client


def post_together(client: TestClient, keys: list[str]) -> list[Any]:
    """Una petición por clave, todas a la vez, contra la misma aplicación (un proceso)."""
    start = threading.Barrier(len(keys))
    responses: list[Any] = [None] * len(keys)

    def post(index: int, key: str) -> None:
        start.wait(timeout=5)
        responses[index] = client.post("/orders", json=ONE_SHIRT, headers={"Idempotency-Key": key})

    threads = [threading.Thread(target=post, args=pair) for pair in enumerate(keys)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(response is not None for response in responses)
    return [response for response in responses if response is not None]


def test_create_read_and_cancel_an_order(clean_engine):
    client = with_stock(clean_engine, 5)

    created = client.post("/orders", json=ONE_SHIRT, headers={"Idempotency-Key": "k-1"}).json()
    order_id = created["order_id"]
    cancelled = client.post(f"/orders/{order_id}/cancellation", json={"reason": "CUSTOMER"})
    again = client.post(f"/orders/{order_id}/cancellation", json={"reason": "CUSTOMER"})

    assert cancelled.status_code == 200
    assert api(clean_engine).get(f"/orders/{order_id}").json()["status"] == "CANCELLED"
    assert again.status_code == 409
    assert client.get("/products/TSH-001").json()["reserved"] == 0
    assert [row["event_type"] for row in read_outbox(clean_engine)][-2:] == [
        "OrderCreated",
        "OrderCancelled",
    ]


def test_the_last_units_are_not_oversold_over_http(clean_engine):
    client = with_stock(clean_engine, 3)

    responses = post_together(client, [uuid.uuid4().hex for _ in range(8)])

    assert sorted(response.status_code for response in responses) == [201] * 3 + [409] * 5
    assert client.get("/products/TSH-001").json()["available"] == 0


def test_the_same_key_sent_at_once_creates_a_single_order(clean_engine):
    client = with_stock(clean_engine, 5)

    responses = post_together(client, ["checkout-42"] * 6)

    assert {response.status_code for response in responses} == {201}
    assert len({response.json()["order_id"] for response in responses}) == 1
    assert client.get("/products/TSH-001").json()["reserved"] == 1
