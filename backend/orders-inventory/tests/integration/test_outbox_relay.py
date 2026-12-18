"""Relay del outbox contra PostgreSQL y RabbitMQ reales.

Cada prueba usa un exchange propio y una cola enlazada a ``orders-inventory.#`` (el papel que
cumplirá audit-catalog en la 3.2), y los borra al terminar.
"""

import asyncio
import json
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import aio_pika
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, select, text

from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.ports import OutboxMessage
from orders_inventory.application.use_cases.products import (
    AdjustStock,
    CreateProduct,
    adjust_stock,
    create_product,
)
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.messaging import relay
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.messaging.settings import RabbitMqSettings, rabbitmq_settings
from orders_inventory.infrastructure.persistence.outbox import OUTBOX, SqlOutbox
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop

DATABASE_UNAVAILABLE_LOG = "outbox.relay.database_unavailable"


@dataclass
class Broker:
    """Exchange y cola de prueba; lee los mensajes que llegaron a la cola."""

    settings: RabbitMqSettings
    queue: str

    async def _connect(self) -> aio_pika.abc.AbstractConnection:
        s = self.settings
        return await aio_pika.connect(
            host=s.host, port=s.port, login=s.login, password=s.password, virtualhost=s.virtualhost
        )

    def setup(self) -> None:
        async def go() -> None:
            async with await self._connect() as connection:
                channel = await connection.channel()
                exchange = await channel.declare_exchange(
                    self.settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
                )
                queue = await channel.declare_queue(self.queue, durable=True)
                await queue.bind(exchange, "orders-inventory.#")

        asyncio.run(go())

    def teardown(self) -> None:
        async def go() -> None:
            async with await self._connect() as connection:
                channel = await connection.channel()
                await channel.queue_delete(self.queue)
                await channel.exchange_delete(self.settings.exchange)

        asyncio.run(go())

    def received(self) -> list[aio_pika.abc.AbstractIncomingMessage]:
        async def go() -> list[aio_pika.abc.AbstractIncomingMessage]:
            async with await self._connect() as connection:
                channel = await connection.channel()
                queue = await channel.get_queue(self.queue)
                messages = []
                while (message := await queue.get(fail=False)) is not None:
                    await message.ack()
                    messages.append(message)
                return messages

        return asyncio.run(go())


@pytest.fixture
def broker() -> Iterator[Broker]:
    suffix = uuid.uuid4().hex[:8]
    defaults = {"RABBITMQ_DEFAULT_USER": "orderflow", "RABBITMQ_DEFAULT_PASS": "orderflow"}
    settings = replace(
        rabbitmq_settings({**defaults, **os.environ}), exchange=f"test.events.{suffix}"
    )
    broker = Broker(settings, f"test.audit.{suffix}")
    broker.setup()
    yield broker
    broker.teardown()


@pytest.fixture
def publisher(broker: Broker) -> Iterator[RabbitMqPublisher]:
    publisher = RabbitMqPublisher(broker.settings)
    yield publisher
    publisher.close()


def stock_changes(engine: Engine, *changes: int) -> None:
    create_product(
        SqlAlchemyUnitOfWork(engine),
        CreateProduct(sku="TSH-001", name="Polera", price="9990", currency="CLP", initial_stock=10),
        Tenant("CLP"),
    )
    for change in changes:
        adjust_stock(SqlAlchemyUnitOfWork(engine), AdjustStock(sku="TSH-001", change=change))


def outbox_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(select(OUTBOX).order_by(OUTBOX.c.position)).mappings()
        return [dict(row) for row in rows]


def pending(engine: Engine) -> list[str]:
    return [str(row["event_id"]) for row in outbox_rows(engine) if row["published_at"] is None]


def bodies(messages: list[aio_pika.abc.AbstractIncomingMessage]) -> list[dict[str, Any]]:
    return [json.loads(message.body) for message in messages]


def test_pending_events_are_published_in_order_and_marked(clean_engine, broker, publisher):
    stock_changes(clean_engine, -1, 3)
    rows = outbox_rows(clean_engine)

    assert relay_outbox(SqlOutbox(clean_engine), publisher) == 3

    messages = broker.received()
    assert [m.message_id for m in messages] == [str(row["event_id"]) for row in rows]
    assert [m.routing_key for m in messages] == ["orders-inventory.StockAdjusted"] * 3
    assert [body["payload"]["change"] for body in bodies(messages)] == [10, -1, 3]
    assert pending(clean_engine) == []
    assert all(isinstance(row["published_at"], datetime) for row in outbox_rows(clean_engine))
    assert relay_outbox(SqlOutbox(clean_engine), publisher) == 0
    assert broker.received() == []


def test_the_message_follows_the_contract(clean_engine, broker, publisher):
    stock_changes(clean_engine)
    row = outbox_rows(clean_engine)[0]

    relay_outbox(SqlOutbox(clean_engine), publisher)

    [message] = broker.received()
    assert (message.type, message.content_type, message.app_id) == (
        "StockAdjusted",
        "application/json",
        "orders-inventory",
    )
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert message.headers == {"event_version": 1}
    assert bodies([message])[0] == {
        "event_id": str(row["event_id"]),
        "event_type": "StockAdjusted",
        "event_version": 1,
        "aggregate_id": "TSH-001",
        "occurred_at": row["occurred_at"].isoformat(),
        "position": row["position"],
        "payload": row["payload"],
    }


