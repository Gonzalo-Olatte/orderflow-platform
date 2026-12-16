"""La API con MongoDB y RabbitMQ caídos."""

import time

from fastapi.testclient import TestClient

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.api.health import CHECK_TIMEOUT_SECONDS
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore
from tests.contracts.event_reader_contract import AT, ORDER, event
from tests.integration.conftest import mongo_test_settings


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
