"""La API con MongoDB y RabbitMQ caídos."""

from fastapi.testclient import TestClient

from audit_catalog.infrastructure.api.app import create_app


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
