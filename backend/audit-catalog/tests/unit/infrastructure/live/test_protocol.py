import json
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from audit_catalog.application.live import Channel, ChannelKind, Subscription, SubscriptionKind
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.live import protocol
from audit_catalog.infrastructure.live.protocol import (
    Ack,
    ErrorCode,
    Ping,
    ProtocolError,
    Resume,
    Subscribe,
    Unsubscribe,
    parse_client_message,
)

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"


def problem(text: str) -> ProtocolError:
    with pytest.raises(ProtocolError) as raised:
        parse_client_message(text)
    assert raised.value.code is ErrorCode.INVALID_MESSAGE
    return raised.value


def test_reads_each_client_message():
    assert parse_client_message('{"type": "ping"}') == Ping(type="ping")
    assert parse_client_message('{"type": "subscribe", "channel": "stock", "id": "s1"}') == (
        Subscribe(type="subscribe", channel=SubscriptionKind.STOCK, id="s1")
    )
    unsubscribe = parse_client_message(
        json.dumps({"type": "unsubscribe", "channel": "order", "order_id": ORDER})
    )
    assert isinstance(unsubscribe, Unsubscribe)
    assert unsubscribe.to_subscription() == Subscription.order(ORDER)
    event_id = uuid.uuid4()
    assert parse_client_message(json.dumps({"type": "ack", "event_id": str(event_id)})) == Ack(
        type="ack", event_id=event_id
    )


def test_the_channel_of_a_request_is_canonical():
    subscribe = parse_client_message(
        json.dumps({"type": "subscribe", "channel": "order", "order_id": ORDER.upper()})
    )
    assert isinstance(subscribe, Subscribe)
    assert subscribe.to_subscription() == Subscription.order(ORDER)
    stock = parse_client_message('{"type": "subscribe", "channel": "stock"}')
    assert isinstance(stock, Subscribe)
    assert stock.to_subscription() == Subscription.stock()


def test_a_cart_subscription_carries_its_skus_in_canonical_form():
    cart = parse_client_message(
        json.dumps({"type": "subscribe", "channel": "cart", "skus": ["tsh-001", " MUG-002 "]})
    )
    assert isinstance(cart, Subscribe)
    assert cart.to_subscription() == Subscription.cart(["TSH-001", "MUG-002"])
    leave = parse_client_message('{"type": "unsubscribe", "channel": "cart"}')
    assert isinstance(leave, Unsubscribe)
    assert leave.to_subscription().key == (SubscriptionKind.CART, None)
    stock = parse_client_message('{"type": "unsubscribe", "channel": "stock"}')
    assert isinstance(stock, Unsubscribe)
    assert stock.to_subscription() == Subscription.stock()


def test_a_full_cart_fits_in_one_message():
    skus = [f"SKU-{n:028d}" for n in range(protocol.MAX_CART_SKUS)]
    text = json.dumps({"type": "subscribe", "channel": "cart", "skus": skus})
    assert len(text.encode()) < 12_288
    cart = parse_client_message(text)
    assert isinstance(cart, Subscribe)
    assert len(cart.to_subscription().skus) == protocol.MAX_CART_SKUS


def test_reads_a_resume_with_the_subscriptions_to_restore():
    event_id = uuid.uuid4()
    resume = parse_client_message(
        json.dumps(
            {
                "type": "resume",
                "event_id": str(event_id),
                "subscriptions": [
                    {"channel": "order", "order_id": ORDER.upper()},
                    {"channel": "stock"},
                    {"channel": "cart", "skus": ["tsh-001"]},
                ],
                "id": "r1",
            }
        )
    )
    assert isinstance(resume, Resume)
    assert (resume.event_id, resume.id) == (event_id, "r1")
    assert [request.to_subscription() for request in resume.subscriptions] == [
        Subscription.order(ORDER),
        Subscription.stock(),
        Subscription.cart(["TSH-001"]),
    ]
    assert resume.received_on() is None


