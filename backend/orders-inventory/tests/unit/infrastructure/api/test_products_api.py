"""Rutas de productos y stock sobre la unidad de trabajo en memoria."""

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from orders_inventory.infrastructure.api.app import create_app
from tests.unit.application.fakes import InMemoryUnitOfWork, open_store

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}


def created(client: TestClient, **overrides: object) -> dict[str, Any]:
    response = client.post("/products", json={**TSHIRT, **overrides})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def adjust(client: TestClient, change: int, key: str = "ajuste-1", sku: str = "TSH-001") -> Any:
    url = f"/products/{sku}/stock-adjustments"
    return client.post(url, json={"change": change}, headers={"Idempotency-Key": key})


def test_a_product_is_created_and_read(client):
    body = created(client, initial_stock=5)

    assert body == {
        "sku": "TSH-001",
        "name": "Polera",
        "price": "9990",
        "currency": "CLP",
        "on_hand": 5,
        "reserved": 0,
        "available": 5,
    }
    assert client.get("/products/TSH-001").json() == body


def test_the_catalog_lists_every_product_by_sku(client):
    created(client, sku="TSH-001")
    created(client, sku="MUG-002", name="Taza")

    assert [product["sku"] for product in client.get("/products").json()] == ["MUG-002", "TSH-001"]


def test_stock_is_adjusted_both_ways(client, store):
    created(client, initial_stock=5)

    assert adjust(client, 3, "uno").json()["on_hand"] == 8
    assert adjust(client, -2, "dos").json()["on_hand"] == 6
    assert [row["event_type"] for row in store.outbox] == ["StockAdjusted"] * 3


def test_a_repeated_adjustment_is_marked_and_answers_the_current_stock(client, store):
    created(client, initial_stock=5)

    first = adjust(client, 10)
    adjust(client, -3, "despacho")
    again = adjust(client, 10)

    assert (first.status_code, "Idempotent-Replayed" in first.headers) == (200, False)
    assert (again.status_code, again.headers["Idempotent-Replayed"]) == (200, "true")
    assert (first.json()["on_hand"], again.json()["on_hand"]) == (15, 12)
    assert set(again.json()) == set(first.json())
    assert len(store.outbox) == 3


def test_an_adjustment_requires_the_key(client, store):
    created(client, initial_stock=5)

    response = client.post("/products/TSH-001/stock-adjustments", json={"change": 1})

    assert (response.status_code, response.json()) == (
        400,
        {
            "error": "InvalidIdempotencyKeyError",
            "detail": "La clave de idempotencia es obligatoria",
        },
    )
    assert client.get("/products/TSH-001").json()["on_hand"] == 5


def test_a_key_belongs_to_one_operation(client, store):
    """Una orden, una compra de carrito y un ajuste nunca comparten la clave."""
    created(client, initial_stock=5)
    cart_id = client.post("/carts").json()["cart_id"]
    client.post(f"/carts/{cart_id}/items", json={"sku": "TSH-001", "quantity": 1})

    def order(key: str) -> Any:
        body = {"items": [{"sku": "TSH-001", "quantity": 1}]}
        return client.post("/orders", json=body, headers={"Idempotency-Key": key})

    def checkout(key: str) -> Any:
        return client.post(f"/carts/{cart_id}/checkout", headers={"Idempotency-Key": key})

    assert adjust(client, 1, "ajuste").status_code == 200
    assert order("orden").status_code == 201
    refused = [order("ajuste"), checkout("ajuste"), adjust(client, 1, "orden")]
    assert checkout("carrito").status_code == 201
    refused.append(adjust(client, 1, "carrito"))

    assert [(each.status_code, each.json()["error"]) for each in refused] == [
        (422, "IdempotencyKeyReusedError")
    ] * 4
    product = client.get("/products/TSH-001").json()
    assert (product["on_hand"], product["reserved"]) == (6, 2)


def test_an_adjustment_in_progress_is_409_with_retry_after(client, store):
    created(client, initial_stock=5)
    store.keys_in_progress.add("ajuste-1")

    response = adjust(client, 1)

    assert (response.status_code, response.headers["Retry-After"]) == (409, "1")
    assert response.json()["error"] == "IdempotencyKeyInProgressError"
    assert client.get("/products/TSH-001").json()["on_hand"] == 5


def test_the_price_changes_keeping_the_currency(client):
    created(client)

    body = client.put("/products/TSH-001/price", json={"price": "8990"}).json()

    assert (body["price"], body["currency"]) == ("8990", "CLP")


