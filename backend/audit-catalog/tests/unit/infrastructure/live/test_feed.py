import asyncio
import logging
import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from audit_catalog.application.live import STOCK, Channel, LiveHub
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.api import app as app_module
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.live.feed import publish_message
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, body


class Inbox:
    def __init__(self) -> None:
        self.received: list[AuditEvent] = []

    def deliver(self, _: Channel, event: AuditEvent) -> None:
        self.received.append(event)


def test_a_valid_message_reaches_the_subscribers(json_logs):
    hub, inbox = LiveHub(), Inbox()
    hub.subscribe(inbox, STOCK)
    publish_message(
        hub,
        body(event_type="StockAdjusted", aggregate_id="TSH-001", payload={"sku": "TSH-001"}),
        "req-1",
    )
    assert [(event.event_type, event.correlation_id) for event in inbox.received] == [
        ("StockAdjusted", "req-1")
    ]
    published = [line for line in json_logs() if line["message"] == "live.event.published"]
    assert published[0]["subscribers"] == 1


@pytest.mark.parametrize(
    ("raw", "error_type"),
    [
        (b"no es json", "MalformedMessageError"),
        (body(event_type="Desconocido"), "InvalidEventError"),
    ],
)
def test_a_message_that_is_not_a_valid_event_is_ignored(raw, error_type, json_logs):
    hub, inbox = LiveHub(), Inbox()
    hub.subscribe(inbox, STOCK)
    publish_message(hub, raw, None)
    assert inbox.received == []
    ignored = [line for line in json_logs() if line["message"] == "live.message.ignored"]
    assert ignored[0]["error_type"] == error_type


def test_the_feed_is_retried_when_rabbitmq_fails(caplog):
    attempts: list[int] = []

    async def flaky(hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionRefusedError("RabbitMQ caído")
        ready()
        await stop.wait()

    caplog.set_level(logging.INFO, "audit_catalog.live")
    app = create_app({}, InMemoryEventStore(), InMemoryCatalog(), flaky, brands=InMemoryBrands())
    with TestClient(app) as client:
        deadline = time.monotonic() + 5
        while len(attempts) < 2:
            assert time.monotonic() < deadline, "no volvió a intentar"
            time.sleep(0.01)
        assert client.get("/health").status_code == 200
    messages = [record.getMessage() for record in caplog.records]
    assert {
        "live.feed.started",
        "live.feed.unavailable",
        "live.feed.ready",
        "live.feed.stopped",
    } <= set(messages)


def test_a_feed_that_does_not_stop_is_cancelled(monkeypatch):
    cancelled = []

    async def stubborn(hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(app_module, "FEED_STOP_SECONDS", 0.05)
    with TestClient(
        create_app({}, InMemoryEventStore(), InMemoryCatalog(), stubborn, brands=InMemoryBrands())
    ):
        pass
    assert cancelled == [True]


def test_a_feed_that_fails_unexpectedly_is_reported(caplog):
    async def broken(hub: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        raise ValueError("error de programación")

    caplog.set_level(logging.INFO, "audit_catalog.live")
    with TestClient(
        create_app({}, InMemoryEventStore(), InMemoryCatalog(), broken, brands=InMemoryBrands())
    ):
        deadline = time.monotonic() + 5
        while not any(record.getMessage() == "live.feed.failed" for record in caplog.records):
            assert time.monotonic() < deadline, "no se informó la falla"
            time.sleep(0.01)
    failed = next(record for record in caplog.records if record.getMessage() == "live.feed.failed")
    assert failed.levelno == logging.ERROR
    assert failed.exc_info is not None
