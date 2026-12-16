import uuid
from datetime import UTC, datetime, timedelta

from audit_catalog.domain.events import AuditEvent, RecordedEvent, canonical_order_id, chronological

AT = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def recorded(
    name: str, position: int | None, occurred_at: datetime = AT, id_: int = 0
) -> RecordedEvent:
    event = AuditEvent(
        event_id=uuid.UUID(int=id_),
        event_type="OrderCreated",
        event_version=1,
        aggregate_id="order-1",
        occurred_at=occurred_at,
        position=position,
        payload={"name": name},
        correlation_id=None,
    )
    # recorded_at al revés del orden real: no debe influir.
    return RecordedEvent(event=event, recorded_at=AT - timedelta(seconds=position or 0))


def names(events: list[RecordedEvent]) -> list[object]:
    return [e.event.payload["name"] for e in chronological(events)]


def test_the_position_orders_even_against_the_instant():
    """El reloj de orders-inventory puede repetir o retroceder; la posición no."""
    events = [
        recorded("c", 3, AT - timedelta(minutes=1)),
        recorded("a", 1, AT + timedelta(minutes=1)),
        recorded("b", 2, AT),
    ]
    assert names(events) == ["a", "b", "c"]


def test_a_position_wins_over_a_lower_event_id():
    assert names([recorded("b", 9, id_=1), recorded("a", 2, id_=9)]) == ["a", "b"]


def test_events_without_position_come_before_the_first_position():
    events = [
        recorded("con posición", 1, AT - timedelta(hours=1)),
        recorded("antiguo", None, AT),
    ]
    assert names(events) == ["antiguo", "con posición"]


def test_events_without_position_follow_their_instant_then_their_id():
    events = [
        recorded("d", None, AT + timedelta(seconds=1), id_=1),
        recorded("c", None, AT, id_=3),
        recorded("a", None, AT - timedelta(seconds=1), id_=9),
        recorded("b", None, AT, id_=2),
    ]
    assert names(events) == ["a", "b", "c", "d"]


def test_nothing_to_order_is_an_empty_timeline():
    assert chronological([]) == []


def test_an_order_id_is_written_as_orders_inventory_writes_it():
    canonical = "9b2f7c1e-0000-4000-8000-000000000042"
    assert canonical_order_id(canonical) == canonical
    assert canonical_order_id(canonical.upper()) == canonical
    assert canonical_order_id(canonical.replace("-", "")) == canonical


def test_what_is_not_a_uuid_is_kept_as_is():
    assert canonical_order_id("no-existe") == "no-existe"
