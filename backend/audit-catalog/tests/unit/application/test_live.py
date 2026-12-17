import uuid
from datetime import UTC, datetime

import pytest

from audit_catalog.application.live import (
    STOCK,
    Channel,
    ChannelKind,
    LiveHub,
    channel_of,
    find_order_channel,
)
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.events import RecordEvent
from audit_catalog.domain.errors import InvalidEventError, OrderTimelineNotFoundError
from audit_catalog.domain.events import AuditEvent
from tests.unit.fakes import InMemoryEventStore

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
AT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def event(event_type: str = "OrderPaid", aggregate_id: str = ORDER) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id=aggregate_id,
        occurred_at=AT,
        position=7,
        payload={},
        correlation_id=None,
    )


class Inbox:
    def __init__(self) -> None:
        self.received: list[tuple[Channel, AuditEvent]] = []

    def deliver(self, channel: Channel, delivered: AuditEvent) -> None:
        self.received.append((channel, delivered))


def test_order_events_go_to_the_channel_of_their_order():
    assert channel_of(event("OrderCancelled")) == Channel(ChannelKind.ORDER, ORDER)


def test_stock_adjustments_go_to_the_stock_channel():
    assert channel_of(event("StockAdjusted", "TSH-001")) == STOCK


def test_price_changes_go_to_no_channel_yet():
    assert channel_of(event("ProductPriceChanged", "TSH-001")) is None


def test_the_order_channel_uses_the_canonical_order_id():
    assert Channel.of_order(ORDER.upper().replace("-", "")) == Channel(ChannelKind.ORDER, ORDER)


def test_only_subscribers_of_the_channel_receive_the_event():
    hub, follower, other, stock = LiveHub(), Inbox(), Inbox(), Inbox()
    hub.subscribe(follower, Channel.of_order(ORDER))
    hub.subscribe(other, Channel.of_order(str(uuid.uuid4())))
    hub.subscribe(stock, STOCK)
    paid = event()

    assert hub.publish(paid) == 1
    assert follower.received == [(Channel.of_order(ORDER), paid)]
    assert other.received == stock.received == []


def test_an_event_without_subscribers_reaches_nobody():
    hub = LiveHub()
    assert hub.publish(event()) == 0
    assert hub.publish(event("ProductPriceChanged", "TSH-001")) == 0


def test_subscribing_twice_delivers_once():
    hub, follower = LiveHub(), Inbox()
    hub.subscribe(follower, STOCK)
    hub.subscribe(follower, STOCK)
    assert hub.publish(event("StockAdjusted", "TSH-001")) == 1
    assert len(follower.received) == 1


def test_unsubscribed_clients_stop_receiving_and_empty_channels_are_forgotten():
    hub, follower, stays = LiveHub(), Inbox(), Inbox()
    hub.subscribe(follower, STOCK)
    hub.subscribe(stays, STOCK)
    hub.unsubscribe(follower, STOCK)
    assert hub.publish(event("StockAdjusted", "TSH-001")) == 1
    assert follower.received == []

    hub.unsubscribe(stays, STOCK)
    assert hub.channels() == 0


def test_unsubscribing_from_an_unknown_channel_changes_nothing():
    hub, follower = LiveHub(), Inbox()
    hub.unsubscribe(follower, STOCK)
    assert hub.channels() == 0


def test_dropping_a_client_removes_all_its_subscriptions():
    hub, gone, stays = LiveHub(), Inbox(), Inbox()
    hub.subscribe(gone, STOCK)
    hub.subscribe(gone, Channel.of_order(ORDER))
    hub.subscribe(stays, STOCK)
    hub.drop(gone, [STOCK, Channel.of_order(ORDER), Channel.of_order(str(uuid.uuid4()))])
    assert hub.channels() == 1
    hub.publish(event())
    hub.publish(event("StockAdjusted", "TSH-001"))
    assert gone.received == []
    assert len(stays.received) == 1


def test_a_subscriber_may_leave_while_the_event_is_delivered():
    hub = LiveHub()

    class Leaves(Inbox):
        def deliver(self, channel: Channel, delivered: AuditEvent) -> None:
            super().deliver(channel, delivered)
            hub.unsubscribe(self, channel)

    first, second = Leaves(), Leaves()
    hub.subscribe(first, STOCK)
    hub.subscribe(second, STOCK)
    assert hub.publish(event("StockAdjusted", "TSH-001")) == 2
    assert len(first.received) == len(second.received) == 1
    assert hub.channels() == 0


def test_an_order_with_events_has_a_channel():
    store = InMemoryEventStore()
    store.add(event("OrderCreated"), AT)
    assert find_order_channel(store, ORDER.upper()) == Channel(ChannelKind.ORDER, ORDER)


def test_an_order_without_events_has_no_channel():
    with pytest.raises(OrderTimelineNotFoundError):
        find_order_channel(InMemoryEventStore(), ORDER)


def test_a_store_that_does_not_answer_is_reported():
    with pytest.raises(StoreUnavailableError):
        find_order_channel(InMemoryEventStore(StoreUnavailableError("caído")), ORDER)


def test_the_command_describes_the_domain_event():
    command = RecordEvent(
        event_id=uuid.uuid4(),
        event_type="OrderPaid",
        event_version=2,
        aggregate_id=ORDER,
        occurred_at=AT,
        position=3,
        payload={"amount": "10"},
        correlation_id="req-1",
    )
    described = command.to_event()
    assert (described.event_id, described.event_version, described.position) == (
        command.event_id,
        2,
        3,
    )
    assert described.payload == {"amount": "10"}
    assert described.correlation_id == "req-1"


def test_a_command_that_breaks_the_rules_is_not_an_event():
    command = RecordEvent(
        event_id=uuid.uuid4(),
        event_type="Unknown",
        event_version=1,
        aggregate_id=ORDER,
        occurred_at=AT,
        position=None,
        payload={},
        correlation_id=None,
    )
    with pytest.raises(InvalidEventError):
        command.to_event()
