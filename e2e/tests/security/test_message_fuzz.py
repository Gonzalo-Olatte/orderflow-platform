"""Mensajes que orders-inventory o el panel nunca enviarían.

Por RabbitMQ: ninguno detiene el consumidor, bloquea la cola ni cambia la línea de tiempo de otra
orden, y ninguno desaparece: queda registrado o en ``.dead``. Por WebSocket: cada uno recibe una
respuesta y la conexión sigue sirviendo.
"""

import json
import random
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import strategies as st
from websockets.sync.client import ClientConnection, connect

from tests.security.conftest import FUZZ_EXAMPLES, Fuzzer
from tests.security.support import UNREADABLE, HostilePublisher, event
from tests.stack import Stack, http, wait_for

SETTLE_SECONDS = 60
# Incluye medio par sustituto ("\ud800"): JSON lo admite y UTF-8 no.
any_text = st.text(st.characters(exclude_categories=()), max_size=30)
any_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | any_text,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(any_text, inner, max_size=4),
    max_leaves=10,
)
ENVELOPE_FIELDS = sorted(event())


def dump(value: Any) -> bytes:
    return json.dumps(value).encode()


def wait(what: str, condition: Callable[[], bool], stack: Stack) -> None:
    wait_for(what, lambda: True if condition() else None, SETTLE_SECONDS, stack.diagnostics)


def ws_url(stack: Stack) -> str:
    return stack.audit_url.replace("http", "ws", 1) + "/ws"


def receive(client: ClientConnection) -> dict[str, Any]:
    return dict(json.loads(client.recv(timeout=SETTLE_SECONDS)))


def follow_stock(client: ClientConnection) -> None:
    client.send('{"type": "subscribe", "channel": "stock"}')
    assert receive(client)["type"] == "subscribed"


def assert_event_arrives(client: ClientConnection, event_id: str) -> None:
    while True:
        message = receive(client)
        if message.get("event", {}).get("event_id") == event_id:
            return


def assert_still_working(stack: Stack, publisher: HostilePublisher, events: Any) -> None:
    """Un evento válido publicado después del ataque queda registrado y la cola se vacía."""
    after = event()
    publisher.publish(after)
    wait(
        "el evento siguiente se registra",
        lambda: events.find_one({"event_id": after["event_id"]}) is not None,
        stack,
    )
    wait("la cola se vacía", lambda: publisher.waiting(stack.resources.queue) == 0, stack)


def assert_kept(
    stack: Stack, publisher: HostilePublisher, events: Any, ids: list[str], expected: int
) -> None:
    """Ningún mensaje se pierde: los registrados con esos ids más los apartados son ``expected``."""
    wait(
        "cada mensaje queda registrado o apartado",
        lambda: (
            events.count_documents({"event_id": {"$in": ids}})
            + publisher.waiting(f"{stack.resources.queue}.dead")
            == expected
        ),
        stack,
    )


def timeline(stack: Stack, order_id: str) -> list[dict[str, Any]]:
    reply = http("GET", f"{stack.audit_url}/orders/{order_id}/timeline")
    assert reply.status == 200, reply.body
    return list(reply.body["events"])


@pytest.fixture
def victim(stack: Stack, publisher: HostilePublisher, events: Any) -> str:
    """Una orden ajena con su línea de tiempo registrada."""
    order_id = str(uuid.uuid4())
    created = event("OrderCreated", aggregate_id=order_id, payload={"order_id": order_id})
    publisher.publish(created)
    wait("la orden se registra", lambda: events.count_documents({"order_id": order_id}) == 1, stack)
    return order_id


def test_hostile_messages_do_not_stop_the_audit_nor_get_lost(
    stack: Stack, publisher: HostilePublisher, events: Any, fuzzer: Fuzzer, victim: str
) -> None:
    before = timeline(stack, victim)

    wrong = st.lists(any_json, max_size=3) | st.booleans()  # ningún campo admite estos tipos
    message = st.one_of(
        st.tuples(st.just("bytes"), st.binary(max_size=200)),
        st.tuples(st.just("json"), any_json),
        st.tuples(st.sampled_from(ENVELOPE_FIELDS), wrong),
        st.tuples(st.just("payload"), st.dictionaries(any_text, any_json, max_size=4)),
        st.tuples(st.just("event_type"), any_text),
        st.tuples(st.just("aggregate_id"), any_text),
    )

    def build(generated: tuple[str, Any], event_id: str) -> bytes:
        """El mensaje: bytes o JSON tal cual, o un sobre que solo tiene cambiado ese campo."""
        kind, value = generated
        if kind == "bytes":
            return bytes(value)
        if kind == "json":
            return dump(value)
        if isinstance(value, list | bool):  # inválido: dirigido a la orden ajena
            envelope = event("OrderPaid", aggregate_id=victim, event_id=event_id)
        else:
            envelope = event(event_id=event_id)
        return dump(envelope | {kind: value})

    def attack(generated: list[tuple[str, Any]]) -> None:
        ids = [str(uuid.uuid4()) for _ in generated]
        apart = publisher.waiting(f"{stack.resources.queue}.dead")
        publisher.publish(*map(build, generated, ids))
        assert_still_working(stack, publisher, events)
        assert_kept(stack, publisher, events, ids, apart + len(ids))

    fuzzer.run("mensajes por RabbitMQ", st.lists(message, min_size=10, max_size=20), attack)
    assert timeline(stack, victim) == before


