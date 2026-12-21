"""La pasarela simulada guarda su estado en PostgreSQL, aparte de la tienda."""

import hashlib
import threading
from datetime import datetime

import pytest
from sqlalchemy import Engine, create_engine, func, select

from orders_inventory.application.ports import (
    GatewayPayment,
    InvalidPaymentTokenError,
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
)
from orders_inventory.domain.errors import PaymentConflictError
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


def test_an_approved_transaction_is_charged_by_the_amount_it_was_created_for(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    assert charges(clean_engine) == 0  # aprobar no cobra

    payment = gateway.commit(token)

    assert payment == GatewayPayment(reference(token), True, ORDER, TOTAL)
    assert charges(clean_engine) == 1


def test_a_rejected_transaction_charges_nothing(gateway):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=False)

    nothing = Money.of(0, "CLP")
    assert gateway.commit(token) == GatewayPayment(reference(token), False, ORDER, nothing)


def test_the_customer_answers_only_once(gateway):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=False)
    gateway.answer(token, approve=False)  # la misma respuesta otra vez no cambia nada

    with pytest.raises(PaymentConflictError, match="ya fue aprobada o rechazada"):
        gateway.answer(token, approve=True)

    assert not gateway.commit(token).approved


def test_confirming_without_an_answer_ends_the_transaction(gateway, clean_engine):
    """«No se cobró» es definitivo: nadie puede aprobarla y cobrarla después."""
    token = gateway.create(ORDER, TOTAL).token

    with pytest.raises(PaymentNotCompletedError, match="terminó sin cobrarse"):
        gateway.commit(token)
    with pytest.raises(PaymentNotCompletedError, match="terminó sin cobrarse"):
        gateway.answer(token, approve=True)
    with pytest.raises(PaymentNotCompletedError, match="terminó sin cobrarse"):
        gateway.commit(token)

    assert charges(clean_engine) == 0


def test_an_expired_transaction_is_never_charged(gateway, clean_engine):
    approved, unanswered = (gateway.create(ORDER, TOTAL).token for _ in range(2))
    gateway.answer(approved, approve=True)
    for token in (approved, unanswered):
        expire_transaction(clean_engine, token)

    with pytest.raises(PaymentNotCompletedError, match="terminó sin cobrarse"):
        gateway.commit(approved)
    with pytest.raises(PaymentNotCompletedError, match="terminó sin cobrarse"):
        gateway.answer(unanswered, approve=True)

    assert charges(clean_engine) == 0


def test_the_result_outlives_the_term(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    payment = gateway.commit(token)

    expire_transaction(clean_engine, token)

    assert gateway.commit(token) == payment


def test_confirming_again_keeps_the_time_of_the_first_charge(gateway, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    gateway.commit(token)
    charged_before = database_now(clean_engine)

    gateway.commit(token)

    with clean_engine.connect() as connection:
        row = connection.execute(select(TRANSACTIONS)).mappings().one()
    assert row["committed_at"] < charged_before


@pytest.mark.parametrize("token", ["", "secreto-123", "a\x00b", "\ud800", "x" * 5000])
def test_an_unknown_token_is_refused_without_echoing_it(gateway, token):
    for call in (gateway.commit, lambda t: gateway.answer(t, approve=True)):
        with pytest.raises(InvalidPaymentTokenError) as error:
            call(token)
        assert str(error.value) == "La pasarela no reconoce el token"


def test_a_confirmation_that_waited_past_the_term_does_not_charge(gateway, clean_engine):
    """La hora se lee con la fila ya bloqueada, no al llegar la petición."""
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


def test_without_its_database_the_gateway_does_not_answer(clean_engine):
    down = webpay(create_engine(clean_engine.url.set(port=1), connect_args={"connect_timeout": 2}))

    for call in (
        lambda: down.create(ORDER, TOTAL),
        lambda: down.answer("t", approve=True),
        lambda: down.commit("t"),
    ):
        with pytest.raises(PaymentGatewayUnavailableError, match="La pasarela no responde"):
            call()
