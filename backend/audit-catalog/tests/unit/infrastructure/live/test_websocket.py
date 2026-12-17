"""``/ws`` en proceso: TestClient para el protocolo y un WebSocket simulado para los bordes."""

import asyncio
import json
import queue
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from audit_catalog.application.live import STOCK, Channel, LiveHub
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live import websocket as websocket_module
from audit_catalog.infrastructure.live.websocket import (
    HEARTBEAT_TIMEOUT_CLOSE,
    SLOW_CLIENT_CLOSE,
    LiveConnection,
    LiveSettings,
)
from tests.unit.fakes import InMemoryCatalog, InMemoryEventStore

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
AT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def event(event_type: str = "OrderPaid", aggregate_id: str = ORDER) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id=aggregate_id,
        occurred_at=AT,
        position=1,
        payload={"n": 1},
        correlation_id=None,
    )


class QueueFeed:
    """Fuente en vivo controlada por la prueba: lo que se pone en ``events`` se reparte."""

    def __init__(self) -> None:
        self.events: queue.Queue[AuditEvent] = queue.Queue()

    async def __call__(self, hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        ready()
        while not stop.is_set():
            while not self.events.empty():
                hub.publish(self.events.get())
            await asyncio.sleep(0.005)


class Live:
    def __init__(self, client: TestClient, feed: QueueFeed, store: InMemoryEventStore) -> None:
        self.client, self.feed, self.store = client, feed, store

    def connect(self) -> Any:
        return self.client.websocket_connect("/ws")


def live(settings: LiveSettings | None = None, store: InMemoryEventStore | None = None) -> Any:
    store = store if store is not None else InMemoryEventStore()
    feed = QueueFeed()
    app = create_app({}, store, InMemoryCatalog(), feed, settings)
    return Live(TestClient(app), feed, store)


@pytest.fixture
def server() -> Iterator[Live]:
    store = InMemoryEventStore()
    store.add(event("OrderCreated"), AT)
    current = live(store=store)
    with current.client:
        yield current


def ask(ws: Any, message: dict[str, Any] | str) -> dict[str, Any]:
    ws.send_text(message if isinstance(message, str) else json.dumps(message))
    return dict(ws.receive_json())


def test_ping_gets_pong_with_the_same_id(server):
    with server.connect() as ws:
        assert ask(ws, {"type": "ping", "id": "p-1"}) == {"type": "pong", "id": "p-1"}
        assert ask(ws, {"type": "ping"}) == {"type": "pong", "id": None}


def test_subscribing_to_stock_delivers_stock_adjustments(server):
    with server.connect() as ws:
        assert ask(ws, {"type": "subscribe", "channel": "stock", "id": "s"}) == {
            "type": "subscribed",
            "channel": "stock",
            "order_id": None,
            "id": "s",
        }
        adjusted = event("StockAdjusted", "TSH-001")
        server.feed.events.put(event())  # de una orden: no es del canal de stock
        server.feed.events.put(adjusted)
        received = ws.receive_json()
        assert received["channel"] == "stock"
        assert received["event"]["event_id"] == str(adjusted.event_id)


def test_subscribing_to_a_known_order_delivers_its_events(server):
    with server.connect() as ws:
        reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER.upper()})
        assert reply["type"] == "subscribed"
        assert reply["order_id"] == ORDER
        server.feed.events.put(event("OrderCreated", str(uuid.uuid4())))  # otra orden
        paid = event()
        server.feed.events.put(paid)
        received = ws.receive_json()
        assert (received["type"], received["order_id"]) == ("event", ORDER)
        assert received["event"]["event_id"] == str(paid.event_id)


def test_an_order_without_events_answers_an_error_and_keeps_the_connection(server):
    with server.connect() as ws:
        missing = {"type": "subscribe", "channel": "order", "order_id": str(uuid.uuid4())}
        assert ask(ws, {**missing, "id": "o"}) == {
            "type": "error",
            "code": "order_not_found",
            "detail": "La auditoría no tiene eventos de esa orden: no existe o aún no llegan",
            "id": "o",
        }
        assert ask(ws, {"type": "ping"})["type"] == "pong"


def test_invalid_messages_answer_an_error_and_keep_the_connection(server):
    with server.connect() as ws:
        assert ask(ws, "{roto")["code"] == "invalid_message"
        assert ask(ws, {"type": "borrar", "id": "b"})["id"] == "b"
        ws.send_bytes(b'{"type": "ping"}')
        assert ws.receive_json() == {
            "type": "error",
            "code": "invalid_message",
            "detail": "Solo se aceptan mensajes de texto",
            "id": None,
        }
        assert ask(ws, {"type": "ping", "padding": "x" * 5000})["code"] == "message_too_large"
        assert ask(ws, {"type": "ping"})["type"] == "pong"


def test_unsubscribing_stops_the_events(server):
    with server.connect() as ws:
        ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
        ask(ws, {"type": "subscribe", "channel": "stock"})
        assert ask(ws, {"type": "unsubscribe", "channel": "order", "order_id": ORDER}) == {
            "type": "unsubscribed",
            "channel": "order",
            "order_id": ORDER,
            "id": None,
        }
        server.feed.events.put(event())
        server.feed.events.put(event("StockAdjusted", "TSH-001"))
        assert ws.receive_json()["channel"] == "stock"


def test_unsubscribing_from_a_channel_never_followed_is_confirmed(server):
    with server.connect() as ws:
        assert ask(ws, {"type": "unsubscribe", "channel": "stock"})["type"] == "unsubscribed"


def test_ack_needs_no_answer(server):
    with server.connect() as ws:
        ws.send_text(json.dumps({"type": "ack", "event_id": str(uuid.uuid4())}))
        assert ask(ws, {"type": "ping", "id": "after"}) == {"type": "pong", "id": "after"}


