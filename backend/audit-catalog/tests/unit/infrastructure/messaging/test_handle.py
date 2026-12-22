"""Qué se hace con cada mensaje: registrarlo, programar un reintento o llevarlo a dead-letter."""

import asyncio
from typing import Any, cast

import aio_pika
import pamqp.commands
import pytest
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage
from aio_pika.exceptions import DeliveryError

from audit_catalog.application.correlation import current_request_id
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.retry import RetryPolicy
from audit_catalog.infrastructure.messaging.consumer import handle
from audit_catalog.infrastructure.messaging.redelivery import Redelivery
from audit_catalog.infrastructure.messaging.settings import rabbitmq_settings
from tests.unit.fakes import EVENT_ID, InMemoryEventStore, body

SETTINGS = rabbitmq_settings(
    {
        "RABBITMQ_DEFAULT_USER": "user",
        "RABBITMQ_DEFAULT_PASS": "pass",
        "AUDIT_EVENTS_QUEUE": "q",
        "AUDIT_MAX_RETRIES": "2",
    }
)


class FakeMessage:
    """Mensaje recibido; ``outcome`` guarda, en orden, lo que se hizo con él."""

    def __init__(
        self,
        content: bytes,
        store: InMemoryEventStore,
        correlation_id: str | None = "req-1",
        headers: dict[str, Any] | None = None,
    ) -> None:
        self.body = content
        self.message_id = EVENT_ID
        self.type = "OrderCreated"
        self.correlation_id = correlation_id
        self.redelivered = False
        self.headers = {"event_version": 1} if headers is None else headers
        self.content_type = "application/json"
        self.content_encoding = "utf-8"
        self.timestamp = None
        self.app_id = "orders-inventory"
        self.outcome: list[str] = []
        self.copies: list[aio_pika.Message] = []
        self._store = store

    async def ack(self) -> None:
        self.outcome.append(f"ack con {len(self._store.events)} guardado")


class FakeChannel:
    """Canal cuyo exchange por defecto anota las copias en el propio mensaje."""

    def __init__(self, message: FakeMessage, failure: Exception | None) -> None:
        self.default_exchange = self
        self._message = message
        self._failure = failure

    async def publish(
        self, copy: aio_pika.Message, routing_key: str, mandatory: bool, timeout: float
    ) -> None:
        assert mandatory
        assert timeout > 0
        if self._failure is not None:
            raise self._failure
        self._message.outcome.append(f"copia a {routing_key}")
        self._message.copies.append(copy)


async def handling(
    message: FakeMessage,
    store: InMemoryEventStore,
    publish_failure: Exception | None = None,
    announce_failure: Exception | None = None,
) -> None:
    channel = cast(AbstractChannel, FakeChannel(message, publish_failure))

    async def announce(announced: AbstractIncomingMessage) -> None:
        assert announced is cast(AbstractIncomingMessage, message)
        if announce_failure is not None:
            raise announce_failure
        message.outcome.append(f"anunciado con {len(store.events)} guardado")

    await handle(
        cast(AbstractIncomingMessage, message), store, Redelivery(channel, SETTINGS), announce
    )


def deliver(store: InMemoryEventStore, content: bytes, **options: Any) -> FakeMessage:
    message = FakeMessage(content, store, **options)
    asyncio.run(handling(message, store))
    return message


def consumer_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["logger"] == "audit_catalog.consumer"]


def test_the_ack_comes_after_recording(json_logs):
    assert deliver(InMemoryEventStore(), body()).outcome == [
        "anunciado con 1 guardado",
        "ack con 1 guardado",
    ]

    lines = json_logs()
    [line] = consumer_lines(lines)
    assert (line["level"], line["message"]) == ("INFO", "events.event.recorded")
    assert (line["event_id"], line["event_type"]) == (EVENT_ID, "OrderCreated")
    assert (line["correlation_id"], line["redelivered"]) == ("req-1", False)
    # El caso de uso corre en otro hilo y aun así registra con el mismo identificador.
    ours = [entry for entry in lines if entry["logger"].startswith("audit_catalog")]
    assert {entry["request_id"] for entry in ours} == {"req-1"}
    assert len(ours) == 3


def test_an_event_that_cannot_be_announced_is_not_acknowledged():
    """Sin ack el mensaje vuelve; al reentregarlo se guarda como repetido y se anuncia."""
    store = InMemoryEventStore()
    message = FakeMessage(body(), store)
    with pytest.raises(ConnectionResetError):
        asyncio.run(handling(message, store, announce_failure=ConnectionResetError("caído")))
    assert message.outcome == []
    assert len(store.events) == 1


def test_a_duplicate_is_acknowledged_and_not_recorded_again(json_logs):
    store = InMemoryEventStore()
    deliver(store, body())
    assert deliver(store, body()).outcome == ["anunciado con 1 guardado", "ack con 1 guardado"]
    assert [line["message"] for line in consumer_lines(json_logs())] == [
        "events.event.recorded",
        "events.event.duplicate",
    ]


def test_a_message_without_correlation_id_is_recorded(json_logs):
    assert deliver(InMemoryEventStore(), body(), correlation_id=None).outcome == [
        "anunciado con 1 guardado",
        "ack con 1 guardado",
    ]
    assert consumer_lines(json_logs())[0]["request_id"] is None


