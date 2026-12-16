import uuid
from datetime import UTC, datetime, timedelta

import pytest

from audit_catalog.application.use_cases.events import RecordEvent, record_event, utc_now
from audit_catalog.domain.errors import InvalidEventError
from tests.unit.fakes import InMemoryEventStore

NOW = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)


def command(event_type: str = "OrderCreated") -> RecordEvent:
    return RecordEvent(
        event_id=uuid.UUID(int=1),
        event_type=event_type,
        event_version=1,
        aggregate_id="order-1",
        occurred_at=NOW - timedelta(seconds=1),
        position=7,
        payload={"order_id": "order-1"},
        correlation_id="req-1",
    )


def test_a_new_event_is_recorded_with_its_instant():
    store = InMemoryEventStore()

    assert record_event(store, command(), clock=lambda: NOW) is True

    [(event, recorded_at)] = store.events.values()
    assert recorded_at == NOW
    assert (event.event_id, event.event_type, event.event_version) == (
        uuid.UUID(int=1),
        "OrderCreated",
        1,
    )
    assert (event.order_id, event.occurred_at) == ("order-1", NOW - timedelta(seconds=1))
    assert event.position == 7
    assert (event.payload, event.correlation_id) == ({"order_id": "order-1"}, "req-1")


def test_a_repeated_event_is_recorded_once():
    store = InMemoryEventStore()
    assert [record_event(store, command()) for _ in range(3)] == [True, False, False]
    assert len(store.events) == 1


def test_an_unknown_type_is_not_recorded():
    store = InMemoryEventStore()
    with pytest.raises(InvalidEventError):
        record_event(store, command("OrderTeleported"))
    assert store.events == {}


def test_the_default_clock_is_utc():
    assert utc_now().utcoffset() == timedelta(0)
