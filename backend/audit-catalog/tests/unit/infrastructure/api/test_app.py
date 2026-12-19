import pytest
from fastapi.testclient import TestClient

from audit_catalog import __version__
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.persistence.settings import MongoConfigError
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

MONGO_ENV = {
    "MONGO_INITDB_ROOT_USERNAME": "x",
    "MONGO_INITDB_ROOT_PASSWORD": "x",
    "MONGO_DB": "x",
    "MONGO_HOST": "127.0.0.1",
    "MONGO_PORT": "1",
    "RABBITMQ_DEFAULT_USER": "x",
    "RABBITMQ_DEFAULT_PASS": "x",
}


async def answers() -> None:
    return None


def test_the_given_checks_are_used():
    with TestClient(
        create_app(
            {"mongodb": answers},
            InMemoryEventStore(),
            InMemoryCatalog(),
            idle_feed,
            brands=InMemoryBrands(),
        )
    ) as client:
        assert client.get("/health").json() == {"status": "ok", "dependencies": {"mongodb": "up"}}


def test_without_connection_variables_the_api_does_not_start(monkeypatch):
    monkeypatch.delenv("MONGO_DB", raising=False)
    with pytest.raises(MongoConfigError, match="MONGO_DB"):
        create_app()


def test_openapi_describes_the_service():
    schema = (
        TestClient(
            create_app(
                {}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=InMemoryBrands()
            )
        )
        .get("/openapi.json")
        .json()
    )
    assert schema["info"]["title"] == "OrderFlow · audit-catalog"
    assert schema["info"]["version"] == __version__
    assert "/health" in schema["paths"]


def test_without_a_reader_the_timeline_reads_mongodb(monkeypatch):
    for name, value in MONGO_ENV.items():
        monkeypatch.setenv(name, value)
    with TestClient(create_app({"mongodb": answers})) as client:
        assert client.get("/orders/o-1/timeline").status_code == 503
        assert client.get("/health").json()["dependencies"] == {"mongodb": "up"}


def test_without_checks_the_health_checks_mongodb_and_rabbitmq(monkeypatch):
    for name, value in MONGO_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("RABBITMQ_PORT", "1")
    with TestClient(create_app(events=InMemoryEventStore())) as client:
        assert client.get("/health").json()["dependencies"] == {
            "mongodb": "down",
            "rabbitmq": "down",
        }
        assert client.get("/orders/o-1/timeline").status_code == 404


def test_only_what_is_not_given_reads_mongodb(monkeypatch):
    for name, value in MONGO_ENV.items():
        monkeypatch.setenv(name, value)
    app = create_app({"mongodb": answers}, catalog=InMemoryCatalog(), brands=InMemoryBrands())
    with TestClient(app) as client:
        assert client.get("/orders/o-1/timeline").status_code == 503
        assert client.get("/catalog/products/TSH-001").status_code == 404
        assert client.get("/tenants/default/brand").status_code == 200
