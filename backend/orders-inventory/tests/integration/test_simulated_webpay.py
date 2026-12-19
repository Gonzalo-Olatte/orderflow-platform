"""La pasarela simulada guarda su estado en PostgreSQL, aparte de la tienda."""

import hashlib
import threading
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import Engine, create_engine, func, select, update

from orders_inventory.application.ports import (
    GatewayPayment,
    InvalidPaymentTokenError,
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
    UnconfirmedTransaction,
)
from orders_inventory.domain.errors import InvalidMoneyError, PaymentConflictError
from orders_inventory.domain.value_objects import Money
from orders_inventory.infrastructure.payments import (
    PAYMENT_PAGE,
    TRANSACTION_TTL,
    TRANSACTIONS,
    SimulatedWebpay,
)
from tests.integration.locks import wait_until_blocked
from tests.integration.payments import charges, expire_transaction, webpay

ORDER = "5f0c8e9a-3b1d-4c2e-9f7a-1d2e3f4a5b6c"
TOTAL = Money.of("19980", "CLP")


@pytest.fixture
def gateway(clean_engine: Engine) -> SimulatedWebpay:
    return webpay(clean_engine)


def reference(token: str) -> str:
    return "WP-" + hashlib.sha256(token.encode()).hexdigest()[:20]


def database_now(engine: Engine) -> datetime:
    with engine.connect() as connection:
        now: datetime = connection.execute(select(func.clock_timestamp())).scalar_one()
    return now


def test_create_returns_a_token_to_pay_before_it_expires(gateway, clean_engine):
    before = database_now(clean_engine)
    first, second = gateway.create(ORDER, TOTAL), gateway.create(ORDER, TOTAL)

    assert (len(first.token), first.url) == (64, PAYMENT_PAGE)
    assert before <= first.expires_at - TRANSACTION_TTL <= database_now(clean_engine)
    assert first.token != second.token
    assert gateway.status(first.token) is UnconfirmedTransaction.PENDING


def test_an_approved_transaction_is_charged_by_the_amount_it_was_created_for(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    assert charges(clean_engine) == 0  # aprobar no cobra

    payment = gateway.commit(token)

    assert payment == GatewayPayment(reference(token), True, ORDER, TOTAL)
    assert gateway.status(token) == payment


def test_a_rejected_transaction_charges_nothing(gateway):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=False, charged_amount="5")

    nothing = Money.of(0, "CLP")
    assert gateway.commit(token) == GatewayPayment(reference(token), False, ORDER, nothing)


def test_the_gateway_can_be_told_to_charge_another_amount(gateway):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True, charged_amount="1000")

    assert gateway.commit(token).charged == Money.of("1000", "CLP")


@pytest.mark.parametrize("amount", ["-1", "x", "1e400", "0", "0.4", "10.5"])
def test_an_invalid_amount_to_charge_is_refused(gateway, amount):
    token = gateway.create(ORDER, TOTAL).token

    with pytest.raises(InvalidMoneyError):
        gateway.answer(token, approve=True, charged_amount=amount)

    gateway.answer(token, approve=True)  # la transacción sigue esperando la respuesta


def test_the_customer_answers_only_once(gateway):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=False)

    with pytest.raises(PaymentConflictError, match="ya fue aprobada o rechazada"):
        gateway.answer(token, approve=True)

    assert not gateway.commit(token).approved


def test_without_an_answer_there_is_nothing_to_confirm(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token

    with pytest.raises(PaymentNotCompletedError, match="todavía no responde"):
        gateway.commit(token)

    assert charges(clean_engine) == 0


def test_an_expired_transaction_is_never_charged(gateway, clean_engine):
    approved, unanswered = (gateway.create(ORDER, TOTAL).token for _ in range(2))
    gateway.answer(approved, approve=True)
    for token in (approved, unanswered):
        expire_transaction(clean_engine, token)

    with pytest.raises(PaymentNotCompletedError, match="venció sin cobrarse"):
        gateway.commit(approved)
    with pytest.raises(PaymentNotCompletedError, match="venció sin cobrarse"):
        gateway.answer(unanswered, approve=True)

    assert gateway.status(approved) is UnconfirmedTransaction.EXPIRED
    assert charges(clean_engine) == 0


def test_the_result_outlives_the_term(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    payment = gateway.commit(token)

    expire_transaction(clean_engine, token)

    assert gateway.commit(token) == gateway.status(token) == payment


def test_confirming_again_keeps_the_time_of_the_first_charge(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    gateway.commit(token)
    charged_before = database_now(clean_engine)

    gateway.commit(token)

    with clean_engine.connect() as connection:
        row = connection.execute(select(TRANSACTIONS)).mappings().one()
    assert row["committed_at"] < charged_before
    assert row["charged_amount"] == Decimal("19980")


@pytest.mark.parametrize("token", ["", "secreto-123", "a\x00b", "\ud800", "x" * 5000])
def test_an_unknown_token_is_refused_without_echoing_it(gateway, token):
    for call in (gateway.commit, gateway.status, lambda t: gateway.answer(t, approve=True)):
        with pytest.raises(InvalidPaymentTokenError) as error:
            call(token)
        assert str(error.value) == "La pasarela no reconoce el token"


def test_the_status_waits_for_a_confirmation_in_progress(gateway, clean_engine):
    """Si no esperara, vería vencida una transacción que se está cobrando en ese instante."""
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    expire_transaction(clean_engine, token)
    states: list[object] = []
    asking = threading.Thread(target=lambda: states.append(gateway.status(token)))

    with clean_engine.begin() as connection:
        connection.execute(
            update(TRANSACTIONS)
            .where(TRANSACTIONS.c.token == token)
            .values(committed_at=func.now())
        )
        asking.start()
        wait_until_blocked(clean_engine)
    asking.join(timeout=10)

    assert states == [GatewayPayment(reference(token), True, ORDER, TOTAL)]


def test_a_confirmation_that_waited_past_the_term_does_not_charge(gateway, clean_engine):
    """La hora se lee con la fila ya bloqueada: quien consultó antes pudo verla vencida."""
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    expire_transaction(clean_engine, token, in_seconds=1.5)
    errors: list[Exception] = []

    def confirm() -> None:
        try:
            gateway.commit(token)
        except PaymentNotCompletedError as error:
            errors.append(error)

    confirming = threading.Thread(target=confirm)
    with clean_engine.begin() as connection:
        connection.execute(
            select(TRANSACTIONS).where(TRANSACTIONS.c.token == token).with_for_update()
        )
        confirming.start()
        wait_until_blocked(clean_engine)
        connection.execute(select(func.pg_sleep(2)))
    confirming.join(timeout=10)

    assert len(errors) == 1
    assert charges(clean_engine) == 0
    assert gateway.status(token) is UnconfirmedTransaction.EXPIRED


def test_without_its_database_the_gateway_does_not_answer(clean_engine):
    down = webpay(create_engine(clean_engine.url.set(port=1), connect_args={"connect_timeout": 2}))

    for call in (
        lambda: down.create(ORDER, TOTAL),
        lambda: down.answer("t", approve=True),
        lambda: down.commit("t"),
        lambda: down.status("t"),
    ):
        with pytest.raises(PaymentGatewayUnavailableError, match="La pasarela no responde"):
            call()
