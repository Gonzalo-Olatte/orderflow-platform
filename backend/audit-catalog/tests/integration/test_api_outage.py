"""La API con MongoDB y RabbitMQ caídos."""

import time
from collections.abc import Callable

from fastapi.testclient import TestClient
from httpx2 import Response

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.api.health import CHECK_TIMEOUT_SECONDS
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore
from tests.contracts.event_reader_contract import AT, ORDER, event
from tests.integration.conftest import mongo_test_settings
from tests.integration.proxy import TcpProxy

CATALOG = "/catalog/products"
BRAND = "/tenants/tienda-andes/brand"


def test_the_api_starts_and_answers_without_mongodb_or_rabbitmq(monkeypatch):
    """Puertos sin nadie escuchando: responde 200 e informa qué falta."""
    for name, value in {
        "MONGO_INITDB_ROOT_USERNAME": "x",
        "MONGO_INITDB_ROOT_PASSWORD": "x",
        "MONGO_DB": "x",
        "MONGO_HOST": "127.0.0.1",
        "MONGO_PORT": "1",
        "RABBITMQ_DEFAULT_USER": "x",
        "RABBITMQ_DEFAULT_PASS": "x",
        "RABBITMQ_HOST": "127.0.0.1",
        "RABBITMQ_PORT": "1",
    }.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app()) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "dependencies": {"mongodb": "down", "rabbitmq": "down"},
    }
    assert response.headers["X-Request-ID"]


def test_the_timeline_answers_503_in_time_without_mongodb(monkeypatch):
    """Nadie escucha en el puerto: responde 503 dentro del tope de 2 segundos."""
    for name, value in {
        "MONGO_INITDB_ROOT_USERNAME": "x",
        "MONGO_INITDB_ROOT_PASSWORD": "x",
        "MONGO_DB": "x",
        "MONGO_HOST": "127.0.0.1",
        "MONGO_PORT": "1",
        "RABBITMQ_DEFAULT_USER": "x",
        "RABBITMQ_DEFAULT_PASS": "x",
    }.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app()) as client:
        started = time.monotonic()
        response = client.get(f"/orders/{ORDER}/timeline")
        elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert response.json()["error"] == "StoreUnavailableError"
    assert elapsed < CHECK_TIMEOUT_SECONDS + 1


def test_the_catalog_answers_503_in_time_without_mongodb(monkeypatch):
    """Nadie escucha en el puerto: cada ruta del catálogo responde 503 dentro del tope."""
    _mongo_env(monkeypatch, "x", 1)
    with TestClient(create_app()) as client:
        started = time.monotonic()
        response = client.post(CATALOG, json={"sku": "TSH-001", "attributes": {}})
        elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert response.json()["error"] == "StoreUnavailableError"
    assert elapsed < CHECK_TIMEOUT_SECONDS + 1


def test_the_timeline_answers_without_rabbitmq(monkeypatch, mongo_client, test_db):
    """La lectura solo depende de MongoDB: con el broker caído sigue respondiendo."""
    store = MongoEventStore(mongo_client, test_db.name)
    store.prepare()
    store.add(event("OrderCreated", 1), AT)
    settings = mongo_test_settings()
    for name, value in {
        "MONGO_INITDB_ROOT_USERNAME": settings.username,
        "MONGO_INITDB_ROOT_PASSWORD": settings.password,
        "MONGO_DB": test_db.name,
        "MONGO_HOST": settings.host,
        "MONGO_PORT": str(settings.port),
        "RABBITMQ_DEFAULT_USER": "x",
        "RABBITMQ_DEFAULT_PASS": "x",
        "RABBITMQ_HOST": "127.0.0.1",
        "RABBITMQ_PORT": "1",
    }.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app()) as client:
        health = client.get("/health").json()
        response = client.get(f"/orders/{ORDER}/timeline")
    assert health["dependencies"] == {"mongodb": "up", "rabbitmq": "down"}
    assert response.status_code == 200
    assert [e["event_type"] for e in response.json()["events"]] == ["OrderCreated"]


def _mongo_env(monkeypatch, database: str, port: int, rabbitmq_port: str = "1") -> None:
    settings = mongo_test_settings()
    for name, value in {
        "MONGO_INITDB_ROOT_USERNAME": settings.username,
        "MONGO_INITDB_ROOT_PASSWORD": settings.password,
        "MONGO_DB": database,
        "MONGO_HOST": "127.0.0.1",
        "MONGO_PORT": str(port),
        "RABBITMQ_DEFAULT_USER": "x",
        "RABBITMQ_DEFAULT_PASS": "x",
        "RABBITMQ_HOST": "127.0.0.1",
        "RABBITMQ_PORT": rabbitmq_port,
    }.items():
        monkeypatch.setenv(name, value)


