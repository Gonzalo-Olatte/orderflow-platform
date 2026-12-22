"""``GET /orders/{id}/timeline`` con el almacén en memoria."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
AT = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


async def answers() -> None:
    return None


def api(store: InMemoryEventStore) -> TestClient:
    return TestClient(
        create_app(
            {"mongodb": answers}, store, InMemoryCatalog(), idle_feed, brands=InMemoryBrands()
        )
    )


def event(event_type: str, position: int | None, event_id: int) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.UUID(int=event_id),
        event_type=event_type,
        event_version=1,
        aggregate_id=ORDER,
        occurred_at=AT,
        position=position,
        payload={"order_id": ORDER},
        correlation_id="req-1",
    )


def test_the_timeline_lists_the_events_in_the_order_they_happened():
    store = InMemoryEventStore()
    store.add(event("RefundRequested", 13, 1), AT + timedelta(seconds=2))
    store.add(event("OrderCancelled", 12, 2), AT + timedelta(seconds=5))

    response = api(store).get(f"/orders/{ORDER}/timeline")

    assert response.status_code == 200
    assert response.json() == {
        "order_id": ORDER,
        "events": [
            {
                "event_id": str(uuid.UUID(int=2)),
                "event_type": "OrderCancelled",
                "event_version": 1,
                "position": 12,
                "occurred_at": "2026-12-16T12:00:00Z",
                "recorded_at": "2026-12-16T12:00:05Z",
                "correlation_id": "req-1",
                "payload": {"order_id": ORDER},
            },
            {
                "event_id": str(uuid.UUID(int=1)),
                "event_type": "RefundRequested",
                "event_version": 1,
                "position": 13,
                "occurred_at": "2026-12-16T12:00:00Z",
                "recorded_at": "2026-12-16T12:00:02Z",
                "correlation_id": "req-1",
                "payload": {"order_id": ORDER},
            },
        ],
    }


def test_an_order_id_in_capitals_reads_the_same_timeline():
    store = InMemoryEventStore()
    store.add(event("OrderCreated", 10, 1), AT)

    response = api(store).get(f"/orders/{ORDER.upper()}/timeline")

    assert response.status_code == 200
    assert response.json()["order_id"] == ORDER
    assert [e["event_type"] for e in response.json()["events"]] == ["OrderCreated"]


def test_an_order_without_events_is_not_found():
    response = api(InMemoryEventStore()).get("/orders/desconocida/timeline")
    assert response.status_code == 404
    assert response.json() == {
        "error": "OrderTimelineNotFoundError",
        "detail": "No hay eventos registrados de la orden 'desconocida'",
    }


def test_an_unavailable_store_answers_503_without_its_details(json_logs):
    store = InMemoryEventStore(StoreUnavailableError("mongo-interno:27017 no responde"))
    client = api(store)
    configure_logging("DEBUG", json_logs.stream)  # create_app escribe a stdout; aquí se captura

    response = client.get(f"/orders/{ORDER}/timeline")

    assert response.status_code == 503
    assert response.json() == {
        "error": "StoreUnavailableError",
        "detail": "La auditoría no está disponible; reintentar",
    }
    [line] = [line for line in json_logs() if line["logger"] == "audit_catalog.timeline"]
    assert (line["level"], line["message"], line["error"]) == (
        "WARNING",
        "timeline.store.unavailable",
        "mongo-interno:27017 no responde",
    )


def test_openapi_documents_the_timeline():
    schema = api(InMemoryEventStore()).get("/openapi.json").json()
    operation = schema["paths"]["/orders/{order_id}/timeline"]["get"]
    assert set(operation["responses"]) == {"200", "404", "422", "503"}
