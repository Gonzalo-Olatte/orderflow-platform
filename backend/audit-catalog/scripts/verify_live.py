"""Recorrido de verificación de la conexión en vivo ``/ws`` (``make verify-live``).

Levanta la API de audit-catalog en un puerto libre, dentro de este mismo proceso, conectada a
MongoDB y RabbitMQ a través de dos proxys TCP que se pueden cortar: así simula la caída de cada
servicio sin detener sus contenedores. Usa su propia base, ``<MONGO_DB>_verificacion``, y su
propio exchange, ``<RABBITMQ_EXCHANGE>.verificacion``: los eventos de prueba no llegan a la
auditoría real. Borra ambos al terminar.

Un cliente WebSocket real recorre el protocolo; cada paso muestra lo que recibió y si era lo
esperado, y el recorrido termina con código 1 si alguno no lo fue. Se ejecuta desde
``backend/audit-catalog`` con ``uv run --env-file ../../.env python -m scripts.verify_live``.
"""

import asyncio
import contextlib
import io
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import aio_pika
import uvicorn
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.websocket import LiveSettings
from audit_catalog.infrastructure.messaging import consumer
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings, rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings
from scripts.verify_catalog import free_port
from tests.integration.proxy import TcpProxy

ORDER = str(uuid.uuid4())
HEARTBEAT_SECONDS = 3.0

type Message = dict[str, Any] | None


class Run:
    def __init__(self) -> None:
        self.failures = 0

    def step(self, title: str, ok: bool, received: object) -> None:
        self.failures += not ok
        print(f"[{'OK ' if ok else 'MAL'}] {title}")
        print(f"      {json.dumps(received, ensure_ascii=False)}")


class Publisher:
    """Publica como orders-inventory, directo al broker (sin pasar por el proxy)."""

    def __init__(self, settings: RabbitMqSettings) -> None:
        self.settings = settings

    def publish(self, event_type: str, aggregate_id: str) -> str:
        event_id = str(uuid.uuid4())
        body = {
            "event_id": event_id,
            "event_type": event_type,
            "event_version": 1,
            "aggregate_id": aggregate_id,
            "occurred_at": datetime.now(UTC).isoformat(),
            "position": None,
            "payload": {},
        }

        async def go() -> None:
            async with await consumer.connect(self.settings) as connection:
                channel = await connection.channel()
                exchange = await channel.declare_exchange(
                    self.settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
                )
                await exchange.publish(
                    aio_pika.Message(json.dumps(body).encode(), correlation_id="verificacion"),
                    routing_key=f"orders-inventory.{event_type}",
                )

        asyncio.run(go())
        return event_id

    def delete_exchange(self) -> None:
        async def go() -> None:
            async with await consumer.connect(self.settings) as connection:
                await (await connection.channel()).exchange_delete(self.settings.exchange)

        asyncio.run(go())


def ask(ws: ClientConnection, message: dict[str, Any] | str) -> Message:
    ws.send(message if isinstance(message, str) else json.dumps(message))
    return receive(ws)


def receive(ws: ClientConnection, timeout: float = 5) -> Message:
    try:
        return dict(json.loads(ws.recv(timeout=timeout)))
    except TimeoutError:
        return None


def is_event(message: Message, event_id: str) -> bool:
    return (
        message is not None
        and message["type"] == "event"
        and (message["event"]["event_id"] == event_id)
    )


def code(message: Message) -> object:
    return None if message is None else message.get("code")


@contextlib.contextmanager
def serving(port: int) -> Iterator[None]:
    """La API en un hilo de este proceso; sus logs JSON van a un búfer, no a la pantalla."""
    app = create_app(live=LiveSettings(heartbeat_timeout=HEARTBEAT_SECONDS))
    configure_logging("WARNING", io.StringIO())
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning", ws_max_size=16384))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            sys.exit("La API no arrancó")
        time.sleep(0.1)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def until_delivered(
    ws: ClientConnection, publisher: Publisher, event_type: str, aggregate_id: str
) -> tuple[bool, Message]:
    """Publica hasta que el evento llega: la API tarda en (re)conectar con RabbitMQ."""
    deadline = time.monotonic() + 40
    message: Message = None
    while time.monotonic() < deadline:
        event_id = publisher.publish(event_type, aggregate_id)
        message = receive(ws, timeout=1)
        if is_event(message, event_id):
            return True, message
    return False, message