@pytest.mark.parametrize(
    ("channel", "kind"),
    [("order", ChannelKind.ORDER), ("stock", ChannelKind.STOCK), ("cart", ChannelKind.PRODUCT)],
)
def test_resume_may_say_the_channel_its_event_arrived_on(channel, kind):
    resume = parse_client_message(
        json.dumps(
            {
                "type": "resume",
                "event_id": str(uuid.uuid4()),
                "subscriptions": [{"channel": "stock"}],
                "channel": channel,
            }
        )
    )
    assert isinstance(resume, Resume)
    assert resume.received_on() is kind


@pytest.mark.parametrize("text", ["no es json", "NaN", '{"type": "ping"', "[" * 100_000])
def test_text_that_is_not_json_is_rejected(text):
    assert problem(text).detail == "El mensaje no es JSON válido"


@pytest.mark.parametrize(
    ("message", "detail"),
    [
        ([], "mensaje: debe ser un objeto JSON"),
        ({}, "type: falta el tipo del mensaje"),
        ({"type": "borrar"}, "type: tipo de mensaje desconocido"),
        ({"type": "subscribe"}, "channel: Field required"),
        (
            {"type": "subscribe", "channel": "carrito"},
            "channel: Input should be 'order', 'stock' or 'cart'",
        ),
        (
            {"type": "subscribe", "channel": "cart"},
            "mensaje: skus va solo, y siempre, con channel cart",
        ),
        (
            {"type": "subscribe", "channel": "stock", "skus": ["TSH-001"]},
            "mensaje: skus va solo, y siempre, con channel cart",
        ),
        (
            {"type": "subscribe", "channel": "cart", "skus": None},
            "mensaje: skus va solo, y siempre, con channel cart",
        ),
        (
            {"type": "subscribe", "channel": "cart", "skus": []},
            "skus: Tuple should have at least 1 item after validation, not 0",
        ),
        (
            {"type": "subscribe", "channel": "cart", "skus": ["SECRETO-ñ"]},
            "skus: cada SKU debe tener de 3 a 32 caracteres: letras, dígitos o guiones",
        ),
        (
            {"type": "subscribe", "channel": "cart", "skus": ["A" * 65]},
            "skus.0: String should have at most 64 characters; skus: Tuple should have at least "
            "1 item after validation, not 0",
        ),
        (
            {"type": "subscribe", "channel": "cart", "skus": ["TSH-001"] * 151},
            "skus: Tuple should have at most 150 items after validation, not 151",
        ),
        (
            {"type": "unsubscribe", "channel": "cart", "skus": ["TSH-001"]},
            "skus: Extra inputs are not permitted",
        ),
        (
            {"type": "unsubscribe", "channel": "stock", "order_id": ORDER},
            "mensaje: order_id va solo, y siempre, con channel order",
        ),
        (
            {"type": "resume", "event_id": str(uuid.UUID(int=1)), "subscriptions": []},
            "subscriptions: Tuple should have at least 1 item after validation, not 0",
        ),
        (
            {
                "type": "resume",
                "event_id": str(uuid.UUID(int=1)),
                "subscriptions": [{"channel": "stock"}, {"channel": "stock"}],
            },
            "mensaje: subscriptions: hay una suscripción repetida",
        ),
        (
            {"type": "resume", "event_id": "x", "subscriptions": [{"channel": "stock"}]},
            "event_id: debe ser un UUID",
        ),
        (
            {"type": "resume", "event_id": str(uuid.UUID(int=1)), "subscriptions": [{}]},
            "subscriptions.0.channel: Field required; subscriptions: Tuple should have at least "
            "1 item after validation, not 0",
        ),
        (
            {"type": "subscribe", "channel": "order"},
            "mensaje: order_id va solo, y siempre, con channel order",
        ),
        (
            {"type": "subscribe", "channel": "stock", "order_id": ORDER},
            "mensaje: order_id va solo, y siempre, con channel order",
        ),
        (
            {"type": "subscribe", "channel": "order", "order_id": "x" * 65},
            "order_id: String should have at most 64 characters",
        ),
        ({"type": "ack", "event_id": "secreto"}, "event_id: debe ser un UUID"),
        ({"type": "ping", "extra": 1}, "extra: Extra inputs are not permitted"),
        ({"type": "ping", "id": 5}, "id: Input should be a valid string"),
    ],
)
def test_messages_that_break_the_schema_name_the_field_but_not_the_value(message, detail):
    assert problem(json.dumps(message)).detail == detail


