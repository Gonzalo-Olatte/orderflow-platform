"""``/ws`` con varias instancias, reanudación y avisos del carrito (3.9).

La prueba de escalado levanta cada instancia como un proceso uvicorn separado sobre el mismo
exchange de RabbitMQ y la misma base de MongoDB de pruebas: cada una declara su propia cola en
vivo. Las demás sirven la API en un hilo. Los clientes son WebSocket reales y las caídas se
simulan con un proxy TCP.
"""

import contextlib
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from websockets.sync.client import ClientConnection, connect

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.feed import rabbitmq_feed
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings
from audit_catalog.infrastructure.persistence.brand_store import MongoBrandRepository
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from tests.contracts.event_reader_contract import ORDER
from tests.integration.conftest import TEST_DATABASE, mongo_test_settings
from tests.integration.live_support import (
    Api,
    Publisher,
    api,
    ask,
    eventually,
    live_queue,
    receive,
)
from tests.integration.proxy import TcpProxy

SERVICE_ROOT = Path(__file__).resolve().parents[2]
INSTANCES = 3
CART = {"channel": "cart", "skus": ["TSH-001", "MUG-002"]}
ORDER_SUB = {"channel": "order", "order_id": ORDER}
STOCK_SUB = {"channel": "stock"}

# Cada instancia toma su puerto, lo conserva y lo informa en su salida: elegirlo antes desde la
# prueba dejaría un lapso en que otro programa podría ocuparlo.
SERVER = """
import socket
import uvicorn
from audit_catalog.infrastructure.api.app import create_app

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
print(f"ws://127.0.0.1:{sock.getsockname()[1]}/ws", flush=True)
uvicorn.Server(uvicorn.Config(create_app, factory=True)).run(sockets=[sock])
"""


def price(publisher: Publisher, sku: str, old: str = "10000", new: str = "12000") -> dict[str, Any]:
    payload = {
        "sku": sku,
        "old_price": old,
        "old_currency": "CLP",
        "new_price": new,
        "new_currency": "CLP",
    }
    return publisher.publish(event_type="ProductPriceChanged", aggregate_id=sku, payload=payload)


def stock(publisher: Publisher, sku: str, available: int) -> dict[str, Any]:
    payload = {"sku": sku, "change": -1, "on_hand": available, "reserved": 0}
    return publisher.publish(
        event_type="StockAdjusted", aggregate_id=sku, payload={**payload, "available": available}
    )


def event_id(message: dict[str, Any]) -> str:
    """El ``event_id`` de un ``event`` o de un aviso del carrito."""
    return str(message["event"]["event_id"] if message["type"] == "event" else message["event_id"])


def until_pong(ws: ClientConnection) -> list[dict[str, Any]]:
    """Lo que llega antes del ``pong``: todo lo que el servidor ya tenía para este cliente."""
    ws.send(json.dumps({"type": "ping"}))
    received = []
    while (message := receive(ws))["type"] != "pong":
        received.append(message)
    return received


def collect(ws: ClientConnection, count: int) -> list[dict[str, Any]]:
    return [receive(ws, timeout=20) for _ in range(count)]


def resume(after: str, *subscriptions: dict[str, Any]) -> dict[str, Any]:
    return {"type": "resume", "event_id": after, "subscriptions": list(subscriptions)}


class Instance:
    """audit-catalog en su propio proceso, con el intérprete de este entorno."""

    def __init__(self, broker: RabbitMqSettings, log: Path) -> None:
        mongo = mongo_test_settings()
        self.log = log
        env = {
            **os.environ,
            "MONGO_HOST": mongo.host,
            "MONGO_PORT": str(mongo.port),
            "MONGO_DB": TEST_DATABASE,
            "MONGO_INITDB_ROOT_USERNAME": mongo.username,
            "MONGO_INITDB_ROOT_PASSWORD": mongo.password,
            "RABBITMQ_HOST": broker.host,
            "RABBITMQ_PORT": str(broker.port),
            "RABBITMQ_DEFAULT_USER": broker.login,
            "RABBITMQ_DEFAULT_PASS": broker.password,
            "RABBITMQ_VHOST": broker.virtualhost,
            "RABBITMQ_EXCHANGE": broker.exchange,
            "AUDIT_EVENTS_QUEUE": broker.queue,
        }
        with log.open("ab") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-c", SERVER], cwd=SERVICE_ROOT, env=env, stdout=out, stderr=out
            )

    def client(self) -> ClientConnection:
        deadline = time.monotonic() + 60
        while True:
            if (url := self.url()) is not None:
                with contextlib.suppress(OSError):  # informó su puerto, pero todavía no atiende
                    return connect(url, open_timeout=5)
            assert self.process.poll() is None, self.output()
            assert time.monotonic() < deadline, self.output()
            time.sleep(0.2)

    def url(self) -> str | None:
        """La dirección que informó el proceso, o ``None`` si todavía no lo hizo."""
        for line in self.output().splitlines(keepends=True):
            if line.startswith("ws://") and line.endswith("\n"):
                return line.strip()
        return None

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover (solo si uvicorn no se detiene)
            self.process.kill()
            self.process.wait(timeout=15)


