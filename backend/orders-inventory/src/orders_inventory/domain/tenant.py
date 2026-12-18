"""Tenant: la empresa que vende en la plataforma, con su moneda."""

from dataclasses import dataclass

from orders_inventory.domain.errors import CurrencyMismatchError
from orders_inventory.domain.value_objects import Money


@dataclass(frozen=True, slots=True)
class Tenant:
    """Vende en una sola moneda (ISO 4217; peso chileno por defecto) y no la cambia nunca.

    Es inmutable a propósito: cambiar la moneda dejaría precios, carritos y órdenes en dos
    monedas. Se exige al dar de alta un producto y no al leerlo, así que ningún producto
    guardado queda ilegible. La capa de aplicación elige el tenant que aplica.
    """

    currency: str = "CLP"

    def __post_init__(self) -> None:
        object.__setattr__(self, "currency", Money.zero(self.currency).currency)

    def require_own_currency(self, price: Money) -> None:
        if price.currency != self.currency:
            raise CurrencyMismatchError(
                f"La tienda vende solo en {self.currency}: no admite precios en {price.currency}"
            )
