"""Tenant: la empresa que vende en la plataforma, con su moneda y sus políticas."""

import re
from dataclasses import dataclass, field, replace
from datetime import timedelta
from zoneinfo import ZoneInfo, available_timezones

from orders_inventory.domain.cart import CartPolicy
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InvalidMoneyError,
    InvalidTenantError,
)
from orders_inventory.domain.order import PLATFORM_MAX_ORDER_LINES, OrderPolicy
from orders_inventory.domain.value_objects import Money, has_control_characters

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


DEFAULT_TENANT_ID = "default"
"""El tenant de las ventas mientras las peticiones no digan a cuál pertenecen (4.11)."""

_ID_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
_LOCALE_PATTERN = re.compile(r"[a-z]{2,3}(?:-(?:[A-Z]{2}|[0-9]{3}))?")

# Solo nombres de la base IANA: abrir cualquier ruta aceptaría variantes que otro sistema
# operativo no reconoce. Los dos excluidos son archivos que acompañan a la base, no zonas.
_TIMEZONES = frozenset(available_timezones() - {"Factory", "localtime"})

# Cotas de las políticas: evitan plazos absurdos, que además desbordarían las fechas.
MAX_WINDOW_MINUTES = 43_200  # 30 días
MAX_RETRACT_DAYS = 365
MAX_LOW_STOCK_THRESHOLD = 10_000
MAX_COURIERS = 20
MAX_COURIER_LENGTH = 80


def parse_tenant_id(raw: str) -> str:
    if not _ID_PATTERN.fullmatch(raw):
        raise InvalidTenantError(
            f"El tenant debe tener de 1 a 32 minúsculas, números o guiones: {raw!r}"
        )
    return raw


def _require_between(value: object, low: int, high: int, label: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise InvalidTenantError(f"{label} debe ser un entero entre {low} y {high}: {value!r}")


def _zone(name: str) -> ZoneInfo:
    if name not in _TIMEZONES:
        raise InvalidTenantError(f"La zona horaria no existe: {name!r}")
    return ZoneInfo(name)


def _clean_couriers(couriers: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(name.strip() for name in couriers)
    if len(cleaned) > MAX_COURIERS:
        raise InvalidTenantError(f"Se admiten hasta {MAX_COURIERS} couriers: hay {len(cleaned)}")
    for name in cleaned:
        visible = any(character.isalnum() for character in name)
        if not visible or len(name) > MAX_COURIER_LENGTH or has_control_characters(name):
            raise InvalidTenantError(f"El nombre del courier no es válido: {name!r}")
    if len({name.casefold() for name in cleaned}) != len(cleaned):
        raise InvalidTenantError("Cada courier puede aparecer una sola vez")
    return cleaned


@dataclass(frozen=True, slots=True, kw_only=True)
class TenantPolicies:
    """Lo que cada tenant configura de su operación; se puede cambiar en cualquier momento.

    Un cambio vale para lo que ocurre después: las órdenes y los carritos guardados conservan los
    plazos con que se crearon.

    - ``timezone``: zona horaria IANA con que se muestran las fechas y se cuenta el retracto.
    - ``locale``: formato de montos y fechas en el panel.
    - ``payment_window_minutes``, ``retract_days`` y ``cart_ttl_minutes``: plazos de pago, de
      retracto y de vigencia del carrito.
    - ``max_order_lines``: máximo de líneas por orden, o ``None`` si el tenant no usa uno propio;
      entonces rige solo el límite de la plataforma (``PLATFORM_MAX_ORDER_LINES``).
    - ``couriers``: empresas con las que despacha; vacío admite cualquiera.
    - ``low_stock_threshold``: con cuántas unidades o menos el panel avisa "pocas unidades".
    """

    timezone: str = "UTC"
    locale: str = "es-CL"
    payment_window_minutes: int = 20
    retract_days: int = 10
    cart_ttl_minutes: int = 120
    max_order_lines: int | None = None
    couriers: tuple[str, ...] = ()
    low_stock_threshold: int = 5

    def __post_init__(self) -> None:
        _zone(self.timezone)
        if not _LOCALE_PATTERN.fullmatch(self.locale):
            raise InvalidTenantError(f"El locale no es válido: {self.locale!r}")
        _require_between(
            self.payment_window_minutes, 1, MAX_WINDOW_MINUTES, "El plazo de pago (minutos)"
        )
        _require_between(self.retract_days, 1, MAX_RETRACT_DAYS, "El plazo de retracto (días)")
        _require_between(
            self.cart_ttl_minutes, 1, MAX_WINDOW_MINUTES, "La vigencia del carrito (minutos)"
        )
        if self.max_order_lines is not None:
            _require_between(
                self.max_order_lines, 1, PLATFORM_MAX_ORDER_LINES, "El máximo de líneas por orden"
            )
        object.__setattr__(self, "couriers", _clean_couriers(self.couriers))
        _require_between(
            self.low_stock_threshold, 0, MAX_LOW_STOCK_THRESHOLD, "El umbral de pocas unidades"
        )

    @property
    def effective_max_lines(self) -> int:
        """El máximo que se aplica: el del tenant o, si no usa uno, el de la plataforma."""
        return PLATFORM_MAX_ORDER_LINES if self.max_order_lines is None else self.max_order_lines

    @property
    def order_policy(self) -> OrderPolicy:
        return OrderPolicy(
            payment_window=timedelta(minutes=self.payment_window_minutes),
            retract_days=self.retract_days,
            legal_timezone=_zone(self.timezone),
            max_lines=self.effective_max_lines,
            couriers=self.couriers,
        )

    @property
    def cart_policy(self) -> CartPolicy:
        return CartPolicy(
            ttl=timedelta(minutes=self.cart_ttl_minutes), max_items=self.effective_max_lines
        )


@dataclass(frozen=True, slots=True)
class Tenant:
    """Vende en una sola moneda (ISO 4217), que se fija al crearlo y no cambia nunca.

    Cambiar la moneda dejaría precios, carritos y órdenes en dos monedas. Es también la moneda en
    que se muestran los montos: no hay conversión. Las políticas sí cambian, con
    ``with_policies``. La moneda se exige al dar de alta un producto y no al leerlo, así que
    ningún producto guardado queda ilegible.
    """

    currency: str = "CLP"
    id: str = DEFAULT_TENANT_ID
    policies: TenantPolicies = field(default_factory=TenantPolicies)

    def __post_init__(self) -> None:
        parse_tenant_id(self.id)
        currency = Money.zero(self.currency).currency
        if currency not in _ISO_4217:
            raise InvalidMoneyError(f"La moneda {currency} no existe en ISO 4217")
        object.__setattr__(self, "currency", currency)

    def with_policies(self, policies: TenantPolicies) -> "Tenant":
        return replace(self, policies=policies)

    def require_own_currency(self, price: Money) -> None:
        if price.currency != self.currency:
            raise CurrencyMismatchError(
                f"La tienda vende solo en {self.currency}: no admite precios en {price.currency}"
            )

    def require_currency_of_catalog(self, other_in_use: str | None) -> None:
        """``other_in_use`` es una moneda distinta en la que ya hay productos guardados.

        Al crear el tenant de una tienda que ya tenía productos, su moneda debe ser la de ellos.
        """
        if other_in_use is not None:
            raise CurrencyMismatchError(
                f"La tienda ya vende en {other_in_use}: no se puede crear en {self.currency}"
            )
