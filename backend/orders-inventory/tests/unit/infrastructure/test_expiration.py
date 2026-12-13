"""Proceso de vencimiento de órdenes: configuración, pasadas, logs y arranque."""

import signal
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from orders_inventory.application.correlation import current_request_id
from orders_inventory.application.use_cases.orders import (
    CreateOrder,
    OrderItem,
    create_order,
)
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure import expiration
from orders_inventory.infrastructure.expiration import ExpirationConfigError, ExpirationSettings
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop, FakeEngine

MUG = Sku("MUG-002")
CREATED = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def stocked_store(orders: int) -> InMemoryStore:
    """Una taza por orden, creadas hace tiempo: todas vencidas con el reloj real."""
    store = InMemoryStore(
        products={
            MUG: Product(MUG, "Taza", Money.of("4990", "CLP"), Stock(Quantity(10), Quantity(0)))
        }
    )
    for number in range(orders):
        command = CreateOrder(
            idempotency_key=f"orden-{number}", items=[OrderItem(sku="MUG-002", quantity=1)]
        )
        create_order(InMemoryUnitOfWork(store), command, OrderPolicy(), lambda: CREATED)
    return store


# Configuración


def test_the_settings_have_defaults():
    assert expiration.expiration_settings({}) == ExpirationSettings(30.0, 100)
    assert expiration.expiration_settings(
        {expiration.INTERVAL: " ", expiration.BATCH_SIZE: ""}
    ) == ExpirationSettings(30.0, 100)


def test_the_settings_are_read_from_the_process_environment(monkeypatch):
    monkeypatch.setenv(expiration.INTERVAL, " 0.5 ")
    monkeypatch.setenv(expiration.BATCH_SIZE, "25")
    assert expiration.expiration_settings() == ExpirationSettings(0.5, 25)


@pytest.mark.parametrize(
    ("name", "raw", "text"),
    [
        (expiration.INTERVAL, "x", "ORDER_EXPIRATION_INTERVAL_SECONDS debe ser un número: 'x'"),
        (expiration.INTERVAL, "0", "ORDER_EXPIRATION_INTERVAL_SECONDS debe ser mayor que cero"),
        (expiration.INTERVAL, "nan", "debe ser mayor que cero y a lo más 86400: nan"),
        (expiration.INTERVAL, "inf", "debe ser mayor que cero y a lo más 86400: inf"),
        (expiration.INTERVAL, "86401", "a lo más 86400: 86401.0"),
        (expiration.BATCH_SIZE, "10001", "BATCH_SIZE debe ser mayor que cero y a lo más 10000"),
        (expiration.BATCH_SIZE, "1.5", "ORDER_EXPIRATION_BATCH_SIZE debe ser un número: '1.5'"),
        (expiration.BATCH_SIZE, "-3", "ORDER_EXPIRATION_BATCH_SIZE debe ser mayor que cero"),
    ],
)
def test_an_invalid_setting_stops_the_start(name, raw, text):
    with pytest.raises(ExpirationConfigError, match=text):
        expiration.expiration_settings({name: raw})


# Pasadas


def expiration_logs(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["logger"] == "orders_inventory.expiration"]


def test_each_pass_logs_the_expired_orders_with_its_own_correlation_id(json_logs):
    store = stocked_store(orders=2)

    assert expiration.expire_once(lambda: InMemoryUnitOfWork(store), batch_size=10) == 2

    lines = json_logs()
    (run,) = expiration_logs(lines)
    assert run["message"] == "orders.expiration.run"
    assert run["level"] == "INFO"
    assert run["expired_count"] == 2
    assert sorted(run["expired_order_ids"]) == sorted(str(order) for order in store.orders)
    assert run["batch_size"] == 10
    # Los logs del caso de uso y los OrderCancelled del outbox llevan el id de la pasada.
    cancelled = [row for row in store.outbox if row["event_type"] == "OrderCancelled"]
    assert {row["correlation_id"] for row in cancelled} == {run["request_id"]}
    use_case = [line for line in lines if line.get("use_case") == "expire_unpaid_orders"]
    assert {line["request_id"] for line in use_case} == {run["request_id"]}


def test_an_empty_pass_is_logged_too(json_logs):
    assert expiration.expire_once(lambda: InMemoryUnitOfWork(InMemoryStore()), 5) == 0

    (run,) = expiration_logs(json_logs())
    assert (run["expired_count"], run["expired_order_ids"]) == (0, [])


def test_two_passes_have_different_correlation_ids_and_none_is_left_bound(json_logs):
    store = stocked_store(orders=2)

    expiration.expire_once(lambda: InMemoryUnitOfWork(store), 1)
    expiration.expire_once(lambda: InMemoryUnitOfWork(store), 1)

    first, second = expiration_logs(json_logs())
    assert first["request_id"] != second["request_id"]

    assert current_request_id() is None


