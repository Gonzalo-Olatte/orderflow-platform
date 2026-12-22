"""El consumidor contra RabbitMQ y MongoDB reales, también con cada uno caído.

Las caídas se simulan con un proxy TCP entre el consumidor y cada servicio; las pruebas publican
y leen directo, sin pasar por el proxy.
"""

import asyncio
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any, cast

import aio_pika
import pamqp.encode
import pytest
from aio_pika.message import IncomingMessage
from pymongo import MongoClient

from audit_catalog.application.retry import RetryPolicy
from audit_catalog.application.use_cases.timeline import get_order_timeline
from audit_catalog.infrastructure.api.health import check_health, mongodb_check, rabbitmq_check
from audit_catalog.infrastructure.messaging.consumer import connect, consume
from audit_catalog.infrastructure.messaging.process import run
from audit_catalog.infrastructure.messaging.redelivery import retry_queue
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings
from audit_catalog.infrastructure.persistence.event_store import (
    EVENTS,
    MongoEventStore,
    create_client,
)
from tests.integration.conftest import TEST_DATABASE, mongo_test_settings
from tests.integration.proxy import TcpProxy
from tests.unit.fakes import envelope


class Broker:
    """Lado del publicador: publica como orders-inventory e inspecciona las colas."""

    def __init__(self, settings: RabbitMqSettings) -> None:
        self.settings = settings

    def _run[T](self, action: Callable[[aio_pika.abc.AbstractChannel], Any]) -> Any:
        async def go() -> Any:
            async with await connect(self.settings) as connection:
                return await action(await connection.channel(publisher_confirms=True))

        return asyncio.run(go())

    def publish(self, *events: dict[str, Any] | bytes) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            exchange = await channel.get_exchange(self.settings.exchange)
            for event in events:
                is_raw = isinstance(event, bytes)
                fields = {} if is_raw else cast(dict[str, Any], event)
                await exchange.publish(
                    aio_pika.Message(
                        cast(bytes, event) if is_raw else json.dumps(event).encode(),
                        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                        message_id=fields.get("event_id"),
                        correlation_id="req-3-2",
                        type=fields.get("event_type"),
                    ),
                    routing_key=f"orders-inventory.{fields.get('event_type', 'Broken')}",
                    mandatory=True,
                )

        self._run(action)

    def count(self, queue: str) -> int:
        async def action(channel: aio_pika.abc.AbstractChannel) -> int:
            declared = await channel.declare_queue(queue, passive=True)
            return declared.declaration_result.message_count or 0

        return cast(int, self._run(action))

    def dead_letters(self) -> list[aio_pika.abc.AbstractIncomingMessage]:
        """Saca todos los mensajes de la cola ``.dead``."""

        async def action(
            channel: aio_pika.abc.AbstractChannel,
        ) -> list[aio_pika.abc.AbstractIncomingMessage]:
            queue = await channel.get_queue(self.settings.dead_letter_queue)
            messages = []
            while message := await queue.get(fail=False, no_ack=True):
                messages.append(message)
            return messages

        return cast(list[aio_pika.abc.AbstractIncomingMessage], self._run(action))

    def delete(self) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            await channel.queue_delete(self.settings.queue)
            for delay in self.settings.retry.delays:
                await channel.queue_delete(retry_queue(self.settings, delay))
            await channel.queue_delete(self.settings.dead_letter_queue)
            await channel.exchange_delete(self.settings.exchange)
            await channel.exchange_delete(self.settings.recorded_exchange)

        self._run(action)

    def delete_retry_queues(self) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            for delay in set(self.settings.retry.delays):
                await channel.queue_delete(retry_queue(self.settings, delay))

        self._run(action)

    def delete_queue(self) -> None:
        async def action(channel: aio_pika.abc.AbstractChannel) -> None:
            await channel.queue_delete(self.settings.queue)

        self._run(action)


class Consumer:
    """El proceso real (``run`` + ``consume``) en un hilo, conectado a través de los proxies."""

    def __init__(self, broker: RabbitMqSettings, mongo_port: int) -> None:
        self._broker = broker
        self._mongo_port = mongo_port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()))

    async def _main(self) -> None:
        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        settings = mongo_test_settings(host="127.0.0.1", port=self._mongo_port)
        with create_client(settings, timeout=0.5) as client:
            store = MongoEventStore(client, TEST_DATABASE)
            await run(
                lambda stop, ready: consume(self._broker, store, stop, ready),
                self._stop,
                first_delay=0.1,
            )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=20)
        assert not self._thread.is_alive(), "el consumidor no se detuvo"