@pytest.fixture
def instances(store, publisher, tmp_path) -> Iterator[list[Instance]]:
    publisher.declare_audit_queue()
    started = [
        Instance(publisher.settings, tmp_path / f"instancia-{n}.log") for n in range(INSTANCES)
    ]
    yield started
    for instance in started:
        instance.stop()


def wait_until_every_instance_reads(publisher: Publisher, clients: list[ClientConnection]) -> int:
    """Publica ajustes de calentamiento hasta que cada cliente (uno por instancia) recibe alguno:
    recién entonces todas las colas en vivo están enlazadas. Devuelve cuántos publicó."""
    published = 0
    pending = set(range(len(clients)))
    deadline = time.monotonic() + 60
    while pending:
        assert time.monotonic() < deadline, "alguna instancia no empezó a leer"
        stock(publisher, "WARM-UP", 1)
        published += 1
        time.sleep(0.3)
        pending -= {n for n in pending if until_pong(clients[n])}
    time.sleep(0.5)
    for each in clients:  # lo que llegó tarde del calentamiento
        until_pong(each)
    return published


def test_every_instance_receives_every_event_and_resume_works_across_instances(
    instances, publisher
):
    first, second, _ = instances
    with contextlib.ExitStack() as stack:
        watchers = [stack.enter_context(instance.client()) for instance in instances]
        for ws in watchers:
            assert ask(ws, {"type": "subscribe", **STOCK_SUB})["type"] == "subscribed"
        warm_up = wait_until_every_instance_reads(publisher, watchers)

        # Un cliente con su carrito y su orden, conectado a la primera instancia.
        with first.client() as shopper:
            assert ask(shopper, {"type": "subscribe", **CART})["type"] == "subscribed"
            assert ask(shopper, {"type": "subscribe", **ORDER_SUB})["type"] == "subscribed"
            seen = price(publisher, "TSH-001")
            assert event_id(receive(shopper)) == seen["event_id"]
        # Se cortó: se pierde lo que se publica ahora.
        missed = [
            stock(publisher, "MUG-002", 1),
            stock(publisher, "SOC-003", 9),  # no está en su carrito
            publisher.publish(event_type="OrderPaid", aggregate_id=ORDER),
            price(publisher, "TSH-001", "12000", "11000"),
        ]
        # Un ajuste más, de ningún carrito, como marca: RabbitMQ entrega en orden, así que cuando
        # un observador lo recibe, su instancia ya leyó todo lo anterior.
        mark = stock(publisher, "MARK-001", 1)
        # Cada instancia lee todos los eventos: los tres observadores de stock ven los ajustes.
        for ws in watchers:
            assert [event_id(message) for message in collect(ws, 3)] == [
                missed[0]["event_id"],
                missed[1]["event_id"],
                mark["event_id"],
            ]

        # Se reconecta a otra instancia y reanuda desde el último evento que recibió.
        with second.client() as shopper:
            resumed = ask(shopper, resume(seen["event_id"], CART, ORDER_SUB))
            assert (resumed["type"], resumed["complete"], resumed["replayed"]) == (
                "resumed",
                True,
                3,
            )
            replayed = collect(shopper, 3)
            assert [(message["type"], event_id(message)) for message in replayed] == [
                ("stock_changed", missed[0]["event_id"]),
                ("event", missed[2]["event_id"]),
                ("price_changed", missed[3]["event_id"]),
            ]
            assert replayed[0]["available"] == 1
            assert (replayed[2]["old_price"], replayed[2]["new_price"]) == ("12000", "11000")
            # Después llega lo nuevo, una sola vez.
            dispatched = publisher.publish(event_type="OrderDispatched", aggregate_id=ORDER)
            assert event_id(receive(shopper)) == dispatched["event_id"]
            assert until_pong(shopper) == []

        # La cola de auditoría guarda una copia de cada evento, no una por instancia.
        total = warm_up + 1 + len(missed) + 1 + 1
        eventually(lambda: publisher.count(publisher.settings.queue) >= total)
        assert publisher.count(publisher.settings.queue) == total
    for instance in instances:
        assert instance.process.poll() is None, instance.output()


