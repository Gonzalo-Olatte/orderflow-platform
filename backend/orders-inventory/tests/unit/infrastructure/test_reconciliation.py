"""Proceso de conciliación de pagos: configuración, pasadas, logs y arranque."""

import signal
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from orders_inventory.application.correlation import current_request_id
from orders_inventory.application.ports import PaymentGatewayUnavailableError
from orders_inventory.application.use_cases.orders import CreateOrder, OrderItem, create_order
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure import reconciliation
from orders_inventory.infrastructure.payments import SimulatedWebpay
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from orders_inventory.infrastructure.reconciliation import ReconciliationConfigError
from tests.unit.application.fakes import FakePaymentGateway, InMemoryStore, InMemoryUnitOfWork
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop, FakeEngine

MUG = Sku("MUG-002")


@pytest.fixture
def store() -> InMemoryStore:
    mug = Product(MUG, "Taza", Money.of("4990", "CLP"), Stock(Quantity(10), Quantity(0)))
    return InMemoryStore(products={MUG: mug})


@pytest.fixture
def gateway(store: InMemoryStore) -> FakePaymentGateway:
    return FakePaymentGateway(store)


def new_order(store: InMemoryStore, key: str) -> str:
    command = CreateOrder(idempotency_key=key, items=[OrderItem(sku="MUG-002", quantity=1)])
    now = datetime.now(UTC)
    return create_order(InMemoryUnitOfWork(store), command, OrderPolicy(), lambda: now).order_id


def begin(store: InMemoryStore, order_id: str, token: str) -> str:
    """Deja el pago en curso, como si la tienda hubiera fallado antes de registrarlo."""
    with InMemoryUnitOfWork(store) as uow:
        order = uow.orders.get_for_update(OrderId.parse(order_id))
        assert order is not None
        order.begin_payment(token, datetime.now(UTC))
        uow.commit()
    return order_id


def halfway(
    store: InMemoryStore, gateway: FakePaymentGateway, token: str, payment_ref: str = "WP-1"
) -> str:
    """Una orden cuyo pago quedó a medias."""
    order_id = new_order(store, token)
    gateway.approve(token, order_id, payment_ref)
    return begin(store, order_id, token)


def reconciliation_logs(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["logger"] == "orders_inventory.reconciliation"]


# Configuración


def test_the_interval_has_a_default_and_can_be_changed(monkeypatch):
    assert reconciliation.reconciliation_interval({}) == 60.0
    assert reconciliation.reconciliation_interval({reconciliation.INTERVAL: " 0.5 "}) == 0.5
    assert reconciliation.reconciliation_interval({reconciliation.INTERVAL: "86400"}) == 86400
    monkeypatch.setenv(reconciliation.INTERVAL, "3")
    assert reconciliation.reconciliation_interval() == 3.0


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("x", "PAYMENT_RECONCILIATION_INTERVAL_SECONDS debe ser un número: 'x'"),
        ("0", "debe ser mayor que cero y a lo más 86400: 0.0"),
        ("nan", "debe ser mayor que cero y a lo más 86400: nan"),
        ("86401", "debe ser mayor que cero y a lo más 86400: 86401.0"),
    ],
)
def test_an_invalid_interval_stops_the_start(raw, text):
    with pytest.raises(ReconciliationConfigError, match=text):
        reconciliation.reconciliation_interval({reconciliation.INTERVAL: raw})


# Pasadas


def test_a_pass_logs_what_it_registered_with_its_own_correlation_id(store, gateway, json_logs):
    order_id = halfway(store, gateway, "tbk-ok")
    unanswered = new_order(store, "sin-respuesta")
    begin(store, unanswered, gateway.register("tbk-pendiente", unanswered))
    gateway.approve("tbk-sin-confirmar", new_order(store, "sin-confirmar"))

    registered = reconciliation.reconcile_once(lambda: InMemoryUnitOfWork(store), gateway)

    assert registered == 1
    lines = json_logs()
    (run,) = reconciliation_logs(lines)
    assert run["message"] == "payments.reconciliation.run"
    assert (run["in_progress_count"], run["registered_count"], run["failed_count"]) == (2, 1, 0)
    assert run["registered"] == [
        {"order_id": order_id, "payment_ref": "WP-1", "result": "ACCEPTED"}
    ]
    (paid,) = [row for row in store.outbox if row["event_type"] == "OrderPaid"]
    assert paid["correlation_id"] == run["request_id"]
    assert current_request_id() is None
    # Con el token se puede pagar: no queda en ningún log.
    assert "tbk-ok" not in str(lines)


def test_a_transaction_that_fails_does_not_stop_the_others(store, gateway, json_logs):
    """La pasarela responde por otra orden en la primera: la segunda se registra igual."""
    gateway.approve("tbk-ajena", new_order(store, "ajena"), "WP-9")
    own = new_order(store, "propia")
    begin(store, own, gateway.register("tbk-ajena", own))
    halfway(store, gateway, "tbk-ok")

    assert reconciliation.reconcile_once(lambda: InMemoryUnitOfWork(store), gateway) == 1

    lines = json_logs()
    failed, run = reconciliation_logs(lines)
    assert (failed["level"], failed["message"]) == ("ERROR", "payments.reconciliation.mismatch")
    assert failed["order_id"] == own
    assert "El pago WP-9 corresponde a la orden" in failed["detail"]
    assert (run["in_progress_count"], run["registered_count"], run["failed_count"]) == (2, 1, 1)
    assert list(store.payments) == ["WP-1"]
    assert "tbk-ajena" not in str(lines)