def test_the_correlation_id_of_the_request_travels_with_the_event(clean_engine, broker, publisher):
    api = TestClient(
        create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(clean_engine), policy=OrderPolicy())
    )
    product = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
    response = api.post(
        "/products", json={**product, "initial_stock": 5}, headers={"X-Request-ID": "req-2-8"}
    )
    request_id = response.headers["X-Request-ID"]

    relay_outbox(SqlOutbox(clean_engine), publisher)

    [message] = broker.received()
    assert message.correlation_id == request_id == "req-2-8"


def test_with_rabbitmq_down_no_event_is_lost(clean_engine, broker, publisher):
    stock_changes(clean_engine, 2)
    down = RabbitMqPublisher(replace(broker.settings, port=1), timeout=2)
    try:
        assert relay_outbox(SqlOutbox(clean_engine), down) == 0
    finally:
        down.close()
    assert len(pending(clean_engine)) == 2

    # El broker vuelve: la siguiente pasada publica todo lo pendiente.
    assert relay_outbox(SqlOutbox(clean_engine), publisher) == 2
    assert len(broker.received()) == 2
    assert pending(clean_engine) == []


def test_an_event_without_a_bound_queue_stays_pending(clean_engine, broker):
    stock_changes(clean_engine)
    unbound = RabbitMqPublisher(replace(broker.settings, exchange=broker.settings.exchange + ".x"))
    try:
        assert relay_outbox(SqlOutbox(clean_engine), unbound) == 0
    finally:
        unbound.close()
    assert len(pending(clean_engine)) == 1


def test_a_crash_after_the_confirmation_republishes_the_same_event(
    clean_engine, broker, publisher, monkeypatch
):
    stock_changes(clean_engine)

    def crash(self: SqlOutbox, event_ids: Any, at: Any) -> None:
        raise RuntimeError("el relay se cayó antes de marcar")

    with monkeypatch.context() as patch:
        patch.setattr(SqlOutbox, "mark_published", crash)
        with pytest.raises(RuntimeError):
            relay_outbox(SqlOutbox(clean_engine), publisher)
    assert len(pending(clean_engine)) == 1

    assert relay_outbox(SqlOutbox(clean_engine), publisher) == 1
    first, second = broker.received()
    assert first.message_id == second.message_id  # al menos una vez: se deduplica por event_id


def test_only_one_relay_publishes_at_a_time(clean_engine):
    stock_changes(clean_engine)
    holding, waiting = threading.Event(), threading.Event()
    seen: list[int] = []

    def first() -> None:
        with SqlOutbox(clean_engine) as outbox:
            seen.append(len(outbox.claim(10)))
            holding.set()
            waiting.wait(timeout=5)

    thread = threading.Thread(target=first)
    thread.start()
    holding.wait(timeout=5)
    with SqlOutbox(clean_engine) as other:
        seen.append(len(other.claim(10)))
    waiting.set()
    thread.join(timeout=5)

    assert seen == [1, 0]
    assert len(pending(clean_engine)) == 1


def test_the_outbox_is_used_inside_a_with_block(clean_engine):
    outbox = SqlOutbox(clean_engine)
    with pytest.raises(PersistenceUsageError, match="dentro de un bloque with"):
        outbox.claim(1)
    with outbox, pytest.raises(PersistenceUsageError, match="ya está abierto"):
        outbox.__enter__()


def test_leaving_without_commit_marks_nothing(clean_engine):
    stock_changes(clean_engine)
    with SqlOutbox(clean_engine) as outbox:
        [message] = outbox.claim(10)
        outbox.mark_published([message.event_id], datetime.now().astimezone())
    assert len(pending(clean_engine)) == 1


# PostgreSQL caído: el proceso espera y sigue


def test_the_relay_survives_an_unreachable_database(clean_engine, broker, publisher, caplog):
    """Primera pasada contra un puerto sin PostgreSQL; las siguientes, contra el real."""
    stock_changes(clean_engine)
    unreachable = create_engine(clean_engine.url.set(port=1), connect_args={"connect_timeout": 2})
    engines = iter([unreachable])

    relay.run(
        lambda: SqlOutbox(next(engines, clean_engine)), publisher, CountingStop(waits=2), 0.01
    )

    assert len(broker.received()) == 1
    assert pending(clean_engine) == []
    assert caplog.messages.count(DATABASE_UNAVAILABLE_LOG) == 1


def test_a_connection_cut_before_marking_republishes_the_same_event(
    clean_engine, broker, publisher, caplog
):
    stock_changes(clean_engine)
    [event_id] = pending(clean_engine)

    class CutsTheFirstTime:
        cut = False

        def publish(self, message: OutboxMessage) -> None:
            publisher.publish(message)
            if not self.cut:
                self.cut = True
                with clean_engine.connect() as admin:
                    admin.execute(
                        text(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                        )
                    )

    relay.run(lambda: SqlOutbox(clean_engine), CutsTheFirstTime(), CountingStop(waits=2), 0.01)

    assert [message.message_id for message in broker.received()] == [event_id, event_id]
    assert pending(clean_engine) == []
    assert caplog.messages.count(DATABASE_UNAVAILABLE_LOG) == 1