def test_price_and_stock_notices_reach_only_the_carts_that_hold_the_sku(store, publisher):
    publisher.declare_audit_queue()
    instance = uuid.uuid4().hex[:8]
    with api(store, publisher.settings, instance) as server:
        eventually(lambda: publisher.has_queue(live_queue(instance)))
        with server.client() as polera, server.client() as taza, server.client() as both:
            ask(polera, {"type": "subscribe", "channel": "cart", "skus": ["TSH-001"]})
            ask(taza, {"type": "subscribe", "channel": "cart", "skus": ["MUG-002"]})
            ask(both, {"type": "subscribe", **CART})

            # Primero uno de ningún carrito: si llegara a alguno, sería su primer mensaje.
            price(publisher, "HAT-004")
            raised = price(publisher, "TSH-001")
            sold_out = stock(publisher, "MUG-002", 0)

            assert [event_id(message) for message in collect(polera, 1)] == [raised["event_id"]]
            assert [event_id(message) for message in collect(taza, 1)] == [sold_out["event_id"]]
            assert [event_id(message) for message in collect(both, 2)] == [
                raised["event_id"],
                sold_out["event_id"],
            ]
            for ws in (polera, taza, both):
                assert until_pong(ws) == []


def test_resume_with_mongodb_down_restores_the_rest_and_lists_the_failed_orders(publisher):
    mongo = mongo_test_settings()
    instance = uuid.uuid4().hex[:8]
    with TcpProxy(mongo.host, mongo.port, up=False) as mongo_proxy:
        settings = mongo_test_settings(host="127.0.0.1", port=mongo_proxy.port)
        with create_client(settings, timeout=0.5) as client:
            server = Api(
                create_app(
                    {},
                    MongoEventStore(client, TEST_DATABASE),
                    MongoCatalogRepository(client, TEST_DATABASE),
                    rabbitmq_feed(publisher.settings, instance),
                    brands=MongoBrandRepository(client, TEST_DATABASE),
                )
            )
            with server:
                eventually(lambda: publisher.has_queue(live_queue(instance)))
                with server.client() as ws:
                    ask(ws, {"type": "subscribe", **CART})
                    seen = stock(publisher, "TSH-001", 5)
                    assert event_id(receive(ws)) == seen["event_id"]
                missed = stock(publisher, "TSH-001", 4)
                time.sleep(0.5)
                with server.client() as ws:
                    resumed = ask(ws, resume(seen["event_id"], CART, ORDER_SUB))
                    # Restaura el carrito y dice que la orden falló, para reintentarla sola.
                    assert (resumed["complete"], resumed["replayed"]) == (True, 1)
                    assert [each["channel"] for each in resumed["subscriptions"]] == ["cart"]
                    assert [(each["order_id"], each["code"]) for each in resumed["failed"]] == [
                        (ORDER, "store_unavailable")
                    ]
                    assert event_id(receive(ws)) == missed["event_id"]


def test_after_a_rabbitmq_outage_resume_from_before_it_asks_to_reload(store, publisher):
    instance = uuid.uuid4().hex[:8]
    broker = publisher.settings
    with TcpProxy(broker.host, broker.port) as broker_proxy:
        through_proxy = replace(broker, host="127.0.0.1", port=broker_proxy.port)
        with api(store, through_proxy, instance) as server:
            eventually(lambda: publisher.has_queue(live_queue(instance)))
            with server.client() as ws:
                ask(ws, {"type": "subscribe", **STOCK_SUB})
                seen = stock(publisher, "TSH-001", 5)
                assert event_id(receive(ws)) == seen["event_id"]

                broker_proxy.down()  # la cola en vivo se borra: lo de ahora no llega
                eventually(lambda: not publisher.has_queue(live_queue(instance)))
                stock(publisher, "TSH-001", 4)
                # Durante el corte tampoco puede reanudar: no sabe qué se está perdiendo.
                with server.client() as during:
                    resumed = ask(during, resume(seen["event_id"], STOCK_SUB))
                    assert (resumed["complete"], resumed["replayed"]) == (False, 0)
                broker_proxy.up()
                eventually(lambda: publisher.has_queue(live_queue(instance)))

            with server.client() as ws:
                resumed = ask(ws, resume(seen["event_id"], STOCK_SUB))
                # No sabe qué pasó durante el corte: lo dice, y el cliente vuelve a leer por REST.
                assert (resumed["complete"], resumed["replayed"]) == (False, 0)
                after = stock(publisher, "TSH-001", 3)
                assert event_id(receive(ws)) == after["event_id"]
