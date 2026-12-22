from decimal import ROUND_HALF_UP, Decimal, localcontext

import pytest

from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InvalidMoneyError,
    InvalidQuantityError,
    InvalidSkuError,
)
from orders_inventory.domain.value_objects import (
    Money,
    Quantity,
    Sku,
    has_control_characters,
)
from tests.unit.domain.helpers import raises_exactly


class TestSku:
    def test_normalizes_to_uppercase_without_spaces(self):
        assert Sku("  tsh-001 ").value == "TSH-001"

    def test_str_returns_value(self):
        assert str(Sku("ABC-1")) == "ABC-1"

    def test_equal_by_value(self):
        assert Sku("abc-1") == Sku("ABC-1")

    @pytest.mark.parametrize("raw", ["AB1", "9" * 32, "A-" * 16])
    def test_accepts_lengths_from_3_to_32(self, raw):
        assert Sku(raw).value == raw

    @pytest.mark.parametrize("raw", ["", "AB", "-ABC", "ABC_1", "A" * 33, "ÑAND"])
    def test_rejects_invalid_format(self, raw):
        with raises_exactly(InvalidSkuError, f"SKU inválido: {raw!r}"):
            Sku(raw)

    @pytest.mark.parametrize("raw", [123, None, b"ABC-1"])
    def test_rejects_non_text(self, raw):
        with raises_exactly(InvalidSkuError, f"El SKU debe ser texto: {raw!r}"):
            Sku(raw)


