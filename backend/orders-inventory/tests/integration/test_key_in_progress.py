"""Una petición repetida mientras la primera sigue en curso: 409 inmediato, sin esperar en la base.

La prueba retiene un producto, la primera petición queda en curso esperándolo y las repetidas tienen
que responder antes de que se suelte. No mide tiempos: una repetida que esperara un bloqueo fallaría
con un 500 por el ``lock_timeout`` del motor de pruebas (``conftest.py``).
"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from tests.integration.locks import hold_product, wait_for_product_queue
from tests.integration.replies import IN_PROGRESS
from tests.integration.test_carts_api import filled_cart, order_events, reserved, shop

type Send = Callable[[str], Any]

ITEMS = {"items": [{"sku": "TSH-001", "quantity": 2}, {"sku": "MUG-002", "quantity": 1}]}
REPEATED = 8
ANSWER_SECONDS = 20  # tope para no colgar la prueba; el lock_timeout corta antes


@pytest.fixture
def client(clean_engine: Engine) -> TestClient:
    return shop(clean_engine)


def order(client: TestClient, body: dict[str, Any] = ITEMS) -> Send:
    return lambda key: client.post("/orders", json=body, headers={"Idempotency-Key": key})


def checkout(client: TestClient) -> Send:
    url = f"/carts/{filled_cart(client)}/checkout"
    return lambda key: client.post(url, headers={"Idempotency-Key": key})


def wait_for_buyers(engine: Engine, buyers: int) -> None:
    """Vuelve cuando hay exactamente ``buyers`` peticiones esperando el producto."""
    wait_for_product_queue(engine, lambda queue: queue.total() == buyers)


@pytest.mark.parametrize("route", [order, checkout])
def test_the_repeated_requests_do_not_wait_for_the_first(clean_engine, client, route):
    send = route(client)
    with ThreadPoolExecutor(max_workers=REPEATED + 1) as executor:
        with hold_product(clean_engine, "TSH-001"):
            first = executor.submit(send, "compra-1")
            wait_for_buyers(clean_engine, 1)
            repeated = [executor.submit(send, "compra-1") for _ in range(REPEATED)]
            refused = [each.result(timeout=ANSWER_SECONDS) for each in repeated]
            assert not first.done()
            wait_for_buyers(clean_engine, 1)
        created = first.result(timeout=ANSWER_SECONDS)
    again = send("compra-1")

    for response in refused:
        assert response.status_code == 409
        assert response.headers["Retry-After"] == "1"
        assert response.json() == {
            "error": IN_PROGRESS,
            "detail": "Otra petición con la clave de idempotencia compra-1 sigue en curso",
        }
    assert (created.status_code, "Idempotent-Replayed" in created.headers) == (201, False)
    assert (again.status_code, again.headers["Idempotent-Replayed"]) == (201, "true")
    assert again.json()["order_id"] == created.json()["order_id"]
    assert order_events(clean_engine) == ["OrderCreated"]
    assert reserved(client) == {"TSH-001": 2, "MUG-002": 1}


def test_other_data_is_409_while_the_first_is_in_progress_and_422_afterwards(clean_engine, client):
    other = order(client, {"items": [{"sku": "MUG-002", "quantity": 3}]})
    with ThreadPoolExecutor(max_workers=2) as executor:
        with hold_product(clean_engine, "TSH-001"):
            first = executor.submit(order(client), "compra-1")
            wait_for_buyers(clean_engine, 1)
            meanwhile = executor.submit(other, "compra-1").result(timeout=ANSWER_SECONDS)
        assert first.result(timeout=ANSWER_SECONDS).status_code == 201
    afterwards = other("compra-1")

    assert (meanwhile.status_code, meanwhile.json()["error"]) == (409, IN_PROGRESS)
    assert (afterwards.status_code, afterwards.json()["error"]) == (
        422,
        "IdempotencyKeyReusedError",
    )
    assert reserved(client) == {"TSH-001": 2, "MUG-002": 1}


def test_two_keys_with_the_same_data_are_two_purchases(clean_engine, client):
    """Desde la misma dirección y con los mismos datos: ninguna se rechaza por la otra."""
    send = order(client)
    with ThreadPoolExecutor(max_workers=2) as executor:
        with hold_product(clean_engine, "TSH-001"):
            both: list[Future[Any]] = [executor.submit(send, key) for key in ("uno", "dos")]
            wait_for_buyers(clean_engine, 2)
        responses = [each.result(timeout=ANSWER_SECONDS) for each in both]

    assert [response.status_code for response in responses] == [201, 201]
    assert len({response.json()["order_id"] for response in responses}) == 2
    assert reserved(client) == {"TSH-001": 4, "MUG-002": 2}


def test_after_a_failed_first_request_the_key_is_a_new_attempt(clean_engine, client):
    too_many = order(client, {"items": [{"sku": "TSH-001", "quantity": 11}]})
    with ThreadPoolExecutor(max_workers=2) as executor:
        with hold_product(clean_engine, "TSH-001"):
            first = executor.submit(too_many, "compra-1")
            wait_for_buyers(clean_engine, 1)
            meanwhile = executor.submit(too_many, "compra-1").result(timeout=ANSWER_SECONDS)
        failed = first.result(timeout=ANSWER_SECONDS)
    retried = order(client)("compra-1")

    assert meanwhile.json()["error"] == IN_PROGRESS
    assert (failed.status_code, failed.json()["error"]) == (409, "InsufficientStockError")
    assert "Retry-After" not in failed.headers
    assert (retried.status_code, "Idempotent-Replayed" in retried.headers) == (201, False)
