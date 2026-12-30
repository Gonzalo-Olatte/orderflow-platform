"""Conciliación de pagos contra PostgreSQL y RabbitMQ reales.

La falla de origen es siempre la misma: la tienda tomó el pago, la pasarela cobró y el registro no
se alcanzó a guardar. Una pasada del proceso lo termina una sola vez, aunque haya varios procesos,
aunque el cliente confirme a la vez y aunque la base o el broker no estén.
"""

import threading
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from functools import partial

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError

from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.ports import PaymentGatewayUnavailableError
from orders_inventory.application.use_cases.orders import (
    ConfirmPayment,
    PaymentView,
    confirm_payment,
    create_order,
    get_order,
    reconcile_payment,
    start_payment,
)
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.infrastructure import reconciliation
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import wait_until_blocked
from tests.integration.payments import (
    answered,
    charges,
    expire_transaction,
    payment_in_progress,
    webpay,
)
from tests.integration.test_create_order import order, shop, stock
from tests.integration.test_order_lifecycle_api import (
    PAY_UNTIL,
    due_order,
    expire,
    order_events,
    payment_rows,
    together,
)
from tests.integration.test_outbox_relay import bodies, broker, pending, publisher
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop

__all__ = ["broker", "publisher", "shop"]  # fixtures compartidas

WORKERS = 4


class CommitFails(SqlAlchemyUnitOfWork):
    """La conexión se corta en el commit número ``at`` (el segundo de un pago es el registro)."""

    def __init__(self, engine: Engine, at: int = 1) -> None:
        super().__init__(engine)
        self._remaining = at

    def commit(self) -> None:
        self._remaining -= 1
        if self._remaining == 0:
            raise OperationalError("COMMIT", {}, ConnectionError("server closed the connection"))
        super().commit()


def new_order(engine: Engine, quantity: int = 2) -> str:
    """Orden recién creada según el reloj real, dentro de su plazo de pago."""
    command = order(("TSH-001", quantity))
    return create_order(SqlAlchemyUnitOfWork(engine), command, OrderPolicy()).order_id


def confirm(engine: Engine, order_id: str, token: str) -> PaymentView:
    command = ConfirmPayment(order_id=order_id, token=token)
    return confirm_payment(SqlAlchemyUnitOfWork(engine), webpay(engine), command)


def unrecorded(engine: Engine, order_id: str, token: str) -> str:
    """La pasarela cobra y la base se corta justo al registrar el pago."""
    command = ConfirmPayment(order_id=order_id, token=token)
    with pytest.raises(OperationalError):
        confirm_payment(CommitFails(engine, at=2), webpay(engine), command)
    assert payment_in_progress(engine, order_id) == token
    return token


def reconcile(engine: Engine) -> int:
    return reconciliation.reconcile_once(lambda: SqlAlchemyUnitOfWork(engine), webpay(engine))


def order_status(engine: Engine, order_id: str) -> str:
    return get_order(SqlAlchemyUnitOfWork(engine), order_id).status


def test_a_charge_lost_on_commit_is_registered_by_the_next_pass(shop):
    order_id = new_order(shop)
    token = unrecorded(shop, order_id, answered(shop, order_id))
    assert order_status(shop, order_id) == "PENDING_PAYMENT"
    assert (charges(shop), payment_rows(shop)) == (1, 0)

    assert [reconcile(shop), reconcile(shop)] == [1, 0]

    assert order_status(shop, order_id) == "AWAITING_DISPATCH"
    assert order_events(shop, order_id) == ["OrderCreated", "OrderPaid"]
    assert (charges(shop), payment_rows(shop)) == (1, 1)
    assert payment_in_progress(shop, order_id) is None
    # El cliente vuelve después: recibe el mismo resultado.
    assert confirm(shop, order_id, token).result == "ACCEPTED"
    assert (charges(shop), payment_rows(shop)) == (1, 1)


