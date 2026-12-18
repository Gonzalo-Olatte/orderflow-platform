"""Tenant: la empresa que vende en la plataforma, con su moneda."""

from dataclasses import dataclass

from orders_inventory.domain.errors import CurrencyMismatchError, InvalidMoneyError
from orders_inventory.domain.value_objects import Money

# Monedas vigentes de ISO 4217 (sin metales, fondos ni códigos de prueba; CLF es la UF chilena).
_CODES = """
AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BHD BIF BMD BND BOB BRL BSD BTN
BWP BYN BZD CAD CDF CHF CLF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN
ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD
IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD
MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD
OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP
SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD
UYU UZS VED VES VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG
"""
_ISO_4217 = frozenset(_CODES.split())


@dataclass(frozen=True, slots=True)
class Tenant:
    """Vende en una sola moneda (ISO 4217; peso chileno por defecto) y no la cambia nunca.

    Es inmutable a propósito: cambiar la moneda dejaría precios, carritos y órdenes en dos
    monedas. Se exige al dar de alta un producto y no al leerlo, así que ningún producto
    guardado queda ilegible. La moneda viene de la configuración y queda fija con el primer
    producto: ``require_unchanged_currency`` rechaza toda alta si la tienda ya vende en otra.
    """

    currency: str = "CLP"

    def __post_init__(self) -> None:
        currency = Money.zero(self.currency).currency
        if currency not in _ISO_4217:
            raise InvalidMoneyError(f"La moneda {currency} no existe en ISO 4217")
        object.__setattr__(self, "currency", currency)

    def require_own_currency(self, price: Money) -> None:
        if price.currency != self.currency:
            raise CurrencyMismatchError(
                f"La tienda vende solo en {self.currency}: no admite precios en {price.currency}"
            )

    def require_unchanged_currency(self, other_in_use: str | None) -> None:
        """``other_in_use`` es una moneda distinta en la que la tienda ya tiene productos."""
        if other_in_use is not None:
            raise CurrencyMismatchError(
                f"La tienda ya vende en {other_in_use}: su moneda no puede pasar a {self.currency}"
            )
