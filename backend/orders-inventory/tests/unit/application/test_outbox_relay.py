"""Relay del outbox sobre fakes: orden, marca solo de lo confirmado y logs."""

from datetime import UTC, datetime

from orders_inventory.application import outbox_relay
from orders_inventory.application.correlation import current_request_id
from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.ports import OutboxMessage
from tests.unit.application.fakes import InMemoryOutbox, RecordingEventPublisher

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def message(position: int, correlation_id: str | None = "req-1") -> OutboxMessage:
    return OutboxMessage(
        event_id=f"evt-{position}",
        position=position,
        event_type="StockAdjusted",
        event_version=1,
        aggregate_id="TSH-001",
        payload={"change": position},
        correlation_id=correlation_id,
        occurred_at=NOW,
    )


def relay(outbox: InMemoryOutbox, publisher: RecordingEventPublisher, **kwargs: int) -> int:
    return relay_outbox(outbox, publisher, clock=lambda: NOW, **kwargs)


def test_publishes_pending_events_in_position_order_and_marks_them():
    outbox = InMemoryOutbox([message(3), message(1), message(2)])
    publisher = RecordingEventPublisher()

    assert relay(outbox, publisher) == 3

    assert [m.event_id for m in publisher.published] == ["evt-1", "evt-2", "evt-3"]
    assert outbox.published_at == dict.fromkeys(["evt-1", "evt-2", "evt-3"], NOW)
    assert outbox.commits == 1


def test_a_second_pass_publishes_nothing_again():
    outbox = InMemoryOutbox([message(1)])
    publisher = RecordingEventPublisher()
    relay(outbox, publisher)

    assert relay(outbox, publisher) == 0
    assert len(publisher.published) == 1
    assert outbox.commits == 1


def test_the_batch_size_limits_each_pass():
    outbox = InMemoryOutbox([message(1), message(2), message(3)])

    assert relay(outbox, RecordingEventPublisher(), batch_size=2) == 2
    assert outbox.claimed_limits == [2]
    assert set(outbox.published_at) == {"evt-1", "evt-2"}


def test_a_broker_failure_stops_the_pass_and_keeps_the_rest_pending():
    outbox = InMemoryOutbox([message(1), message(2), message(3)])
    publisher = RecordingEventPublisher(failing={"evt-2"})

    assert relay(outbox, publisher) == 1

    assert [m.event_id for m in publisher.published] == ["evt-1"]
    assert set(outbox.published_at) == {"evt-1"}

    publisher.failing.clear()
    assert relay(outbox, publisher) == 2
    assert [m.event_id for m in publisher.published] == ["evt-1", "evt-2", "evt-3"]


def test_when_nothing_is_confirmed_nothing_is_marked():
    outbox = InMemoryOutbox([message(1)])

    assert relay(outbox, RecordingEventPublisher(failing={"evt-1"})) == 0
    assert (outbox.published_at, outbox.commits) == ({}, 0)


def test_when_another_relay_has_the_turn_nothing_happens():
    outbox = InMemoryOutbox([message(1)], busy=True)
    publisher = RecordingEventPublisher()

    assert relay(outbox, publisher) == 0
    assert publisher.published == []


def test_each_publication_is_logged_with_event_and_correlation(json_logs):
    outbox = InMemoryOutbox([message(1), message(2, correlation_id=None)])
    publisher = RecordingEventPublisher(failing={"evt-2"})

    relay(outbox, publisher)

    lines = [line for line in json_logs() if line["logger"] == "orders_inventory.outbox"]
    assert [
        (line["message"], line["event_id"], line["correlation_id"], line["request_id"])
        for line in lines
    ] == [
        ("outbox.event.published", "evt-1", "req-1", "req-1"),
        ("outbox.event.publish_failed", "evt-2", None, None),
    ]
    assert lines[0]["event_type"] == "StockAdjusted"
    assert lines[1]["level"] == "WARNING"
    assert "evt-2" in lines[1]["error"]
    assert current_request_id() is None


def test_the_default_clock_is_utc_now():
    outbox = InMemoryOutbox([message(1)])
    before = datetime.now(UTC)

    relay_outbox(outbox, RecordingEventPublisher())

    assert before <= outbox.published_at["evt-1"] <= outbox_relay.utc_now()
