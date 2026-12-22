"""El tamaño del cuerpo tiene un tope, y ninguna ruta acepta campos que no conoce."""

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from audit_catalog.domain.catalog import (
    MAX_ATTRIBUTES,
    MAX_LIST_ITEMS,
    MAX_NAME_LENGTH,
    MAX_TEXT_LENGTH,
)
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.api.body_limit import MAX_BODY_BYTES, BodyLimitMiddleware
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed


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
    app: FastAPI = create_app(
        {}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=InMemoryBrands()
    )
    return TestClient(app)


def test_the_limit_of_the_service_is_documented_and_logged(client, caplog):
    caplog.set_level("INFO", logger="audit_catalog.http")
    response = client.post("/catalog/products", content=b"x" * (MAX_BODY_BYTES + 1))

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


def test_the_largest_valid_product_fits(client):
    texts = [f"{'😀' * (MAX_TEXT_LENGTH - 2)}{index:02}" for index in range(MAX_LIST_ITEMS)]
    names = [f"{index:02}".rjust(MAX_NAME_LENGTH, "a") for index in range(MAX_ATTRIBUTES)]
    product = {"sku": "A" * 32, "attributes": dict.fromkeys(names, texts)}

    # Escapado, como lo envían muchos clientes: es la forma que más ocupa.
    response = client.post(
        "/catalog/products",
        content=json.dumps(product),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/catalog/products", {"sku": "TSH-001", "attributes": {}}),
        ("PUT", "/catalog/products/TSH-001/attributes", {"attributes": {}}),
        ("PATCH", "/catalog/products/TSH-001/attributes", {"attributes": {}}),
    ],
)
def test_unknown_fields_are_rejected_by_name(client, method, path, body: dict[str, Any]):
    response = client.request(method, path, json={**body, "tenant": "otro"})

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidRequestError",
            "detail": "body.tenant: Extra inputs are not permitted",
        },
    )


def test_a_field_name_with_invalid_unicode_answers_422(client):
    response = client.post(
        "/catalog/products",
        content=rb'{"\ud800": 1}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_a_method_that_does_not_exist_says_which_ones_do(client):
    response = client.put("/health")
    assert (response.status_code, response.headers["Allow"]) == (405, "GET")