def test_a_gateway_that_does_not_answer_leaves_the_payment_in_progress(
    store, gateway, json_logs, monkeypatch
):
    halfway(store, gateway, "tbk-ok")

    def down(token: str) -> Any:
        raise PaymentGatewayUnavailableError("La pasarela no responde")

    with monkeypatch.context() as patch:
        patch.setattr(gateway, "commit", down)
        assert reconciliation.reconcile_once(lambda: InMemoryUnitOfWork(store), gateway) == 0

    assert reconciliation.reconcile_once(lambda: InMemoryUnitOfWork(store), gateway) == 1


def test_stopping_does_not_wait_for_the_remaining_payments(store, gateway, json_logs):
    for number in range(3):
        halfway(store, gateway, f"tbk-{number}", f"WP-{number}")
    answers = iter([False, True])

    registered = reconciliation.reconcile_once(
        lambda: InMemoryUnitOfWork(store), gateway, lambda: next(answers)
    )

    assert registered == 1
    (run,) = reconciliation_logs(json_logs())
    assert (run["in_progress_count"], run["registered_count"]) == (3, 1)


def test_a_database_outage_is_logged_and_the_next_pass_registers(store, gateway, json_logs):
    halfway(store, gateway, "tbk-ok")
    outages = iter([OperationalError("SELECT 1", {}, ConnectionRefusedError("no responde"))])
    stop = CountingStop(waits=2)

    def new_uow() -> InMemoryUnitOfWork:
        for outage in outages:
            raise outage
        return InMemoryUnitOfWork(store)

    reconciliation.run(new_uow, gateway, stop, 0.5)

    logs = reconciliation_logs(json_logs())
    assert [(line["level"], line["message"]) for line in logs] == [
        ("INFO", "payments.reconciliation.started"),
        ("ERROR", "payments.reconciliation.database_unavailable"),
        ("INFO", "payments.reconciliation.run"),
        ("INFO", "payments.reconciliation.stopped"),
    ]
    assert logs[0]["interval_seconds"] == 0.5
    assert logs[1]["error"] == "no responde"
    assert logs[2]["registered_count"] == 1
    assert stop.waits == [0.5, 0.5]
    assert current_request_id() is None


def test_a_defect_still_stops_the_process(gateway):
    def broken() -> Any:
        raise ProgrammingError("SELECT x", {}, Exception("no existe la columna x"))

    with pytest.raises(ProgrammingError):
        reconciliation.run(broken, gateway, CountingStop(waits=1), 0.5)


def test_a_stopped_process_does_not_start_a_pass(gateway, json_logs):
    stop = threading.Event()
    stop.set()

    reconciliation.run(InMemoryUnitOfWork, gateway, stop, 0.5)

    assert [line["message"] for line in reconciliation_logs(json_logs())] == [
        "payments.reconciliation.started",
        "payments.reconciliation.stopped",
    ]


# Arranque


def test_main_wires_postgres_and_cleans_up_even_if_the_loop_fails(monkeypatch):
    engine = FakeEngine()
    calls: dict[str, Any] = {}
    monkeypatch.setattr(
        reconciliation, "configure_logging", lambda: calls.setdefault("logging", True)
    )
    monkeypatch.setattr(reconciliation, "create_database_engine", lambda: engine)
    monkeypatch.setenv(reconciliation.INTERVAL, "2")

    def failing_run(new_uow: Any, gateway: Any, stop: threading.Event, interval: float) -> None:
        calls.update(uow=new_uow(), gateway=gateway, stop=stop, interval=interval)
        raise RuntimeError("PostgreSQL no responde")

    monkeypatch.setattr(reconciliation, "run", failing_run)
    stop = threading.Event()

    with pytest.raises(RuntimeError):
        reconciliation.main(stop)

    assert isinstance(calls["uow"], SqlAlchemyUnitOfWork)
    gateway: Any = calls["gateway"]
    assert isinstance(gateway, SimulatedWebpay)
    assert (calls["stop"], calls["interval"], calls["logging"]) == (stop, 2.0, True)
    assert engine.disposed


def test_main_stops_on_sigint_and_sigterm(monkeypatch):
    handlers: dict[int, Any] = {}
    seen: list[threading.Event] = []
    monkeypatch.setattr(reconciliation, "configure_logging", lambda: None)
    monkeypatch.setattr(reconciliation, "create_database_engine", FakeEngine)
    monkeypatch.setattr(
        signal, "signal", lambda signum, handler: handlers.update({signum: handler})
    )
    monkeypatch.setattr(
        reconciliation, "run", lambda new_uow, gateway, stop, interval: seen.append(stop)
    )

    reconciliation.main()

    (stop,) = seen
    assert set(handlers) == {signal.SIGINT, signal.SIGTERM}
    for signum, handler in handlers.items():
        stop.clear()
        handler(signum, None)
        assert stop.is_set()
