"""``seconds_left`` de órdenes y carritos: lo calcula el servidor al responder (3.9.1)."""

from datetime import UTC, datetime, timedelta

import pytest

from orders_inventory.infrastructure.api import schemas
from orders_inventory.infrastructure.api.schemas import now as real_now  # antes de fijarlo

TWO_SHIRTS = {"items": [{"sku": "TSH-001", "quantity": 2}]}


@pytest.fixture
def shirts(client):
    client.post(
        "/products",
        json={"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"},
    )
    headers = {"Idempotency-Key": "ajuste-1"}
    url = "/products/TSH-001/stock-adjustments"
    assert client.post(url, json={"change": 5}, headers=headers).status_code == 200


def later(monkeypatch, response_instant, seconds: float) -> None:
    monkeypatch.setattr(schemas, "now", lambda: response_instant + timedelta(seconds=seconds))


def test_seconds_until_never_goes_below_zero(response_instant, monkeypatch):
    deadline = response_instant + timedelta(seconds=90.7)
    assert schemas.seconds_until(deadline) == 90  # el segundo en curso no cuenta
    later(monkeypatch, response_instant, 200)
    assert schemas.seconds_until(deadline) == 0


def test_a_pending_order_says_how_long_is_left_to_pay_each_time_it_is_read(
    client, shirts, response_instant, monkeypatch
):
    created = client.post("/orders", json=TWO_SHIRTS, headers={"Idempotency-Key": "k-1"}).json()
    window = schemas.seconds_until(schemas.OrderOut.model_validate(created).pay_until)
    assert created["seconds_left"] == window > 0

    later(monkeypatch, response_instant, 60)
    read = client.get(f"/orders/{created['order_id']}").json()
    assert read["seconds_left"] == window - 60


def test_repeating_the_key_answers_with_the_time_left_now(
    client, shirts, response_instant, monkeypatch
):
    """El reintento más común: no llegó la primera respuesta. Trae la cuenta de ahora."""
    headers = {"Idempotency-Key": "k-1"}
    created = client.post("/orders", json=TWO_SHIRTS, headers=headers).json()
    later(monkeypatch, response_instant, 60)
    again = client.post("/orders", json=TWO_SHIRTS, headers=headers)
    assert again.headers["Idempotent-Replayed"] == "true"
    assert (again.json()["order_id"], again.json()["seconds_left"]) == (
        created["order_id"],
        created["seconds_left"] - 60,
    )


def test_repeating_the_key_of_a_cancelled_order_says_it_is_cancelled(client, shirts):
    """Con el estado actual, el panel no muestra "Pagar" en una orden que ya no está pendiente."""
    headers = {"Idempotency-Key": "k-4"}
    created = client.post("/orders", json=TWO_SHIRTS, headers=headers).json()
    client.post(f"/orders/{created['order_id']}/cancellation", json={"reason": "CUSTOMER"})
    again = client.post("/orders", json=TWO_SHIRTS, headers=headers).json()
    assert (again["order_id"], again["status"], again["seconds_left"]) == (
        created["order_id"],
        "CANCELLED",
        None,
    )


def test_an_order_that_is_no_longer_pending_has_no_countdown(client, shirts):
    created = client.post("/orders", json=TWO_SHIRTS, headers={"Idempotency-Key": "k-2"}).json()
    cancelled = client.post(
        f"/orders/{created['order_id']}/cancellation", json={"reason": "CUSTOMER"}
    ).json()
    assert (cancelled["status"], cancelled["seconds_left"]) == ("CANCELLED", None)


def test_a_cart_says_how_long_until_it_expires_until_it_is_bought(
    client, shirts, response_instant, monkeypatch
):
    cart = client.post("/carts").json()
    ttl = schemas.seconds_until(schemas.CartOut.model_validate(cart).expires_at)
    assert cart["seconds_left"] == ttl > 0
    later(monkeypatch, response_instant, 30)
    assert client.get(f"/carts/{cart['cart_id']}").json()["seconds_left"] == ttl - 30

    client.post(f"/carts/{cart['cart_id']}/items", json={"sku": "TSH-001", "quantity": 1})
    client.post(f"/carts/{cart['cart_id']}/checkout", headers={"Idempotency-Key": "k-3"})
    bought = client.get(f"/carts/{cart['cart_id']}").json()
    assert (bought["status"], bought["seconds_left"]) == ("CHECKED_OUT", None)


def test_the_real_instant_is_utc():
    before = datetime.now(UTC)
    assert before <= real_now() <= datetime.now(UTC)
