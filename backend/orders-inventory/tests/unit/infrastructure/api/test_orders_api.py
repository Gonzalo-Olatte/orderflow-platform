"""Rutas de órdenes sobre la unidad de trabajo en memoria."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from orders_inventory.domain.order import OrderId
from tests.unit.domain.helpers import new_order

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
ONE_SHIRT = {"items": [{"sku": "TSH-001", "quantity": 1}]}
TWO_SHIRTS = {"items": [{"sku": "TSH-001", "quantity": 2}]}


@pytest.fixture(autouse=True)
def tshirts_in_stock(client: TestClient) -> None:
    assert client.post("/products", json={**TSHIRT, "initial_stock": 5}).status_code == 201


def stock(client: TestClient) -> tuple[int, int]:
    product = client.get("/products/TSH-001").json()
    return product["on_hand"], product["reserved"]


def placed(client: TestClient, body: dict[str, Any] = TWO_SHIRTS) -> dict[str, Any]:
    response = client.post("/orders", json=body, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert response.status_code == 201, response.text
    order: dict[str, Any] = response.json()
    return order


def test_an_order_is_created_reserving_its_stock(client):
    order = placed(client)

    assert order["status"] == "PENDING_PAYMENT"
    assert order["lines"] == [
        {"sku": "TSH-001", "quantity": 2, "unit_price": "9990", "subtotal": "19980"}
    ]
    assert (order["total"], order["currency"]) == ("19980", "CLP")
    assert datetime.fromisoformat(order["pay_until"]).utcoffset() == timedelta(0)
    assert stock(client) == (5, 2)


def test_an_order_is_read_by_its_id(client):
    order = placed(client)

    assert client.get(f"/orders/{order['order_id']}").json() == order


def test_the_list_has_each_order_as_it_is_read_by_its_id(client):
    order = placed(client)
    assert datetime.fromisoformat(order["created_at"]) + timedelta(minutes=20) == (
        datetime.fromisoformat(order["pay_until"])
    )

    page = client.get("/orders").json()

    [listed] = page["orders"]
    read = client.get(f"/orders/{order['order_id']}").json()
    assert set(listed) == set(read) >= {"cancel_reason", "courier", "retract_until", "seconds_left"}
    del listed["seconds_left"], read["seconds_left"]  # cada respuesta lo calcula al salir
    assert (listed, page["next_after"]) == (read, None)


def test_orders_are_listed_by_pages_and_statuses(client):
    ids = {placed(client, ONE_SHIRT)["order_id"] for _ in range(3)}
    gone = ids.pop()
    client.post(f"/orders/{gone}/cancellation", json={"reason": "STORE"})

    def listed(**params: Any) -> tuple[set[str], str | None]:
        page = client.get("/orders", params=params).json()
        return {order["order_id"] for order in page["orders"]}, page["next_after"]

    first, after = listed(status="PENDING_PAYMENT", limit=1)
    second, end = listed(status="PENDING_PAYMENT", limit=1, after=after)
    assert (first | second, end) == (ids, None)
    assert listed(status=["CANCELLED", "RETURNED"]) == ({gone}, None)
    assert listed(status=["CANCELLED", "PENDING_PAYMENT"]) == (ids | {gone}, None)
    assert listed(status="DELIVERED") == (set(), None)


def test_a_page_has_twenty_orders_by_default_and_a_hundred_at_most(client, store):
    for _ in range(101):
        order = new_order(order_id=OrderId.new())
        store.orders[order.id] = order

    assert len(client.get("/orders").json()["orders"]) == 20
    assert len(client.get("/orders", params={"limit": 100}).json()["orders"]) == 100
    for limit in (0, 101):
        assert client.get("/orders", params={"limit": limit}).status_code == 422


def test_an_unknown_status_is_refused(client):
    response = client.get("/orders", params={"status": ["DELIVERED", "PERDIDA"]})

    assert response.status_code == 422
    assert response.json()["error"] == "InvalidRequestError"


@pytest.mark.parametrize(
    "headers", [{}, {"Idempotency-Key": ""}, {"Idempotency-Key": "con espacio"}]
)
def test_without_a_valid_idempotency_key_it_is_400_and_nothing_is_reserved(client, store, headers):
    response = client.post("/orders", json=TWO_SHIRTS, headers=headers)

    assert response.status_code == 400
    assert response.json()["error"] == "InvalidIdempotencyKeyError"
    assert (store.orders, stock(client)) == ({}, (5, 0))


def test_repeating_the_request_returns_the_same_order(client, store):
    headers = {"Idempotency-Key": "checkout-42"}

    first = client.post("/orders", json=TWO_SHIRTS, headers=headers)
    second = client.post("/orders", json=TWO_SHIRTS, headers=headers)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()
    assert ("Idempotent-Replayed" in first.headers, second.headers["Idempotent-Replayed"]) == (
        False,
        "true",
    )
    assert len(store.orders) == 1
    assert stock(client) == (5, 2)


def test_the_same_key_with_another_body_is_422(client, store):
    headers = {"Idempotency-Key": "checkout-42"}
    client.post("/orders", json=TWO_SHIRTS, headers=headers)

    response = client.post(
        "/orders", json={"items": [{"sku": "TSH-001", "quantity": 1}]}, headers=headers
    )

    assert response.status_code == 422
    assert response.json() == {
        "error": "IdempotencyKeyReusedError",
        "detail": "La clave de idempotencia checkout-42 ya se usó con otros datos",
    }
    assert len(store.orders) == 1


def test_a_key_in_progress_is_409_with_retry_after(client, store):
    store.keys_in_progress.add("checkout-42")

    response = client.post("/orders", json=TWO_SHIRTS, headers={"Idempotency-Key": "checkout-42"})

    assert (response.status_code, response.headers["Retry-After"]) == (409, "1")
    assert response.json()["error"] == "IdempotencyKeyInProgressError"
    assert (store.orders, stock(client)) == ({}, (5, 0))


def test_insufficient_stock_is_409_without_changes(client, store):
    response = client.post(
        "/orders",
        json={"items": [{"sku": "TSH-001", "quantity": 6}]},
        headers={"Idempotency-Key": "k-1"},
    )

    assert response.status_code == 409
    assert response.json()["error"] == "InsufficientStockError"
    assert "Retry-After" not in response.headers
    assert (store.orders, store.idempotency_keys, stock(client)) == ({}, {}, (5, 0))


def test_an_unknown_product_is_404(client):
    response = client.post(
        "/orders",
        json={"items": [{"sku": "NOPE-404", "quantity": 1}]},
        headers={"Idempotency-Key": "k-1"},
    )
    assert (response.status_code, response.json()["error"]) == (404, "ProductNotFoundError")


def test_an_order_without_lines_is_422(client):
    response = client.post("/orders", json={"items": []}, headers={"Idempotency-Key": "k-1"})
    assert (response.status_code, response.json()["error"]) == (422, "InvalidOrderError")


def test_cancelling_releases_the_stock(client):
    order = placed(client)

    response = client.post(f"/orders/{order['order_id']}/cancellation", json={"reason": "CUSTOMER"})

    assert response.status_code == 200
    assert response.json()["status"] == "CANCELLED"
    assert stock(client) == (5, 0)


def test_cancelling_twice_is_409_without_changes(client, store):
    order = placed(client)
    path = f"/orders/{order['order_id']}/cancellation"
    client.post(path, json={"reason": "STORE"})

    response = client.post(path, json={"reason": "STORE"})

    assert response.status_code == 409
    assert response.json()["error"] == "InvalidOrderTransitionError"
    assert stock(client) == (5, 0)
    assert [row["event_type"] for row in store.outbox].count("OrderCancelled") == 1


@pytest.mark.parametrize(
    ("order_id", "status", "error"),
    [
        (str(uuid.uuid4()), 404, "OrderNotFoundError"),
        ("no-es-un-uuid", 422, "InvalidOrderError"),
    ],
)
def test_a_missing_or_malformed_order_id(client, order_id, status, error):
    for response in (
        client.get(f"/orders/{order_id}"),
        client.post(f"/orders/{order_id}/cancellation", json={"reason": "CUSTOMER"}),
    ):
        assert (response.status_code, response.json()["error"]) == (status, error)


def test_an_unknown_cancel_reason_is_422(client):
    order = placed(client)

    response = client.post(f"/orders/{order['order_id']}/cancellation", json={"reason": "EXPIRED"})

    assert (response.status_code, response.json()["error"]) == (422, "InvalidOrderError")
    assert stock(client) == (5, 2)


def test_openapi_documents_the_order_routes(client):
    spec = client.get("/openapi.json").json()

    create = spec["paths"]["/orders"]["post"]
    assert set(create["responses"]) == {"201", "400", "404", "409", "413", "422", "503"}
    assert "Idempotent-Replayed" in create["responses"]["201"]["headers"]
    checkout = spec["paths"]["/carts/{cart_id}/checkout"]["post"]
    for operation in (create, checkout):
        conflict = operation["responses"]["409"]
        assert "IdempotencyKeyInProgressError" in conflict["description"]
        assert conflict["headers"]["Retry-After"]["schema"] == {"type": "integer", "minimum": 1}
        header = next(p for p in operation["parameters"] if p["in"] == "header")
        assert header["name"] == "Idempotency-Key"
        assert header["required"] is True
        assert header["schema"]["type"] == "string"
        assert header["schema"]["examples"]
        assert "anyOf" not in header["schema"]
    assert set(spec["paths"]["/orders/{order_id}/cancellation"]["post"]["responses"]) == {
        "200",
        "400",
        "404",
        "409",
        "413",
        "422",
    }