def test_the_id_of_an_invalid_message_is_echoed_when_it_is_valid():
    assert problem('{"type": "borrar", "id": "r-1"}').request_id == "r-1"
    assert problem('{"type": "borrar", "id": ""}').request_id is None
    assert problem(json.dumps({"type": "borrar", "id": "x" * 65})).request_id is None
    assert problem('{"type": "borrar", "id": 7}').request_id is None
    assert problem("[1]").request_id is None


def test_server_messages():
    order = Subscription.order(ORDER)
    assert json.loads(protocol.subscribed(order, "s1")) == {
        "type": "subscribed",
        "channel": "order",
        "order_id": ORDER,
        "id": "s1",
    }
    assert json.loads(protocol.unsubscribed(Subscription.stock(), None)) == {
        "type": "unsubscribed",
        "channel": "stock",
        "order_id": None,
        "id": None,
    }
    assert json.loads(protocol.subscribed(Subscription.cart(["TSH-001", "MUG-002"]), None)) == {
        "type": "subscribed",
        "channel": "cart",
        "order_id": None,
        "skus": ["MUG-002", "TSH-001"],
        "id": None,
    }
    assert json.loads(protocol.unsubscribed(Subscription(SubscriptionKind.CART), "u")) == {
        "type": "unsubscribed",
        "channel": "cart",
        "order_id": None,
        "id": "u",
    }
    now = datetime(2026, 12, 17, 12, 0, 1, tzinfo=UTC)
    assert json.loads(protocol.pong("p1", now)) == {
        "type": "pong",
        "id": "p1",
        "server_time": "2026-12-17T12:00:01Z",
    }
    assert set(json.loads(protocol.pong(None))) == {"type", "id", "server_time"}
    missing = ProtocolError(ErrorCode.ORDER_NOT_FOUND, "No hay eventos", "r1")
    resumed = protocol.resumed(
        [Subscription.stock(), Subscription.cart(["TSH-001"])],
        [(Subscription.order(ORDER), missing)],
        True,
        2,
        "r1",
    )
    assert json.loads(resumed) == {
        "type": "resumed",
        "complete": True,
        "replayed": 2,
        "subscriptions": [
            {"channel": "stock", "order_id": None},
            {"channel": "cart", "order_id": None, "skus": ["TSH-001"]},
        ],
        "failed": [
            {
                "channel": "order",
                "order_id": ORDER,
                "code": "order_not_found",
                "detail": "No hay eventos",
            }
        ],
        "id": "r1",
    }
    assert json.loads(
        protocol.error(ProtocolError(ErrorCode.ORDER_NOT_FOUND, "No hay eventos", "s2"))
    ) == {"type": "error", "code": "order_not_found", "detail": "No hay eventos", "id": "s2"}


def test_the_event_message_carries_the_event():
    event_id = uuid.uuid4()
    paid = AuditEvent(
        event_id=event_id,
        event_type="OrderPaid",
        event_version=1,
        aggregate_id=ORDER,
        occurred_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        position=9,
        payload={"amount": "9990"},
        correlation_id="req-1",
    )
    assert json.loads(protocol.event_message(Channel.of_order(ORDER), paid)) == {
        "type": "event",
        "channel": "order",
        "order_id": ORDER,
        "event": {
            "event_id": str(event_id),
            "event_type": "OrderPaid",
            "event_version": 1,
            "aggregate_id": ORDER,
            "position": 9,
            "occurred_at": "2026-12-17T12:00:00Z",
            "correlation_id": "req-1",
            "payload": {"amount": "9990"},
        },
        "seconds_left": None,
    }


