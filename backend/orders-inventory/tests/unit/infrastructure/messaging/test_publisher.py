"""Contrato del mensaje AMQP y manejo de fallas del publicador, sin broker."""

import json
from datetime import UTC, datetime
from typing import Any

import aio_pika
import pytest

from orders_inventory.application.ports import OutboxMessage, PublishError
from orders_inventory.infrastructure.messaging import publisher as module
from orders_inventory.infrastructure.messaging.publisher import (
    RabbitMqPublisher,
    routing_key,
    to_amqp,
)
from orders_inventory.infrastructure.messaging.settings import RabbitMqSettings

OCCURRED = datetime(2026, 12, 11, 12, 0, 30, tzinfo=UTC)
MESSAGE = OutboxMessage(
    event_id="5b0e4c0e-8d0a-4c1e-9a55-0f2b8c1d2e3f",
    position=7,
    event_type="OrderCreated",
    event_version=1,
    aggregate_id="9b2f7c1e-0000-4000-8000-000000000042",
    payload={"total": "19980", "currency": "CLP"},
    correlation_id="req-42",
    occurred_at=OCCURRED,
)
SETTINGS = RabbitMqSettings("127.0.0.1", 1, "u", "p", "/", "orderflow.events")


def test_the_routing_key_names_the_service_and_the_event():
    assert routing_key("OrderCreated") == "orders-inventory.OrderCreated"


def test_the_message_carries_the_event_envelope():
    amqp = to_amqp(MESSAGE)

    assert json.loads(amqp.body) == {
        "event_id": MESSAGE.event_id,
        "event_type": "OrderCreated",
        "event_version": 1,
        "aggregate_id": MESSAGE.aggregate_id,
        "occurred_at": "2026-12-11T12:00:30+00:00",
        "position": 7,
        "payload": {"total": "19980", "currency": "CLP"},
    }
    assert (amqp.message_id, amqp.correlation_id, amqp.type, amqp.app_id) == (
        MESSAGE.event_id,
        "req-42",
        "OrderCreated",
        "orders-inventory",
    )
    assert amqp.content_type == "application/json"
    assert amqp.delivery_mode is aio_pika.DeliveryMode.PERSISTENT
    assert amqp.headers == {"event_version": 1}
    assert amqp.timestamp is not None


class BrokenConnection:
    closed = False

    async def close(self) -> None:
        self.closed = True
        raise ConnectionResetError("ya estaba cortada")


def test_a_failure_drops_the_connection_even_if_closing_it_fails(monkeypatch):
    publisher = RabbitMqPublisher(SETTINGS)
    connection = BrokenConnection()

    async def failing(message: OutboxMessage) -> Any:
        publisher._connection = connection  # type: ignore[assignment]
        raise TimeoutError("sin respuesta")

    monkeypatch.setattr(publisher, "_publish", failing)

    with pytest.raises(PublishError, match=f"RabbitMQ no confirmó {MESSAGE.event_id}"):
        publisher.publish(MESSAGE)

    assert connection.closed
    assert publisher._connection is None
    publisher.close()


def test_an_unrouted_message_is_a_failure(monkeypatch):
    publisher = RabbitMqPublisher(SETTINGS)

    async def returned(message: OutboxMessage) -> Any:
        return object()

    monkeypatch.setattr(publisher, "_publish", returned)

    with pytest.raises(PublishError, match="sin cola enlazada"):
        publisher.publish(MESSAGE)
    publisher.close()


def test_an_unreachable_broker_is_a_publish_error():
    publisher = RabbitMqPublisher(SETTINGS, timeout=2)
    with pytest.raises(PublishError, match="RabbitMQ no confirmó"):
        publisher.publish(MESSAGE)
    publisher.close()


def test_the_connection_does_not_depend_on_heartbeats(monkeypatch):
    """En reposo el bucle del publicador no corre: con latidos, el broker la cortaría."""
    seen: dict[str, Any] = {}

    async def connect(**kwargs: Any) -> Any:
        seen.update(kwargs)
        raise ConnectionRefusedError

    monkeypatch.setattr(aio_pika, "connect", connect)
    publisher = RabbitMqPublisher(SETTINGS)

    with pytest.raises(PublishError):
        publisher.publish(MESSAGE)

    assert seen["heartbeat"] == 0
    publisher.close()


def test_the_default_timeout_is_bounded():
    assert 0 < module.DEFAULT_TIMEOUT_SECONDS <= 30