def test_a_failing_pass_also_unbinds_its_correlation_id(json_logs):

    def broken() -> Any:
        raise RuntimeError("PostgreSQL no responde")

    with pytest.raises(RuntimeError, match="PostgreSQL no responde"):
        expiration.expire_once(broken, 5)

    assert current_request_id() is None


def test_a_full_batch_continues_without_waiting(json_logs):
    store = stocked_store(orders=5)
    stop = CountingStop(waits=1)

    expiration.run(lambda: InMemoryUnitOfWork(store), stop, ExpirationSettings(0.5, 2))

    # 2 + 2 sin esperar; la tercera pasada vence 1 (< 2) y espera, y ahí se detiene.
    logs = expiration_logs(json_logs())
    counts = [line["expired_count"] for line in logs[1:-1]]
    assert counts == [2, 2, 1]
    assert stop.waits == [0.5]
    messages = [line["message"] for line in logs]
    assert messages[0] == "orders.expiration.started"
    assert messages[-1] == "orders.expiration.stopped"
    assert store.products[MUG].stock.reserved == Quantity(0)


def test_a_database_outage_is_logged_and_the_next_pass_expires(json_logs):
    store = stocked_store(orders=1)
    outages = iter([OperationalError("SELECT 1", {}, ConnectionRefusedError("no responde"))])
    stop = CountingStop(waits=2)

    def new_uow() -> InMemoryUnitOfWork:
        for outage in outages:
            raise outage
        return InMemoryUnitOfWork(store)

    expiration.run(new_uow, stop, ExpirationSettings(0.5, 10))

    logs = expiration_logs(json_logs())
    assert [(line["level"], line["message"]) for line in logs[1:-1]] == [
        ("ERROR", "orders.expiration.database_unavailable"),
        ("INFO", "orders.expiration.run"),
    ]
    assert logs[1]["error"] == "no responde"
    assert logs[2]["expired_count"] == 1
    assert stop.waits == [0.5, 0.5]  # también espera tras la falla: no gira en vacío
    assert current_request_id() is None


def test_a_defect_still_stops_the_process():
    def broken() -> Any:
        raise ProgrammingError("SELECT x", {}, Exception("no existe la columna x"))

    with pytest.raises(ProgrammingError):
        expiration.run(broken, CountingStop(waits=1), ExpirationSettings(0.5, 10))


def test_a_stopped_process_does_not_start_a_pass():
    stop = threading.Event()
    stop.set()
    calls: list[int] = []

    def new_uow() -> InMemoryUnitOfWork:
        calls.append(1)
        return InMemoryUnitOfWork()

    expiration.run(new_uow, stop, ExpirationSettings())

    assert calls == []


# Arranque


def test_main_wires_postgres_and_cleans_up(monkeypatch):
    engine = FakeEngine()
    calls: dict[str, Any] = {}
    monkeypatch.setattr(expiration, "configure_logging", lambda: calls.setdefault("logging", True))
    monkeypatch.setattr(expiration, "create_database_engine", lambda: engine)
    monkeypatch.setenv(expiration.INTERVAL, "2")
    monkeypatch.setenv(expiration.BATCH_SIZE, "7")

    def fake_run(new_uow: Any, stop: threading.Event, settings: ExpirationSettings) -> None:
        calls.update(uow=new_uow(), stop=stop, settings=settings)

    monkeypatch.setattr(expiration, "run", fake_run)
    stop = threading.Event()

    expiration.main(stop)

    assert isinstance(calls["uow"], SqlAlchemyUnitOfWork)
    assert (calls["stop"], calls["settings"]) == (stop, ExpirationSettings(2.0, 7))
    assert calls["logging"]
    assert engine.disposed


def test_main_disposes_the_engine_even_if_the_loop_fails(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(expiration, "configure_logging", lambda: None)
    monkeypatch.setattr(expiration, "create_database_engine", lambda: engine)

    def failing_run(*_: Any) -> None:
        raise RuntimeError("PostgreSQL no responde")

    monkeypatch.setattr(expiration, "run", failing_run)

    with pytest.raises(RuntimeError):
        expiration.main(threading.Event())

    assert engine.disposed


def test_main_stops_on_sigint_and_sigterm(monkeypatch):
    handlers: dict[int, Any] = {}
    seen: list[threading.Event] = []
    monkeypatch.setattr(expiration, "configure_logging", lambda: None)
    monkeypatch.setattr(expiration, "create_database_engine", FakeEngine)
    monkeypatch.setattr(
        signal, "signal", lambda signum, handler: handlers.update({signum: handler})
    )
    monkeypatch.setattr(expiration, "run", lambda new_uow, stop, settings: seen.append(stop))

    expiration.main()

    (stop,) = seen
    assert set(handlers) == {signal.SIGINT, signal.SIGTERM}
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert stop.is_set()