def created(pay_until: object) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type="OrderCreated",
        event_version=1,
        aggregate_id=ORDER,
        occurred_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        position=1,
        payload={"pay_until": pay_until},
        correlation_id=None,
    )


NOW = datetime(2026, 12, 17, 12, 5, 0, 400_000, tzinfo=UTC)


@pytest.mark.parametrize(
    ("pay_until", "left"),
    [
        ("2026-12-17T12:20:00+00:00", 899),  # 14 min 59,6 s: el segundo en curso no cuenta
        ("2026-12-17T09:20:00-03:00", 899),  # otra zona horaria, el mismo instante
        ("2026-12-17T12:00:00+00:00", 0),  # vencido: nunca negativo
        ("2026-12-17T12:20:00", None),  # sin zona horaria: no se puede calcular
        ("no es una fecha", None),
        (None, None),
    ],
)
def test_order_created_carries_the_seconds_left_to_pay_at_sending_time(pay_until, left):
    message = json.loads(protocol.event_message(Channel.of_order(ORDER), created(pay_until), NOW))
    assert message["seconds_left"] == left


def test_seconds_left_is_computed_when_the_message_is_sent():
    pending = created("2999-01-01T00:00:00+00:00")
    left = protocol.seconds_left(pending)
    assert left is not None
    assert left > 0


def product_event(event_type: str, payload: dict[str, object]) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.UUID(int=7),
        event_type=event_type,
        event_version=1,
        aggregate_id="TSH-001",
        occurred_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        position=11,
        payload=payload,
        correlation_id=None,
    )


def test_a_price_change_becomes_a_cart_notice_with_both_prices():
    changed = product_event(
        "ProductPriceChanged",
        {
            "sku": "TSH-001",
            "old_price": "10000",
            "old_currency": "CLP",
            "new_price": "12000",
            "new_currency": "CLP",
        },
    )
    assert json.loads(protocol.cart_message(Channel.of_product("TSH-001"), changed)) == {
        "type": "price_changed",
        "sku": "TSH-001",
        "event_id": str(uuid.UUID(int=7)),
        "position": 11,
        "occurred_at": "2026-12-17T12:00:00Z",
        "old_price": "10000",
        "old_currency": "CLP",
        "new_price": "12000",
        "new_currency": "CLP",
    }


def test_a_stock_adjustment_becomes_a_cart_notice_with_the_available_units():
    adjusted = product_event(
        "StockAdjusted",
        {"sku": "TSH-001", "change": -3, "on_hand": 5, "reserved": 3, "available": 2},
    )
    assert json.loads(protocol.cart_message(Channel.of_product("TSH-001"), adjusted)) == {
        "type": "stock_changed",
        "sku": "TSH-001",
        "event_id": str(uuid.UUID(int=7)),
        "position": 11,
        "occurred_at": "2026-12-17T12:00:00Z",
        "available": 2,
    }


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("StockAdjusted", {}),
        ("StockAdjusted", {"available": "2"}),
        ("StockAdjusted", {"available": True}),
        ("ProductPriceChanged", {"old_price": "1", "new_price": "2"}),
        (
            "ProductPriceChanged",
            {"old_price": 1, "old_currency": "CLP", "new_price": "2", "new_currency": "CLP"},
        ),
    ],
)
def test_a_product_event_without_the_notice_data_is_rejected(event_type, payload):
    with pytest.raises(ValidationError):
        protocol.cart_message(Channel.of_product("TSH-001"), product_event(event_type, payload))
