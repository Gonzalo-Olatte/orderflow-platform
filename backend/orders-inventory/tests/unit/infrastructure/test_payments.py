"""Pasarela simulada con la forma del commit de Webpay."""

import hashlib

import pytest

from orders_inventory.application.ports import GatewayPayment, InvalidPaymentTokenError
from orders_inventory.infrastructure.payments import SimulatedWebpay

GATEWAY = SimulatedWebpay()
ORDER = "5f0c8e9a-3b1d-4c2e-9f7a-1d2e3f4a5b6c"


def reference(token: str) -> str:
    return "WP-" + hashlib.sha256(token.encode()).hexdigest()[:20]


def test_the_order_id_is_an_approved_payment_for_that_order():
    payment = GatewayPayment("WP-cf7f071eb761e676859b", approved=True, order_id=ORDER)
    assert GATEWAY.commit(ORDER) == payment


def test_the_same_token_always_gets_the_same_reference():
    token = f"{ORDER}-intento_1"

    assert GATEWAY.commit(token) == GATEWAY.commit(token)
    assert GATEWAY.commit(token).payment_ref == reference(token)


def test_each_attempt_gets_its_own_reference():
    assert GATEWAY.commit(f"{ORDER}-1").payment_ref != GATEWAY.commit(f"{ORDER}-2").payment_ref


@pytest.mark.parametrize("prefix", ["RECHAZO-", "rechazo-", "Rechazo-"])
def test_the_rechazo_prefix_is_a_rejected_payment_of_the_same_order(prefix):
    payment = GATEWAY.commit(f"{prefix}{ORDER}-1")

    assert (payment.approved, payment.order_id) == (False, ORDER)
    assert payment.payment_ref != GATEWAY.commit(f"{ORDER}-1").payment_ref


def test_the_reference_does_not_depend_on_how_the_token_is_written():
    lower, upper = GATEWAY.commit(f"{ORDER}-a1"), GATEWAY.commit(f"{ORDER.upper()}-a1")
    rejected = {GATEWAY.commit(f"{prefix}{ORDER}-a1") for prefix in ("RECHAZO-", "rechazo-")}

    assert lower == upper
    assert upper.order_id == ORDER
    assert len(rejected) == 1


def test_the_suffix_is_part_of_the_reference():
    assert GATEWAY.commit(f"{ORDER}-A1").payment_ref != GATEWAY.commit(f"{ORDER}-a1").payment_ref


def test_the_error_does_not_echo_the_token():
    with pytest.raises(InvalidPaymentTokenError) as error:
        GATEWAY.commit("secreto-123")

    assert str(error.value) == "La pasarela no reconoce el token"


@pytest.mark.parametrize(
    "token",
    [
        "",
        "tbk-1",
        "RECHAZO-",
        "RECHAZO-tbk",
        ORDER[:-1],
        f"{ORDER}x",
        f"{ORDER}-",
        f"{ORDER}-{'x' * 65}",
        f"RECHAZO-{ORDER}-{'x' * 65}",
        f"{ORDER}-con espacio",
        f"{ORDER}-ñandú",
        f"x{ORDER}",
    ],
)
def test_a_token_without_an_order_is_refused(token):
    with pytest.raises(InvalidPaymentTokenError, match="no reconoce el token"):
        GATEWAY.commit(token)


def test_a_token_that_is_not_text_is_refused():
    with pytest.raises(InvalidPaymentTokenError):
        GATEWAY.commit(42)  # type: ignore[arg-type]


def test_the_longest_token_is_accepted():
    assert GATEWAY.commit(f"RECHAZO-{ORDER}-{'x' * 64}").order_id == ORDER
