"""Bucle del proceso del relay y su arranque, con dependencias falsas."""

import signal
import threading
from typing import Any

import pytest
from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

from orders_inventory.infrastructure.messaging import relay
from orders_inventory.infrastructure.messaging.settings import MessagingConfigError
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from tests.unit.application.fakes import InMemoryOutbox, RecordingEventPublisher
from tests.unit.application.test_outbox_relay import message


@pytest.mark.parametrize(("raw", "expected"), [(None, 1.0), ("", 1.0), (" 0.25 ", 0.25)])
def test_the_interval_has_a_default(raw, expected):
    env = {} if raw is None else {relay.INTERVAL: raw}
    assert relay.relay_interval(env) == expected


def test_the_interval_is_read_from_the_process_environment(monkeypatch):
    monkeypatch.setenv(relay.INTERVAL, "3")
    assert relay.relay_interval() == 3.0


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("x", "debe ser un número: 'x'"),
        ("0", "debe ser mayor que cero y a lo más 86400: 0.0"),
        ("-1", "mayor que cero"),
        ("nan", "mayor que cero y a lo más 86400: nan"),
        ("inf", "mayor que cero y a lo más 86400: inf"),
        ("86401", "a lo más 86400"),
    ],
)
def test_an_invalid_interval_stops_the_start(raw, text):
    with pytest.raises(MessagingConfigError, match=text):
        relay.relay_interval({relay.INTERVAL: raw})


class CountingStop(threading.Event):
    """Se detiene sola después de ``waits`` esperas, registrando cada una."""

    def __init__(self, waits: int) -> None:
        super().__init__()
        self.waits: list[float | None] = []
        self._left = waits

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        self._left -= 1
        if self._left <= 0:
            self.set()
        return self.is_set()


def test_a_full_batch_continues_without_waiting(json_logs):
    outbox = InMemoryOutbox([message(position) for position in range(1, 6)])
    publisher = RecordingEventPublisher()
    stop = CountingStop(waits=1)

    relay.run(lambda: outbox, publisher, stop, interval=0.5, batch_size=2)

    # 2 + 2 sin esperar; la tercera pasada trae 1 (< 2) y espera, y ahí se detiene.
    assert len(publisher.published) == 5
    assert stop.waits == [0.5]
    messages = [line["message"] for line in json_logs() if line["logger"].endswith("outbox")]
    assert messages[0] == "outbox.relay.started"
    assert messages[-1] == "outbox.relay.stopped"


def test_a_database_outage_is_logged_and_the_next_pass_publishes(json_logs):
    outages = iter(
        [
            OperationalError("SELECT 1", {}, ConnectionRefusedError("no responde")),
            InterfaceError("SELECT 1", {}, ConnectionResetError("conexión cerrada")),
        ]
    )
    outbox = InMemoryOutbox([message(1)])

    def new_outbox() -> InMemoryOutbox:
        for outage in outages:
            raise outage
        return outbox

    publisher = RecordingEventPublisher()
    stop = CountingStop(waits=3)

    relay.run(new_outbox, publisher, stop, interval=0.5)

    assert [sent.position for sent in publisher.published] == [1]
    assert stop.waits == [0.5, 0.5, 0.5]  # también espera tras cada falla: no gira en vacío
    failures = [line for line in json_logs() if line["message"].endswith("database_unavailable")]
    assert [(line["level"], line["error"]) for line in failures] == [
        ("ERROR", "no responde"),
        ("ERROR", "conexión cerrada"),
    ]


def test_a_defect_still_stops_the_relay():
    def broken() -> InMemoryOutbox:
        raise ProgrammingError("SELECT x", {}, Exception("no existe la columna x"))

    with pytest.raises(ProgrammingError):
        relay.run(broken, RecordingEventPublisher(), CountingStop(waits=1), interval=0.5)


def test_a_stopped_relay_does_not_start_a_pass():
    stop = threading.Event()
    stop.set()
    outbox = InMemoryOutbox([message(1)])

    relay.run(lambda: outbox, RecordingEventPublisher(), stop, interval=1)

    assert outbox.claimed_limits == []


class FakeEngine:
    disposed = False

    def dispose(self) -> None:
        self.disposed = True


class FakePublisher(RecordingEventPublisher):
    closed = False

    def close(self) -> None:
        self.closed = True


def test_main_wires_postgres_and_rabbitmq_and_cleans_up(monkeypatch):
    engine, publisher = FakeEngine(), FakePublisher()
    calls: dict[str, Any] = {}
    monkeypatch.setattr(relay, "configure_logging", lambda: calls.setdefault("logging", True))
    monkeypatch.setattr(relay, "create_database_engine", lambda: engine)
    monkeypatch.setattr(relay, "rabbitmq_settings", lambda: "settings")
    monkeypatch.setattr(relay, "RabbitMqPublisher", lambda settings: publisher)
    monkeypatch.setenv(relay.INTERVAL, "2")

    def fake_run(new_outbox: Any, used: Any, stop: threading.Event, interval: float) -> None:
        calls.update(outbox=new_outbox(), publisher=used, stop=stop, interval=interval)

    monkeypatch.setattr(relay, "run", fake_run)
    stop = threading.Event()

    relay.main(stop)

    assert isinstance(calls["outbox"], SqlOutbox)
    assert (calls["publisher"], calls["stop"], calls["interval"]) == (publisher, stop, 2.0)
    assert calls["logging"]
    assert publisher.closed
    assert engine.disposed


def test_main_stops_on_sigint_and_sigterm(monkeypatch):
    handlers: dict[int, Any] = {}
    monkeypatch.setattr(relay, "configure_logging", lambda: None)
    monkeypatch.setattr(relay, "create_database_engine", FakeEngine)
    monkeypatch.setattr(relay, "rabbitmq_settings", lambda: None)
    monkeypatch.setattr(relay, "RabbitMqPublisher", lambda settings: FakePublisher())
    monkeypatch.setattr(
        signal, "signal", lambda signum, handler: handlers.update({signum: handler})
    )
    seen: list[threading.Event] = []
    monkeypatch.setattr(
        relay, "run", lambda new_outbox, publisher, stop, interval: seen.append(stop)
    )

    relay.main()

    stop = seen[0]
    assert set(handlers) == {signal.SIGINT, signal.SIGTERM}
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert stop.is_set()
    stop.clear()
    handlers[signal.SIGINT](signal.SIGINT, None)
    assert stop.is_set()
