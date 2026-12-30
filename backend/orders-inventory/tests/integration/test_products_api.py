"""Rutas de productos sobre PostgreSQL real: la transacción de cada petición y el outbox."""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import OperationalError

from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence import unit_of_work
from orders_inventory.infrastructure.persistence.repositories import IDEMPOTENCY_KEYS
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import hold_product, wait_for_product_queue
from tests.integration.replies import IN_PROGRESS
from tests.integration.test_sql_unit_of_work import read_outbox

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}


def api(engine: Engine) -> TestClient:
    return TestClient(create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine)))


def adjust(client: TestClient, change: int, key: str = "ajuste-1") -> Any:
    url = "/products/TSH-001/stock-adjustments"
    return client.post(url, json={"change": change}, headers={"Idempotency-Key": key})


def test_the_catalog_and_stock_persist_between_requests(clean_engine):
    client = api(clean_engine)

    assert client.post("/products", json={**TSHIRT, "initial_stock": 5}).status_code == 201
    assert adjust(client, -2).status_code == 200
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
    too_many = adjust(client, -3)

    assert (duplicate.status_code, too_many.status_code) == (409, 409)
    assert client.get("/products/TSH-001").json()["on_hand"] == 2
    assert len(read_outbox(clean_engine)) == 1


REPEATED = 6
ANSWER_SECONDS = 20  # tope para no colgar la prueba; el lock_timeout corta antes


def adjusted(engine: Engine) -> list[int]:
    return [row["payload"]["change"] for row in read_outbox(engine)]


def keys(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.scalar(select(func.count()).select_from(IDEMPOTENCY_KEYS)) or 0


@pytest.fixture
def client(clean_engine: Engine) -> TestClient:
    client = api(clean_engine)
    assert client.post("/products", json={**TSHIRT, "initial_stock": 5}).status_code == 201
    return client


def test_a_repeated_adjustment_is_applied_once(clean_engine, client):
    first = adjust(client, 10)
    adjust(client, -3, "despacho")
    again = adjust(client, 10)

    assert (first.json()["on_hand"], "Idempotent-Replayed" in first.headers) == (15, False)
    assert (again.json()["on_hand"], again.headers["Idempotent-Replayed"]) == (12, "true")
    assert adjusted(clean_engine) == [5, 10, -3]
    assert keys(clean_engine) == 2


def test_a_refused_adjustment_does_not_save_the_key(clean_engine, client):
    assert adjust(client, -6).json()["error"] == "InsufficientStockError"
    assert keys(clean_engine) == 0
    adjust(client, 1, "ingreso")

    retried = adjust(client, -6)

    assert (retried.status_code, retried.json()["on_hand"]) == (200, 0)
    assert "Idempotent-Replayed" not in retried.headers


def test_the_key_the_stock_and_the_event_are_saved_together(clean_engine, client, monkeypatch):
    """Falla al guardar el evento, lo último de la transacción: no queda ni el stock ni la clave."""

    def broken(events: Sequence[object]) -> None:
        raise OperationalError("INSERT INTO outbox", {}, Exception("se cortó la conexión"))

    with monkeypatch.context() as patch:
        patch.setattr(unit_of_work, "collect_events", broken)
        assert adjust(client, 10).status_code == 500

    assert client.get("/products/TSH-001").json()["on_hand"] == 5
    assert (keys(clean_engine), adjusted(clean_engine)) == (0, [5])
    assert adjust(client, 10).json()["on_hand"] == 15


def test_simultaneous_requests_with_the_same_key_adjust_once(clean_engine, client):
    """Con la primera detenida en el producto, las repetidas reciben 409 sin esperarla."""
    with ThreadPoolExecutor(max_workers=REPEATED + 1) as executor:
        with hold_product(clean_engine, "TSH-001"):
            first = executor.submit(adjust, client, 10)
            wait_for_product_queue(clean_engine, lambda queue: queue.total() == 1)
            repeated = [executor.submit(adjust, client, 10) for _ in range(REPEATED)]
            refused = [each.result(timeout=ANSWER_SECONDS) for each in repeated]
            assert not first.done()
        applied = first.result(timeout=ANSWER_SECONDS)
    again = adjust(client, 10)

    for response in refused:
        assert (response.status_code, response.json()["error"]) == (409, IN_PROGRESS)
        assert response.headers["Retry-After"] == "1"
    assert (applied.status_code, applied.json()["on_hand"]) == (200, 15)
    assert (again.json()["on_hand"], again.headers["Idempotent-Replayed"]) == (15, "true")
    assert adjusted(clean_engine) == [5, 10]


def test_simultaneous_adjustments_with_two_keys_are_both_applied(clean_engine, client):
    with ThreadPoolExecutor(max_workers=2) as executor:
        with hold_product(clean_engine, "TSH-001"):
            both = [executor.submit(adjust, client, 10, key) for key in ("uno", "dos")]
            wait_for_product_queue(clean_engine, lambda queue: queue.total() == 2)
        responses = [each.result(timeout=ANSWER_SECONDS) for each in both]

    assert sorted(response.json()["on_hand"] for response in responses) == [15, 25]
    assert adjusted(clean_engine) == [5, 10, 10]