def _until(request: Callable[[], Response], status: int, timeout: float = 20) -> Response:
    deadline = time.monotonic() + timeout
    while (response := request()).status_code != status:
        assert time.monotonic() < deadline, f"siguió respondiendo {response.status_code}"
        time.sleep(0.2)
    return response


def test_the_catalog_answers_503_while_mongodb_is_down_and_recovers(monkeypatch, test_db):
    """MongoDB se cae con la API en marcha: 503 a tiempo, sin cambios a medias, y luego vuelve."""
    settings = mongo_test_settings()
    with TcpProxy(settings.host, settings.port) as proxy:
        _mongo_env(monkeypatch, test_db.name, proxy.port)
        with TestClient(create_app()) as client:
            created = client.post(CATALOG, json={"sku": "TSH-001", "attributes": {"color": "azul"}})
            assert created.status_code == 201

            proxy.down()
            started = time.monotonic()
            read = client.get(f"{CATALOG}/TSH-001")
            elapsed = time.monotonic() - started
            changed = client.patch(f"{CATALOG}/TSH-001/attributes", json={"attributes": {"a": 1}})
            listed = client.get(CATALOG)

            assert [read.status_code, changed.status_code, listed.status_code] == [503, 503, 503]
            assert read.json() == {
                "error": "StoreUnavailableError",
                "detail": "El catálogo no está disponible; reintentar",
            }
            assert elapsed < CHECK_TIMEOUT_SECONDS + 1

            proxy.up()
            recovered = _until(lambda: client.get(f"{CATALOG}/TSH-001"), 200)
            assert recovered.json() == {
                "sku": "TSH-001",
                "attributes": {"color": "azul"},
                "image": None,
            }
            patched = client.patch(f"{CATALOG}/TSH-001/attributes", json={"attributes": {"a": 1}})
            assert patched.json()["attributes"] == {"a": 1, "color": "azul"}


def test_the_catalog_works_without_rabbitmq(monkeypatch, test_db):
    """El catálogo solo depende de MongoDB: con el broker caído crea, cambia y lee."""
    settings = mongo_test_settings()
    _mongo_env(monkeypatch, test_db.name, settings.port)
    monkeypatch.setenv("MONGO_HOST", settings.host)
    with TestClient(create_app()) as client:
        created = client.post(CATALOG, json={"sku": "MUG-002", "attributes": {"capacidad_ml": 350}})
        removed = client.delete(f"{CATALOG}/MUG-002/attributes/capacidad_ml")
        health = client.get("/health").json()
        read = client.get(f"{CATALOG}/MUG-002")

    assert [created.status_code, removed.status_code, read.status_code] == [201, 204, 200]
    assert read.json() == {"sku": "MUG-002", "attributes": {}, "image": None}
    assert health["dependencies"] == {"mongodb": "up", "rabbitmq": "down"}


def test_the_brand_answers_503_while_mongodb_is_down_and_recovers(monkeypatch, test_db):
    """MongoDB se cae con la API en marcha: 503 a tiempo, sin cambios a medias, y luego vuelve."""
    settings = mongo_test_settings()
    with TcpProxy(settings.host, settings.port) as proxy:
        _mongo_env(monkeypatch, test_db.name, proxy.port)
        with TestClient(create_app()) as client:
            saved = client.put(BRAND, json={"display_name": "Tienda Andes"})
            assert saved.status_code == 200

            proxy.down()
            started = time.monotonic()
            read = client.get(BRAND)
            elapsed = time.monotonic() - started
            changed = client.put(BRAND, json={"display_name": "Otra"})

            assert [read.status_code, changed.status_code] == [503, 503]
            assert read.json() == {
                "error": "StoreUnavailableError",
                "detail": "La marca no está disponible; reintentar",
            }
            assert elapsed < CHECK_TIMEOUT_SECONDS + 1

            proxy.up()
            assert _until(lambda: client.get(BRAND), 200).json() == saved.json()


def test_the_brand_works_without_rabbitmq(monkeypatch, test_db):
    """La marca solo depende de MongoDB: con el broker caído se guarda y se lee."""
    settings = mongo_test_settings()
    _mongo_env(monkeypatch, test_db.name, settings.port)
    monkeypatch.setenv("MONGO_HOST", settings.host)
    with TestClient(create_app()) as client:
        saved = client.put(BRAND, json={"colors": {"primary": "#7a1f3d"}})
        health = client.get("/health").json()
        read = client.get(BRAND)

    assert [saved.status_code, read.status_code] == [200, 200]
    assert read.json()["colors"]["primary"] == "#7A1F3D"
    assert health["dependencies"] == {"mongodb": "up", "rabbitmq": "down"}
