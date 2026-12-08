from decimal import Decimal

import pytest

from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InvalidMoneyError,
    InvalidQuantityError,
    InvalidSkuError,
)
from orders_inventory.domain.value_objects import Money, Quantity, Sku


class TestSku:
    def test_normalizes_to_uppercase_without_spaces(self):
        assert Sku("  tsh-001 ").value == "TSH-001"

    def test_str_returns_value(self):
        assert str(Sku("ABC-1")) == "ABC-1"

    def test_equal_by_value(self):
        assert Sku("abc-1") == Sku("ABC-1")

    @pytest.mark.parametrize("raw", ["", "AB", "-ABC", "ABC_1", "A" * 33, "ÑAND"])
    def test_rejects_invalid_format(self, raw):
        with pytest.raises(InvalidSkuError):
            Sku(raw)


class TestQuantity:
    def test_zero(self):
        assert Quantity.zero() == Quantity(0)
        assert Quantity.zero().is_zero
        assert not Quantity(1).is_zero

    @pytest.mark.parametrize("raw", [-1, 1.5, "3", True])
    def test_rejects_negative_or_non_integer(self, raw):
        with pytest.raises(InvalidQuantityError):
            Quantity(raw)

    def test_add(self):
        assert Quantity(2) + Quantity(3) == Quantity(5)

    def test_sub(self):
        assert Quantity(5) - Quantity(5) == Quantity(0)

    def test_sub_never_goes_negative(self):
        with pytest.raises(InvalidQuantityError):
            Quantity(1) - Quantity(2)

    def test_ordering(self):
        assert Quantity(1) < Quantity(2)
        assert Quantity(2) > Quantity(1)

    def test_str(self):
        assert str(Quantity(7)) == "7"


class TestMoney:
    def test_rounds_to_cents_half_even_and_normalizes_currency(self):
        money = Money.of("10.125", " usd ")
        assert money.amount == Decimal("10.12")
        assert money.currency == "USD"

    @pytest.mark.parametrize("raw", [10, "10", Decimal("10.00")])
    def test_of_accepts_int_str_and_decimal(self, raw):
        assert Money.of(raw, "USD") == Money(Decimal("10"), "USD")

    def test_zero(self):
        assert Money.zero("eur") == Money.of("0", "EUR")

    @pytest.mark.parametrize("raw", ["abc", "NaN", "Infinity", "-1"])
    def test_rejects_invalid_amounts(self, raw):
        with pytest.raises(InvalidMoneyError):
            Money.of(raw, "USD")

    def test_rejects_float_amount(self):
        with pytest.raises(InvalidMoneyError):
            Money(10.5, "USD")  # type: ignore[arg-type]

    def test_rejects_amount_out_of_range(self):
        with pytest.raises(InvalidMoneyError):
            Money.of("1E+40", "USD")

    @pytest.mark.parametrize("currency", ["", "US", "USDT", "U5D"])
    def test_rejects_invalid_currency(self, currency):
        with pytest.raises(InvalidMoneyError):
            Money.of("1", currency)

    def test_add_same_currency(self):
        assert Money.of("1.50", "USD") + Money.of("2.25", "USD") == Money.of("3.75", "USD")

    def test_add_different_currency_fails(self):
        with pytest.raises(CurrencyMismatchError):
            Money.of("1", "USD") + Money.of("1", "EUR")

    def test_multiply_by_quantity(self):
        assert Money.of("19.99", "USD") * Quantity(3) == Money.of("59.97", "USD")

    def test_str(self):
        assert str(Money.of("5", "USD")) == "5.00 USD"