def test_a_payment_taken_in_time_pays_the_order_even_if_it_is_finished_late(clean_engine):
    """La tienda se cayó cobrando y el plazo terminó: la orden no venció, así que se paga."""
    order_id = due_order(clean_engine)
    token = answered(clean_engine, order_id)
    with pytest.raises(OperationalError):
        confirm_payment(
            CommitFails(clean_engine, at=2),
            webpay(clean_engine),
            ConfirmPayment(order_id=order_id, token=token),
            lambda: PAY_UNTIL - timedelta(seconds=1),
        )

    assert expire(clean_engine) == ()
    assert reconcile(clean_engine) == 1

    assert order_status(clean_engine, order_id) == "AWAITING_DISPATCH"
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderPaid"]


def test_a_payment_cut_before_charging_is_charged_by_the_next_pass(shop):
    """La pasarela no respondió: la tienda no sabe si cobró, y repetirlo es seguro."""
    order_id = new_order(shop)
    token = answered(shop, order_id)
    down = webpay(create_engine(shop.url.set(port=1), connect_args={"connect_timeout": 2}))
    with pytest.raises(PaymentGatewayUnavailableError):
        confirm_payment(
            SqlAlchemyUnitOfWork(shop), down, ConfirmPayment(order_id=order_id, token=token)
        )
    assert (charges(shop), payment_in_progress(shop, order_id)) == (0, token)

    assert reconcile(shop) == 1

    assert (charges(shop), order_status(shop, order_id)) == (1, "AWAITING_DISPATCH")


def test_a_payment_that_expired_in_the_gateway_releases_the_order(clean_engine):
    order_id = due_order(clean_engine)
    token = answered(clean_engine, order_id)
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        order = uow.orders.get_for_update(OrderId.parse(order_id))
        assert order is not None
        order.begin_payment(token, PAY_UNTIL - timedelta(seconds=1))
        uow.commit()
    expire_transaction(clean_engine, token)

    assert reconcile(clean_engine) == 0

    assert (charges(clean_engine), payment_in_progress(clean_engine, order_id)) == (0, None)
    assert expire(clean_engine) == (order_id,)  # y ahora sí vence


def test_transactions_the_customer_did_not_confirm_are_never_charged(shop):
    order_id = new_order(shop)
    answered(shop, order_id)

    assert reconcile(shop) == 0

    assert charges(shop) == 0


def test_a_payment_that_cannot_be_taken_charges_nothing(shop):
    """La base se corta al tomar el pago: la pasarela ni se entera y se puede reintentar."""
    order_id = new_order(shop)
    command = ConfirmPayment(order_id=order_id, token=answered(shop, order_id))

    with pytest.raises(OperationalError):
        confirm_payment(CommitFails(shop), webpay(shop), command)

    assert (charges(shop), payment_in_progress(shop, order_id)) == (0, None)
    assert confirm(shop, order_id, command.token).result == "ACCEPTED"


def test_several_reconcilers_at_once_register_the_charge_once(shop):
    order_id = new_order(shop)
    token = unrecorded(shop, order_id, answered(shop, order_id))

    with SqlAlchemyUnitOfWork(shop) as uow:
        lost = uow.payment_transactions.get(token)
    assert lost is not None
    views = together(
        [
            partial(reconcile_payment, SqlAlchemyUnitOfWork(shop), webpay(shop), lost)
            for _ in range(WORKERS)
        ]
    )

    assert {view.result for view in views} == {"ACCEPTED"}
    assert payment_rows(shop) == 1
    assert order_events(shop, order_id) == ["OrderCreated", "OrderPaid"]


def test_a_reconciler_racing_the_customer_registers_the_charge_once(shop):
    """Una ronda por orden: gane quien gane, un solo cobro, un solo registro y ningún reembolso."""
    for _ in range(5):
        order_id = new_order(shop, quantity=1)
        token = answered(shop, order_id)
        together([partial(confirm, shop, order_id, token), partial(reconcile, shop)])
        assert order_events(shop, order_id) == ["OrderCreated", "OrderPaid"]
    assert (charges(shop), payment_rows(shop)) == (5, 5)
    assert stock(shop)["TSH-001"] == (10, 5)


