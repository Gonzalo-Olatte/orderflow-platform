"""Rutas del carrito sobre PostgreSQL real: dos compras simultáneas crean una sola orden."""

import threading
from collections import Counter
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from orders_inventory.application.use_cases.orders import utc_now
from orders_inventory.domain.cart import Cart, CartId
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.replies import the_only_order
from tests.integration.test_sql_unit_of_work import read_outbox

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
MUG = {"sku": "MUG-002", "name": "Taza", "price": "4990", "currency": "CLP"}
BUYERS = 6


def shop(engine: Engine) -> TestClient:
    """Una sola aplicación compartida por todos los hilos (un proceso), con catálogo cargado."""
    client = TestClient(create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine)))
    for product, units in ((TSHIRT, 10), (MUG, 5)):
        assert client.post("/products", json={**product, "initial_stock": units}).status_code == 201
    return client


def filled_cart(client: TestClient) -> str:
    cart_id: str = client.post("/carts").json()["cart_id"]
    for sku, quantity in (("TSH-001", 2), ("MUG-002", 1)):
        response = client.post(f"/carts/{cart_id}/items", json={"sku": sku, "quantity": quantity})
        assert response.status_code == 200, response.text
    return cart_id


def checkout_together(client: TestClient, cart_id: str, keys: list[str]) -> list[Any]:
    """Una compra por clave, todas a la vez sobre el mismo carrito."""
    start = threading.Barrier(len(keys))
    responses: list[Any] = [None] * len(keys)

    def buy(index: int, key: str) -> None:
        start.wait(timeout=5)
        responses[index] = client.post(
            f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": key}
        )

    threads = [threading.Thread(target=buy, args=pair) for pair in enumerate(keys)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert all(response is not None for response in responses)
    return responses


def reserved(client: TestClient) -> dict[str, int]:
    return {
        sku: client.get(f"/products/{sku}").json()["reserved"] for sku in ("TSH-001", "MUG-002")
    }


def order_events(engine: Engine) -> list[str]:
    return [
        row["event_type"] for row in read_outbox(engine) if row["event_type"].startswith("Order")
    ]


def test_simultaneous_checkouts_of_one_cart_create_a_single_order(clean_engine):
    client = shop(clean_engine)
    cart_id = filled_cart(client)

    responses = checkout_together(client, cart_id, [f"compra-{n}" for n in range(BUYERS)])

    statuses = Counter(response.status_code for response in responses)
    assert statuses == {201: 1, 409: BUYERS - 1}
    (winner,) = [response.json() for response in responses if response.status_code == 201]
    losers = {response.json()["error"] for response in responses if response.status_code == 409}
    assert losers == {"InvalidCartStateError"}
    assert order_events(clean_engine) == ["OrderCreated"]
    assert reserved(client) == {"TSH-001": 2, "MUG-002": 1}
    cart = client.get(f"/carts/{cart_id}").json()
    assert (cart["status"], cart["order_id"]) == ("CHECKED_OUT", winner["order_id"])


def test_the_same_key_sent_at_once_returns_one_order(clean_engine):
    client = shop(clean_engine)
    cart_id = filled_cart(client)

    order_id = the_only_order(checkout_together(client, cart_id, ["compra-42"] * BUYERS))

    assert client.get(f"/carts/{cart_id}").json()["order_id"] == order_id
    assert order_events(clean_engine) == ["OrderCreated"]
    assert reserved(client) == {"TSH-001": 2, "MUG-002": 1}


def test_a_price_change_is_accepted_before_buying(clean_engine):
    client = shop(clean_engine)
    cart_id = filled_cart(client)
    client.put("/products/TSH-001/price", json={"price": "10990"})

    warned = client.get(f"/carts/{cart_id}").json()
    blocked = client.post(f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": "k-1"})
    untouched = reserved(client)
    client.post(f"/carts/{cart_id}/items/TSH-001/price-acceptance", json={"price": "10990"})
    bought = client.post(f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": "k-1"})

    assert warned["items"][0]["price_change"] == "UP"
    assert blocked.status_code == 409
    assert blocked.json()["changes"][0]["current_price"] == "10990"
    assert untouched == {"TSH-001": 0, "MUG-002": 0}
    assert bought.status_code == 201
    assert bought.json()["total"] == "26970"
    assert reserved(client) == {"TSH-001": 2, "MUG-002": 1}


def test_the_customer_never_pays_a_price_that_was_not_shown(clean_engine):
    """Ve 12.000, el precio pasa a 50.000 y acepta: no hay orden hasta que acepte 50.000."""
    client = shop(clean_engine)
    cart_id = filled_cart(client)
    acceptance = f"/carts/{cart_id}/items/TSH-001/price-acceptance"
    client.put("/products/TSH-001/price", json={"price": "12000"})
    seen = client.get(f"/carts/{cart_id}").json()["items"][0]["current_price"]
    client.put("/products/TSH-001/price", json={"price": "50000"})

    refused = client.post(acceptance, json={"price": seen})
    blocked = client.post(f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": "k-1"})
    kept = client.get(f"/carts/{cart_id}").json()["items"][0]
    (change,) = refused.json()["changes"]
    accepted = client.post(acceptance, json={"price": change["current_price"]})
    bought = client.post(f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": "k-1"})

    assert (refused.status_code, blocked.status_code) == (409, 409)
    assert (change["seen_price"], change["current_price"]) == ("12000", "50000")
    assert (kept["unit_price"], kept["price_change"]) == ("9990", "UP")
    assert accepted.status_code == 200
    assert (bought.status_code, bought.json()["total"]) == (201, "104990")
    assert order_events(clean_engine) == ["OrderCreated"]


def test_an_expired_cart_is_410(clean_engine):
    client = shop(clean_engine)
    cart_id = CartId.new()
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.carts.add(Cart(cart_id, expires_at=utc_now() - timedelta(minutes=1)))
        uow.commit()

    response = client.get(f"/carts/{cart_id}")

    assert response.status_code == 410
    assert response.json()["error"] == "CartExpiredError"
