import json
import uuid
from datetime import UTC, datetime

import pytest

from audit_catalog.application.live import STOCK, Channel, ChannelKind
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.live import protocol
from audit_catalog.infrastructure.live.protocol import (
    Ack,
    ErrorCode,
    Ping,
    ProtocolError,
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
        Subscribe(type="subscribe", channel=ChannelKind.STOCK, id="s1")
    )
    unsubscribe = parse_client_message(
        json.dumps({"type": "unsubscribe", "channel": "order", "order_id": ORDER})
    )
    assert isinstance(unsubscribe, Unsubscribe)
    assert unsubscribe.to_channel() == Channel(ChannelKind.ORDER, ORDER)
    event_id = uuid.uuid4()
    assert parse_client_message(json.dumps({"type": "ack", "event_id": str(event_id)})) == Ack(
        type="ack", event_id=event_id
    )


def test_the_channel_of_a_request_is_canonical():
    subscribe = parse_client_message(
        json.dumps({"type": "subscribe", "channel": "order", "order_id": ORDER.upper()})
    )
    assert isinstance(subscribe, Subscribe)
    assert subscribe.to_channel() == Channel(ChannelKind.ORDER, ORDER)
    stock = parse_client_message('{"type": "subscribe", "channel": "stock"}')
    assert isinstance(stock, Subscribe)
    assert stock.to_channel() == STOCK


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
            "channel: Input should be 'order' or 'stock'",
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
    order = Channel.of_order(ORDER)
    assert json.loads(protocol.subscribed(order, "s1")) == {
        "type": "subscribed",
        "channel": "order",
        "order_id": ORDER,
        "id": "s1",
    }
    assert json.loads(protocol.unsubscribed(STOCK, None)) == {
        "type": "unsubscribed",
        "channel": "stock",
        "order_id": None,
        "id": None,
    }
    assert json.loads(protocol.pong("p1")) == {"type": "pong", "id": "p1"}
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
    }
