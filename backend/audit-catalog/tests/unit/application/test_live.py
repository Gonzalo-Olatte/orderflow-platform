import itertools
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from audit_catalog.application.live import (
    STOCK,
    Channel,
    ChannelKind,
    LiveHub,
    RecentEvents,
    ResumeUnavailableError,
    Subscription,
    SubscriptionKind,
    channels_of,
    find_order_channel,
    replay_key,
)
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.events import RecordEvent
from audit_catalog.domain.errors import InvalidEventError, OrderTimelineNotFoundError
from audit_catalog.domain.events import PRODUCT_EVENTS, AuditEvent
from tests.unit.fakes import InMemoryEventStore

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
AT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


POSITIONS = itertools.count(1)


def event(
    event_type: str = "OrderPaid", aggregate_id: str = ORDER, event_id: uuid.UUID | None = None
) -> AuditEvent:
    return AuditEvent(
        event_id=event_id or uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id=aggregate_id,
        occurred_at=AT,
        position=next(POSITIONS),  # única y creciente, como la del outbox
        payload={},
        correlation_id=None,
    )


class Inbox:
    def __init__(self) -> None:
        self.received: list[tuple[Channel, AuditEvent]] = []

    def deliver(self, channel: Channel, delivered: AuditEvent) -> None:
        self.received.append((channel, delivered))


def test_order_events_go_to_the_channel_of_their_order():
    assert channels_of(event("OrderCancelled")) == (Channel(ChannelKind.ORDER, ORDER),)


@pytest.mark.parametrize("event_type", sorted(PRODUCT_EVENTS))
def test_product_events_go_to_the_stock_channel_and_then_to_their_product(event_type):
    assert channels_of(event(event_type, "tsh-001")) == (
        STOCK,
        Channel(ChannelKind.PRODUCT, sku="TSH-001"),
    )


def test_a_product_event_with_an_invalid_sku_has_no_product_channel():
    assert channels_of(event("ProductPriceChanged", "x")) == (STOCK,)
    assert channels_of(event("StockAdjusted", "x")) == (STOCK,)


def test_the_order_channel_uses_the_canonical_order_id():
    assert Channel.of_order(ORDER.upper().replace("-", "")) == Channel(ChannelKind.ORDER, ORDER)


def test_subscriptions_and_their_channels():
    assert Subscription.order(ORDER.upper()).channels() == {Channel.of_order(ORDER)}
    assert Subscription.stock().channels() == {STOCK}
    cart = Subscription.cart(["tsh-001", "MUG-002", "TSH-001"])
    assert cart.skus == {"TSH-001", "MUG-002"}
    assert cart.channels() == {Channel.of_product("TSH-001"), Channel.of_product("MUG-002")}
    # El carrito es una sola suscripción, cualesquiera sean sus SKU.
    assert cart.key == Subscription.cart(["SOC-003"]).key == (SubscriptionKind.CART, None)
    assert Subscription.order(ORDER).key == (SubscriptionKind.ORDER, ORDER)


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


def test_product_events_reach_the_catalog_and_only_the_carts_that_hold_the_sku():
    hub, holder, other, stock = LiveHub(), Inbox(), Inbox(), Inbox()
    for channel in Subscription.cart(["TSH-001", "MUG-002"]).channels():
        hub.subscribe(holder, channel)
    hub.subscribe(other, Channel.of_product("SOC-003"))
    hub.subscribe(stock, STOCK)
    price, adjusted = event("ProductPriceChanged", "TSH-001"), event("StockAdjusted", "MUG-002")

    assert hub.publish(price) == 2
    assert hub.publish(adjusted) == 2
    assert holder.received == [
        (Channel.of_product("TSH-001"), price),
        (Channel.of_product("MUG-002"), adjusted),
    ]
    assert other.received == []
    assert stock.received == [(STOCK, price), (STOCK, adjusted)]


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


def test_recent_events_keep_the_order_in_which_they_were_read():
    recent = RecentEvents(3)
    first, second, third = event(), event(), event()
    assert [recent.append(each) for each in (first, second, third, second)] == [
        True,
        True,
        True,
        False,  # la reentrega no se repite
    ]
    assert len(recent) == 3
    assert recent.find(second.event_id) is second
    assert recent.after(first.event_id) == [second, third]
    assert recent.after(third.event_id) == []


def test_the_oldest_events_are_forgotten_when_the_history_is_full():
    recent = RecentEvents(2)
    first, second, third = event(), event(), event()
    for each in (first, second, third):
        recent.append(each)
    with pytest.raises(ResumeUnavailableError):
        recent.after(first.event_id)
    assert recent.after(second.event_id) == [third]


