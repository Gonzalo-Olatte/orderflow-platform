"""Value objects compartidos del dominio: Sku, Quantity y Money."""

import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Self

from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InvalidMoneyError,
    InvalidQuantityError,
    InvalidSkuError,
)

_SKU_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,31}$")
_CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
_DEFAULT_DECIMALS = 2
MAX_QUANTITY = 2_147_483_647
MAX_AMOUNT = Decimal("1E+15")
# Decimales que define ISO 4217 cuando no son 2. CLP (peso chileno) no usa decimales y
# CLF (Unidad de Fomento) usa 4.
_DECIMALS_BY_CURRENCY: dict[str, int] = {
    "CLP": 0,
    "ISK": 0,
    "JPY": 0,
    "KRW": 0,
    "PYG": 0,
    "VND": 0,
    "BHD": 3,
    "IQD": 3,
    "JOD": 3,
    "KWD": 3,
    "LYD": 3,
    "OMR": 3,
    "TND": 3,
    "CLF": 4,
}


def has_control_characters(text: str) -> bool:
    """Caracteres de control (como NUL o un salto de línea) o Unicode inválido.

    No se ven, no se pueden guardar como texto o rompen las pantallas y los logs: un nombre o
    una referencia escritos por una persona nunca los tienen.
    """
    return any(unicodedata.category(character) in {"Cc", "Cs"} for character in text)


@dataclass(frozen=True, slots=True)
class Sku:
    """Identificador de producto: 3 a 32 caracteres en mayúsculas, dígitos o guiones."""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str):
            raise InvalidSkuError(f"El SKU debe ser texto: {self.value!r}")
        normalized = self.value.strip().upper()
        if not _SKU_PATTERN.fullmatch(normalized):
            raise InvalidSkuError(f"SKU inválido: {self.value!r}")
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class Quantity:
    """Cantidad entera de unidades, entre 0 y ``MAX_QUANTITY``.

    El máximo vale también para el resultado de una suma, así ninguna operación produce una
    cantidad que no se pueda guardar.
    """

    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int):
            raise InvalidQuantityError(f"La cantidad debe ser un entero: {self.value!r}")
        if self.value < 0:
            raise InvalidQuantityError(f"La cantidad no puede ser negativa: {self.value}")
        if self.value > MAX_QUANTITY:
            raise InvalidQuantityError(f"La cantidad no puede superar {MAX_QUANTITY} unidades")

    @classmethod
    def zero(cls) -> Self:
        return cls(0)

    @property
    def is_zero(self) -> bool:
        return self.value == 0

    def __add__(self, other: "Quantity") -> "Quantity":
        return Quantity(self.value + other.value)

    def __sub__(self, other: "Quantity") -> "Quantity":
        if other.value > self.value:
            raise InvalidQuantityError(
                f"La resta dejaría una cantidad negativa: {self.value} - {other.value}"
            )
        return Quantity(self.value - other.value)

    def __str__(self) -> str:
        return str(self.value)


def _decimals_of(currency: str) -> int:
    return _DECIMALS_BY_CURRENCY.get(currency, _DEFAULT_DECIMALS)


@dataclass(frozen=True, slots=True)
class Money:
    """Importe no negativo en una moneda ISO 4217, con los decimales de esa moneda.

    Debe ser menor que ``MAX_AMOUNT`` (mil billones), también como resultado de una suma o de
    multiplicar un precio por una cantidad: el total de una orden siempre se puede guardar.

    Se redondea con ROUND_HALF_EVEN: 0 decimales en CLP, 2 en USD, 4 en CLF; una moneda sin
    entrada en la tabla usa 2.

    Un importe negativo se rechaza antes de redondear (``-0.001`` no se convierte en cero) y el
    cero negativo se guarda como cero.
    """

    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):
            raise InvalidMoneyError(f"El importe debe ser Decimal: {self.amount!r}")
        if not self.amount.is_finite():
            raise InvalidMoneyError(f"El importe debe ser finito: {self.amount}")
        if self.amount < 0:
            raise InvalidMoneyError(f"El importe no puede ser negativo: {self.amount}")
        if not isinstance(self.currency, str):
            raise InvalidMoneyError(f"La moneda debe ser texto: {self.currency!r}")
        currency = self.currency.strip().upper()
        if not _CURRENCY_PATTERN.fullmatch(currency):
            raise InvalidMoneyError(f"Moneda inválida: {self.currency!r}")
        quantum = Decimal("1").scaleb(-_decimals_of(currency))
        try:
            amount = self.amount.quantize(quantum, rounding=ROUND_HALF_EVEN).copy_abs()
        except InvalidOperation as exc:
            raise InvalidMoneyError(f"Importe fuera de rango: {self.amount}") from exc
        if amount >= MAX_AMOUNT:
            raise InvalidMoneyError(f"Importe fuera de rango: {self.amount}")
        object.__setattr__(self, "amount", amount)
        object.__setattr__(self, "currency", currency)

    @classmethod
    def of(cls, amount: str | int | Decimal, currency: str) -> Self:
        """Crea un importe desde texto, entero o Decimal (nunca desde float ni bool)."""
        if isinstance(amount, bool) or not isinstance(amount, str | int | Decimal):
            raise InvalidMoneyError(f"El importe debe ser texto, entero o Decimal: {amount!r}")
        try:
            value = Decimal(amount)
        except InvalidOperation as exc:
            raise InvalidMoneyError(f"Importe inválido: {amount!r}") from exc
        return cls(value, currency)

    @property
    def decimals(self) -> int:
        return _decimals_of(self.currency)

    @classmethod
    def zero(cls, currency: str) -> Self:
        return cls(Decimal(0), currency)

    def __add__(self, other: "Money") -> "Money":
        self._ensure_same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __mul__(self, quantity: Quantity) -> "Money":
        return Money(self.amount * quantity.value, self.currency)

    def __lt__(self, other: "Money") -> bool:
        self._ensure_same_currency(other)
        return self.amount < other.amount

    def _ensure_same_currency(self, other: "Money") -> None:
        if other.currency != self.currency:
            raise CurrencyMismatchError(f"No se pueden operar {self.currency} y {other.currency}")

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"
