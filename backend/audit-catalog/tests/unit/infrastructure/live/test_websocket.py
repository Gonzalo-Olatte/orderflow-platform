"""``/ws`` en proceso: TestClient para el protocolo y un WebSocket simulado para los bordes."""

import asyncio
import itertools
import json
import queue
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Headers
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
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
AT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
PANEL = "http://localhost:4200"


POSITIONS = itertools.count(1)


def event(
    event_type: str = "OrderPaid", aggregate_id: str = ORDER, payload: dict[str, Any] | None = None
) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id=aggregate_id,
        occurred_at=AT,
        position=next(POSITIONS),  # única y creciente, como la del outbox
        payload={"n": 1} if payload is None else payload,
        correlation_id=None,
    )


def price(sku: str, old: str = "10000", new: str = "12000") -> AuditEvent:
    return event(
        "ProductPriceChanged",
        sku,
        {
            "sku": sku,
            "old_price": old,
            "old_currency": "CLP",
            "new_price": new,
            "new_currency": "CLP",
        },
    )


def stock(sku: str, available: int) -> AuditEvent:
    return event(
        "StockAdjusted",
        sku,
        {"sku": sku, "change": -1, "on_hand": available, "reserved": 0, "available": available},
    )


class QueueFeed:
    """Fuente en vivo controlada por la prueba: lo que se pone en ``events`` se reparte, y
    ``events.join()`` espera a que esté repartido."""

    def __init__(self) -> None:
        self.events: queue.Queue[AuditEvent] = queue.Queue()

    async def __call__(self, hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        hub.start_reading()
        ready()
        while not stop.is_set():
            while not self.events.empty():
                hub.publish(self.events.get())
                self.events.task_done()
            await asyncio.sleep(0.005)


class Live:
    def __init__(self, client: TestClient, feed: QueueFeed, store: InMemoryEventStore) -> None:
        self.client, self.feed, self.store = client, feed, store

    def connect(self, *origins: str) -> Any:
        headers = Headers([("Origin", origin) for origin in origins])
        return self.client.websocket_connect("/ws", headers=headers)


def live(settings: LiveSettings | None = None, store: InMemoryEventStore | None = None) -> Any:
    store = store if store is not None else InMemoryEventStore()
    feed = QueueFeed()
    app = create_app(
        {}, store, InMemoryCatalog(), feed, settings, InMemoryBrands(), frozenset({PANEL})
    )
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
        pong = ask(ws, {"type": "ping", "id": "p-1"})
        assert (pong["type"], pong["id"]) == ("pong", "p-1")
        assert datetime.fromisoformat(pong["server_time"]).tzinfo is not None
        assert ask(ws, {"type": "ping"})["id"] is None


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
        assert ask(ws, {"type": "ping", "padding": "x" * 13_000})["code"] == "message_too_large"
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
        assert ask(ws, {"type": "ping", "id": "after"})["id"] == "after"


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


def test_a_hidden_tab_stays_connected():
    # A los 5 minutos oculta, el navegador deja pasar un ``ping`` cada 61 s.
    assert LiveSettings().heartbeat_timeout > 61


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
        # Con max_pending tan bajo, el reenvío de un resume debe ser 0.
        LiveSettings(**{"max_replay": 0, **settings}),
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


def test_a_cart_receives_the_price_and_stock_notices_of_its_skus_only(server):
    with server.connect() as holder, server.connect() as other:
        reply = ask(
            holder, {"type": "subscribe", "channel": "cart", "skus": ["tsh-001", "MUG-002"]}
        )
        assert reply == {
            "type": "subscribed",
            "channel": "cart",
            "order_id": None,
            "skus": ["MUG-002", "TSH-001"],
            "id": None,
        }
        ask(other, {"type": "subscribe", "channel": "cart", "skus": ["SOC-003"]})
        raised = price("TSH-001")
        server.feed.events.put(raised)
        server.feed.events.put(stock("MUG-002", 1))
        server.feed.events.put(price("HAT-004"))  # de nadie
        server.feed.events.put(stock("SOC-003", 0))

        notice = holder.receive_json()
        assert notice["type"] == "price_changed"
        assert (notice["sku"], notice["old_price"], notice["new_price"]) == (
            "TSH-001",
            "10000",
            "12000",
        )
        assert notice["event_id"] == str(raised.event_id)
        assert holder.receive_json()["available"] == 1
        out_of_stock = other.receive_json()
        assert (out_of_stock["type"], out_of_stock["sku"], out_of_stock["available"]) == (
            "stock_changed",
            "SOC-003",
            0,
        )
        # Nada más para ninguno: el ping se contesta sin avisos de por medio.
        assert ask(holder, {"type": "ping"})["type"] == "pong"
        assert ask(other, {"type": "ping"})["type"] == "pong"


def test_the_catalog_receives_price_changes_with_both_prices(server):
    with server.connect() as catalog:
        ask(catalog, {"type": "subscribe", "channel": "stock"})
        raised = price("TSH-001")
        server.feed.events.put(raised)
        message = catalog.receive_json()
        assert (message["type"], message["channel"], message["order_id"]) == (
            "event",
            "stock",
            None,
        )
        assert message["event"]["event_type"] == "ProductPriceChanged"
        assert message["event"]["position"] == raised.position
        assert message["event"]["payload"] == {
            "sku": "TSH-001",
            "old_price": "10000",
            "old_currency": "CLP",
            "new_price": "12000",
            "new_currency": "CLP",
        }


def test_subscribing_the_cart_again_replaces_its_skus(server):
    with server.connect() as ws:
        ask(ws, {"type": "subscribe", "channel": "cart", "skus": ["TSH-001", "MUG-002"]})
        reply = ask(ws, {"type": "subscribe", "channel": "cart", "skus": ["MUG-002", "SOC-003"]})
        assert reply["skus"] == ["MUG-002", "SOC-003"]
        server.feed.events.put(price("TSH-001"))  # ya no está en el carrito
        kept, added = stock("MUG-002", 4), stock("SOC-003", 2)
        server.feed.events.put(kept)
        server.feed.events.put(added)
        assert ws.receive_json()["event_id"] == str(kept.event_id)
        assert ws.receive_json()["event_id"] == str(added.event_id)

        assert ask(ws, {"type": "unsubscribe", "channel": "cart", "id": "u"}) == {
            "type": "unsubscribed",
            "channel": "cart",
            "order_id": None,
            "id": "u",
        }
        server.feed.events.put(stock("MUG-002", 3))
        assert ask(ws, {"type": "ping"})["type"] == "pong"


def test_the_cart_counts_as_one_subscription():
    current = live(LiveSettings(max_subscriptions=2))
    with current.client, current.connect() as ws:
        skus = [f"SKU-{n:03d}" for n in range(150)]
        assert ask(ws, {"type": "subscribe", "channel": "cart", "skus": skus})["type"] == (
            "subscribed"
        )
        assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
        assert ask(ws, {"type": "subscribe", "channel": "cart", "skus": ["A-1"]})["type"] == (
            "subscribed"
        )


def test_a_product_event_without_its_data_is_not_notified(server, caplog):
    with server.connect() as ws:
        ask(ws, {"type": "subscribe", "channel": "cart", "skus": ["TSH-001"]})
        server.feed.events.put(event("StockAdjusted", "TSH-001", {}))
        good = stock("TSH-001", 5)
        server.feed.events.put(good)
        assert ws.receive_json()["event_id"] == str(good.event_id)
    assert any(record.getMessage() == "live.cart.event_ignored" for record in caplog.records)


def resume(event_id: uuid.UUID, *subscriptions: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "type": "resume",
        "event_id": str(event_id),
        "subscriptions": list(subscriptions),
        **extra,
    }


ORDER_SUB = {"channel": "order", "order_id": ORDER}
STOCK_SUB = {"channel": "stock"}


def test_resume_restores_the_subscriptions_and_replays_what_was_missed(server):
    seen = event()
    server.feed.events.put(seen)
    with server.connect() as first:  # la conexión anterior: recibe ``seen`` y se corta
        ask(first, {"type": "ping"})
    missed_paid, missed_price = event("OrderDispatched"), price("TSH-001")
    for each in (event(aggregate_id=str(uuid.uuid4())), missed_paid, missed_price):
        server.feed.events.put(each)
    server.feed.events.join()  # el feed ya repartió lo anterior
    with server.connect() as ws:
        reply = ask(
            ws,
            resume(
                seen.event_id,
                ORDER_SUB,
                {"channel": "cart", "skus": ["TSH-001"]},
                id="r",
            ),
        )
        assert reply == {
            "type": "resumed",
            "complete": True,
            "replayed": 2,
            "subscriptions": [
                {"channel": "order", "order_id": ORDER},
                {"channel": "cart", "order_id": None, "skus": ["TSH-001"]},
            ],
            "failed": [],
            "id": "r",
        }
        assert ws.receive_json()["event"]["event_id"] == str(missed_paid.event_id)
        assert ws.receive_json()["event_id"] == str(missed_price.event_id)
        live_one = event("OrderDelivered")
        server.feed.events.put(live_one)
        assert ws.receive_json()["event"]["event_id"] == str(live_one.event_id)


def test_resume_from_an_event_the_instance_does_not_keep_still_subscribes(server):
    with server.connect() as ws:
        reply = ask(ws, resume(uuid.uuid4(), STOCK_SUB))
        assert (reply["complete"], reply["replayed"]) == (False, 0)
        adjusted = stock("TSH-001", 3)
        server.feed.events.put(adjusted)
        assert ws.receive_json()["event"]["event_id"] == str(adjusted.event_id)


def test_resume_that_missed_too_much_is_incomplete():
    current = live(LiveSettings(max_replay=1))
    with current.client, current.connect() as ws:
        seen = stock("TSH-001", 9)
        # Dos SKU distintos: compactados siguen siendo dos mensajes, más que el tope.
        for each in (seen, stock("MUG-002", 8), stock("SOC-003", 7)):
            current.feed.events.put(each)
        current.feed.events.join()
        reply = ask(ws, resume(seen.event_id, STOCK_SUB))
        assert (reply["complete"], reply["replayed"]) == (False, 0)


def test_resume_goes_before_any_subscription(server):
    with server.connect() as ws:
        ask(ws, {"type": "subscribe", "channel": "stock"})
        reply = ask(ws, resume(uuid.uuid4(), ORDER_SUB, id="late"))
        assert reply == {
            "type": "error",
            "code": "resume_not_allowed",
            "detail": "resume va antes de cualquier suscripción de la conexión",
            "id": "late",
        }


def test_resume_with_too_many_subscriptions_is_refused():
    current = live(LiveSettings(max_subscriptions=1))
    with current.client, current.connect() as ws:
        reply = ask(ws, resume(uuid.uuid4(), STOCK_SUB, {"channel": "cart", "skus": ["A-1"]}))
        assert reply["code"] == "too_many_subscriptions"
        assert ask(ws, resume(uuid.uuid4(), STOCK_SUB))["type"] == "resumed"


def test_resume_of_an_unknown_order_restores_the_rest_and_says_which_failed(server):
    with server.connect() as ws:
        unknown = str(uuid.uuid4())
        reply = ask(ws, resume(uuid.uuid4(), STOCK_SUB, {"channel": "order", "order_id": unknown}))
        assert (reply["type"], reply["subscriptions"]) == (
            "resumed",
            [{"channel": "stock", "order_id": None}],
        )
        assert reply["failed"] == [
            {
                "channel": "order",
                "order_id": unknown,
                "code": "order_not_found",
                "detail": "La auditoría no tiene eventos de esa orden: no existe o aún no llegan",
            }
        ]
        adjusted = stock("TSH-001", 1)
        server.feed.events.put(adjusted)
        assert ws.receive_json()["event"]["event_id"] == str(adjusted.event_id)
        # La orden se reintenta con subscribe: la conexión ya tiene suscripciones.
        assert ask(ws, {"type": "subscribe", **ORDER_SUB})["type"] == "subscribed"


def test_resume_with_the_store_down_restores_the_rest_without_asking_again_for_each_order():
    store = InMemoryEventStore(StoreUnavailableError("sin MongoDB"))
    current = live(store=store)
    other = str(uuid.uuid4())
    with current.client, current.connect() as ws:
        reply = ask(
            ws,
            resume(
                uuid.uuid4(),
                ORDER_SUB,
                {"channel": "order", "order_id": other},
                {"channel": "cart", "skus": ["TSH-001"]},
            ),
        )
        assert reply["subscriptions"] == [
            {"channel": "cart", "order_id": None, "skus": ["TSH-001"]}
        ]
        # Solo la primera orden consultó MongoDB (el único fallo programado): la segunda falla
        # igual, sin esperar otro tope; si se hubiera consultado, diría order_not_found.
        assert [(each["order_id"], each["code"]) for each in reply["failed"]] == [
            (ORDER, "store_unavailable"),
            (other, "store_unavailable"),
        ]
        current.feed.events.put(notice := price("TSH-001"))
        assert ws.receive_json()["event_id"] == str(notice.event_id)


def test_resume_sends_the_latest_state_of_each_product_and_every_order_event(server):
    seen = event("OrderCreated")
    first_price, paid = price("TSH-001", "10000", "11000"), event("OrderPaid")
    low, last_price = stock("TSH-001", 3), price("TSH-001", "11000", "12000")
    lower, mug = stock("TSH-001", 1), stock("MUG-002", 5)
    dispatched = event("OrderDispatched")
    for each in (seen, first_price, paid, low, last_price, lower, mug, dispatched):
        server.feed.events.put(each)
    server.feed.events.join()
    with server.connect() as ws:
        reply = ask(
            ws,
            resume(seen.event_id, ORDER_SUB, {"channel": "cart", "skus": ["TSH-001", "MUG-002"]}),
        )
        assert (reply["complete"], reply["replayed"]) == (True, 5)
        replayed = [ws.receive_json() for _ in range(5)]
        ids = [
            message["event"]["event_id"] if message["type"] == "event" else message["event_id"]
            for message in replayed
        ]
        # En el orden en que se publicaron: el último precio y el último disponible de cada SKU,
        # y todos los eventos de la orden.
        assert ids == [str(each.event_id) for each in (paid, last_price, lower, mug, dispatched)]


def test_resume_sends_the_catalog_the_last_price_and_the_last_stock_of_each_product(server):
    seen = stock("TSH-001", 9)
    old_price, low = price("TSH-001", "10000", "11000"), stock("TSH-001", 3)
    last_price, lower = price("TSH-001", "11000", "12000"), stock("TSH-001", 1)
    mug = price("MUG-002")
    for each in (seen, old_price, low, last_price, lower, mug):
        server.feed.events.put(each)
    server.feed.events.join()
    with server.connect() as ws:
        reply = ask(ws, resume(seen.event_id, STOCK_SUB))
        assert (reply["complete"], reply["replayed"]) == (True, 3)
        assert [ws.receive_json()["event"]["event_id"] for _ in range(3)] == [
            str(each.event_id) for each in (last_price, lower, mug)
        ]


def test_events_that_arrive_while_resume_checks_the_order_are_sent_once_and_in_order():
    """Fuerza la carrera: llegan eventos mientras ``resume`` consulta la orden en otro hilo."""

    class SlowStore(InMemoryEventStore):
        def __init__(
            self, hub: LiveHub, arriving: list[AuditEvent], loop: asyncio.AbstractEventLoop
        ) -> None:
            super().__init__()
            self.hub, self.arriving, self.loop = hub, arriving, loop

        def events_of_order(self, order_id: str) -> Any:
            for each in self.arriving:
                self.loop.call_soon_threadsafe(self.hub.publish, each)
            time.sleep(0.2)  # el bucle reparte lo que llegó mientras tanto
            return super().events_of_order(order_id)

    seen, during = event("OrderCreated"), [event("OrderPaid"), event("OrderDispatched")]

    async def scenario() -> list[dict[str, Any]]:
        hub = LiveHub()
        hub.start_reading()
        store = SlowStore(hub, during, asyncio.get_running_loop())
        store.add(seen, AT)
        hub.publish(seen)
        websocket = FakeWebSocket()
        client = LiveConnection(websocket, hub, store, LiveSettings())  # type: ignore[arg-type]
        await websocket.incoming.put(
            {"type": "websocket.receive", "text": json.dumps(resume(seen.event_id, ORDER_SUB))}
        )
        serving = asyncio.create_task(client.serve())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if len(websocket.sent) >= 3:
                break
        await websocket.incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(serving, 5)
        return websocket.sent

    sent = asyncio.run(scenario())
    assert sent[0]["type"] == "resumed"
    assert sent[0]["replayed"] == 2
    assert [message["event"]["event_id"] for message in sent[1:]] == [
        str(each.event_id) for each in during
    ]


def test_resume_after_a_stock_message_also_replays_the_cart_notice_of_that_event(server):
    """Un ``StockAdjusted`` sale por stock y luego por el carrito: si la conexión se cortó entre
    los dos, ``channel`` le dice al servidor que también falta el aviso del carrito."""
    cut = stock("TSH-001", 4)
    server.feed.events.put(cut)
    server.feed.events.join()
    with server.connect() as ws:
        reply = ask(
            ws,
            resume(
                cut.event_id,
                STOCK_SUB,
                {"channel": "cart", "skus": ["TSH-001"]},
                channel="stock",
            ),
        )
        assert (reply["complete"], reply["replayed"]) == (True, 1)
        notice = ws.receive_json()
        assert (notice["type"], notice["event_id"], notice["available"]) == (
            "stock_changed",
            str(cut.event_id),
            4,
        )


def test_replayed_counts_only_the_messages_that_are_sent(server, caplog):
    seen = stock("TSH-001", 9)
    good = stock("TSH-001", 8)
    unusable = event("StockAdjusted", "TSH-001", {})
    # El último no se puede avisar: se reenvía el anterior, que sí.
    for each in (seen, good, unusable):
        server.feed.events.put(each)
    server.feed.events.join()
    with server.connect() as ws:
        reply = ask(ws, resume(seen.event_id, {"channel": "cart", "skus": ["TSH-001"]}))
        assert (reply["complete"], reply["replayed"]) == (True, 1)
        assert ws.receive_json()["event_id"] == str(good.event_id)
    assert any(record.getMessage() == "live.cart.event_ignored" for record in caplog.records)


def test_resume_while_the_instance_is_not_reading_is_incomplete():
    """RabbitMQ caído: la instancia no sabe qué se pierde, aunque conserve el cursor."""

    async def scenario() -> list[dict[str, Any]]:
        hub = LiveHub()
        hub.start_reading()
        seen = stock("TSH-001", 2)
        hub.publish(seen)
        hub.stop_reading()
        websocket = FakeWebSocket()
        client = LiveConnection(websocket, hub, InMemoryEventStore(), LiveSettings())  # type: ignore[arg-type]
        await websocket.incoming.put(
            {"type": "websocket.receive", "text": json.dumps(resume(seen.event_id, STOCK_SUB))}
        )
        serving = asyncio.create_task(client.serve())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if websocket.sent:
                break
        await websocket.incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(serving, 5)
        return websocket.sent

    sent = asyncio.run(scenario())
    assert (sent[0]["type"], sent[0]["complete"], sent[0]["replayed"]) == ("resumed", False, 0)


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ({"history": 0}, "history debe ser al menos 1"),
        ({"max_replay": 500, "max_pending": 500}, "max_replay debe ser de 0 a max_pending - 1"),
        ({"max_replay": -1}, "max_replay debe ser de 0 a max_pending - 1"),
    ],
)
def test_live_settings_reject_values_that_break_resume(settings, problem):
    with pytest.raises(ValueError, match=problem):
        LiveSettings(**settings)