class TestQuantity:
    def test_zero(self):
        assert Quantity.zero() == Quantity(0)
        assert Quantity.zero().is_zero
        assert not Quantity(1).is_zero

    def test_rejects_negative(self):
        with raises_exactly(InvalidQuantityError, "La cantidad no puede ser negativa: -1"):
            Quantity(-1)

    def test_the_maximum_fits_and_one_more_does_not(self):
        maximum = 2_147_483_647
        assert Quantity(maximum).value == maximum
        with raises_exactly(
            InvalidQuantityError, "La cantidad no puede superar 2147483647 unidades"
        ):
            Quantity(maximum) + Quantity(1)

    @pytest.mark.parametrize("raw", [1.5, "3", True])
    def test_rejects_non_integer(self, raw):
        with raises_exactly(InvalidQuantityError, f"La cantidad debe ser un entero: {raw!r}"):
            Quantity(raw)

    def test_add(self):
        assert Quantity(2) + Quantity(3) == Quantity(5)

    def test_sub(self):
        assert Quantity(5) - Quantity(5) == Quantity(0)

    def test_sub_never_goes_negative(self):
        with raises_exactly(InvalidQuantityError, "La resta dejaría una cantidad negativa: 1 - 2"):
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

    def test_rounding_ignores_the_decimal_context(self):
        with localcontext(rounding=ROUND_HALF_UP):
            assert Money.of("10.125", "USD").amount == Decimal("10.12")

    @pytest.mark.parametrize("raw", [10, "10", Decimal("10.00")])
    def test_of_accepts_int_str_and_decimal(self, raw):
        assert Money.of(raw, "USD") == Money(Decimal("10"), "USD")

    def test_zero(self):
        assert Money.zero("eur") == Money.of("0", "EUR")

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ("abc", "Importe inválido: 'abc'"),
            ("NaN", "El importe debe ser finito: NaN"),
            ("Infinity", "El importe debe ser finito: Infinity"),
            ("-1", "El importe no puede ser negativo: -1"),
            ("1E+40", "Importe fuera de rango: 1E+40"),
        ],
    )
    def test_rejects_invalid_amounts(self, raw, message):
        with raises_exactly(InvalidMoneyError, message):
            Money.of(raw, "USD")

    @pytest.mark.parametrize("raw", [10.5, True, False, None])
    def test_of_rejects_float_bool_and_other_types(self, raw):
        message = f"El importe debe ser texto, entero o Decimal: {raw!r}"
        with raises_exactly(InvalidMoneyError, message):
            Money.of(raw, "USD")

    @pytest.mark.parametrize("raw", ["-0.001", "-0.004", "-1E+40"])
    def test_rejects_any_negative_amount_before_rounding(self, raw):
        with raises_exactly(InvalidMoneyError, f"El importe no puede ser negativo: {raw}"):
            Money.of(raw, "USD")

    @pytest.mark.parametrize("raw", ["-0", "-0.00", Decimal("-0")])
    def test_negative_zero_is_stored_as_zero(self, raw):
        money = Money.of(raw, "USD")
        assert not money.amount.is_signed()
        assert str(money) == "0.00 USD"

    def test_rejects_non_text_currency(self):
        with raises_exactly(InvalidMoneyError, "La moneda debe ser texto: 840"):
            Money.of("1", 840)  # type: ignore[arg-type]

    def test_rejects_float_amount(self):
        with raises_exactly(InvalidMoneyError, "El importe debe ser Decimal: 10.5"):
            Money(10.5, "USD")  # type: ignore[arg-type]

    @pytest.mark.parametrize("currency", ["", "US", "USDT", "U5D"])
    def test_rejects_invalid_currency(self, currency):
        with raises_exactly(InvalidMoneyError, f"Moneda inválida: {currency!r}"):
            Money.of("1", currency)

    @pytest.mark.parametrize(
        ("raw", "currency", "expected", "decimals"),
        [
            ("19990", "CLP", "19990", 0),
            ("1990.5", "clp", "1990", 0),
            ("1991.5", "CLP", "1992", 0),
            ("1500.4", "JPY", "1500", 0),
            ("19.995", "USD", "20.00", 2),
            ("1.2345", "KWD", "1.234", 3),
            ("38000.12345", "CLF", "38000.1234", 4),
            ("38000.12355", "CLF", "38000.1236", 4),
            ("7.5", "XYZ", "7.50", 2),
        ],
    )
    def test_rounds_to_the_decimals_of_its_currency(self, raw, currency, expected, decimals):
        money = Money.of(raw, currency)
        assert str(money.amount) == expected
        assert money.decimals == decimals

    @pytest.mark.parametrize(
        ("currency", "decimals"),
        [
            *[(code, 0) for code in ("CLP", "ISK", "JPY", "KRW", "PYG", "VND")],
            *[(code, 3) for code in ("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND")],
            ("CLF", 4),
            *[(code, 2) for code in ("USD", "EUR", "ARS", "PEN", "MXN", "BRL")],
        ],
    )
    def test_decimals_follow_iso_4217(self, currency, decimals):
        assert Money.of("1", currency).decimals == decimals
        assert str(Money.zero(currency).amount) == ("0." + "0" * decimals).rstrip(".")

    def test_clp_has_no_decimals_in_text_and_arithmetic(self):
        total = Money.of("19990", "CLP") * Quantity(3) + Money.of("990", "CLP")
        assert str(total) == "60960 CLP"

    def test_amount_out_of_range_for_a_zero_decimal_currency(self):
        with raises_exactly(InvalidMoneyError, "Importe fuera de rango: 1E+40"):
            Money.of("1E+40", "CLP")

    def test_the_largest_amount_fits_and_the_next_does_not(self):
        assert str(Money.of("999999999999999.9999", "CLF").amount) == "999999999999999.9999"
        with raises_exactly(InvalidMoneyError, "Importe fuera de rango: 1000000000000000"):
            Money.of("1000000000000000", "CLF")

    def test_an_amount_that_rounds_up_to_the_limit_is_out_of_range(self):
        with raises_exactly(InvalidMoneyError, "Importe fuera de rango: 999999999999999.5"):
            Money.of("999999999999999.5", "CLP")

    def test_a_product_that_does_not_fit_is_out_of_range(self):
        with raises_exactly(InvalidMoneyError, "Importe fuera de rango: 1999999999999998"):
            Money.of("999999999999999", "CLP") * Quantity(2)

    def test_add_same_currency(self):
        assert Money.of("1.50", "USD") + Money.of("2.25", "USD") == Money.of("3.75", "USD")

    def test_compares_amounts_of_the_same_currency(self):
        low, high = Money.of("1.50", "USD"), Money.of("2", "USD")
        assert low < high
        assert not high < low
        assert not low < Money.of("1.50", "USD")

    def test_comparing_different_currencies_fails(self):
        with raises_exactly(CurrencyMismatchError, "No se pueden operar USD y CLP"):
            assert Money.of("1", "USD") < Money.of("900", "CLP")

    def test_add_different_currency_fails(self):
        with raises_exactly(CurrencyMismatchError, "No se pueden operar USD y EUR"):
            Money.of("1", "USD") + Money.of("1", "EUR")

    def test_multiply_by_quantity(self):
        assert Money.of("19.99", "USD") * Quantity(3) == Money.of("59.97", "USD")

    def test_str(self):
        assert str(Money.of("5", "USD")) == "5.00 USD"


@pytest.mark.parametrize("text", ["a\x00b", "a\nb", "\x1b[31m", "\x85", "\ud800"])
def test_detects_control_characters_and_invalid_unicode(text):
    assert has_control_characters(text)


@pytest.mark.parametrize("text", ["", "Polerón ñandú", "Taza \u2615\ufe0f", "日本", "a\u00a0b"])
def test_accepts_any_visible_text(text):
    assert not has_control_characters(text)