class Scenario:
    def __init__(
        self,
        mongo: MongoClient[dict[str, Any]],
        broker: Broker,
        mongo_proxy: TcpProxy,
        broker_proxy: TcpProxy,
    ) -> None:
        self._events = mongo[TEST_DATABASE][EVENTS]
        self.store = MongoEventStore(mongo, TEST_DATABASE)
        self.broker = broker
        self.mongo_proxy = mongo_proxy
        self.broker_proxy = broker_proxy
        self.consumer = Consumer(
            replace(broker.settings, host="127.0.0.1", port=broker_proxy.port), mongo_proxy.port
        )

    def stored(self) -> list[str]:
        return [document["event_id"] for document in self._events.find().sort("_id")]

    def documents(self) -> list[dict[str, Any]]:
        return list(self._events.find().sort("_id"))


@pytest.fixture
def scenario(mongo_client, test_db, broker_settings) -> Iterator[Scenario]:
    mongo, broker = mongo_test_settings(), Broker(broker_settings)
    with (
        TcpProxy(mongo.host, mongo.port) as mongo_proxy,
        TcpProxy(broker_settings.host, broker_settings.port) as broker_proxy,
    ):
        scenario = Scenario(mongo_client, broker, mongo_proxy, broker_proxy)
        yield scenario
        scenario.consumer.stop()
    broker.delete()


def eventually(condition: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "la condición no se cumplió a tiempo"
        time.sleep(0.05)


def seen(caplog: pytest.LogCaptureFixture, message: str, **fields: Any) -> int:
    return sum(
        record.getMessage() == message
        and all(getattr(record, name, None) == value for name, value in fields.items())
        for record in list(caplog.records)
    )


@pytest.fixture(autouse=True)
def _info_logs(caplog) -> None:
    caplog.set_level("INFO", logger="audit_catalog")


READY = "events.consumer.ready"
UNAVAILABLE = "events.consumer.unavailable"
RETRY = "events.message.retry_scheduled"
EXHAUSTED = "events.message.retries_exhausted"


def order_event(event_type: str = "OrderCreated", position: int = 1) -> dict[str, Any]:
    return envelope(event_id=str(uuid.uuid4()), event_type=event_type, position=position)


def stock_event() -> dict[str, Any]:
    return envelope(
        event_id=str(uuid.uuid4()),
        event_type="StockAdjusted",
        aggregate_id="TSH-001",
        payload={"sku": "TSH-001", "change": -2, "on_hand": 8, "reserved": 0, "available": 8},
    )


def ids(*events: dict[str, Any]) -> list[str]:
    return [event["event_id"] for event in events]


def test_events_are_recorded_once_and_in_order(scenario, caplog):
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    created, stock, cancelled = order_event(), stock_event(), order_event("OrderCancelled")

    scenario.broker.publish(created, stock, created, cancelled, created)
    eventually(lambda: seen(caplog, "events.event.duplicate") == 2)

    assert scenario.stored() == ids(created, stock, cancelled)
    assert [document["order_id"] for document in scenario.documents()] == [
        "order-1",
        None,
        "order-1",
    ]
    assert {document["correlation_id"] for document in scenario.documents()} == {"req-3-2"}
    scenario.consumer.stop()
    assert scenario.broker.count(scenario.broker.settings.queue) == 0
    assert scenario.broker.count(scenario.broker.settings.dead_letter_queue) == 0


def test_unusable_messages_go_to_the_dead_letter_queue_without_blocking(scenario, caplog):
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    valid = order_event()
    unstorable = order_event() | {"payload": {"total": 2**70}}

    scenario.broker.publish(b"{", order_event("OrderTeleported"), unstorable, valid)
    eventually(lambda: scenario.stored() == ids(valid))

    assert seen(caplog, "events.message.rejected") == 3
    eventually(lambda: scenario.broker.count(scenario.broker.settings.dead_letter_queue) == 3)
    assert seen(caplog, READY) == 1
    assert seen(caplog, RETRY) == 0
    causes = [message.headers["x-audit-dead-error-type"] for message in dead_letters(scenario)]
    assert causes == ["MalformedMessageError", "InvalidEventError", "OverflowError"]


def dead_letters(scenario: Scenario) -> list[aio_pika.abc.AbstractIncomingMessage]:
    return scenario.broker.dead_letters()


def test_starting_with_mongodb_down_queues_the_events_until_it_returns(scenario, caplog):
    scenario.mongo_proxy.down()
    scenario.consumer.start()
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="mongodb") >= 2)
    event = order_event()
    scenario.broker.publish(event)  # la cola ya existe: el publicador no se detiene
    assert scenario.stored() == []

    scenario.mongo_proxy.up()
    eventually(lambda: scenario.stored() == ids(event))


