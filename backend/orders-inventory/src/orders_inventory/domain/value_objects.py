"""Value objects compartidos del dominio: Sku, Quantity y Money."""

import re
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
_CENTS = Decimal("0.01")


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
    """Cantidad entera de unidades, nunca negativa."""

    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int):
            raise InvalidQuantityError(f"La cantidad debe ser un entero: {self.value!r}")
        if self.value < 0:
            raise InvalidQuantityError(f"La cantidad no puede ser negativa: {self.value}")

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


@dataclass(frozen=True, slots=True)
class Money:
    """Importe no negativo con dos decimales y moneda ISO 4217.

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
        try:
            amount = self.amount.quantize(_CENTS, rounding=ROUND_HALF_EVEN).copy_abs()
        except InvalidOperation as exc:
            raise InvalidMoneyError(f"Importe fuera de rango: {self.amount}") from exc
        if not isinstance(self.currency, str):
            raise InvalidMoneyError(f"La moneda debe ser texto: {self.currency!r}")
        currency = self.currency.strip().upper()
        if not _CURRENCY_PATTERN.fullmatch(currency):
            raise InvalidMoneyError(f"Moneda inválida: {self.currency!r}")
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

    @classmethod
    def zero(cls, currency: str) -> Self:
        return cls(Decimal(0), currency)

    def __add__(self, other: "Money") -> "Money":
        self._ensure_same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __mul__(self, quantity: Quantity) -> "Money":
        return Money(self.amount * quantity.value, self.currency)

    def _ensure_same_currency(self, other: "Money") -> None:
        if other.currency != self.currency:
            raise CurrencyMismatchError(f"No se pueden operar {self.currency} y {other.currency}")

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"
