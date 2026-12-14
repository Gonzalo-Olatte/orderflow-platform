"""Qué se hace con cada mensaje: ack, rechazo o nada (para que RabbitMQ lo vuelva a entregar)."""

import asyncio
from typing import Any, cast

import pytest
from aio_pika.abc import AbstractIncomingMessage

from audit_catalog.application.correlation import current_request_id
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.infrastructure.messaging.consumer import handle
from tests.unit.fakes import EVENT_ID, InMemoryEventStore, body


class FakeMessage:
    def __init__(
        self, content: bytes, store: InMemoryEventStore, correlation_id: str | None = "req-1"
    ) -> None:
        self.body = content
        self.message_id = EVENT_ID
        self.type = "OrderCreated"
        self.correlation_id = correlation_id
        self.redelivered = False
        self.outcome: list[str] = []
        self._store = store

    async def ack(self) -> None:
        self.outcome.append(f"ack con {len(self._store.events)} guardado")

    async def reject(self, requeue: bool) -> None:
        self.outcome.append(f"reject requeue={requeue}")


def deliver(store: InMemoryEventStore, content: bytes, **options: Any) -> FakeMessage:
    message = FakeMessage(content, store, **options)
    asyncio.run(handle(cast(AbstractIncomingMessage, message), store))
    return message


def consumer_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["logger"] == "audit_catalog.consumer"]


def test_the_ack_comes_after_recording(json_logs):
    assert deliver(InMemoryEventStore(), body()).outcome == ["ack con 1 guardado"]

    lines = json_logs()
    [line] = consumer_lines(lines)
    assert (line["level"], line["message"]) == ("INFO", "events.event.recorded")
    assert (line["event_id"], line["event_type"]) == (EVENT_ID, "OrderCreated")
    assert (line["correlation_id"], line["redelivered"]) == ("req-1", False)
    # El caso de uso corre en otro hilo y aun así registra con el mismo identificador.
    ours = [entry for entry in lines if entry["logger"].startswith("audit_catalog")]
    assert {entry["request_id"] for entry in ours} == {"req-1"}
    assert len(ours) == 3


def test_a_duplicate_is_acknowledged_and_not_recorded_again(json_logs):
    store = InMemoryEventStore()
    deliver(store, body())
    assert deliver(store, body()).outcome == ["ack con 1 guardado"]
    assert [line["message"] for line in consumer_lines(json_logs())] == [
        "events.event.recorded",
        "events.event.duplicate",
    ]


def test_a_message_without_correlation_id_is_recorded(json_logs):
    assert deliver(InMemoryEventStore(), body(), correlation_id=None).outcome == [
        "ack con 1 guardado"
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
    assert deliver(store, content).outcome == ["reject requeue=False"]
    assert store.events == {}
    [line] = consumer_lines(json_logs())
    assert (line["level"], line["message"]) == ("ERROR", "events.message.rejected")
    assert line["error_type"] == error_type
    assert line["event_id"] == EVENT_ID
    assert "exception" not in line


def test_an_event_the_store_cannot_hold_is_rejected_with_its_trace(json_logs):
    store = InMemoryEventStore(OverflowError("entero de más de 8 bytes"))
    assert deliver(store, body()).outcome == ["reject requeue=False"]
    [line] = consumer_lines(json_logs())
    assert line["error_type"] == "OverflowError"
    assert "Traceback" in line["exception"]


def test_with_the_store_down_the_message_is_neither_acknowledged_nor_rejected():
    store = InMemoryEventStore(StoreUnavailableError("MongoDB no responde"))
    message = FakeMessage(body(), store)

    async def go() -> None:
        with pytest.raises(StoreUnavailableError):
            await handle(cast(AbstractIncomingMessage, message), store)
        assert current_request_id() is None

    asyncio.run(go())
    assert message.outcome == []
