"""Rutas del tenant y efecto de sus políticas en las ventas, sobre memoria."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from orders_inventory.infrastructure.api.app import create_app
from tests.unit.application.fakes import FakePaymentGateway, InMemoryStore, InMemoryUnitOfWork

DEFAULTS: dict[str, Any] = {
    "timezone": "UTC",
    "locale": "es-CL",
    "payment_window_minutes": 20,
    "retract_days": 30,
    "cart_ttl_minutes": 120,
    "max_order_lines": None,
    "couriers": [],
    "low_stock_threshold": 5,
}
SKUS = ("SKU-1", "SKU-2", "SKU-3")


@pytest.fixture
def gateway(store: InMemoryStore) -> FakePaymentGateway:
    return FakePaymentGateway(store)


@pytest.fixture
def client(store: InMemoryStore, gateway: FakePaymentGateway) -> TestClient:
    return TestClient(create_app(unit_of_work=lambda: InMemoryUnitOfWork(store), gateway=gateway))


def configure(client: TestClient, **changes: Any) -> Any:
    response = client.put("/tenants/default/policies", json={**DEFAULTS, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def stocked(client: TestClient) -> None:
    for sku in SKUS:
        product = {"sku": sku, "name": sku, "price": "1000", "currency": "CLP", "initial_stock": 9}
        assert client.post("/products", json=product).status_code == 201


def order(client: TestClient, lines: int, key: str) -> Any:
    items = [{"sku": sku, "quantity": 1} for sku in SKUS[:lines]]
    return client.post("/orders", json={"items": items}, headers={"Idempotency-Key": key})


def full_cart(client: TestClient) -> str:
    cart_id: str = client.post("/carts").json()["cart_id"]
    for sku in SKUS:
        item = {"sku": sku, "quantity": 1}
        assert client.post(f"/carts/{cart_id}/items", json=item).status_code == 200
    return cart_id


def between(earlier: str, later: str) -> timedelta:
    return datetime.fromisoformat(later) - datetime.fromisoformat(earlier)


def test_the_tenant_shows_its_currency_and_policies(client):
    response = client.get("/tenants/default")

    assert response.status_code == 200
    assert response.json() == {
        "id": "default",
        "currency": "CLP",
        "policies": DEFAULTS,
        "effective_max_order_lines": 150,
    }


def test_policies_are_replaced_and_what_was_read_can_be_sent_back(client):
    changes = {
        "timezone": "America/Santiago",
        "locale": "en-US",
        "payment_window_minutes": 45,
        "retract_days": 90,
        "cart_ttl_minutes": 30,
        "max_order_lines": 50,
        "couriers": ["Chilexpress", "Starken"],
        "low_stock_threshold": 2,
    }
    changed = configure(client, **changes)

    assert changed["policies"] == changes
    assert changed["effective_max_order_lines"] == 50
    assert client.get("/tenants/default").json() == changed
    assert configure(client, **changed["policies"]) == changed


@pytest.mark.parametrize(
    "body",
    [
        {**DEFAULTS, "currency": "USD"},
        {name: value for name, value in DEFAULTS.items() if name != "max_order_lines"},
        {**DEFAULTS, "retract_days": "10"},
        {**DEFAULTS, "max_order_lines": 151},
        {**DEFAULTS, "max_order_lines": 0},
        {**DEFAULTS, "timezone": "Marte/Base"},
        {**DEFAULTS, "couriers": [f"C{n}" for n in range(21)]},
    ],
    ids=["currency", "missing", "text", "over-platform", "zero", "timezone", "couriers"],
)
def test_invalid_policies_change_nothing(client, body):
    response = client.put("/tenants/default/policies", json=body)

    assert response.status_code == 422
    assert client.get("/tenants/default").json()["policies"] == DEFAULTS


def test_an_unknown_tenant_is_404(client):
    for response in (
        client.get("/tenants/otro"),
        client.put("/tenants/otro/policies", json=DEFAULTS),
    ):
        assert response.status_code == 404
        assert response.json() == {
            "error": "TenantNotFoundError",
            "detail": "No existe el tenant otro",
        }


def test_the_maximum_of_lines_applies_to_orders_and_carts(client):
    stocked(client)
    configure(client, max_order_lines=2)

    assert order(client, 2, "k-2").status_code == 201
    rejected = order(client, 3, "k-3")
    assert (rejected.status_code, rejected.json()["detail"]) == (
        422,
        "La orden admite hasta 2 líneas: tiene 3",
    )
    cart = client.post("/carts").json()["cart_id"]
    added = [
        client.post(f"/carts/{cart}/items", json={"sku": sku, "quantity": 1}).status_code
        for sku in SKUS
    ]
    assert added == [200, 200, 422]

    configure(client, max_order_lines=None)
    assert order(client, 3, "k-3").status_code == 201


def test_lowering_the_maximum_keeps_existing_carts_and_orders_usable(client):
    stocked(client)
    created = order(client, 3, "antes").json()
    cart = full_cart(client)
    configure(client, max_order_lines=2)

    assert order(client, 3, "antes").json()["order_id"] == created["order_id"]
    assert len(client.get(f"/carts/{cart}").json()["items"]) == 3
    key = {"Idempotency-Key": "compra"}
    assert client.post(f"/carts/{cart}/checkout", headers=key).status_code == 422
    assert client.delete(f"/carts/{cart}/items/SKU-3").status_code == 200
    assert client.post(f"/carts/{cart}/checkout", headers=key).status_code == 201


def test_a_new_payment_term_does_not_move_existing_orders(client):
    stocked(client)
    first = order(client, 1, "primera").json()
    configure(client, payment_window_minutes=60)
    second = order(client, 1, "segunda").json()

    assert client.get(f"/orders/{first['order_id']}").json()["pay_until"] == first["pay_until"]
    extra = between(first["pay_until"], second["pay_until"])
    assert timedelta(minutes=40) <= extra < timedelta(minutes=41)


def test_a_new_cart_term_applies_to_the_next_change(client):
    stocked(client)
    cart = client.post("/carts").json()
    configure(client, cart_ttl_minutes=5)

    unchanged = client.get(f"/carts/{cart['cart_id']}").json()
    assert unchanged["expires_at"] == cart["expires_at"]
    url = f"/carts/{cart['cart_id']}/items"
    changed = client.post(url, json={"sku": "SKU-1", "quantity": 1}).json()
    shortened = between(changed["expires_at"], cart["expires_at"])
    assert timedelta(minutes=114) < shortened <= timedelta(minutes=115)


def test_a_new_retract_term_does_not_move_delivered_orders(client, gateway):
    stocked(client)
    deadlines = []
    for key, days in (("primera", 30), ("segunda", 1)):
        configure(client, retract_days=days)
        url = f"/orders/{order(client, 1, key).json()['order_id']}"
        token = gateway.approve(key, url.rpartition("/")[2])
        client.post(f"{url}/payment", json={"token": token})
        client.post(f"{url}/dispatch", json={"courier": "Starken", "tracking_number": "1"})
        delivered = client.post(f"{url}/deliver").json()
        deadlines.append((url, delivered["retract_until"]))

    (first_url, first), (_, second) = deadlines
    assert client.get(first_url).json()["retract_until"] == first
    # 29 días, o 28 si la medianoche UTC cae entre las dos entregas.
    assert between(second, first) in (timedelta(days=29), timedelta(days=28))


def test_only_the_couriers_of_the_store_can_take_an_order(client, gateway):
    stocked(client)
    order_id = order(client, 1, "k").json()["order_id"]
    client.post(f"/orders/{order_id}/payment", json={"token": gateway.approve("t", order_id)})
    configure(client, couriers=["Chilexpress"])
    url = f"/orders/{order_id}/dispatch"

    rejected = client.post(url, json={"courier": "Starken", "tracking_number": "1"})
    assert (rejected.status_code, rejected.json()["detail"]) == (
        422,
        "La tienda no despacha con Starken: use Chilexpress",
    )
    accepted = client.post(url, json={"courier": "chilexpress", "tracking_number": "1"})
    assert accepted.json()["status"] == "IN_DISPATCH"


def test_without_a_tenant_nothing_is_sold_and_the_catalog_still_answers():
    empty = InMemoryStore()
    client = TestClient(create_app(unit_of_work=lambda: InMemoryUnitOfWork(empty)))

    assert client.get("/products").status_code == 200
    for response in (client.post("/carts"), order(client, 1, "k")):
        assert response.status_code == 503
        assert response.json() == {
            "error": "ServiceUnavailable",
            "detail": "No existe el tenant default: créelo con orders-inventory-tenant para "
            "poder vender",
        }
