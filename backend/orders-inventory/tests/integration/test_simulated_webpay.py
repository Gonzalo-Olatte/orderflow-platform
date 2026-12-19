"""La pasarela simulada guarda su estado en PostgreSQL, aparte de la tienda."""

import hashlib
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select, update

from orders_inventory.application.ports import (
    GatewayPayment,
    InvalidPaymentTokenError,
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
from tests.integration.payments import charges

ORDER = "5f0c8e9a-3b1d-4c2e-9f7a-1d2e3f4a5b6c"
TOTAL = Money.of("19980", "CLP")
CREATED = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
LAST_MOMENT = CREATED + TRANSACTION_TTL - timedelta(microseconds=1)


class Clock:
    now = CREATED

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def gateway(clean_engine: Engine, clock: Clock) -> SimulatedWebpay:
    return SimulatedWebpay(lambda: clean_engine, clock)


def reference(token: str) -> str:
    return "WP-" + hashlib.sha256(token.encode()).hexdigest()[:20]


def test_create_returns_a_token_to_pay_before_it_expires(gateway):
    first, second = gateway.create(ORDER, TOTAL), gateway.create(ORDER, TOTAL)

    assert (len(first.token), first.url) == (64, PAYMENT_PAGE)
    assert first.expires_at == CREATED + TRANSACTION_TTL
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


@pytest.mark.parametrize("amount", ["-1", "x", "1e400"])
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


def test_an_expired_transaction_is_never_charged(gateway, clock, clean_engine):
    approved, unanswered = (gateway.create(ORDER, TOTAL).token for _ in range(2))
    gateway.answer(approved, approve=True)
    clock.now = CREATED + TRANSACTION_TTL

    with pytest.raises(PaymentNotCompletedError, match="venció sin cobrarse"):
        gateway.commit(approved)
    with pytest.raises(PaymentNotCompletedError, match="venció sin cobrarse"):
        gateway.answer(unanswered, approve=True)

    assert gateway.status(approved) is UnconfirmedTransaction.EXPIRED
    assert charges(clean_engine) == 0


def test_the_last_moment_still_counts_and_the_result_outlives_the_term(gateway, clock):
    token = gateway.create(ORDER, TOTAL).token
    clock.now = LAST_MOMENT
    gateway.answer(token, approve=True)
    payment = gateway.commit(token)

    clock.now = CREATED + timedelta(days=30)

    assert gateway.commit(token) == gateway.status(token) == payment


def test_confirming_again_keeps_the_time_of_the_first_charge(gateway, clock, clean_engine):
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    gateway.commit(token)
    clock.now = CREATED + timedelta(minutes=5)

    gateway.commit(token)

    with clean_engine.connect() as connection:
        row = connection.execute(select(TRANSACTIONS)).mappings().one()
    assert (row["committed_at"], row["charged_amount"]) == (CREATED, Decimal("19980"))


@pytest.mark.parametrize("token", ["", "secreto-123", "a\x00b", "\ud800", "x" * 5000])
def test_an_unknown_token_is_refused_without_echoing_it(gateway, token):
    for call in (gateway.commit, gateway.status, lambda t: gateway.answer(t, approve=True)):
        with pytest.raises(InvalidPaymentTokenError) as error:
            call(token)
        assert str(error.value) == "La pasarela no reconoce el token"


def test_the_status_waits_for_a_confirmation_in_progress(gateway, clock, clean_engine):
    """Si no esperara, vería vencida una transacción que se está cobrando en ese instante."""
    token = gateway.create(ORDER, TOTAL).token
    gateway.answer(token, approve=True)
    clock.now = CREATED + TRANSACTION_TTL
    states: list[object] = []
    asking = threading.Thread(target=lambda: states.append(gateway.status(token)))

    with clean_engine.begin() as connection:
        connection.execute(
            update(TRANSACTIONS).where(TRANSACTIONS.c.token == token).values(committed_at=CREATED)
        )
        asking.start()
        wait_until_blocked(clean_engine)
    asking.join(timeout=10)

    assert states == [GatewayPayment(reference(token), True, ORDER, TOTAL)]


def test_by_default_it_uses_the_real_clock(clean_engine):
    before = datetime.now(UTC)

    expires_at = SimulatedWebpay(lambda: clean_engine).create(ORDER, TOTAL).expires_at

    assert before <= expires_at - TRANSACTION_TTL <= datetime.now(UTC)
