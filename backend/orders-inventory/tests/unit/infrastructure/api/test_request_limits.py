"""El tamaño del cuerpo tiene un tope, y ninguna ruta acepta campos que no conoce."""

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.api.body_limit import MAX_BODY_BYTES, BodyLimitMiddleware
from tests.unit.application.fakes import InMemoryUnitOfWork, open_store


def call(chunks: list[bytes], limit: int, kind: str = "http") -> tuple[list[Message], int]:
    """Los mensajes que responde el middleware y cuántas partes del cuerpo leyó."""
    sent: list[Message] = []
    parts: list[Message] = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    total = len(parts)

    async def receive() -> Message:
        return parts.pop(0) if parts else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    async def echo(scope: Scope, receive: Receive, send: Send) -> None:
        body, more = b"", True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        await send({"type": "echo", "body": body, "next": (await receive())["type"]})

    scope: Scope = {"type": kind, "headers": []}
    asyncio.run(BodyLimitMiddleware(echo, limit)(scope, receive, send))
    return sent, total - len(parts)


def test_a_body_up_to_the_limit_arrives_intact():
    sent, _ = call([b"abc", b"de"], 5)
    assert sent == [{"type": "echo", "body": b"abcde", "next": "http.disconnect"}]


def test_a_longer_body_is_rejected_without_reading_the_rest():
    sent, read = call([b"abc", b"def", b"ghi", b"jkl"], 5)
    assert read == 2
    assert sent[0]["status"] == 413
    assert (b"connection", b"close") in sent[0]["headers"]
    assert json.loads(sent[1]["body"]) == {
        "error": "ContentTooLarge",
        "detail": "El cuerpo supera 5 bytes",
    }


def test_other_connections_are_not_limited():
    sent, _ = call([b"abcdef"], 5, kind="websocket")
    assert sent[0]["body"] == b"abcdef"


@pytest.fixture
def client() -> TestClient:
    """Con la pasarela simulada, para probar también su ruta."""
    app: FastAPI = create_app(unit_of_work=lambda: InMemoryUnitOfWork(open_store()))
    return TestClient(app)


def test_the_limit_of_the_service_is_documented_and_logged(client, caplog):
    caplog.set_level("INFO", logger="orders_inventory.http")
    response = client.post("/products", content=b"x" * (MAX_BODY_BYTES + 1))

    assert response.status_code == 413
    completed = [r for r in caplog.records if r.getMessage() == "http.request.completed"]
    assert [record.__dict__["status_code"] for record in completed] == [413]
    operations = [
        operation
        for path in client.get("/openapi.json").json()["paths"].values()
        for operation in path.values()
    ]
    for operation in operations:
        assert ("413" in operation["responses"]) == ("requestBody" in operation)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/products", {"sku": "TSH-001", "name": "x", "price": "1", "currency": "CLP"}),
        ("POST", "/products/TSH-001/stock-adjustments", {"change": 1}),
        ("PUT", "/products/TSH-001/price", {"price": "1"}),
        ("POST", "/orders", {"items": [{"sku": "TSH-001", "quantity": 1}]}),
        ("POST", "/orders/x/cancellation", {"reason": "STORE"}),
        ("POST", "/orders/x/payment", {"token": "t"}),
        ("POST", "/orders/x/dispatch", {"courier": "C", "tracking_number": "1"}),
        ("POST", "/carts/x/items", {"sku": "TSH-001", "quantity": 1}),
        ("PUT", "/carts/x/items/TSH-001", {"quantity": 1}),
        ("POST", "/simulated-webpay/payments", {"token": "t", "approve": True}),
    ],
)
def test_unknown_fields_are_rejected_by_name(client, method, path, body):
    headers = {"Idempotency-Key": "k-1"}
    response = client.request(method, path, json={**body, "status": "PAID"}, headers=headers)

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidRequestError",
            "detail": "body.status: Extra inputs are not permitted",
        },
    )


def test_a_client_cannot_set_the_price_of_an_order_line(client):
    items = [{"sku": "TSH-001", "quantity": 1, "unit_price": "1"}]
    response = client.post("/orders", json={"items": items}, headers={"Idempotency-Key": "k-1"})

    assert response.status_code == 422
    assert "items.0.unit_price" in response.json()["detail"]


@pytest.mark.parametrize("quantity", [True, "2", 2.5, None])
def test_a_quantity_is_not_converted_from_another_type(client, quantity: Any):
    items = [{"sku": "TSH-001", "quantity": quantity}]
    response = client.post("/orders", json={"items": items}, headers={"Idempotency-Key": "k-1"})

    assert (response.status_code, response.json()["error"]) == (422, "InvalidRequestError")


def test_a_field_name_with_invalid_unicode_answers_422(client):
    response = client.post(
        "/products", content=rb'{"\ud800": 1}', headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("quantity", "status"), [(2, 201), (2.0, 201), (2.5, 422), (True, 422), ("2", 422)]
)
def test_a_quantity_is_a_whole_number(client, quantity: object, status: int):
    product = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
    response = client.post("/products", json={**product, "initial_stock": quantity})
    assert response.status_code == status