def test_after_a_gap_nothing_earlier_can_be_resumed():
    recent = RecentEvents(5)
    before, after_gap = event(), event()
    recent.append(before)
    recent.forget()
    recent.append(after_gap)
    with pytest.raises(ResumeUnavailableError):
        recent.after(before.event_id)
    assert recent.after(after_gap.event_id) == []
    assert len(recent) == 1


def reading_hub() -> LiveHub:
    hub = LiveHub()
    hub.start_reading()
    return hub


def test_missed_lists_the_later_events_of_the_given_channels_in_order():
    hub = reading_hub()
    seen = event("OrderCreated")
    other_order = event(aggregate_id=str(uuid.uuid4()))
    paid = event("OrderPaid")
    adjusted = event("StockAdjusted", "TSH-001")
    price = event("ProductPriceChanged", "MUG-002")
    for each in (seen, other_order, paid, adjusted, price):
        hub.publish(each)
    channels = frozenset({Channel.of_order(ORDER), STOCK, Channel.of_product("TSH-001")})

    assert hub.missed(seen.event_id, channels) == [
        (Channel.of_order(ORDER), paid),
        (STOCK, adjusted),
        (Channel.of_product("TSH-001"), adjusted),
        (STOCK, price),
    ]
    assert hub.missed(price.event_id, channels) == []


def test_missed_refuses_an_unknown_event():
    hub = reading_hub()
    seen = event()
    hub.publish(seen)
    hub.publish(event())
    hub.publish(event())
    channels = frozenset({Channel.of_order(ORDER)})
    assert len(hub.missed(seen.event_id, channels)) == 2
    with pytest.raises(ResumeUnavailableError, match="no conserva ese evento"):
        hub.missed(uuid.uuid4(), channels)


def test_a_redelivered_event_is_not_delivered_again():
    hub, follower = LiveHub(), Inbox()
    hub.subscribe(follower, Channel.of_order(ORDER))
    paid = event()
    assert hub.publish(paid) == 1
    assert hub.publish(paid) == 0
    assert follower.received == [(Channel.of_order(ORDER), paid)]


def test_missed_is_unavailable_while_the_hub_is_not_reading_its_queue():
    hub = LiveHub()
    seen = event()
    hub.publish(seen)
    channels = frozenset({Channel.of_order(ORDER)})
    with pytest.raises(ResumeUnavailableError, match="no está leyendo"):
        hub.missed(seen.event_id, channels)

    hub.start_reading()
    assert hub.reading
    hub.publish(seen := event())
    later = event()
    hub.publish(later)
    assert hub.missed(seen.event_id, channels) == [(Channel.of_order(ORDER), later)]

    # RabbitMQ se cae: lo que reciba después no cuenta, y nada anterior sirve de cursor.
    hub.stop_reading()
    assert (hub.reading, len(hub.recent)) == (False, 0)
    with pytest.raises(ResumeUnavailableError, match="no está leyendo"):
        hub.missed(seen.event_id, channels)

    # Al volver a leer, el historial empieza de cero.
    hub.start_reading()
    with pytest.raises(ResumeUnavailableError, match="no conserva ese evento"):
        hub.missed(seen.event_id, channels)


def test_missed_includes_the_deliveries_of_the_cursor_after_the_channel_it_arrived_on():
    hub = reading_hub()
    adjusted = event("StockAdjusted", "TSH-001")
    price = event("ProductPriceChanged", "TSH-001")
    hub.publish(adjusted)
    hub.publish(price)
    product = Channel.of_product("TSH-001")
    both = frozenset({STOCK, product})

    # Llegó por stock y la conexión se cortó antes de la entrega al carrito: también falta esa.
    assert hub.missed(adjusted.event_id, both, received_on=ChannelKind.STOCK) == [
        (product, adjusted),
        (STOCK, price),
        (product, price),
    ]
    # Llegó por el carrito, la última de sus entregas: solo falta lo posterior.
    later = [(STOCK, price), (product, price)]
    assert hub.missed(adjusted.event_id, both, received_on=ChannelKind.PRODUCT) == later
    # Sin canal, como antes: lo posterior.
    assert hub.missed(adjusted.event_id, both) == later
    # Un canal por el que el evento no sale, o uno no suscrito, no agrega nada.
    assert hub.missed(adjusted.event_id, both, received_on=ChannelKind.ORDER) == later
    only_stock = frozenset({STOCK})
    assert hub.missed(adjusted.event_id, only_stock, received_on=ChannelKind.STOCK) == later[:1]
    # Con un cambio de precio pasa lo mismo: al carrito le llega después que al catálogo.
    assert hub.missed(price.event_id, both, received_on=ChannelKind.STOCK) == [(product, price)]


