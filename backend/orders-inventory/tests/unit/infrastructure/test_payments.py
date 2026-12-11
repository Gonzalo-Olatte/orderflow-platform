"""Pasarela simulada con la forma del commit de Webpay."""

import pytest

from orders_inventory.application.ports import GatewayPayment, InvalidPaymentTokenError
from orders_inventory.infrastructure.payments import SimulatedWebpay

GATEWAY = SimulatedWebpay()


def test_a_token_is_approved_with_a_stable_reference():
    first, again = GATEWAY.commit("01ab-cd_23"), GATEWAY.commit("01ab-cd_23")

    assert first == again == GatewayPayment("WP-1c13f81ad3f5b3503404", approved=True)


def test_each_token_gets_its_own_reference():
    assert GATEWAY.commit("tbk-1").payment_ref != GATEWAY.commit("tbk-2").payment_ref


@pytest.mark.parametrize("token", ["RECHAZO", "rechazo-42", "Rechazo_tarjeta"])
def test_a_token_starting_with_rechazo_is_rejected(token):
    assert GATEWAY.commit(token).approved is False


@pytest.mark.parametrize("token", ["", "con espacio", "x" * 65, "ñandú", "a/b"])
def test_an_unknown_token_is_refused(token):
    with pytest.raises(InvalidPaymentTokenError, match="no reconoce el token"):
        GATEWAY.commit(token)


def test_the_longest_token_is_accepted():
    assert GATEWAY.commit("x" * 64).approved is True