@pytest.mark.parametrize("prop", ["message_id", "correlation_id", "type"])
def test_a_message_that_cannot_be_read_does_not_block_the_queue(
    stack: Stack, publisher: HostilePublisher, events: Any, prop: str
) -> None:
    apart = publisher.waiting(f"{stack.resources.queue}.dead")
    publisher.publish(event(), **{prop: UNREADABLE})
    assert_still_working(stack, publisher, events)
    assert_kept(stack, publisher, events, [], apart + 1)


HUGE = str(uuid.uuid4())


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(dump(event(event_id=HUGE, payload={"x": "a" * 15_000_000})), id="15 MB"),
        pytest.param(b"[" * 1_000_000, id="un millón de niveles"),
        pytest.param(
            dump(event()).replace(b'"change": 1', b'"change": ' + b"9" * 100_000), id="entero"
        ),
    ],
)
def test_huge_messages_do_not_block_the_queue(
    stack: Stack, publisher: HostilePublisher, events: Any, body: bytes
) -> None:
    before = events.count_documents({"event_id": HUGE})
    apart = publisher.waiting(f"{stack.resources.queue}.dead")
    publisher.publish(body)
    assert_still_working(stack, publisher, events)
    assert_kept(stack, publisher, events, [HUGE], before + apart + 1)


def test_repeated_and_disordered_events_leave_the_right_timeline(
    stack: Stack, publisher: HostilePublisher, events: Any, fuzzer: Fuzzer
) -> None:
    types = ["OrderCreated", "OrderPaid", "OrderDispatched", "OrderDelivered"]

    def attack(shuffle_seed: int) -> None:
        order_id = str(uuid.uuid4())
        history = [
            event(name, aggregate_id=order_id, position=place, payload={"order_id": order_id})
            for place, name in enumerate(types, start=1)
        ]
        delivery = history * 3
        random.Random(shuffle_seed).shuffle(delivery)
        publisher.publish(*delivery)
        assert_still_working(stack, publisher, events)
        assert [entry["event_type"] for entry in timeline(stack, order_id)] == types

    fuzzer.run("orden de llegada", st.integers(0, 10_000), attack, max(1, FUZZ_EXAMPLES // 3))


def test_an_event_with_invalid_text_does_not_disconnect_the_clients(
    stack: Stack, publisher: HostilePublisher
) -> None:
    with connect(ws_url(stack)) as client:
        follow_stock(client)
        after = event()
        publisher.publish(event(payload={"x": "\ud800"}), event(aggregate_id="\ud800"), after)
        assert_event_arrives(client, after["event_id"])


def test_hostile_live_messages_get_an_answer_and_disturb_nobody(
    stack: Stack, publisher: HostilePublisher, fuzzer: Fuzzer
) -> None:
    kinds = st.sampled_from(["subscribe", "unsubscribe", "resume", "ack", "ping", "x"])
    keys = st.sampled_from(["id", "channel", "order_id", "skus", "event_id", "subscriptions"])
    channels = st.sampled_from(["order", "stock", "cart"])
    shaped = st.tuples(kinds, st.dictionaries(keys, channels | any_json, max_size=4)).map(
        lambda parts: dump({"type": parts[0]} | parts[1]).decode()
    )
    message = st.one_of(
        shaped, shaped, any_json.map(lambda value: dump(value).decode()), st.binary(max_size=200)
    )

    with connect(ws_url(stack)) as watcher, connect(ws_url(stack)) as attacker:
        follow_stock(watcher)

        def attack(hostile: str | bytes) -> None:
            attacker.send(hostile)
            attacker.send('{"type": "ping", "id": "sigo aquí"}')
            # Un ``ack`` bien formado no tiene respuesta; todo lo demás, exactamente una. Los avisos
            # no cuentan: el mensaje pudo suscribir al atacante.
            answers = 0
            while (reply := receive(attacker)).get("id") != "sigo aquí":
                answers += reply["type"] not in {"event", "price_changed", "stock_changed"}
            is_ack = isinstance(hostile, str) and hostile.startswith('{"type": "ack"')
            assert answers == 1 or (is_ack and answers == 0)
            # Señal de vida: sin ella, el servidor cierra al observador a los 45 s.
            watcher.send(json.dumps({"type": "ack", "event_id": str(uuid.uuid4())}))

        fuzzer.run("mensajes por WebSocket", message, attack, FUZZ_EXAMPLES * 10)
        after = event()
        publisher.publish(after)
        assert_event_arrives(watcher, after["event_id"])