def test_replay_keeps_every_order_event_and_only_the_last_of_each_type_per_product():
    adjusted, price = event("StockAdjusted", "TSH-001"), event("ProductPriceChanged", "TSH-001")
    product = Channel.of_product("TSH-001")
    assert replay_key(Channel.of_order(ORDER), event()) is None
    assert replay_key(STOCK, adjusted) == (STOCK, "stock", "TSH-001")
    # En el canal de stock, cada SKU por separado.
    assert replay_key(STOCK, event("StockAdjusted", "MUG-002")) == (
        STOCK,
        "stock",
        "MUG-002",
    )
    assert replay_key(product, adjusted) == (product, "stock", "TSH-001")
    # Una reserva o una liberación reemplaza al ajuste: las tres dicen cuánto queda disponible.
    for other in ("StockReserved", "StockReleased"):
        assert replay_key(product, event(other, "TSH-001")) == replay_key(product, adjusted)
    # El precio es otro dato: no reemplaza al stock ni al revés, en ninguno de los dos canales.
    for channel in (STOCK, product):
        assert replay_key(channel, price) == (channel, "ProductPriceChanged", "TSH-001")


def positioned(event_type: str, aggregate_id: str, position: int | None) -> AuditEvent:
    return replace(event(event_type, aggregate_id), position=position)


def test_an_older_product_notice_is_not_delivered_nor_resumed():
    """3.8.1: tras una caída de MongoDB el consumidor puede anunciar un ajuste viejo después del
    nuevo; el carrito y el canal de stock se quedan con el último estado."""
    hub, cart, stock = LiveHub(), Inbox(), Inbox()
    hub.start_reading()
    hub.subscribe(cart, Channel.of_product("TSH-001"))
    hub.subscribe(stock, STOCK)
    seen = positioned("ProductPriceChanged", "MUG-002", 1)
    hub.publish(seen)
    newer = positioned("StockAdjusted", "TSH-001", 20)
    older = positioned("StockAdjusted", "TSH-001", 10)
    price = positioned("ProductPriceChanged", "TSH-001", 15)  # otro tipo: no compite

    stock.received.clear()
    assert hub.publish(newer) == 2
    assert hub.publish(older) == 0
    assert hub.publish(price) == 2
    # Un precio más viejo que el último tampoco sale por ningún canal.
    assert hub.publish(positioned("ProductPriceChanged", "TSH-001", 12)) == 0
    assert [e for _, e in cart.received] == [newer, price]
    assert [e for _, e in stock.received] == [newer, price]
    # Tampoco entra al historial: reanudar no lo reenvía.
    resumed = hub.missed(seen.event_id, frozenset({Channel.of_product("TSH-001")}))
    assert [e for _, e in resumed] == [newer, price]


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("StockAdjusted", "StockReserved"),
        ("StockReserved", "StockReleased"),
        ("StockReleased", "StockAdjusted"),
    ],
)
def test_an_older_stock_notice_of_another_type_does_not_undo_the_latest(older, newer):
    """El disponible es uno solo: un ajuste viejo que llega tarde no pisa la reserva posterior."""
    hub, cart = LiveHub(), Inbox()
    hub.subscribe(cart, Channel.of_product("TSH-001"))
    latest = positioned(newer, "TSH-001", 20)

    assert hub.publish(latest) == 1
    assert hub.publish(positioned(older, "TSH-001", 10)) == 0
    assert [e for _, e in cart.received] == [latest]


def test_the_latest_position_survives_a_broker_outage():
    hub, stock = LiveHub(), Inbox()
    hub.subscribe(stock, STOCK)
    hub.start_reading()
    hub.publish(positioned("StockAdjusted", "TSH-001", 20))
    hub.stop_reading()
    hub.start_reading()
    assert hub.publish(positioned("StockAdjusted", "TSH-001", 10)) == 0
    # El mismo evento anunciado otra vez tras el corte (el historial se vació) tampoco se repite.
    assert hub.publish(positioned("StockAdjusted", "TSH-001", 20)) == 0


def test_a_notice_of_an_invalid_sku_is_still_kept_in_order_on_the_stock_channel():
    hub, stock = LiveHub(), Inbox()
    hub.subscribe(stock, STOCK)
    assert hub.publish(positioned("StockAdjusted", "no es un sku", 20)) == 1
    assert hub.publish(positioned("StockAdjusted", "no es un sku", 10)) == 0


def test_order_events_and_notices_without_position_are_always_delivered():
    hub, follower, stock = LiveHub(), Inbox(), Inbox()
    hub.subscribe(follower, Channel.of_order(ORDER))
    hub.subscribe(stock, STOCK)
    assert hub.publish(positioned("OrderDispatched", ORDER, 30)) == 1
    assert hub.publish(positioned("OrderPaid", ORDER, 20)) == 1
    hub.publish(positioned("StockAdjusted", "TSH-001", 20))
    assert hub.publish(positioned("StockAdjusted", "TSH-001", None)) == 1