def test_the_replay_limit_applies_after_compacting():
    """Tres ajustes del mismo SKU son un solo mensaje: con tope 1 la reanudación es completa."""
    current = live(LiveSettings(max_replay=1))
    with current.client, current.connect() as ws:
        seen = stock("TSH-001", 9)
        middle = [stock("TSH-001", 8), stock("TSH-001", 7)]
        latest = stock("TSH-001", 6)
        for each in (seen, *middle, latest):
            current.feed.events.put(each)
        current.feed.events.join()
        reply = ask(ws, resume(seen.event_id, STOCK_SUB))
        assert (reply["complete"], reply["replayed"]) == (True, 1)
        assert ws.receive_json()["event"]["event_id"] == str(latest.event_id)


@pytest.mark.parametrize(("changed", "complete"), [(2, True), (3, False)])
def test_exactly_the_limit_is_replayed_and_one_more_is_not(changed, complete):
    current = live(LiveSettings(max_replay=2))
    with current.client, current.connect() as ws:
        seen = stock("TSH-001", 9)
        current.feed.events.put(seen)
        for sku in ("MUG-002", "SOC-003", "HAT-004")[:changed]:
            current.feed.events.put(stock(sku, 1))
        current.feed.events.join()
        reply = ask(ws, resume(seen.event_id, STOCK_SUB))
        assert (reply["complete"], reply["replayed"]) == (complete, changed if complete else 0)


@pytest.mark.parametrize("origins", [(), (PANEL,)], ids=["sin navegador", "panel"])
def test_the_panel_and_clients_that_are_not_browsers_connect(server, origins):
    with server.connect(*origins) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


@pytest.mark.parametrize(
    "origins",
    [
        ("https://otro.example.com",),
        ("http://localhost:42000",),
        ("http://localhost:4200.otro.test",),
        ("null",),
        ("",),
        (PANEL, "https://otro.example.com"),
    ],
)
def test_a_page_from_another_origin_is_rejected_before_accepting(server, caplog, origins):
    with pytest.raises(WebSocketDisconnect), server.connect(*origins):
        pass
    messages = [record.getMessage() for record in caplog.records]
    assert "live.connection.rejected" in messages
    assert "live.connection.opened" not in messages


def test_a_rejected_origin_is_logged_shortened(server, caplog):
    with pytest.raises(WebSocketDisconnect), server.connect("https://" + "x" * 5000):
        pass
    (rejected,) = [r for r in caplog.records if r.getMessage() == "live.connection.rejected"]
    assert rejected.__dict__["origin"] == "https://" + "x" * 192
