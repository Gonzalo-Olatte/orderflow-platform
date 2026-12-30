"""Recorrido de verificación de la conexión en vivo ``/ws`` (``make verify-live``).

Levanta la API de audit-catalog en un puerto libre, dentro de este mismo proceso, conectada a
MongoDB y RabbitMQ a través de dos proxys TCP que se pueden cortar: así simula la caída de cada
servicio sin detener sus contenedores. El recorrido hace de consumidor: anuncia los eventos como
si ya estuvieran guardados, en el exchange de eventos registrados. Cada recorrido usa su propia
base, ``<MONGO_DB>_verificacion_<sufijo único>``, y su propio exchange de registrados,
``<AUDIT_EVENTS_QUEUE>.verificacion.<sufijo único>.recorded``: los eventos de prueba no llegan a
las APIs reales ni a otro recorrido. Borra ambos al terminar, también si falla un paso.

Levanta dos instancias de la API (cada una con su cola en vivo) para mostrar que ambas reciben
todos los eventos y que un cliente reanuda en otra instancia lo que se perdió.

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
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection, connect
from websockets.typing import Origin

from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.websocket import LiveSettings
from audit_catalog.infrastructure.messaging import consumer
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings, rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings
from tests.integration.proxy import TcpProxy

ORDER = str(uuid.uuid4())
HEARTBEAT_SECONDS = 3.0
PANEL = Origin("http://localhost:4200")

type Message = dict[str, Any] | None


class Run:
    def __init__(self) -> None:
        self.failures = 0

    def step(self, title: str, ok: bool, received: object) -> None:
        self.failures += not ok
        print(f"[{'OK ' if ok else 'MAL'}] {title}")
        print(f"      {json.dumps(received, ensure_ascii=False)}")


class Publisher:
    """Anuncia eventos como el consumidor tras guardarlos, directo al broker (sin el proxy)."""

    def __init__(self, settings: RabbitMqSettings) -> None:
        self.settings = settings

    def publish(
        self, event_type: str, aggregate_id: str, payload: dict[str, Any] | None = None
    ) -> str:
        event_id = str(uuid.uuid4())
        body = {
            "event_id": event_id,
            "event_type": event_type,
            "event_version": 1,
            "aggregate_id": aggregate_id,
            "occurred_at": datetime.now(UTC).isoformat(),
            "position": None,
            "payload": payload or {},
        }

        async def go() -> None:
            async with await consumer.connect(self.settings) as connection:
                channel = await connection.channel()
                exchange = await consumer.declare_recorded_exchange(channel, self.settings)
                await exchange.publish(
                    aio_pika.Message(json.dumps(body).encode(), correlation_id="verificacion"),
                    routing_key="",
                )

        asyncio.run(go())
        return event_id

    def delete_exchange(self) -> None:
        """Borra el exchange de registrados del recorrido."""
        settings = self.settings

        async def go() -> None:
            async with await consumer.connect(settings) as connection:
                channel = await connection.channel()
                await channel.exchange_delete(settings.recorded_exchange)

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


def is_pong(message: Message, request_id: str | None = None) -> bool:
    return message is not None and message["type"] == "pong" and message["id"] == request_id


def price(publisher: Publisher, sku: str, old: str, new: str) -> str:
    changed = {"old_price": old, "new_price": new, "old_currency": "CLP", "new_currency": "CLP"}
    return publisher.publish("ProductPriceChanged", sku, {"sku": sku, **changed})


def stock(publisher: Publisher, sku: str, available: int) -> str:
    adjusted = {"change": -1, "on_hand": available, "reserved": 0, "available": available}
    return publisher.publish("StockAdjusted", sku, {"sku": sku, **adjusted})


def notice(message: Message, kind: str, event_id: str) -> bool:
    return message is not None and message["type"] == kind and message["event_id"] == event_id


@contextlib.contextmanager
def serving() -> Iterator[int]:
    """La API en un hilo de este proceso; sus logs JSON van a un búfer, no a la pantalla.

    Entrega el puerto que tomó uvicorn: elegirlo antes dejaría un lapso en que otro programa
    podría ocuparlo.
    """
    app = create_app(
        live=LiveSettings(heartbeat_timeout=HEARTBEAT_SECONDS), origins=frozenset({PANEL})
    )
    configure_logging("WARNING", io.StringIO())
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning", ws_max_size=16384))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            sys.exit("La API no arrancó")
        time.sleep(0.1)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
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
            drain(ws)
            return True, message
    return False, message


def drain(ws: ClientConnection) -> None:
    """Descarta lo que quedó en camino de los intentos anteriores."""
    while receive(ws, timeout=0.5) is not None:
        pass


def scenario(url: str, other: str, publisher: Publisher, mongo: TcpProxy, broker: TcpProxy) -> int:
    run = Run()
    print("\n== Orígenes ==")
    with connect(url, origin=PANEL, open_timeout=10) as ws:
        pong = ask(ws, {"type": "ping"})
        run.step(f"El panel ({PANEL}) se conecta", is_pong(pong), pong)
    try:
        connect(url, origin=Origin("https://otro.example.com"), open_timeout=10).close()
        status = 101
    except InvalidStatus as error:
        status = error.response.status_code
    run.step("Una página de otro sitio recibe 403 y no se conecta", status == 403, status)

    print("\n== Dos instancias ==")
    with connect(url, open_timeout=10) as ws, connect(other, open_timeout=10) as ws2:
        for each in (ws, ws2):
            ask(each, {"type": "subscribe", "channel": "stock"})
            until_delivered(each, publisher, "StockAdjusted", "WARM-UP")
        for each in (ws, ws2):
            drain(each)
        adjusted = publisher.publish("StockAdjusted", "TSH-001")
        first, second = receive(ws), receive(ws2)
        run.step(
            "El mismo ajuste de stock llega a un cliente de cada instancia",
            is_event(first, adjusted) and is_event(second, adjusted),
            [first, second],
        )

    with connect(url, open_timeout=10) as ws:
        print("\n== Protocolo ==")
        pong = ask(ws, {"type": "ping", "id": "p-1"})
        run.step(
            "ping recibe pong con el mismo id y la hora del servidor", is_pong(pong, "p-1"), pong
        )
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
        run.step("La conexión sigue abierta tras los errores", is_pong(pong), pong)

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
        changed = price(publisher, "TSH-001", "9000", "10000")
        reply = receive(ws)
        run.step(
            "El canal stock también trae los cambios de precio", is_event(reply, changed), reply
        )
        ask(ws, {"type": "unsubscribe", "channel": "stock"})

        print("\n== Avisos del carrito ==")
        cart = {"channel": "cart", "skus": ["tsh-001", "MUG-002"]}
        reply = ask(ws, {"type": "subscribe", **cart, "id": "carrito"})
        run.step(
            "Suscribir el carrito con sus SKU (quedan en mayúsculas)",
            reply is not None and reply.get("skus") == ["MUG-002", "TSH-001"],
            reply,
        )
        raised = price(publisher, "TSH-001", "10000", "12000")
        price(publisher, "SOC-003", "5000", "4000")  # no está en el carrito
        reply = receive(ws)
        run.step(
            "price_changed con el precio anterior y el nuevo",
            notice(reply, "price_changed", raised),
            reply,
        )
        low = stock(publisher, "MUG-002", 1)
        reply = receive(ws)
        run.step(
            "stock_changed con el disponible actual", notice(reply, "stock_changed", low), reply
        )
        reply = ask(ws, {"type": "subscribe", "channel": "cart", "skus": ["TSH-001"]})
        run.step(
            "Quitar un producto actualiza la suscripción",
            reply is not None and reply.get("skus") == ["TSH-001"],
            reply,
        )
        stock(publisher, "MUG-002", 0)
        reply = receive(ws, timeout=2)
        run.step("Ya no llegan avisos del producto quitado", reply is None, reply)

    print("\n== Reanudación en otra instancia ==")
    publisher.publish("OrderDispatched", ORDER)
    price(publisher, "TSH-001", "12000", "11500")
    missed = price(publisher, "TSH-001", "11500", "11000")
    print("      (el cliente se desconectó; se publicaron un despacho y dos cambios de precio)")
    with connect(other, open_timeout=10) as watcher:
        # Una marca al final: RabbitMQ entrega en orden, así que cuando llega a la otra
        # instancia, esta ya leyó el despacho y el precio.
        ask(watcher, {"type": "subscribe", "channel": "stock"})
        mark = publisher.publish("StockAdjusted", "MARK-001")
        while (arrived := receive(watcher, timeout=10)) is not None and not is_event(arrived, mark):
            pass
    with connect(other, open_timeout=10) as ws:
        resume = {
            "type": "resume",
            "event_id": low,
            "subscriptions": [
                {"channel": "cart", "skus": ["TSH-001"]},
                {"channel": "order", "order_id": ORDER},
            ],
            "id": "volver",
        }
        reply = ask(ws, resume)
        run.step(
            "resume en la otra instancia: completo, 2 mensajes (el despacho y el último precio)",
            reply is not None and reply.get("complete") is True and reply.get("replayed") == 2,
            reply,
        )
        replayed = [receive(ws) for _ in range(2)]
        kinds = [None if m is None else m["type"] for m in replayed]
        run.step(
            "Llegan en orden: el despacho y solo el precio vigente",
            kinds == ["event", "price_changed"] and notice(replayed[1], "price_changed", missed),
            kinds,
        )
        pong = ask(ws, {"type": "ping"})
        run.step("Después no queda nada repetido en camino", is_pong(pong), pong)

        print("\n== MongoDB caído ==")
        mongo.down()
        another = {"type": "subscribe", "channel": "order", "order_id": str(uuid.uuid4())}
        reply = ask(ws, {**another, "id": "sin-mongo"})
        run.step(
            "Suscribirse a una orden: error store_unavailable",
            code(reply) == "store_unavailable",
            reply,
        )
        pong = ask(ws, {"type": "ping"})
        run.step("La conexión sigue abierta", pong is not None and pong["type"] == "pong", pong)
        with connect(url, open_timeout=10) as again:
            reply = ask(again, {**resume, "id": "sin-mongo"})
        restored = [] if reply is None else [s["channel"] for s in reply.get("subscriptions", [])]
        failed = [] if reply is None else [f["code"] for f in reply.get("failed", [])]
        run.step(
            "resume sin MongoDB: restaura el carrito y lista la orden como fallida",
            restored == ["cart"] and failed == ["store_unavailable"],
            reply,
        )
        mongo.up()

        print("\n== RabbitMQ caído y de vuelta ==")
        broker.down()
        deadline = time.monotonic() + 20
        while True:  # hasta que la API note el corte
            ask(ws, {"type": "ping"})  # mantiene abierta esta conexión
            with connect(url, open_timeout=10) as during:
                reply = ask(during, {**resume, "id": "durante-el-corte"})
            noticed = reply is not None and reply.get("complete") is False
            if noticed or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        run.step("resume durante el corte: complete=false (no sabe qué se pierde)", noticed, reply)
        pong = ask(ws, {"type": "ping"})
        run.step(
            "Con RabbitMQ caído la conexión responde",
            pong is not None and pong["type"] == "pong",
            pong,
        )
        broker.up()
        ask(ws, {"type": "subscribe", "channel": "stock"})
        delivered, reply = until_delivered(ws, publisher, "StockAdjusted", "TSH-001")
        run.step("Al volver RabbitMQ los eventos llegan de nuevo", delivered, reply)

    with connect(url, open_timeout=10) as ws:
        reply = ask(ws, {**resume, "id": "tras-el-corte"})
        run.step(
            "resume desde antes del corte: complete=false (el panel vuelve a leer por REST)",
            reply is not None and reply.get("complete") is False,
            reply,
        )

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
    suffix = uuid.uuid4().hex[:12]
    database = f"{mongo_config.database}_verificacion_{suffix}"
    # El exchange de registrados se llama como la cola más ``.recorded``: con una cola propia, el
    # recorrido no anuncia nada a las APIs reales.
    queue = f"{broker_config.queue}.verificacion.{suffix}"
    publisher = Publisher(RabbitMqSettings(**{**_fields(broker_config), "queue": queue}))
    try:
        with create_client(mongo_config) as client:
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
                    "AUDIT_EVENTS_QUEUE": queue,
                }
            )
            with serving() as port, serving() as other:
                url, other_url = f"ws://127.0.0.1:{port}/ws", f"ws://127.0.0.1:{other}/ws"
                print(f"API de audit-catalog en {url} y {other_url}")
                print(f"(base {database}, exchange {publisher.settings.recorded_exchange})")
                return scenario(url, other_url, publisher, mongo, broker)
    finally:
        try:
            with create_client(mongo_config) as client:
                client.drop_database(database)
        finally:
            publisher.delete_exchange()


def _fields(settings: RabbitMqSettings) -> dict[str, Any]:
    return {name: getattr(settings, name) for name in settings.__slots__}


if __name__ == "__main__":
    sys.exit(main())
