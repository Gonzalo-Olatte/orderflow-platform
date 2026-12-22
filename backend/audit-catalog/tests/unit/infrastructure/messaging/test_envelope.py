import json
import uuid
from datetime import UTC, datetime

import pytest

from audit_catalog.infrastructure.messaging.envelope import MalformedMessageError, decode_event
from tests.unit.fakes import EVENT_ID, body, envelope


def test_the_published_envelope_is_read():
    command = decode_event(body(), "req-1")
    assert command.event_id == uuid.UUID(EVENT_ID)
    assert command.event_type == "OrderCreated"
    assert command.event_version == 1
    assert command.aggregate_id == "order-1"
    assert command.occurred_at == datetime(2026, 12, 14, 15, 0, 0, 123456, tzinfo=UTC)
    assert command.position == 41
    assert command.payload == {"order_id": "order-1", "total": "9990", "currency": "CLP"}
    assert command.correlation_id == "req-1"


def test_a_message_published_before_the_position_existed_is_read_without_it():
    """Puede seguir en la cola, en espera de un reintento o en ``.dead``."""
    legacy = envelope()
    del legacy["position"]
    assert decode_event(json.dumps(legacy).encode(), None).position is None
    assert decode_event(body(position=None), None).position is None


def test_the_same_id_written_differently_is_the_same_event():
    """Si no, un duplicado con el id en mayúsculas se registraría dos veces."""
    assert decode_event(body(event_id=EVENT_ID.upper()), None).event_id == uuid.UUID(EVENT_ID)


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"", "no es JSON"),
        (b"{", "no es JSON"),
        (b"\xff\xfe\xfa", "no es JSON"),
        (b'{"event_id": NaN}', "NaN no es JSON"),
        (b"[" * 200_000, "no es JSON"),
        (b"[]", "no es un objeto"),
        (b"null", "no es un objeto"),
        (rb'{"payload": {"x": "\ud800"}}', "Unicode inválido"),
        (rb'{"\udfff": 1}', "Unicode inválido"),
        (b'{"x": "\xed\xa0\x80"}', "Unicode inválido"),
    ],
)
def test_an_unreadable_body_is_malformed(raw, text):
    with pytest.raises(MalformedMessageError, match=text):
        decode_event(raw, None)


@pytest.mark.parametrize("name", sorted(set(envelope()) - {"position"}))
def test_every_field_is_required(name):
    incomplete = envelope()
    del incomplete[name]
    with pytest.raises(MalformedMessageError, match=f"Falta {name} "):
        decode_event(json.dumps(incomplete).encode(), None)


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"event_version": True}, "Falta event_version"),
        ({"event_version": "1"}, "Falta event_version"),
        ({"payload": []}, "Falta payload"),
        ({"position": "41"}, "Falta position"),
        ({"position": 41.0}, "Falta position"),
        ({"position": True}, "Falta position"),
        ({"event_id": "evt-1"}, "ilegible"),
        ({"occurred_at": "ayer"}, "ilegible"),
    ],
)
def test_a_field_of_the_wrong_kind_is_malformed(changes, text):
    with pytest.raises(MalformedMessageError, match=text):
        decode_event(body(**changes), None)