def test_mongodb_failing_while_running_loses_nothing(scenario, caplog):
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    before = order_event("OrderCreated", position=1)
    during, after = order_event("OrderPaid", position=2), order_event("OrderCancelled", position=3)
    scenario.broker.publish(before)
    eventually(lambda: scenario.stored() == ids(before))

    scenario.mongo_proxy.down()
    scenario.broker.publish(during, before)
    eventually(lambda: seen(caplog, RETRY, event_id=during["event_id"]) >= 3)
    assert scenario.stored() == ids(before)

    scenario.mongo_proxy.up()
    scenario.broker.publish(after)
    # Sin orden: ``after`` puede registrarse mientras ``during`` espera su reintento.
    eventually(lambda: sorted(scenario.stored()) == sorted(ids(before, during, after)))
    eventually(lambda: seen(caplog, "events.event.duplicate", event_id=before["event_id"]) == 1)
    assert seen(caplog, UNAVAILABLE) == 0
    assert seen(caplog, EXHAUSTED) == 0
    assert scenario.broker.count(scenario.broker.settings.dead_letter_queue) == 0
    # Aunque ``during`` se haya registrado al final, la línea de tiempo sigue la posición.
    timeline = get_order_timeline(scenario.store, "order-1")
    assert [str(recorded.event.event_id) for recorded in timeline] == ids(before, during, after)


def with_retries(scenario: Scenario, policy: RetryPolicy) -> None:
    """Cambia la política antes de arrancar el consumidor."""
    scenario.broker.settings = replace(scenario.broker.settings, retry=policy)
    scenario.consumer = Consumer(
        replace(scenario.broker.settings, host="127.0.0.1", port=scenario.broker_proxy.port),
        scenario.mongo_proxy.port,
    )


def test_exhausting_the_retries_dead_letters_the_event_with_its_cause(scenario, caplog):
    # Espera constante: el mensaje pasa varias veces por la misma cola de reintento.
    with_retries(scenario, RetryPolicy(max_retries=4, first_delay=0.2, max_delay=0.2))
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    event = order_event()
    scenario.mongo_proxy.down()
    scenario.broker.publish(event)
    eventually(lambda: seen(caplog, EXHAUSTED) == 1)

    assert [
        record.__dict__["retries"] for record in caplog.records if record.getMessage() == RETRY
    ] == [0, 1, 2, 3]
    assert scenario.broker.count(scenario.broker.settings.queue) == 0
    [dead] = dead_letters(scenario)
    assert json.loads(dead.body) == event
    assert (dead.message_id, dead.correlation_id) == (event["event_id"], "req-3-2")
    assert dead.headers["x-audit-dead-reason"] == "retries_exhausted"
    assert dead.headers["x-audit-dead-retries"] == 4
    assert dead.headers["x-audit-dead-error-type"] == "StoreUnavailableError"
    assert "MongoDB no confirmó el evento" in str(dead.headers["x-audit-dead-error"])

    # El consumidor sigue vivo y atiende lo que llegue después.
    scenario.mongo_proxy.up()
    later = order_event("OrderPaid")
    scenario.broker.publish(later)
    eventually(lambda: scenario.stored() == ids(later))


def test_losing_the_broker_between_the_retry_copy_and_the_ack_does_not_duplicate(
    scenario, caplog, monkeypatch
):
    """La copia quedó publicada y el original sin ack: llegan los dos y se registra uno."""
    original = IncomingMessage.ack
    with_retries(scenario, RetryPolicy(max_retries=40, first_delay=2, max_delay=2))

    async def cut_before_ack(self: IncomingMessage, multiple: bool = False) -> None:
        monkeypatch.setattr(IncomingMessage, "ack", original)
        scenario.broker_proxy.down()
        await original(self, multiple)
        raise ConnectionResetError("se cortó antes del ack")

    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    monkeypatch.setattr(IncomingMessage, "ack", cut_before_ack)
    scenario.mongo_proxy.down()
    event = order_event()
    scenario.broker.publish(event)
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="rabbitmq") >= 1)

    scenario.mongo_proxy.up()
    scenario.broker_proxy.up()
    eventually(lambda: seen(caplog, "events.event.duplicate", event_id=event["event_id"]) == 1)
    assert scenario.stored() == ids(event)
    assert seen(caplog, "events.event.recorded", event_id=event["event_id"]) == 1


def test_a_missing_retry_queue_does_not_lose_the_message(scenario, caplog):
    """Sin destino para la copia no hay ack: el original sigue en la cola principal."""
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    scenario.broker.delete_retry_queues()
    scenario.mongo_proxy.down()
    event = order_event()
    scenario.broker.publish(event)
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="rabbitmq") >= 1)
    assert seen(caplog, RETRY) == 0

    scenario.mongo_proxy.up()
    eventually(lambda: scenario.stored() == ids(event))


