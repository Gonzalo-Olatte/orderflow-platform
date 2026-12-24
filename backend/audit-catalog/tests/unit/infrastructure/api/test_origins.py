"""Solo los orígenes configurados pueden usar la API desde un navegador."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.api.body_limit import MAX_BODY_BYTES
from audit_catalog.infrastructure.api.origins import (
    METHODS,
    REQUEST_HEADERS,
    RESPONSE_HEADERS,
    OriginsConfigError,
    allowed_origins,
)
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

PANEL = "https://panel.example.com"
ALLOWED = "access-control-allow-origin"
FOREIGN = [
    "https://otro.example.com",
    "http://panel.example.com",
    "https://panel.example.com:8443",
    "https://panel.example.com.otro.test",
    "https://otro-panel.example.com",
    "null",
]


@pytest.fixture
def app() -> FastAPI:
    app = create_app(
        {},
        InMemoryEventStore(),
        InMemoryCatalog(),
        idle_feed,
        brands=InMemoryBrands(),
        origins=frozenset({PANEL}),
    )

    @app.get("/boom", include_in_schema=False)
    def boom() -> None:
        raise RuntimeError("fallo inesperado")

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def preflight(client: TestClient, origin: str, method: str = "POST", headers: str = ""):
    asked = {"Origin": origin, "Access-Control-Request-Method": method}
    if headers:
        asked["Access-Control-Request-Headers"] = headers
    return client.options("/catalog/products", headers=asked)


def test_the_configured_origin_reads_the_response(client):
    response = client.get("/health", headers={"Origin": PANEL})

    assert response.headers[ALLOWED] == PANEL
    assert "Origin" in response.headers["Vary"]
    assert "access-control-allow-credentials" not in response.headers
    exposed = response.headers["access-control-expose-headers"].split(", ")
    assert exposed == ["X-Request-ID"]


@pytest.mark.parametrize("origin", FOREIGN)
def test_another_origin_reads_nothing(client, origin: str):
    assert ALLOWED not in client.get("/health", headers={"Origin": origin}).headers
    asked = preflight(client, origin)
    assert (asked.status_code, ALLOWED in asked.headers) == (400, False)


@pytest.mark.parametrize(
    ("path", "status"), [("/catalog/products", 413), ("/boom", 500), ("/nada", 404)]
)
def test_the_panel_can_read_an_error(client, path: str, status: int):
    method, body = ("POST", b"x" * (MAX_BODY_BYTES + 1)) if status == 413 else ("GET", None)
    response = client.request(method, path, content=body, headers={"Origin": PANEL})

    assert (response.status_code, response.headers.get(ALLOWED)) == (status, PANEL)
    assert response.headers["X-Request-ID"]


def test_every_documented_method_and_header_is_allowed_and_no_other_method(app, client):
    """Una ruta nueva con otro método o cabecera debe sumarlo a CORS, o el panel no podrá usarla."""
    operations = [
        (method.upper(), operation)
        for path in app.openapi()["paths"].values()
        for method, operation in path.items()
    ]
    headers = {
        parameter["name"]
        for _, operation in operations
        for parameter in operation.get("parameters", [])
        if parameter["in"] == "header"
    }
    assert {method for method, _ in operations} == set(METHODS)
    assert headers <= set(REQUEST_HEADERS)
    answered = {
        name
        for _, operation in operations
        for response in operation["responses"].values()
        for name in response.get("headers", {})
    }
    assert answered <= set(RESPONSE_HEADERS)
    for method in METHODS:
        asked = preflight(client, PANEL, method, "content-type,x-request-id")
        assert (asked.status_code, asked.headers[ALLOWED]) == (200, PANEL)


@pytest.mark.parametrize("content_type", ["text/plain", None])
def test_json_is_only_read_when_it_is_declared_as_json(client, content_type: str | None):
    """Declararlo como JSON obliga al navegador a pedir permiso antes de enviarlo."""
    headers = {} if content_type is None else {"Content-Type": content_type}
    product = b'{"sku": "TSH-001", "attributes": {}}'

    assert client.post("/catalog/products", content=product, headers=headers).status_code == 422
    declared = {"Content-Type": "application/json"}
    assert client.post("/catalog/products", content=product, headers=declared).status_code == 201


def test_the_origins_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", f" {PANEL} ,http://localhost:4200,")
    client = TestClient(
        create_app({}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=InMemoryBrands())
    )

    for origin in (PANEL, "http://localhost:4200"):
        assert client.get("/health", headers={"Origin": origin}).headers[ALLOWED] == origin


@pytest.mark.parametrize("environ", [{}, {"ALLOWED_ORIGINS": " , "}])
def test_without_configuration_no_other_origin_is_allowed(environ):
    assert allowed_origins(environ) == frozenset()


@pytest.mark.parametrize("origin", ["http://127.0.0.1:4200", "http://[::1]:4200", "https://a-b.cl"])
def test_an_origin_as_the_browser_sends_it_is_accepted(origin: str):
    assert allowed_origins({"ALLOWED_ORIGINS": origin}) == {origin}


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "localhost:4200",
        "http://localhost:4200/",
        "https://panel.example.com/app",
        "https://Panel.example.com",
        "https://*.example.com",
        "https://panel.example.com:443",
        "http://localhost:80",
        "https://yo@panel.example.com",
        "ws://localhost:4200",
    ],
)
def test_a_value_that_is_not_an_origin_stops_the_start(origin: str):
    with pytest.raises(OriginsConfigError, match="ALLOWED_ORIGINS"):
        allowed_origins({"ALLOWED_ORIGINS": f"{PANEL},{origin}"})
