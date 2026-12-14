from fastapi.testclient import TestClient

from audit_catalog import __version__
from audit_catalog.infrastructure.api.app import create_app


def test_health_answers_without_mongodb_or_rabbitmq(monkeypatch):
    """La API arranca y responde aunque la base y el broker no existan."""
    monkeypatch.setenv("MONGO_HOST", "nohost.invalid")
    monkeypatch.setenv("RABBITMQ_HOST", "nohost.invalid")
    with TestClient(create_app()) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"]


def test_openapi_describes_the_service():
    schema = TestClient(create_app()).get("/openapi.json").json()
    assert schema["info"]["title"] == "OrderFlow · audit-catalog"
    assert schema["info"]["version"] == __version__
    assert "/health" in schema["paths"]
