"""Repositorio de eventos contra MongoDB real."""

import threading
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pymongo.errors import WriteError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.persistence.event_store import (
    EVENTS,
    MongoEventStore,
    create_client,
)
from tests.integration.conftest import mongo_test_settings

NOW = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)


def event(event_type: str = "OrderCreated", **payload: Any) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id="order-1",
        occurred_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone(timedelta(hours=-3))),
        position=5,
        payload=payload,
        correlation_id="req-1",
    )


@pytest.fixture
def store(mongo_client, test_db) -> MongoEventStore:
    store = MongoEventStore(mongo_client, test_db.name)
    store.prepare()
    store.prepare()  # repetirlo no falla
    return store


def test_the_event_is_stored_complete(store, test_db):
    created = event(lines=[{"sku": "TSH-001", "quantity": 2}])
    assert store.add(created, NOW) is True

    [document] = test_db[EVENTS].find({}, {"_id": 0})
    assert {**document, "occurred_at": None, "recorded_at": None} == {
        "event_id": str(created.event_id),
        "event_type": "OrderCreated",
        "event_version": 1,
        "aggregate_id": "order-1",
        "order_id": "order-1",
        "occurred_at": None,
        "position": 5,
        "correlation_id": "req-1",
        "payload": {"lines": [{"sku": "TSH-001", "quantity": 2}]},
        "recorded_at": None,
    }
    assert document["occurred_at"].replace(tzinfo=UTC) == datetime(2026, 12, 14, 15, tzinfo=UTC)


def test_simultaneous_deliveries_of_one_event_store_it_once(store, test_db):
    repeated = event()
    barrier = threading.Barrier(8)
    results: list[bool] = []

    def deliver() -> None:
        barrier.wait(timeout=5)
        results.append(store.add(repeated, NOW))

    threads = [threading.Thread(target=deliver) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(results) == [False] * 7 + [True]
    assert test_db[EVENTS].count_documents({}) == 1


def test_an_unreachable_server_is_reported_as_unavailable():
    with create_client(mongo_test_settings(port=1), timeout=0.2) as client:
        store = MongoEventStore(client, "unreachable")
        with pytest.raises(StoreUnavailableError, match="no está disponible"):
            store.prepare()
        with pytest.raises(StoreUnavailableError, match="no confirmó"):
            store.add(event(), NOW)


def test_wrong_credentials_are_an_outage_and_not_a_bad_event():
    """Si se tomara como falla del evento, todos acabarían en la cola de rechazados."""
    settings = mongo_test_settings(password="otra")
    with create_client(settings, timeout=2) as client, pytest.raises(StoreUnavailableError):
        MongoEventStore(client, "x").add(event(), NOW)


def test_a_document_the_server_refuses_is_not_an_outage(store):
    nested: dict[str, Any] = {}
    for _ in range(190):
        nested = {"n": nested}
    with pytest.raises(WriteError):
        store.add(event(nested=nested), NOW)
