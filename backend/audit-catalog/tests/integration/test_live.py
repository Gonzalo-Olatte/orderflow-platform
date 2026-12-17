"""``/ws`` con un cliente WebSocket real, contra un uvicorn real, MongoDB y RabbitMQ.

Las caídas se simulan con un proxy TCP entre la API y cada servicio; las pruebas publican y
registran directo, sin pasar por el proxy.
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any, Self

import aio_pika
import pytest
import uvicorn
from pymongo import MongoClient
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from audit_catalog.application.live import LiveHub
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.feed import LIVE_QUEUE_PREFIX, rabbitmq_feed
from audit_catalog.infrastructure.live.websocket import (
    HEARTBEAT_TIMEOUT_CLOSE,
    SLOW_CLIENT_CLOSE,
    LiveSettings,
)
from audit_catalog.infrastructure.messaging import consumer
from audit_catalog.infrastructure.messaging.process import run
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from tests.contracts.event_reader_contract import AT, ORDER, event
from tests.integration.conftest import TEST_DATABASE, mongo_test_settings
from tests.integration.proxy import TcpProxy
from tests.unit.fakes import InMemoryCatalog, InMemoryEventStore, envelope


class Api:
    """La API real servida por uvicorn en un hilo, en un puerto libre."""

    def __init__(self, app: Any) -> None:
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="on")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        eventually(lambda: self._server.started)
        return self

    def __exit__(self, *_: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=20)
        assert not self._thread.is_alive(), "la API no se detuvo"

    @property
    def url(self) -> str:
        port = self._server.servers[0].sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}/ws"

    def client(self) -> ClientConnection:
        return connect(self.url, open_timeout=5)


class Publisher:
    """Publica como orders-inventory y observa las colas, sin pasar por ningún proxy."""

    def __init__(self, settings: RabbitMqSettings) -> None:
        self.settings = settings

    def _run(self, action: Callable[[aio_pika.abc.AbstractChannel], Any]) -> Any:
        async def go() -> Any:
            async with await consumer.connect(self.settings) as connection:
                return await action(await connection.channel())

        return asyncio.run(go())

    def publish(self, **changes: Any) -> dict[str, Any]:
        sent = envelope(event_id=str(uuid.uuid4()), **changes)

        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            exchange = await channel.declare_exchange(
                self.settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
            )
            await exchange.publish(
                aio_pika.Message(json.dumps(sent).encode(), correlation_id="req-3-8"),
                routing_key=f"orders-inventory.{sent['event_type']}",
            )

        self._run(action)
        return sent

    def has_queue(self, name: str) -> bool:
        """Si la cola existe. La cola en vivo es exclusiva: si existe, otra conexión que la
        declara recibe RESOURCE_LOCKED."""

        async def action(channel: aio_pika.abc.AbstractChannel) -> bool:
            try:
                await channel.declare_queue(name, passive=True)
            except aio_pika.exceptions.ChannelNotFoundEntity:
                return False
            except aio_pika.exceptions.ChannelClosed:
                return True
            return True

        return bool(self._run(action))

    def declare_audit_queue(self) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            await consumer.declare_topology(channel, self.settings)

        self._run(action)

    def count(self, queue: str) -> int:
        async def action(channel: aio_pika.abc.AbstractChannel) -> int:
            declared = await channel.declare_queue(queue, passive=True)
            return declared.declaration_result.message_count or 0

        return int(self._run(action))

    def delete(self) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            await channel.queue_delete(self.settings.queue)
            await channel.queue_delete(self.settings.dead_letter_queue)
            for delay in set(self.settings.retry.delays):
                await channel.queue_delete(f"{self.settings.queue}.retry.{int(delay * 1000)}")
            await channel.exchange_delete(self.settings.exchange)

        self._run(action)


def eventually(condition: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "la condición no se cumplió a tiempo"
        time.sleep(0.05)


def ask(ws: ClientConnection, message: dict[str, Any] | str) -> dict[str, Any]:
    ws.send(message if isinstance(message, str) else json.dumps(message))
    return receive(ws)


def receive(ws: ClientConnection, timeout: float = 10) -> dict[str, Any]:
    return dict(json.loads(ws.recv(timeout=timeout)))


@pytest.fixture
def publisher(broker_settings) -> Iterator[Publisher]:
    publisher = Publisher(broker_settings)
    yield publisher
    publisher.delete()


@pytest.fixture
def store(mongo_client: MongoClient[dict[str, Any]], test_db) -> MongoClient[dict[str, Any]]:
    """MongoDB con el ``OrderCreated`` de ``ORDER`` ya registrado."""
    store = MongoEventStore(mongo_client, TEST_DATABASE)
    store.prepare()
    store.add(event("OrderCreated", 1), AT)
    return mongo_client


def api(
    mongo: MongoClient[dict[str, Any]],
    broker: RabbitMqSettings,
    instance: str,
    live: LiveSettings | None = None,
) -> Api:
    return Api(
        create_app(
            {},
            MongoEventStore(mongo, TEST_DATABASE),
            MongoCatalogRepository(mongo, TEST_DATABASE),
            rabbitmq_feed(broker, instance),
            live,
        )
    )


def live_queue(instance: str) -> str:
    return f"{LIVE_QUEUE_PREFIX}.{instance}"


def test_each_client_receives_only_the_events_of_its_channels(store, publisher):
    publisher.declare_audit_queue()
    instance = uuid.uuid4().hex[:8]
    with api(store, publisher.settings, instance) as server:
        eventually(lambda: publisher.has_queue(live_queue(instance)))
        with server.client() as order_ws, server.client() as stock_ws:
            subscribed = ask(order_ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
            assert subscribed == {
                "type": "subscribed",
                "channel": "order",
                "order_id": ORDER,
                "id": None,
            }
            assert ask(stock_ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"

            publisher.publish(event_type="OrderPaid", aggregate_id=str(uuid.uuid4()))
            paid = publisher.publish(event_type="OrderPaid", aggregate_id=ORDER)
            adjusted = publisher.publish(
                event_type="StockAdjusted", aggregate_id="TSH-001", payload={"sku": "TSH-001"}
            )

            received = receive(order_ws)
            assert (received["type"], received["channel"], received["order_id"]) == (
                "event",
                "order",
                ORDER,
            )
            assert received["event"]["event_id"] == paid["event_id"]
            assert received["event"]["correlation_id"] == "req-3-8"
            assert receive(stock_ws)["event"]["event_id"] == adjusted["event_id"]
            # Nada más para cada uno: el ping se contesta sin eventos de por medio.
            assert ask(order_ws, {"type": "ping"})["type"] == "pong"
            assert ask(stock_ws, {"type": "ping"})["type"] == "pong"
    # La cola de auditoría recibió los tres: la conexión en vivo no le quita mensajes.
    assert publisher.count(publisher.settings.queue) == 3
    # Y la cola en vivo desaparece con la instancia.
    eventually(lambda: not publisher.has_queue(live_queue(instance)))


def test_invalid_messages_and_unknown_orders_do_not_close_the_connection(store, publisher):
    with api(store, publisher.settings, uuid.uuid4().hex[:8]) as server, server.client() as ws:
        assert ask(ws, "no es json")["code"] == "invalid_message"
        assert ask(ws, {"type": "subscribe", "channel": "order"})["code"] == "invalid_message"
        unknown = {"type": "subscribe", "channel": "order", "order_id": str(uuid.uuid4())}
        assert ask(ws, {**unknown, "id": "u"}) == {
            "type": "error",
            "code": "order_not_found",
            "detail": "La auditoría no tiene eventos de esa orden: no existe o aún no llegan",
            "id": "u",
        }
        assert ask(ws, {"type": "ping", "id": "still"}) == {"type": "pong", "id": "still"}


def test_a_client_that_stops_sending_heartbeats_is_closed(store, publisher):
    settings = LiveSettings(heartbeat_timeout=0.5)
    with api(store, publisher.settings, uuid.uuid4().hex[:8], settings) as server:
        with server.client() as ws:
            for _ in range(3):  # con ping a tiempo sigue abierta
                time.sleep(0.3)
                assert ask(ws, {"type": "ping"})["type"] == "pong"
            with pytest.raises(ConnectionClosed) as closed:
                ws.recv(timeout=5)
        assert closed.value.rcvd is not None
        assert closed.value.rcvd.code == HEARTBEAT_TIMEOUT_CLOSE


def test_without_mongodb_orders_cannot_be_followed_but_stock_can(publisher):
    mongo = mongo_test_settings()
    instance = uuid.uuid4().hex[:8]
    with TcpProxy(mongo.host, mongo.port, up=False) as mongo_proxy:
        settings = mongo_test_settings(host="127.0.0.1", port=mongo_proxy.port)
        with create_client(settings, timeout=0.5) as client:
            store = MongoEventStore(client, TEST_DATABASE)
            server = Api(
                create_app(
                    {},
                    store,
                    MongoCatalogRepository(client, TEST_DATABASE),
                    rabbitmq_feed(publisher.settings, instance),
                )
            )
            with server, server.client() as ws:
                reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
                assert reply["code"] == "store_unavailable"
                assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
                eventually(lambda: publisher.has_queue(live_queue(instance)))
                adjusted = publisher.publish(event_type="StockAdjusted", aggregate_id="TSH-001")
                assert receive(ws)["event"]["event_id"] == adjusted["event_id"]


def test_without_rabbitmq_the_connection_works_and_events_resume_when_it_returns(store, publisher):
    instance = uuid.uuid4().hex[:8]
    broker = publisher.settings
    with TcpProxy(broker.host, broker.port, up=False) as broker_proxy:
        through_proxy = replace(broker, host="127.0.0.1", port=broker_proxy.port)
        with api(store, through_proxy, instance) as server, server.client() as ws:
            assert (
                ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})["type"]
                == "subscribed"
            )
            assert ask(ws, {"type": "ping"})["type"] == "pong"

            broker_proxy.up()
            eventually(lambda: publisher.has_queue(live_queue(instance)))
            first = publisher.publish(event_type="OrderPaid", aggregate_id=ORDER)
            assert receive(ws)["event"]["event_id"] == first["event_id"]

            broker_proxy.down()  # la conexión se corta: RabbitMQ borra la cola en vivo
            eventually(lambda: not publisher.has_queue(live_queue(instance)))
            assert ask(ws, {"type": "ping"})["type"] == "pong"

            broker_proxy.up()
            eventually(lambda: publisher.has_queue(live_queue(instance)))
            second = publisher.publish(event_type="OrderDispatched", aggregate_id=ORDER)
            assert receive(ws)["event"]["event_id"] == second["event_id"]


def test_run_starts_the_feed_and_stops_it_on_request(publisher):
    """``run`` con la cola en vivo: arranca, queda lista y se detiene a pedido."""
    feed = rabbitmq_feed(publisher.settings)
    ready_count = 0

    async def scenario() -> None:
        nonlocal ready_count
        stop = asyncio.Event()

        def ready() -> None:
            nonlocal ready_count
            ready_count += 1
            stop.set()

        await asyncio.wait_for(run(lambda halt, _: feed(LiveHub(), halt, ready), stop), 10)

    asyncio.run(scenario())
    assert ready_count == 1


def drain(ws: ClientConnection) -> None:
    """Lee todo lo que quedó en camino hasta el cierre."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ws.recv(timeout=5)


