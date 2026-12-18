"""Rutas de productos y stock sobre la unidad de trabajo en memoria."""

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api.app import create_app
from tests.unit.application.fakes import InMemoryUnitOfWork

TSHIRT = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}


def created(client: TestClient, **overrides: object) -> dict[str, Any]:
    response = client.post("/products", json={**TSHIRT, **overrides})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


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

    assert (
        client.post("/products/TSH-001/stock-adjustments", json={"change": 3}).json()["on_hand"]
        == 8
    )
    assert (
        client.post("/products/TSH-001/stock-adjustments", json={"change": -2}).json()["on_hand"]
        == 6
    )
    assert [row["event_type"] for row in store.outbox] == ["StockAdjusted"] * 3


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
    response = client.request(method, path, json=body)

    assert response.status_code == 404
    assert response.json()["error"] == "ProductNotFoundError"


def test_removing_more_than_available_is_a_conflict_without_changes(client, store):
    created(client, initial_stock=2)

    response = client.post("/products/TSH-001/stock-adjustments", json={"change": -3})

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
    response = client.post("/products/TSH-001/stock-adjustments", json={"change": 0})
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
    adjust = spec["paths"]["/products/{sku}/stock-adjustments"]["post"]["responses"]
    assert set(adjust) == {"200", "404", "409", "422"}
    assert adjust["409"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }


def test_the_currency_of_the_store_comes_from_the_environment(monkeypatch, store):
    monkeypatch.setenv("TENANT_CURRENCY", "USD")
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store), policy=OrderPolicy())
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
