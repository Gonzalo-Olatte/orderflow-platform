"""Rutas del carrito sobre la unidad de trabajo en memoria."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from orders_inventory.domain.cart import CartId
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api.app import create_app
from tests.unit.application.fakes import InMemoryUnitOfWork

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
MUG = {"sku": "MUG-002", "name": "Taza", "price": "4990", "currency": "CLP"}


@pytest.fixture(autouse=True)
def catalog(client: TestClient) -> None:
    for product, units in ((TSHIRT, 5), (MUG, 2)):
        assert client.post("/products", json={**product, "initial_stock": units}).status_code == 201


def new_cart(client: TestClient) -> str:
    response = client.post("/carts")
    assert response.status_code == 201, response.text
    cart_id: str = response.json()["cart_id"]
    return cart_id


def filled(client: TestClient) -> str:
    cart_id = new_cart(client)
    for sku, quantity in (("TSH-001", 2), ("MUG-002", 1)):
        response = client.post(f"/carts/{cart_id}/items", json={"sku": sku, "quantity": quantity})
        assert response.status_code == 200, response.text
    return cart_id


def checkout(client: TestClient, cart_id: str, key: str | None = "compra-1") -> Any:
    headers = {} if key is None else {"Idempotency-Key": key}
    return client.post(f"/carts/{cart_id}/checkout", headers=headers)


def test_a_new_cart_is_empty(client):
    response = client.post("/carts")

    body = response.json()
    assert response.status_code == 201
    assert (body["status"], body["items"], body["total"], body["order_id"]) == (
        "ACTIVE",
        [],
        None,
        None,
    )
    assert body["price_changes"] is False


def test_build_the_cart_and_read_it(client):
    cart_id = filled(client)

    body = client.get(f"/carts/{cart_id}").json()

    assert body["items"][0] == {
        "sku": "TSH-001",
        "name": "Polera",
        "quantity": 2,
        "unit_price": "9990",
        "currency": "CLP",
        "current_price": "9990",
        "current_currency": "CLP",
        "price_change": None,
        "subtotal": "19980",
    }
    assert (body["total"], body["currency"]) == ("24970", "CLP")


def test_change_quantity_and_remove(client):
    cart_id = filled(client)

    changed = client.put(f"/carts/{cart_id}/items/MUG-002", json={"quantity": 2})
    removed = client.delete(f"/carts/{cart_id}/items/TSH-001")

    assert changed.status_code == 200
    assert [(i["sku"], i["quantity"]) for i in changed.json()["items"]] == [
        ("TSH-001", 2),
        ("MUG-002", 2),
    ]
    assert [i["sku"] for i in removed.json()["items"]] == ["MUG-002"]


def test_a_price_change_is_shown_and_can_be_accepted(client):
    cart_id = filled(client)
    assert client.put("/products/TSH-001/price", json={"price": "10990"}).status_code == 200

    warned = client.get(f"/carts/{cart_id}").json()
    accepted = client.post(f"/carts/{cart_id}/items/TSH-001/price-acceptance")

    shirt = warned["items"][0]
    assert (shirt["unit_price"], shirt["current_price"], shirt["price_change"]) == (
        "9990",
        "10990",
        "UP",
    )
    assert warned["price_changes"] is True
    assert accepted.status_code == 200
    assert accepted.json()["items"][0]["price_change"] is None
    assert accepted.json()["price_changes"] is False


def test_checkout_creates_the_order(client):
    cart_id = filled(client)

    response = checkout(client, cart_id)

    order = response.json()
    assert response.status_code == 201
    assert order["status"] == "PENDING_PAYMENT"
    assert order["total"] == "24970"
    assert client.get("/products/TSH-001").json()["reserved"] == 2
    cart = client.get(f"/carts/{cart_id}").json()
    assert (cart["status"], cart["order_id"]) == ("CHECKED_OUT", order["order_id"])
    assert client.get(f"/orders/{order['order_id']}").json() == order


def test_checkout_with_a_changed_price_is_409_with_the_changes(client, store):
    cart_id = filled(client)
    client.put("/products/TSH-001/price", json={"price": "8990"})

    response = checkout(client, cart_id)

    assert response.status_code == 409
    body = response.json()
    assert body["error"] == "CartPriceChangedError"
    assert "TSH-001" in body["detail"]
    assert body["changes"] == [
        {
            "sku": "TSH-001",
            "seen_price": "9990",
            "seen_currency": "CLP",
            "current_price": "8990",
            "current_currency": "CLP",
        }
    ]
    assert store.orders == {}
    assert client.get("/products/TSH-001").json()["reserved"] == 0


def test_other_conflicts_keep_the_plain_error_body(client):
    cart_id = filled(client)
    checkout(client, cart_id)

    again = checkout(client, cart_id, key="compra-2")
    change = client.post(f"/carts/{cart_id}/items", json={"sku": "MUG-002", "quantity": 1})

    assert again.status_code == change.status_code == 409
    assert set(again.json()) == {"error", "detail"}
    assert again.json()["error"] == "InvalidCartStateError"


def test_repeating_the_checkout_returns_the_same_order(client):
    cart_id = filled(client)

    first, second = checkout(client, cart_id), checkout(client, cart_id)

    assert second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["Idempotent-Replayed"] == "true"


def test_checkout_requires_the_idempotency_key(client):
    response = checkout(client, filled(client), key=None)

    assert response.status_code == 400
    assert response.json()["error"] == "InvalidIdempotencyKeyError"


def test_an_expired_cart_is_410(client, store):
    cart_id = filled(client)
    cart = store.carts[CartId.parse(cart_id)]
    cart._expires_at -= timedelta(days=1)  # el plazo ya pasó

    responses = [
        client.get(f"/carts/{cart_id}"),
        client.post(f"/carts/{cart_id}/items", json={"sku": "MUG-002", "quantity": 1}),
        client.put(f"/carts/{cart_id}/items/MUG-002", json={"quantity": 2}),
        client.delete(f"/carts/{cart_id}/items/MUG-002"),
        client.post(f"/carts/{cart_id}/items/MUG-002/price-acceptance"),
        checkout(client, cart_id),
    ]

    assert [response.status_code for response in responses] == [410] * 6
    assert {response.json()["error"] for response in responses} == {"CartExpiredError"}


@pytest.mark.parametrize(
    ("method", "path", "body", "status", "error"),
    [
        ("get", "/carts/{missing}", None, 404, "CartNotFoundError"),
        ("get", "/carts/no-es-uuid", None, 422, "InvalidCartError"),
        (
            "post",
            "/carts/{cart}/items",
            {"sku": "NOP-404", "quantity": 1},
            404,
            "ProductNotFoundError",
        ),
        ("post", "/carts/{cart}/items", {"sku": "TSH-001", "quantity": 0}, 422, "InvalidCartError"),
        ("put", "/carts/{cart}/items/CAP-004", {"quantity": 1}, 422, "InvalidCartError"),
    ],
)
def test_errors(client, method, path, body, status, error):
    url = path.format(missing=CartId.new(), cart=filled(client))
    kwargs = {} if body is None else {"json": body}

    response = getattr(client, method)(url, **kwargs)

    assert response.status_code == status
    assert response.json()["error"] == error


def test_openapi_documents_the_cart_routes(client):
    spec = client.get("/openapi.json").json()

    checkout_responses = spec["paths"]["/carts/{cart_id}/checkout"]["post"]["responses"]
    assert {"201", "400", "404", "409", "410", "422"} <= set(checkout_responses)
    assert "Idempotent-Replayed" in checkout_responses["201"]["headers"]
    assert "PriceChangedResponse" in spec["components"]["schemas"]
    assert set(spec["paths"]) >= {
        "/carts",
        "/carts/{cart_id}",
        "/carts/{cart_id}/items",
        "/carts/{cart_id}/items/{sku}",
        "/carts/{cart_id}/items/{sku}/price-acceptance",
    }


def test_the_cart_policy_comes_from_the_environment(monkeypatch, store):
    monkeypatch.setenv("CART_TTL_MINUTES", "7")
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store), policy=OrderPolicy())

    assert app.state.cart_policy.ttl == timedelta(minutes=7)