def test_a_client_that_does_not_read_is_closed_with_4429(caplog):
    """Cliente real que deja de leer: su buffer TCP se llena y el envío del servidor se bloquea."""
    big = {"blob": "x" * 20_000}

    async def flood(hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        ready()
        while not stop.is_set():
            for _ in range(50):
                hub.publish(replace(event("StockAdjusted", 1, aggregate_id="TSH-001"), payload=big))
            await asyncio.sleep(0.001)

    def closed_by_server() -> bool:
        return any(
            record.getMessage() == "live.connection.closed_by_server"
            and getattr(record, "close_code", None) == SLOW_CLIENT_CLOSE
            for record in list(caplog.records)
        )

    caplog.set_level(logging.INFO, "audit_catalog.live")
    app = create_app(
        {}, InMemoryEventStore(), InMemoryCatalog(), flood, LiveSettings(max_pending=50)
    )
    with Api(app) as server, connect(server.url, open_timeout=5, max_queue=1) as ws:
        ws.send(json.dumps({"type": "subscribe", "channel": "stock"}))
        eventually(closed_by_server, timeout=60)  # sin leer nada
        with pytest.raises(ConnectionClosed) as closed:
            drain(ws)
    assert closed.value.rcvd is not None
    assert closed.value.rcvd.code == SLOW_CLIENT_CLOSE
