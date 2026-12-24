"""Piezas comunes de las pruebas de ``/ws``: la API servida por uvicorn en un hilo, un
publicador que habla directo con RabbitMQ y la lectura de mensajes del cliente."""

import asyncio
import itertools
import json
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, Self

import aio_pika
import uvicorn
from pymongo import MongoClient
from websockets.sync.client import ClientConnection, connect

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.feed import LIVE_QUEUE_PREFIX, rabbitmq_feed
from audit_catalog.infrastructure.live.websocket import LiveSettings
from audit_catalog.infrastructure.messaging import consumer
from audit_catalog.infrastructure.messaging.redelivery import retry_queue
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings
from audit_catalog.infrastructure.persistence.brand_store import MongoBrandRepository
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore
from tests.integration.conftest import TEST_DATABASE, rabbitmq_test_settings
from tests.unit.fakes import envelope

POSITIONS = itertools.count(1)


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

    def announce(self, **changes: Any) -> dict[str, Any]:
        """Anuncia un evento como lo hace el consumidor después de guardarlo, con una ``position``
        única y creciente como la del outbox (la API descarta avisos de producto que no avanzan)."""
        sent = envelope(event_id=str(uuid.uuid4()), position=next(POSITIONS), **changes)

        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            exchange = await consumer.declare_recorded_exchange(channel, self.settings)
            await exchange.publish(
                aio_pika.Message(json.dumps(sent).encode(), correlation_id="req-3-8"),
                routing_key="",
            )

        self._run(action)
        return sent

    def publish_like_the_relay(self, **changes: Any) -> dict[str, Any]:
        """Publica como el relay de orders-inventory: con confirmación y ``mandatory``.

        El relay solo marca el evento como publicado si el broker lo enrutó a alguna cola; si no,
        el broker lo devuelve y aquí se lanza ``DeliveryError``.
        """
        sent = envelope(event_id=str(uuid.uuid4()), **changes)

        async def go() -> None:
            async with await consumer.connect(self.settings) as connection:
                channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
                exchange = await channel.declare_exchange(
                    self.settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
                )
                await exchange.publish(
                    aio_pika.Message(json.dumps(sent).encode()),
                    routing_key=f"orders-inventory.{sent['event_type']}",
                    mandatory=True,
                )

        asyncio.run(go())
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

    def count(self, queue: str) -> int:
        async def action(channel: aio_pika.abc.AbstractChannel) -> int:
            declared = await channel.declare_queue(queue, passive=True)
            return declared.declaration_result.message_count or 0

        return int(self._run(action))

    def delete(self) -> None:
        """Borra el exchange y las colas de la prueba, también las de reintento que declaró una
        API en otro proceso con la política del entorno (``AUDIT_RETRY_*``)."""
        delays = set(self.settings.retry.delays) | set(rabbitmq_test_settings().retry.delays)

        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            await channel.queue_delete(self.settings.queue)
            await channel.queue_delete(self.settings.dead_letter_queue)
            for delay in delays:
                await channel.queue_delete(retry_queue(self.settings, delay))
            await channel.exchange_delete(self.settings.exchange)
            await channel.exchange_delete(self.settings.recorded_exchange)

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


def api(
    mongo: MongoClient[dict[str, Any]],
    broker: RabbitMqSettings,
    instance: str,
    live: LiveSettings | None = None,
    origins: frozenset[str] = frozenset(),
) -> Api:
    return Api(
        create_app(
            {},
            MongoEventStore(mongo, TEST_DATABASE),
            MongoCatalogRepository(mongo, TEST_DATABASE),
            rabbitmq_feed(broker, instance),
            live,
            MongoBrandRepository(mongo, TEST_DATABASE),
            origins,
        )
    )


def live_queue(instance: str) -> str:
    return f"{LIVE_QUEUE_PREFIX}.{instance}"