def scenario(url: str, publisher: Publisher, mongo: TcpProxy, broker: TcpProxy) -> int:
    run = Run()
    with connect(url, open_timeout=10) as ws:
        print("\n== Protocolo ==")
        pong = ask(ws, {"type": "ping", "id": "p-1"})
        run.step("ping recibe pong con el mismo id", pong == {"type": "pong", "id": "p-1"}, pong)
        follow = {"type": "subscribe", "channel": "order", "order_id": ORDER, "id": "orden"}
        reply = ask(ws, follow)
        run.step(
            "Suscribirse a una orden conocida",
            reply is not None and reply["type"] == "subscribed",
            reply,
        )
        reply = ask(ws, {"type": "subscribe", "channel": "stock", "id": "stock"})
        run.step("Suscribirse al stock", reply is not None and reply["type"] == "subscribed", reply)
        unknown = {"type": "subscribe", "channel": "order", "order_id": str(uuid.uuid4())}
        reply = ask(ws, unknown)
        run.step(
            "Orden sin eventos: error order_not_found", code(reply) == "order_not_found", reply
        )
        reply = ask(ws, "esto no es JSON")
        run.step("JSON inválido: error invalid_message", code(reply) == "invalid_message", reply)
        reply = ask(ws, {"type": "borrar_orden", "order_id": ORDER})
        run.step("Tipo desconocido: error invalid_message", code(reply) == "invalid_message", reply)
        pong = ask(ws, {"type": "ping"})
        run.step(
            "La conexión sigue abierta tras los errores", pong == {"type": "pong", "id": None}, pong
        )

        print("\n== Eventos en vivo ==")
        delivered, reply = until_delivered(ws, publisher, "OrderPaid", ORDER)
        run.step("OrderPaid de la orden llega por su canal", delivered, reply)
        publisher.publish("OrderPaid", str(uuid.uuid4()))
        adjusted = publisher.publish("StockAdjusted", "TSH-001")
        reply = receive(ws)
        run.step(
            "El evento de otra orden no llega; el de stock sí", is_event(reply, adjusted), reply
        )
        reply = ask(ws, {"type": "unsubscribe", "channel": "order", "order_id": ORDER})
        run.step(
            "Desuscribirse de la orden",
            reply is not None and reply["type"] == "unsubscribed",
            reply,
        )
        publisher.publish("OrderDispatched", ORDER)
        reply = receive(ws, timeout=2)
        run.step("Tras desuscribirse no llegan sus eventos", reply is None, reply)

        print("\n== MongoDB caído ==")
        mongo.down()
        reply = ask(ws, {**follow, "id": "sin-mongo"})
        run.step(
            "Suscribirse a una orden: error store_unavailable",
            code(reply) == "store_unavailable",
            reply,
        )
        pong = ask(ws, {"type": "ping"})
        run.step("La conexión sigue abierta", pong is not None and pong["type"] == "pong", pong)
        mongo.up()

        print("\n== RabbitMQ caído y de vuelta ==")
        broker.down()
        pong = ask(ws, {"type": "ping"})
        run.step(
            "Con RabbitMQ caído la conexión responde",
            pong is not None and pong["type"] == "pong",
            pong,
        )
        broker.up()
        delivered, reply = until_delivered(ws, publisher, "StockAdjusted", "TSH-001")
        run.step("Al volver RabbitMQ los eventos llegan de nuevo", delivered, reply)

    print("\n== Heartbeat ==")
    with connect(url, open_timeout=10) as silent:
        started = time.monotonic()
        try:
            silent.recv(timeout=HEARTBEAT_SECONDS * 4)
            closed: object = "no se cerró"
        except ConnectionClosed as error:
            closed = None if error.rcvd is None else error.rcvd.code
        seconds = round(time.monotonic() - started, 1)
        run.step(
            f"Cliente que no envía nada: cerrado con 4408 a los {seconds} s",
            closed == 4408,
            {"close_code": closed},
        )

    print(
        f"\n{'Todo como se esperaba.' if not run.failures else f'{run.failures} pasos fallaron.'}"
    )
    return 1 if run.failures else 0


def main() -> int:
    mongo_config, broker_config = mongo_settings(), rabbitmq_settings()
    database = f"{mongo_config.database}_verificacion"
    exchange = f"{broker_config.exchange}.verificacion"
    publisher = Publisher(RabbitMqSettings(**{**_fields(broker_config), "exchange": exchange}))
    with create_client(mongo_config) as client:
        client.drop_database(database)
        store = MongoEventStore(client, database)
        store.prepare()
        store.add(
            AuditEvent(
                event_id=uuid.uuid4(),
                event_type="OrderCreated",
                event_version=1,
                aggregate_id=ORDER,
                occurred_at=datetime.now(UTC),
                position=None,
                payload={},
                correlation_id="verificacion",
            ),
            datetime.now(UTC),
        )
    port = free_port()
    with (
        TcpProxy(mongo_config.host, mongo_config.port) as mongo,
        TcpProxy(broker_config.host, broker_config.port) as broker,
    ):
        os.environ.update(
            {
                "MONGO_HOST": "127.0.0.1",
                "MONGO_PORT": str(mongo.port),
                "MONGO_DB": database,
                "RABBITMQ_HOST": "127.0.0.1",
                "RABBITMQ_PORT": str(broker.port),
                "RABBITMQ_EXCHANGE": exchange,
            }
        )
        with serving(port):
            url = f"ws://127.0.0.1:{port}/ws"
            print(f"API de audit-catalog en {url} (base {database}, exchange {exchange})")
            result = scenario(url, publisher, mongo, broker)
    publisher.delete_exchange()
    with create_client(mongo_config) as client:
        client.drop_database(database)
    return result


def _fields(settings: RabbitMqSettings) -> dict[str, Any]:
    return {name: getattr(settings, name) for name in settings.__slots__}


if __name__ == "__main__":
    sys.exit(main())