def test_starting_with_rabbitmq_down_connects_when_it_returns(scenario, caplog):
    scenario.broker_proxy.down()
    scenario.consumer.start()
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="rabbitmq") >= 2)

    scenario.broker_proxy.up()
    eventually(lambda: seen(caplog, READY) == 1)
    event = order_event()
    scenario.broker.publish(event)
    eventually(lambda: scenario.stored() == ids(event))


def test_rabbitmq_failing_while_running_reconnects(scenario, caplog):
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    before, during = order_event(), order_event("OrderPaid")
    scenario.broker.publish(before)
    eventually(lambda: scenario.stored() == ids(before))

    scenario.broker_proxy.down()
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="rabbitmq") >= 1)
    scenario.broker.publish(during, before)
    assert scenario.stored() == ids(before)

    scenario.broker_proxy.up()
    # Solo cuenta el duplicado publicado aquí: si el corte llegó antes que el ack del primer
    # mensaje, RabbitMQ también lo vuelve a entregar, marcado como redelivered.
    eventually(lambda: seen(caplog, "events.event.duplicate", redelivered=False) == 1)
    assert scenario.stored() == ids(before, during)


def test_losing_the_broker_between_saving_and_acknowledging_does_not_duplicate(
    scenario, caplog, monkeypatch
):
    """El caso que justifica la idempotencia: guardado en MongoDB, pero sin ack."""
    original = MongoEventStore.add

    def add_and_cut(self: MongoEventStore, *args: Any) -> bool:
        recorded = original(self, *args)
        monkeypatch.setattr(MongoEventStore, "add", original)
        scenario.broker_proxy.down()
        return recorded

    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    monkeypatch.setattr(MongoEventStore, "add", add_and_cut)
    event = order_event()
    scenario.broker.publish(event)
    eventually(lambda: seen(caplog, UNAVAILABLE, dependency="rabbitmq") >= 1)
    assert scenario.stored() == ids(event)

    scenario.broker_proxy.up()
    eventually(lambda: seen(caplog, "events.event.duplicate", redelivered=True) == 1)
    assert scenario.stored() == ids(event)


def test_a_deleted_queue_is_declared_again(scenario, caplog):
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    scenario.broker.delete_queue()
    eventually(lambda: seen(caplog, READY) == 2)
    event = order_event()
    scenario.broker.publish(event)
    eventually(lambda: scenario.stored() == ids(event))


def test_health_reflects_each_service(scenario, mongo_client):
    broker = replace(scenario.broker.settings, host="127.0.0.1", port=scenario.broker_proxy.port)
    checks = {"mongodb": mongodb_check(mongo_client), "rabbitmq": rabbitmq_check(broker)}
    scenario.consumer.start()

    assert asyncio.run(check_health(checks, timeout=5)).status == "ok"
    scenario.broker_proxy.down()
    health = asyncio.run(check_health(checks, timeout=5))
    assert (health.status, health.dependencies) == (
        "degraded",
        {"mongodb": "up", "rabbitmq": "down"},
    )
    scenario.broker_proxy.up()
    assert asyncio.run(check_health(checks, timeout=5)).status == "ok"


UNREADABLE = b"\x04\xff\xfe\xfdA"
"""Un texto corto de AMQP (largo y contenido) que no es UTF-8."""


@pytest.mark.parametrize("prop", ["message_id", "correlation_id", "type"])
def test_a_message_the_client_cannot_read_is_set_aside_without_blocking(
    scenario, caplog, monkeypatch, prop
):
    """El cliente AMQP corta la conexión al leerlo: solo el broker puede apartarlo."""
    encode = pamqp.encode.METHODS["shortstr"]
    monkeypatch.setitem(
        pamqp.encode.METHODS,
        "shortstr",
        lambda value: UNREADABLE if value == "unreadable" else encode(value),
    )
    scenario.consumer.start()
    eventually(lambda: seen(caplog, READY) == 1)
    before, *after = order_event(), order_event("OrderPaid"), stock_event(), stock_event()

    async def poison(channel: aio_pika.abc.AbstractChannel) -> None:
        exchange = await channel.get_exchange(scenario.broker.settings.exchange)
        message = aio_pika.Message(b"{}", **cast(Any, {prop: "unreadable"}))
        await exchange.publish(message, routing_key="orders-inventory.Broken", mandatory=True)

    scenario.broker.publish(before)
    scenario.broker._run(poison)
    scenario.broker.publish(*after)

    eventually(lambda: scenario.stored() == ids(before, *after))
    # Solo el ilegible: los que esperaban detrás no gastaron sus entregas.
    eventually(lambda: scenario.broker.count(scenario.broker.settings.dead_letter_queue) == 1)
    assert scenario.broker.count(scenario.broker.settings.queue) == 0
