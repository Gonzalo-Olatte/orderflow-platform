"""Bucle del consumidor y su arranque, con sesiones falsas."""

import asyncio
import signal
from collections.abc import Callable

import pytest
from aio_pika.exceptions import AMQPConnectionError, ChannelInvalidStateError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.infrastructure.messaging import process


class Sessions:
    """Cada sesión consume un paso: una excepción la hace fallar; ``None`` llega a estar lista.

    Al acabarse los pasos se pide parar.
    """

    def __init__(self, *steps: Exception | None) -> None:
        self._steps = list(steps)

    async def __call__(self, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        if not self._steps:
            stop.set()
            return
        step = self._steps.pop(0)
        if step is not None:
            raise step
        ready()
        raise ConnectionResetError("se cortó")


def run(sessions: Sessions, first_delay: float = 0.001) -> None:
    asyncio.run(process.run(sessions, asyncio.Event(), first_delay))


def test_outages_are_logged_and_retried_with_a_growing_wait(json_logs):
    run(
        Sessions(
            AMQPConnectionError("no responde"),
            StoreUnavailableError("sin base"),
            ChannelInvalidStateError("canal cerrado"),
            TimeoutError(),
        )
    )
    lines = [line for line in json_logs() if line["logger"] == "audit_catalog.consumer"]
    failures = [line for line in lines if line["message"] == "events.consumer.unavailable"]
    assert [line["dependency"] for line in failures] == [
        "rabbitmq",
        "mongodb",
        "rabbitmq",
        "rabbitmq",
    ]
    assert [line["retry_in_seconds"] for line in failures] == [0.001, 0.002, 0.004, 0.008]
    assert failures[1]["error"] == "sin base"
    assert failures[3]["error"] == "TimeoutError"
    assert {line["level"] for line in failures} == {"ERROR"}
    assert (lines[0]["message"], lines[-1]["message"]) == (
        "events.consumer.started",
        "events.consumer.stopped",
    )


def test_a_successful_connection_resets_the_wait(json_logs):
    run(Sessions(OSError("a"), OSError("b"), None, OSError("c")))
    waits = [line["retry_in_seconds"] for line in json_logs() if "retry_in_seconds" in line]
    assert waits == [0.001, 0.002, 0.001, 0.002]


def test_the_wait_has_a_maximum(json_logs, monkeypatch):
    monkeypatch.setattr(process, "MAX_DELAY_SECONDS", 0.002)
    run(Sessions(*[OSError("x")] * 4))
    waits = [line["retry_in_seconds"] for line in json_logs() if "retry_in_seconds" in line]
    assert waits == [0.001, 0.002, 0.002, 0.002]


def test_stopping_does_not_wait_for_the_next_attempt():
    async def go() -> None:
        stop = asyncio.Event()

        async def fails_and_stops(stop: asyncio.Event, ready: Callable[[], None]) -> None:
            asyncio.get_running_loop().call_later(0.01, stop.set)
            raise OSError("caído")

        await asyncio.wait_for(process.run(fails_and_stops, stop, first_delay=30), timeout=5)

    asyncio.run(go())


def test_a_defect_still_stops_the_process():
    with pytest.raises(KeyError):
        run(Sessions(KeyError("defecto")))


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_the_process_stops_with_a_signal(monkeypatch, json_logs, number):
    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for name in ("RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS"):
        monkeypatch.setenv(name, "test")
    for name in ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD", "MONGO_DB"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setattr(process, "configure_logging", lambda: None)
    seen = []

    async def consume(
        broker: object, store: object, stop: asyncio.Event, ready: Callable[[], None]
    ) -> None:
        seen.append((broker, store))
        ready()
        signal.raise_signal(number)
        await asyncio.wait_for(stop.wait(), timeout=5)

    monkeypatch.setattr(process, "consume", consume)
    try:
        process.main()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)

    assert len(seen) == 1
    ours = [line for line in json_logs() if line["logger"] == "audit_catalog.consumer"]
    assert ours[-1]["message"] == "events.consumer.stopped"