def test_a_store_that_does_not_answer_is_reported_without_closing():
    store = InMemoryEventStore(StoreUnavailableError("sin MongoDB"))
    current = live(store=store)
    with current.client, current.connect() as ws:
        reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
        assert (reply["code"], reply["detail"]) == (
            "store_unavailable",
            "La auditoría no está disponible; reintentar",
        )
        assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"


def test_the_number_of_subscriptions_is_limited():
    store = InMemoryEventStore()
    store.add(event("OrderCreated"), AT)
    current = live(LiveSettings(max_subscriptions=1), store)
    with current.client, current.connect() as ws:
        assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
        # Repetir una suscripción no cuenta como otra.
        assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
        reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER, "id": "x"})
        assert (reply["code"], reply["id"]) == ("too_many_subscriptions", "x")


def test_resubscribing_to_an_order_does_not_read_the_store_again():
    store = InMemoryEventStore()
    store.add(event("OrderCreated"), AT)
    current = live(store=store)
    with current.client, current.connect() as ws:
        subscribe = {"type": "subscribe", "channel": "order", "order_id": ORDER}
        assert ask(ws, subscribe)["type"] == "subscribed"
        store._failures.append(StoreUnavailableError("caído"))
        assert ask(ws, subscribe)["type"] == "subscribed"


def test_a_silent_client_is_closed():
    current = live(LiveSettings(heartbeat_timeout=0.1))
    with current.client, current.connect() as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == HEARTBEAT_TIMEOUT_CLOSE


class FakeWebSocket:
    """Lo mínimo de ``WebSocket`` que usa ``LiveConnection``."""

    def __init__(self, send_error: Exception | None = None, blocked: bool = False) -> None:
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.closed: tuple[int, str] | None = None
        self.close_error: Exception | None = None
        self.close_blocks = False
        self._send_error = send_error
        self._blocked = blocked

    async def accept(self) -> None:
        return None

    async def receive(self) -> dict[str, Any]:
        return await self.incoming.get()

    async def send_text(self, text: str) -> None:
        if self._send_error is not None:
            raise self._send_error
        if self._blocked:  # como un cliente que no lee: el envío nunca termina
            await asyncio.Event().wait()
        self.sent.append(json.loads(text))

    async def close(self, code: int, reason: str) -> None:
        if self.close_error is not None:
            raise self.close_error
        if self.close_blocks:
            await asyncio.Event().wait()
        self.closed = (code, reason)


def connection(websocket: FakeWebSocket, **settings: Any) -> LiveConnection:
    return LiveConnection(
        websocket,  # type: ignore[arg-type]
        LiveHub(),
        InMemoryEventStore(),
        LiveSettings(**settings),
    )


def test_a_client_that_does_not_read_its_events_is_closed():
    """El envío queda bloqueado (buffer TCP lleno): el cierre no puede esperar a la cola."""

    async def scenario() -> FakeWebSocket:
        websocket = FakeWebSocket(blocked=True)
        client = connection(websocket, max_pending=2)
        serving = asyncio.create_task(client.serve())
        for _ in range(10):
            client.deliver(STOCK, event("StockAdjusted", "TSH-001"))
            await asyncio.sleep(0)
        await asyncio.wait_for(serving, 5)
        return websocket

    websocket = asyncio.run(scenario())
    assert websocket.closed == (SLOW_CLIENT_CLOSE, "Cliente lento")


def test_a_client_that_sends_but_does_not_read_its_answers_is_closed():
    async def scenario() -> FakeWebSocket:
        websocket = FakeWebSocket(blocked=True)
        for _ in range(10):
            await websocket.incoming.put({"type": "websocket.receive", "text": '{"type": "ping"}'})
        await asyncio.wait_for(connection(websocket, max_pending=3).serve(), 5)
        return websocket

    assert asyncio.run(scenario()).closed == (SLOW_CLIENT_CLOSE, "Cliente lento")


def test_a_client_that_does_not_accept_the_close_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(websocket_module, "CLOSE_TIMEOUT_SECONDS", 0.05)

    async def scenario() -> FakeWebSocket:
        websocket = FakeWebSocket(blocked=True)
        websocket.close_blocks = True
        client = connection(websocket, max_pending=1)
        serving = asyncio.create_task(client.serve())
        for _ in range(3):
            client.deliver(STOCK, event("StockAdjusted", "TSH-001"))
            await asyncio.sleep(0)
        await asyncio.wait_for(serving, 5)
        return websocket

    assert asyncio.run(scenario()).closed is None


def test_a_client_that_left_while_receiving_ends_the_connection():
    async def scenario() -> FakeWebSocket:
        websocket = FakeWebSocket(send_error=OSError("conexión reiniciada"))
        client = connection(websocket)
        client.deliver(Channel.of_order(ORDER), event())
        await asyncio.wait_for(client.serve(), 5)
        return websocket

    assert asyncio.run(scenario()).closed is None


def test_closing_a_connection_that_is_already_closed_is_harmless():
    async def scenario() -> None:
        websocket = FakeWebSocket()
        websocket.close_error = RuntimeError("ya cerrada")
        await asyncio.wait_for(connection(websocket, heartbeat_timeout=0.01).serve(), 5)

    asyncio.run(scenario())


def test_the_last_ack_is_remembered():
    event_id = uuid.uuid4()

    async def scenario() -> LiveConnection:
        websocket = FakeWebSocket()
        client = connection(websocket)
        await websocket.incoming.put(
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "ack", "event_id": str(event_id)}),
            }
        )
        await websocket.incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(client.serve(), 5)
        return client

    assert asyncio.run(scenario()).last_ack == event_id
