import asyncio
import re
from collections.abc import Iterable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Scope

from audit_catalog.application.correlation import current_request_id
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.observability.request_logging import (
    RequestLoggingMiddleware,
    incoming_request_id,
)
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

GENERATED_ID = re.compile(r"[0-9a-f]{32}")


@logged_use_case("read_timeline")
def read_timeline() -> str:
    return "ok"


@pytest.fixture
def app(json_logs) -> FastAPI:
    app = create_app(
        {}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=InMemoryBrands()
    )
    configure_logging("DEBUG", json_logs.stream)  # create_app escribe a stdout; aquí se captura

    @app.get("/timeline")
    def timeline() -> dict[str, str | None]:
        return {"result": read_timeline(), "request_id": current_request_id()}

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("fallo inesperado")

    return app


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


Lines = list[dict[str, Any]]


def http_lines(logs: Lines) -> Lines:
    return [line for line in logs if line["logger"] == "audit_catalog.http"]


def own_lines(logs: Lines) -> Lines:
    """Descarta los logs del cliente de pruebas y de asyncio: solo los del servicio."""
    return [line for line in logs if line["logger"].startswith("audit_catalog.")]


def test_health_answers_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "dependencies": {}}


def test_request_start_and_end_are_logged_with_the_required_fields(client, json_logs):
    json_logs()  # descarta los logs de arranque
    response = client.get("/health")

    started, completed = http_lines(json_logs())
    request_id = response.headers["X-Request-ID"]
    assert GENERATED_ID.fullmatch(request_id)
    assert started == {
        "timestamp": started["timestamp"],
        "level": "INFO",
        "logger": "audit_catalog.http",
        "message": "http.request.started",
        "request_id": request_id,
        "method": "GET",
        "path": "/health",
    }
    assert completed["message"] == "http.request.completed"
    assert completed["level"] == "INFO"
    assert completed["request_id"] == request_id
    assert completed["method"] == "GET"
    assert completed["path"] == "/health"
    assert completed["status_code"] == 200
    assert isinstance(completed["duration_ms"], float)
    assert completed["duration_ms"] >= 0


def test_a_valid_client_request_id_is_reused(client, json_logs):
    response = client.get("/health", headers={"X-Request-ID": "pedido-2026.12:abc_1"})

    assert response.headers["X-Request-ID"] == "pedido-2026.12:abc_1"
    assert {line["request_id"] for line in http_lines(json_logs())} == {"pedido-2026.12:abc_1"}


@pytest.mark.parametrize("unsafe", ["", "con espacios", "a" * 129, 'x"}{inyeccion', "<script>"])
def test_an_unsafe_client_request_id_is_replaced(client, json_logs, unsafe):
    response = client.get("/health", headers={"X-Request-ID": unsafe})

    assert GENERATED_ID.fullmatch(response.headers["X-Request-ID"])
    assert unsafe not in [line["request_id"] for line in json_logs()]


def test_each_request_gets_its_own_id(client):
    first = client.get("/health").headers["X-Request-ID"]
    second = client.get("/health").headers["X-Request-ID"]
    assert first != second


def test_use_case_logs_share_the_request_id(client, json_logs):
    json_logs()
    response = client.get("/timeline")

    logs = own_lines(json_logs())
    request_id = response.headers["X-Request-ID"]
    assert response.json() == {"result": "ok", "request_id": request_id}
    assert [line["message"] for line in logs] == [
        "http.request.started",
        "use_case.invoked",
        "use_case.succeeded",
        "http.request.completed",
    ]
    assert {line["request_id"] for line in logs} == {request_id}
    assert current_request_id() is None


def test_query_string_headers_and_body_are_not_logged(client, json_logs):
    client.post(
        "/health?token=secreto-query",
        headers={"Authorization": "Bearer secreto-header"},
        content=b'{"password": "secreto-body"}',
    )

    logs = http_lines(json_logs())
    assert logs[0]["path"] == "/health"
    assert logs[1]["status_code"] == 405
    assert "secreto" not in str(logs)


def test_not_found_is_logged_with_its_status(client, json_logs):
    response = client.get("/no-existe")

    assert response.status_code == 404
    assert http_lines(json_logs())[-1]["status_code"] == 404


def test_unhandled_error_answers_500_with_request_id_and_logs_the_trace(client, json_logs):
    json_logs()
    response = client.get("/boom", headers={"X-Request-ID": "req-boom"})

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    assert response.headers["X-Request-ID"] == "req-boom"
    started, completed = http_lines(json_logs())
    assert started["request_id"] == completed["request_id"] == "req-boom"
    assert completed["message"] == "http.request.completed"
    assert completed["level"] == "ERROR"
    assert completed["status_code"] == 500
    assert "RuntimeError: fallo inesperado" in completed["exception"]
    assert current_request_id() is None


def run_asgi(app: RequestLoggingMiddleware, scope: Scope) -> list[Message]:
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def http_scope(headers: Iterable[tuple[bytes, bytes]] = ()) -> Scope:
    return {"type": "http", "method": "GET", "path": "/x", "headers": list(headers)}


def test_error_after_the_response_started_is_logged_and_reraised(json_logs):
    async def streaming_then_fail(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        raise RuntimeError("se cortó el stream")

    sent = []

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        sent.append(message)

    middleware = RequestLoggingMiddleware(streaming_then_fail)
    with pytest.raises(RuntimeError, match="se cortó el stream"):
        asyncio.run(middleware(http_scope(), receive, send))

    assert len(sent) == 1
    assert sent[0]["headers"][0][0] == b"x-request-id"
    completed = json_logs()[-1]
    assert completed["level"] == "ERROR"
    assert completed["status_code"] == 500
    assert current_request_id() is None


def test_other_asgi_scopes_pass_through_untouched(json_logs):
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["type"])
        await send({"type": "lifespan.startup.complete"})

    sent = run_asgi(RequestLoggingMiddleware(app), {"type": "lifespan"})

    assert calls == ["lifespan"]
    assert sent == [{"type": "lifespan.startup.complete"}]
    assert own_lines(json_logs()) == []


def test_header_lookup_ignores_other_headers_and_case():
    scope = http_scope([(b"accept", b"*/*"), (b"X-REQUEST-ID", b"abc")])
    assert incoming_request_id(scope) == "abc"
    assert incoming_request_id(http_scope([(b"accept", b"*/*")])) is None


def test_non_ascii_or_control_bytes_in_the_header_are_rejected():
    assert (
        incoming_request_id(http_scope([(b"x-request-id", "inyección".encode("latin-1"))])) is None
    )
    assert incoming_request_id(http_scope([(b"x-request-id", b"abc\r\nlevel: CRITICAL")])) is None