@pytest.mark.parametrize(
    ("content", "error_type"),
    [
        (b"{", "MalformedMessageError"),
        (body(event_type="OrderTeleported"), "InvalidEventError"),
    ],
)
def test_an_unusable_message_goes_to_the_dead_letter_queue(json_logs, content, error_type):
    store = InMemoryEventStore()
    message = deliver(store, content)
    assert message.outcome == ["copia a q.dead", "ack con 0 guardado"]
    assert store.events == {}
    [copy] = message.copies
    assert copy.body == content
    assert copy.headers["x-audit-dead-reason"] == "unprocessable"
    assert copy.headers["x-audit-dead-error-type"] == error_type
    assert copy.headers["x-audit-dead-retries"] == 0
    [line] = consumer_lines(json_logs())
    assert (line["level"], line["message"]) == ("ERROR", "events.message.rejected")
    assert line["error_type"] == error_type
    assert line["event_id"] == EVENT_ID
    assert "exception" not in line


def test_an_event_the_store_cannot_hold_is_rejected_with_its_trace(json_logs):
    store = InMemoryEventStore(OverflowError("entero de más de 8 bytes"))
    assert deliver(store, body()).outcome == ["copia a q.dead", "ack con 0 guardado"]
    [line] = consumer_lines(json_logs())
    assert line["error_type"] == "OverflowError"
    assert "Traceback" in line["exception"]


def unavailable(text: str = "MongoDB no responde") -> InMemoryEventStore:
    return InMemoryEventStore(StoreUnavailableError(text))


@pytest.mark.parametrize(
    ("headers", "queue", "retries", "wait"),
    [
        ({"event_version": 1}, "q.retry.1000", 0, 1),
        ({"event_version": 1, "x-audit-retries": 1}, "q.retry.2000", 1, 2),
    ],
)
def test_with_the_store_down_the_message_waits_for_its_next_retry(
    json_logs, headers, queue, retries, wait
):
    message = deliver(unavailable(), body(), headers=headers)

    # La copia primero: al revés, un corte entre los dos pasos perdería el mensaje.
    assert message.outcome == [f"copia a {queue}", "ack con 0 guardado"]
    [copy] = message.copies
    assert copy.headers == {"event_version": 1, "x-audit-retries": retries + 1}
    assert copy.body == body()
    assert copy.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert (copy.message_id, copy.type) == (EVENT_ID, "OrderCreated")
    assert (copy.correlation_id, copy.app_id) == ("req-1", "orders-inventory")
    assert (copy.content_type, copy.content_encoding) == ("application/json", "utf-8")
    [line] = consumer_lines(json_logs())
    assert (line["level"], line["message"]) == ("WARNING", "events.message.retry_scheduled")
    assert (line["retries"], line["retry_in_seconds"]) == (retries, wait)
    assert (line["event_id"], line["correlation_id"]) == (EVENT_ID, "req-1")
    assert (line["error_type"], line["error"]) == ("StoreUnavailableError", "MongoDB no responde")


def test_after_the_last_retry_it_goes_to_the_dead_letter_queue_with_its_cause(json_logs):
    message = deliver(unavailable("x" * 600), body(), headers={"x-audit-retries": 2})

    assert message.outcome == ["copia a q.dead", "ack con 0 guardado"]
    # Sin x-audit-retries: devuelto a la cola principal, vuelve a tener todos sus reintentos.
    assert message.copies[0].headers == {
        "x-audit-dead-retries": 2,
        "x-audit-dead-reason": "retries_exhausted",
        "x-audit-dead-error-type": "StoreUnavailableError",
        "x-audit-dead-error": "x" * 500,
    }
    [line] = consumer_lines(json_logs())
    assert (line["level"], line["message"]) == ("ERROR", "events.message.retries_exhausted")
    assert (line["retries"], line["error_type"]) == (2, "StoreUnavailableError")


def test_the_copy_drops_the_expiration_history_and_a_previous_cause():
    headers = {
        "event_version": 1,
        "x-death": [{"queue": "q.retry.1000"}],
        "x-first-death-queue": "q.retry.1000",
        "x-last-death-reason": "expired",
        "x-audit-dead-reason": "retries_exhausted",
    }
    [copy] = deliver(unavailable(), body(), headers=headers).copies
    assert copy.headers == {"event_version": 1, "x-audit-retries": 1}


@pytest.mark.parametrize("value", ["1", -1, True, None])
def test_an_unreadable_counter_starts_over(value):
    message = deliver(unavailable(), body(), headers={"x-audit-retries": value})
    assert message.outcome[0] == "copia a q.retry.1000"


@pytest.mark.parametrize(
    ("store", "content"), [(unavailable(), body()), (InMemoryEventStore(), b"{")]
)
def test_if_the_copy_is_not_confirmed_the_message_stays_in_its_queue(store, content):
    message = FakeMessage(content, store)

    async def go() -> None:
        with pytest.raises(DeliveryError):
            await handling(message, store, DeliveryError(None, pamqp.commands.Basic.Nack()))
        assert current_request_id() is None

    asyncio.run(go())
    assert message.outcome == []


def test_the_retries_are_the_configured_ones():
    assert SETTINGS.retry == RetryPolicy(max_retries=2, first_delay=1, max_delay=60)
