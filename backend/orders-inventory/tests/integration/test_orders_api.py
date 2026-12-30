"""Rutas de órdenes sobre PostgreSQL real: sin sobreventa ni órdenes duplicadas por HTTP."""

import itertools
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, update

from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.replies import the_only_order
from tests.integration.test_sql_unit_of_work import read_outbox

ORDERS = metadata.tables["orders"]
TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
ONE_SHIRT = {"items": [{"sku": "TSH-001", "quantity": 1}]}


def api(engine: Engine) -> TestClient:
    return TestClient(create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine)))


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
    assert [row["event_type"] for row in read_outbox(clean_engine)][-4:] == [
        "StockReserved",
        "OrderCreated",
        "StockReleased",
        "OrderCancelled",
    ]


def test_the_last_units_are_not_oversold_over_http(clean_engine):
    client = with_stock(clean_engine, 3)

    responses = post_together(client, [uuid.uuid4().hex for _ in range(8)])

    assert sorted(response.status_code for response in responses) == [201] * 3 + [409] * 5
    assert client.get("/products/TSH-001").json()["available"] == 0


def test_the_same_key_sent_at_once_creates_a_single_order(clean_engine):
    client = with_stock(clean_engine, 5)

    order_id = the_only_order(post_together(client, ["checkout-42"] * 6))

    assert client.get(f"/orders/{order_id}").status_code == 200
    assert client.get("/products/TSH-001").json()["reserved"] == 1


def test_buying_between_two_pages_does_not_repeat_or_skip_orders(clean_engine):
    """Las fechas se fijan a un segundo de distancia: el reloj del equipo puede repetir una."""
    client = with_stock(clean_engine, 20)
    seconds = itertools.count()

    def buy() -> str:
        headers = {"Idempotency-Key": uuid.uuid4().hex}
        order_id: str = client.post("/orders", json=ONE_SHIRT, headers=headers).json()["order_id"]
        created_at = datetime(2026, 12, 30, 15, 0, next(seconds), tzinfo=UTC)
        with clean_engine.begin() as connection:
            connection.execute(
                update(ORDERS)
                .where(ORDERS.c.id == uuid.UUID(order_id))
                .values(created_at=created_at)
            )
        return order_id

    placed = [buy() for _ in range(7)]
    seen: list[dict[str, Any]] = []
    bought_meanwhile = []
    after = None
    while True:
        position = "" if after is None else f"&after={after}"
        page = client.get(f"/orders?limit=3&status=PENDING_PAYMENT&status=CANCELLED{position}")
        seen += page.json()["orders"]
        after = page.json()["next_after"]
        if after is None:
            break
        bought_meanwhile.append(buy())
        # La orden desde la que sigue la página cambia de estado.
        client.post(f"/orders/{after}/cancellation", json={"reason": "CUSTOMER"})

    assert len(bought_meanwhile) == 2
    assert [order["order_id"] for order in seen] == placed[::-1]
    newest = client.get("/orders", params={"limit": 2}).json()["orders"]
    assert [order["order_id"] for order in newest] == bought_meanwhile[::-1]