def test_the_process_survives_an_unreachable_database(shop, caplog):
    """Primera pasada contra un puerto sin PostgreSQL; la siguiente, contra el real."""
    order_id = new_order(shop)
    unrecorded(shop, order_id, answered(shop, order_id))
    down = create_engine(shop.url.set(port=1), connect_args={"connect_timeout": 2})
    engines = iter([down])

    reconciliation.run(
        lambda: SqlAlchemyUnitOfWork(next(engines, shop)), webpay(shop), CountingStop(waits=2), 0.01
    )

    assert caplog.messages.count("payments.reconciliation.database_unavailable") == 1
    assert order_status(shop, order_id) == "AWAITING_DISPATCH"
    assert Counter(order_events(shop, order_id))["OrderPaid"] == 1


def test_a_pass_cut_while_registering_is_completed_by_the_next(shop, caplog):
    """La base se corta al guardar el primero de dos cobros perdidos: ninguno queda a medias."""
    orders = [new_order(shop, quantity=1) for _ in range(2)]
    for order_id in orders:
        unrecorded(shop, order_id, answered(shop, order_id))
    # Primera pasada: se listan los pagos en curso y falla el registro del primero.
    units = iter([SqlAlchemyUnitOfWork(shop), CommitFails(shop)])

    reconciliation.run(
        lambda: next(units, SqlAlchemyUnitOfWork(shop)), webpay(shop), CountingStop(waits=2), 0.01
    )

    assert caplog.messages.count("payments.reconciliation.database_unavailable") == 1
    assert [order_status(shop, order_id) for order_id in orders] == ["AWAITING_DISPATCH"] * 2
    assert (charges(shop), payment_rows(shop)) == (2, 2)


def test_a_gateway_down_during_the_pass_is_asked_again_later(shop, caplog):
    order_id = new_order(shop)
    unrecorded(shop, order_id, answered(shop, order_id))
    down = webpay(create_engine(shop.url.set(port=1), connect_args={"connect_timeout": 2}))

    assert reconciliation.reconcile_once(lambda: SqlAlchemyUnitOfWork(shop), down) == 0
    assert caplog.messages.count("payments.reconciliation.failed") == 1

    assert reconcile(shop) == 1


def test_starting_a_payment_that_cannot_be_saved_gives_no_token(shop):
    """La pasarela crea la transacción y la base se corta al guardarla: no hay qué cobrar."""
    order_id = new_order(shop)

    with pytest.raises(OperationalError):
        start_payment(CommitFails(shop), webpay(shop), order_id)

    assert reconcile(shop) == 0
    retry = start_payment(SqlAlchemyUnitOfWork(shop), webpay(shop), order_id)
    webpay(shop).answer(retry.token, approve=True)
    assert confirm(shop, order_id, retry.token).result == "ACCEPTED"


def test_with_rabbitmq_down_the_payment_is_registered_and_published_later(shop, broker, publisher):
    order_id = new_order(shop)
    unrecorded(shop, order_id, answered(shop, order_id))

    assert reconcile(shop) == 1

    down = RabbitMqPublisher(replace(broker.settings, port=1), timeout=2)
    try:
        assert relay_outbox(SqlOutbox(shop), down) == 0
    finally:
        down.close()
    assert order_status(shop, order_id) == "AWAITING_DISPATCH"
    assert len(pending(shop)) == 3

    assert relay_outbox(SqlOutbox(shop), publisher) == 3
    assert [body["event_type"] for body in bodies(broker.received())] == [
        "StockReserved",
        "OrderCreated",
        "OrderPaid",
    ]


def test_repeating_a_registered_payment_never_deadlocks(shop):
    """Quien repite el pago y quien lo concilia bloquean en el mismo orden: orden y referencia."""
    order_id = new_order(shop)
    token = answered(shop, order_id)
    paid = confirm(shop, order_id, token)
    with SqlAlchemyUnitOfWork(shop) as uow:
        transaction = uow.payment_transactions.get(token)
    assert transaction is not None
    results: list[object] = []
    late = threading.Thread(
        target=lambda: results.append(
            reconcile_payment(SqlAlchemyUnitOfWork(shop), webpay(shop), transaction)
        )
    )

    with SqlAlchemyUnitOfWork(shop) as uow:
        uow.orders.get_for_update(OrderId.parse(order_id))
        late.start()
        wait_until_blocked(shop)
        assert uow.payments.claim(paid.payment_ref) is not None
    late.join(timeout=10)

    assert results == [paid]
