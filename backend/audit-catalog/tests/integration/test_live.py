"""``/ws`` con un cliente WebSocket real, contra un uvicorn real, MongoDB y RabbitMQ.

Las caídas se simulan con un proxy TCP entre la API y cada servicio; las pruebas publican y
registran directo, sin pasar por el proxy.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import replace

import pytest
from aio_pika.exceptions import DeliveryError
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection, connect
from websockets.typing import Origin

from audit_catalog.application.live import LiveHub
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.feed import rabbitmq_feed
from audit_catalog.infrastructure.live.websocket import (
    HEARTBEAT_TIMEOUT_CLOSE,
    SLOW_CLIENT_CLOSE,
    LiveSettings,
)
from audit_catalog.infrastructure.messaging.process import run
from audit_catalog.infrastructure.persistence.brand_store import MongoBrandRepository
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from tests.contracts.event_reader_contract import ORDER, event
from tests.integration.conftest import TEST_DATABASE, mongo_test_settings
from tests.integration.consumer_support import Consumer
from tests.integration.live_support import Api, api, ask, eventually, live_queue, receive
from tests.integration.proxy import TcpProxy
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore


def test_with_only_the_api_running_the_relay_cannot_publish_and_keeps_the_event(store, publisher):
    """3.8.1: en una instalación nueva, con la API arriba y el consumidor todavía sin arrancar.

    El relay da un evento por publicado si el broker lo enruta a alguna cola. La API no engancha
    nada al exchange de dominio: sin la cola de auditoría, el broker devuelve el evento y el relay
    lo deja pendiente para el próximo intento, en vez de darlo por publicado.
    """
    instance = uuid.uuid4().hex[:8]
    with api(store, publisher.settings, instance):
        eventually(lambda: publisher.has_queue(live_queue(instance)))
        with pytest.raises(DeliveryError):
            publisher.publish_like_the_relay(event_type="OrderPaid", aggregate_id=ORDER)
    assert not publisher.has_queue(publisher.settings.queue)


def test_an_event_reaches_the_live_client_only_after_it_is_recorded(store, publisher):
    """Del relay al panel: mientras el consumidor no puede guardar, nada llega en vivo; cuando
    guarda, la API lo reparte y ya está en la línea de tiempo REST."""
    instance = uuid.uuid4().hex[:8]
    events = MongoEventStore(store, TEST_DATABASE)
    mongo = mongo_test_settings()
    with TcpProxy(mongo.host, mongo.port, up=False) as consumer_mongo:
        consumer = Consumer(publisher.settings, consumer_mongo.port)
        consumer.start()
        try:
            with api(store, publisher.settings, instance) as server, server.client() as ws:
                eventually(lambda: publisher.has_queue(publisher.settings.queue))
                eventually(lambda: publisher.has_queue(live_queue(instance)))
                reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
                assert reply["type"] == "subscribed"
                paid = publisher.publish_like_the_relay(event_type="OrderPaid", aggregate_id=ORDER)
                # El consumidor no puede guardar: el aviso no sale.
                with pytest.raises(TimeoutError):
                    receive(ws, timeout=1.5)
                consumer_mongo.up()
                assert receive(ws)["event"]["event_id"] == paid["event_id"]
                recorded = [str(each.event.event_id) for each in events.events_of_order(ORDER)]
                assert paid["event_id"] in recorded
        finally:
            consumer.stop()


def test_each_client_receives_only_the_events_of_its_channels(store, publisher):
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

            publisher.announce(event_type="OrderPaid", aggregate_id=str(uuid.uuid4()))
            paid = publisher.announce(event_type="OrderPaid", aggregate_id=ORDER)
            adjusted = publisher.announce(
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
    # La cola en vivo desaparece con la instancia.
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
        assert ask(ws, {"type": "ping", "id": "still"})["id"] == "still"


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
    """La API pierde MongoDB pero el consumidor no (otro proceso, otra red): lo que el consumidor
    guarda y anuncia sigue llegando por el stock; las órdenes no se pueden validar."""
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
                    brands=MongoBrandRepository(client, TEST_DATABASE),
                )
            )
            with server, server.client() as ws:
                reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})
                assert reply["code"] == "store_unavailable"
                assert ask(ws, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
                eventually(lambda: publisher.has_queue(live_queue(instance)))
                adjusted = publisher.announce(event_type="StockAdjusted", aggregate_id="TSH-001")
                assert receive(ws)["event"]["event_id"] == adjusted["event_id"]


def test_without_rabbitmq_the_connection_works_and_events_resume_when_it_returns(
    store, publisher, caplog
):
    caplog.set_level(logging.ERROR, "audit_catalog.live")
    instance = uuid.uuid4().hex[:8]
    broker = publisher.settings
    with TcpProxy(broker.host, broker.port, up=False) as broker_proxy:
        through_proxy = replace(broker, host="127.0.0.1", port=broker_proxy.port)
        with api(store, through_proxy, instance) as server, server.client() as ws:
            # RabbitMQ está caído de verdad: la API ya intentó conectarse y no pudo.
            eventually(lambda: "live.feed.unavailable" in caplog.messages)
            assert not publisher.has_queue(live_queue(instance))
            assert (
                ask(ws, {"type": "subscribe", "channel": "order", "order_id": ORDER})["type"]
                == "subscribed"
            )
            assert ask(ws, {"type": "ping"})["type"] == "pong"

            broker_proxy.up()
            eventually(lambda: publisher.has_queue(live_queue(instance)))
            first = publisher.announce(event_type="OrderPaid", aggregate_id=ORDER)
            assert receive(ws)["event"]["event_id"] == first["event_id"]

            broker_proxy.down()  # la conexión se corta: RabbitMQ borra la cola en vivo
            eventually(lambda: not publisher.has_queue(live_queue(instance)))
            assert ask(ws, {"type": "ping"})["type"] == "pong"

            broker_proxy.up()
            eventually(lambda: publisher.has_queue(live_queue(instance)))
            second = publisher.announce(event_type="OrderDispatched", aggregate_id=ORDER)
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
        position = 0
        while not stop.is_set():
            for _ in range(50):
                position += 1  # cada ajuste más nuevo que el anterior: ninguno se descarta
                adjusted = event("StockAdjusted", position, aggregate_id="TSH-001")
                hub.publish(replace(adjusted, payload=big))
            await asyncio.sleep(0.001)

    def closed_by_server() -> bool:
        return any(
            record.getMessage() == "live.connection.closed_by_server"
            and getattr(record, "close_code", None) == SLOW_CLIENT_CLOSE
            for record in list(caplog.records)
        )

    caplog.set_level(logging.INFO, "audit_catalog.live")
    app = create_app(
        {},
        InMemoryEventStore(),
        InMemoryCatalog(),
        flood,
        LiveSettings(max_pending=50, max_replay=0),
        InMemoryBrands(),
    )
    with Api(app) as server, connect(server.url, open_timeout=5, max_queue=1) as ws:
        ws.send(json.dumps({"type": "subscribe", "channel": "stock"}))
        eventually(closed_by_server, timeout=60)  # sin leer nada
        with pytest.raises(ConnectionClosed) as closed:
            drain(ws)
    assert closed.value.rcvd is not None
    assert closed.value.rcvd.code == SLOW_CLIENT_CLOSE


def test_only_pages_from_the_allowed_origins_open_the_connection(store, publisher):
    panel, foreign = Origin("http://localhost:4200"), Origin("https://otro.example.com")
    with api(store, publisher.settings, uuid.uuid4().hex[:8], origins=frozenset({panel})) as server:
        with connect(server.url, origin=panel, open_timeout=5) as ws:
            assert ask(ws, {"type": "ping"})["type"] == "pong"
        with pytest.raises(InvalidStatus) as rejected:
            connect(server.url, origin=foreign, open_timeout=5)
        assert rejected.value.response.status_code == 403
        with server.client() as ws:  # sin Origin: no es un navegador
            assert ask(ws, {"type": "ping"})["type"] == "pong"
