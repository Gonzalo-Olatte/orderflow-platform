"""Conciliación de pagos contra PostgreSQL y RabbitMQ reales.

La falla de origen es siempre la misma: la pasarela cobró y la tienda no alcanzó a registrarlo.
Una pasada del proceso lo registra una sola vez, aunque haya varios procesos, aunque el cliente
confirme a la vez y aunque la base o el broker no estén.
"""

from collections import Counter
from dataclasses import replace
from functools import partial

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError

from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.use_cases.orders import (
    ConfirmPayment,
    PaymentView,
    confirm_payment,
    create_order,
    get_order,
    reconcile_payment,
    start_payment,
)
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure import reconciliation
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.payments import (
    answered,
    charges,
    expire_transaction,
    open_transaction,
    transaction_status,
    webpay,
)
from tests.integration.test_create_order import order, shop, stock
from tests.integration.test_late_payment_outage import CommitFails
from tests.integration.test_order_lifecycle_api import (
    due_order,
    order_events,
    payment_rows,
    refund_reasons,
    reserved_units,
    together,
)
from tests.integration.test_outbox_relay import bodies, broker, pending, publisher
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop

__all__ = ["broker", "publisher", "shop"]  # fixtures compartidas

WORKERS = 4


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
        confirm_payment(CommitFails(engine), webpay(engine), command)
    assert charges(engine) == 1
    assert payment_rows(engine) == 0
    return token


def reconcile(engine: Engine) -> int:
    return reconciliation.reconcile_once(lambda: SqlAlchemyUnitOfWork(engine), webpay(engine))


def order_status(engine: Engine, order_id: str) -> str:
    return get_order(SqlAlchemyUnitOfWork(engine), order_id).status


def test_a_charge_lost_on_commit_is_registered_by_the_next_pass(shop):
    order_id = new_order(shop)
    token = unrecorded(shop, order_id, answered(shop, order_id))
    assert order_status(shop, order_id) == "PENDING_PAYMENT"

    assert [reconcile(shop), reconcile(shop)] == [1, 0]

    assert order_status(shop, order_id) == "AWAITING_DISPATCH"
    assert order_events(shop, order_id) == ["OrderCreated", "OrderPaid"]
    assert (charges(shop), payment_rows(shop)) == (1, 1)
    assert transaction_status(shop, token) == "REGISTERED"
    # El cliente vuelve después: recibe el mismo resultado.
    assert confirm(shop, order_id, token).result == "ACCEPTED"
    assert (charges(shop), payment_rows(shop)) == (1, 1)


def test_a_lost_charge_by_another_amount_is_refunded(shop):
    order_id = new_order(shop)
    unrecorded(shop, order_id, answered(shop, order_id, charged_amount="1000"))

    assert reconcile(shop) == 1

    assert refund_reasons(shop, order_id) == ["AMOUNT_MISMATCH"]
    assert order_status(shop, order_id) == "PENDING_PAYMENT"


def test_a_lost_charge_of_an_order_whose_term_ended_is_refunded(clean_engine):
    """Regla actual: lo que se registra después del plazo se devuelve, aunque se cobró antes."""
    order_id = due_order(clean_engine)
    token = answered(clean_engine, order_id)
    webpay(clean_engine).commit(token)

    assert reconcile(clean_engine) == 1

    view = get_order(SqlAlchemyUnitOfWork(clean_engine), order_id)
    assert (view.status, view.cancel_reason) == ("CANCELLED", "PAYMENT_EXPIRED")
    assert refund_reasons(clean_engine, order_id) == ["LATE_PAYMENT"]
    assert reserved_units(clean_engine) == 0


def test_only_transactions_the_gateway_will_never_charge_are_closed(shop):
    order_id = new_order(shop)
    waiting, approved = open_transaction(shop, order_id), answered(shop, order_id)
    expired = answered(shop, order_id)
    expire_transaction(shop, expired)

    assert reconcile(shop) == 0

    assert [transaction_status(shop, token) for token in (waiting, approved, expired)] == [
        "OPEN",
        "OPEN",
        "ABANDONED",
    ]
    assert charges(shop) == 0  # conciliar nunca cobra
    # La que seguía abierta todavía sirve para pagar.
    assert confirm(shop, order_id, approved).result == "ACCEPTED"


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
        reconcile(shop)  # por si la pasada miró antes del cobro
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
        webpay(shop).commit(answered(shop, order_id))
    # Primera pasada: se listan las transacciones y falla el registro de la primera.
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
    assert len(pending(shop)) == 2

    assert relay_outbox(SqlOutbox(shop), publisher) == 2
    assert [body["event_type"] for body in bodies(broker.received())] == [
        "OrderCreated",
        "OrderPaid",
    ]
