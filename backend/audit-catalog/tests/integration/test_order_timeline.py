"""Línea de tiempo contra MongoDB real: mismo contrato, documentos antiguos e índice."""

import uuid
from datetime import timedelta

import pytest

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.timeline import get_order_timeline
from audit_catalog.infrastructure.persistence.event_store import (
    EVENTS,
    MongoEventStore,
    create_client,
)
from tests.contracts.event_reader_contract import AT, ORDER, EventReaderContract, event, types
from tests.integration.conftest import mongo_test_settings


class TestMongoEventReader(EventReaderContract):
    @pytest.fixture
    def store(self, mongo_client, test_db):
        store = MongoEventStore(mongo_client, test_db.name)
        store.prepare()
        return store


@pytest.fixture
def store(mongo_client, test_db) -> MongoEventStore:
    store = MongoEventStore(mongo_client, test_db.name)
    store.prepare()
    return store


def test_a_document_stored_before_the_position_existed_is_read(store, test_db):
    """Los documentos de la 3.2 no tienen el campo: se leen como sin posición."""
    test_db[EVENTS].insert_one(
        {
            "event_id": str(uuid.uuid4()),
            "event_type": "OrderCreated",
            "event_version": 1,
            "aggregate_id": ORDER,
            "order_id": ORDER,
            "occurred_at": AT - timedelta(minutes=1),
            "correlation_id": None,
            "payload": {},
            "recorded_at": AT,
        }
    )
    store.add(event("OrderPaid", 7), AT)

    [legacy, paid] = get_order_timeline(store, ORDER)

    assert (legacy.event.event_type, legacy.event.position) == ("OrderCreated", None)
    assert (paid.event.event_type, paid.event.position) == ("OrderPaid", 7)
    assert types(store) == ["OrderCreated", "OrderPaid"]


def test_the_timeline_is_read_through_the_order_index(store, test_db):
    indexes = test_db[EVENTS].index_information()
    assert indexes["ix_events_order_id_position"]["key"] == [("order_id", 1), ("position", 1)]

    plan = test_db.command(
        "explain", {"find": EVENTS, "filter": {"order_id": ORDER}}, verbosity="queryPlanner"
    )
    assert "ix_events_order_id_position" in str(plan["queryPlanner"]["winningPlan"])


def test_an_unreachable_server_is_reported_as_unavailable():
    settings = mongo_test_settings(port=1)
    with (
        create_client(settings, timeout=0.2) as client,
        pytest.raises(StoreUnavailableError, match="no respondió"),
    ):
        MongoEventStore(client, "unreachable").events_of_order(ORDER)
