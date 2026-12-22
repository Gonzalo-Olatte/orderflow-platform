"""``/tenants/{tenant_id}/brand`` con el repositorio en memoria."""

import pytest
from fastapi.testclient import TestClient

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

BRAND = "/tenants/tienda-andes/brand"


def api(brands: InMemoryBrands) -> TestClient:
    return TestClient(
        create_app({}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=brands)
    )


@pytest.fixture
def brands() -> InMemoryBrands:
    return InMemoryBrands()


def test_a_tenant_without_a_brand_answers_the_default_one(brands):
    body = api(brands).get(BRAND).json()

    assert (body["tenant_id"], body["display_name"]) == ("tienda-andes", "OrderFlow")
    assert body["colors"]["primary"] == "#1F3A5F"


def test_saving_answers_the_complete_brand(brands):
    client = api(brands)

    saved = client.put(
        BRAND, json={"display_name": " Tienda Andes ", "colors": {"primary": "#7a1f3d"}}
    )

    assert saved.status_code == 200
    assert saved.json()["display_name"] == "Tienda Andes"
    assert saved.json()["colors"]["primary"] == "#7A1F3D"
    assert saved.json()["radius"] == "medium"
    assert client.get(BRAND).json() == saved.json()
    assert brands.brands == {
        "tienda-andes": {"display_name": "Tienda Andes", "colors.primary": "#7A1F3D"}
    }


def test_each_problem_names_its_token(brands):
    response = api(brands).put(
        BRAND,
        json={"colors": {"primary": "rojo", "neon": "#00FF00"}, "tenant_id": "x", "scheme": None},
    )

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidBrandError",
            "detail": "colors.primary: debe ser un color #RRGGBB: 'rojo'; "
            "colors.'neon': token desconocido; 'tenant_id': token desconocido; "
            "scheme: debe ser texto: None",
        },
    )
    assert brands.brands == {}


def test_a_low_contrast_is_rejected(brands):
    response = api(brands).put(BRAND, json={"colors": {"primary": "#FFD166"}})

    assert response.status_code == 422
    assert "colors.on_primary: contraste 1.4" in response.json()["detail"]
    assert brands.brands == {}


@pytest.mark.parametrize("body", [[], "x", None])
def test_the_body_must_be_an_object(brands, body):
    response = api(brands).put(BRAND, json=body)
    assert (response.status_code, response.json()["error"]) == (422, "InvalidRequestError")


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_an_invalid_tenant(brands, method):
    response = api(brands).request(method, "/tenants/Mala/brand", json={})
    assert (response.status_code, response.json()) == (
        422,
        {"error": "InvalidTenantError", "detail": "Tenant inválido: 'Mala'"},
    )


def test_a_hostile_body_gets_a_short_answer(brands):
    tokens = {"Z" * 10_000 + str(index): 1 for index in range(50)}

    response = api(brands).put(BRAND, json=tokens)

    assert response.status_code == 422
    assert len(response.content) < 1200
    assert response.json()["detail"].endswith("; y 40 más")


def test_a_text_with_invalid_unicode_answers_422(brands):
    response = api(brands).put(
        BRAND,
        content=b'{"display_name": "a\\ud800"}',
        headers={"Content-Type": "application/json"},
    )
    assert (response.status_code, response.json()["error"]) == (422, "InvalidBrandError")


def test_an_unavailable_store_answers_503_without_its_details(json_logs):
    client = api(InMemoryBrands(StoreUnavailableError("mongo-interno:27017 no responde")))
    configure_logging("DEBUG", json_logs.stream)  # create_app escribe a stdout; aquí se captura

    response = client.get(BRAND)

    assert (response.status_code, response.json()) == (
        503,
        {"error": "StoreUnavailableError", "detail": "La marca no está disponible; reintentar"},
    )
    [line] = [line for line in json_logs() if line["logger"] == "audit_catalog.brand"]
    assert (line["level"], line["message"], line["error"]) == (
        "WARNING",
        "brand.store.unavailable",
        "mongo-interno:27017 no responde",
    )


def test_openapi_documents_the_brand(brands):
    operations = api(brands).get("/openapi.json").json()["paths"]["/tenants/{tenant_id}/brand"]
    assert {method: set(op["responses"]) for method, op in operations.items()} == {
        "get": {"200", "422", "503"},
        "put": {"200", "400", "413", "422", "503"},
    }
