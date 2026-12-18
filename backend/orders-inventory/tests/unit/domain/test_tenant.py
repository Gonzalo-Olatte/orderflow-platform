"""Tenant: vende en una sola moneda, que no cambia."""

import dataclasses

import pytest

from orders_inventory.domain.errors import CurrencyMismatchError, InvalidMoneyError
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money
from tests.unit.domain.helpers import raises_exactly


def test_sells_in_chilean_pesos_by_default():
    assert Tenant().currency == "CLP"


def test_normalizes_its_currency():
    assert Tenant(" usd ") == Tenant("USD")
    assert Tenant(" usd ").currency == "USD"


@pytest.mark.parametrize("currency", ["", "pesos", "U5D"])
def test_rejects_an_invalid_currency(currency):
    with raises_exactly(InvalidMoneyError, f"Moneda inválida: {currency!r}"):
        Tenant(currency)


def test_its_currency_cannot_be_changed():
    tenant = Tenant("CLP")
    with pytest.raises(dataclasses.FrozenInstanceError):
        tenant.currency = "USD"  # type: ignore[misc]
    assert tenant.currency == "CLP"


def test_admits_prices_in_its_currency_only():
    tenant = Tenant("CLP")
    tenant.require_own_currency(Money.of("9990", "CLP"))
    with raises_exactly(
        CurrencyMismatchError, "La tienda vende solo en CLP: no admite precios en USD"
    ):
        tenant.require_own_currency(Money.of("9.99", "USD"))