def test_a_duplicate_sku_is_a_conflict(client):
    created(client)

    response = client.post("/products", json=TSHIRT)

    assert response.status_code == 409
    assert response.json() == {
        "error": "ProductAlreadyExistsError",
        "detail": "Ya existe el producto TSH-001",
    }


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/products/NOPE-404", None),
        ("post", "/products/NOPE-404/stock-adjustments", {"change": 1}),
        ("put", "/products/NOPE-404/price", {"price": "1"}),
    ],
)
def test_a_missing_product_is_404(client, method, path, body):
    response = client.request(method, path, json=body, headers={"Idempotency-Key": "k-1"})

    assert response.status_code == 404
    assert response.json()["error"] == "ProductNotFoundError"


def test_removing_more_than_available_is_a_conflict_without_changes(client, store):
    created(client, initial_stock=2)

    response = adjust(client, -3)

    assert response.status_code == 409
    assert response.json()["error"] == "InsufficientStockError"
    assert client.get("/products/TSH-001").json()["on_hand"] == 2
    assert len(store.outbox) == 1


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"sku": "no valido"}, "InvalidSkuError"),
        ({"price": "-1"}, "InvalidMoneyError"),
        ({"currency": "pesos"}, "InvalidMoneyError"),
        ({"currency": "USD"}, "CurrencyMismatchError"),
        ({"name": " "}, "InvalidProductError"),
        ({"initial_stock": -1}, "InvalidQuantityError"),
    ],
)
def test_business_rules_answer_422(client, store, overrides, error):
    response = client.post("/products", json={**TSHIRT, **overrides})

    assert response.status_code == 422
    assert response.json()["error"] == error
    assert store.products == {}


def test_a_zero_adjustment_is_422(client):
    created(client)
    response = adjust(client, 0)
    assert (response.status_code, response.json()["error"]) == (422, "InvalidQuantityError")


def test_a_malformed_body_is_a_schema_422(client):
    response = client.post("/products", json={"sku": "TSH-001"})

    assert response.status_code == 422
    assert response.json() == {
        "error": "InvalidRequestError",
        "detail": "body.name: Field required; body.price: Field required; "
        "body.currency: Field required",
    }


def test_framework_errors_use_the_same_body(client):
    missing = client.get("/no-existe")
    method = client.delete("/products")

    assert (missing.status_code, missing.json()) == (
        404,
        {"error": "NotFound", "detail": "Not Found"},
    )
    assert (method.status_code, method.json()["error"]) == (405, "MethodNotAllowed")
    assert "allow" in method.headers  # conserva las cabeceras propias del error


def test_openapi_documents_one_error_body_for_every_route(client):
    schema = client.get("/openapi.json").json()

    assert "HTTPValidationError" not in schema["components"]["schemas"]
    declared = {
        name
        for path in schema["paths"].values()
        for operation in path.values()
        for status, response in operation["responses"].items()
        if status >= "400"
        for name in re.findall(r"schemas/(\w+)", str(response))
    }
    assert declared == {"ErrorResponse", "PriceChangedResponse"}


def test_openapi_documents_the_routes_and_their_errors(client):
    spec = client.get("/openapi.json").json()

    assert set(spec["paths"]) >= {
        "/products",
        "/products/{sku}",
        "/products/{sku}/stock-adjustments",
        "/products/{sku}/price",
    }
    operation = spec["paths"]["/products/{sku}/stock-adjustments"]["post"]
    key = next(each for each in operation["parameters"] if each["name"] == "Idempotency-Key")
    assert (key["required"], key["schema"]["type"]) == (True, "string")
    responses = operation["responses"]
    assert set(responses) == {"200", "400", "404", "409", "413", "422"}
    assert "Idempotent-Replayed" in responses["200"]["headers"]
    assert "IdempotencyKeyInProgressError" in responses["409"]["description"]
    assert "Retry-After" in responses["409"]["headers"]
    assert responses["409"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }


def test_the_currency_of_the_store_is_the_one_of_its_tenant():
    store = open_store(currency="USD")
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store))
    client = TestClient(app)

    rejected = client.post("/products", json=TSHIRT)
    accepted = client.post("/products", json={**TSHIRT, "price": "9.99", "currency": "USD"})

    assert (rejected.status_code, rejected.json()) == (
        422,
        {
            "error": "CurrencyMismatchError",
            "detail": "La tienda vende solo en USD: no admite precios en CLP",
        },
    )
    assert (accepted.status_code, accepted.json()["currency"]) == (201, "USD")
