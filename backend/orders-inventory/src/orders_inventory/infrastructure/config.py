"""Valores iniciales del tenant desde variables de entorno.

Solo se leen al crear el tenant (``orders-inventory-tenant``). Después manda lo guardado: las
políticas se cambian por la API y la moneda no cambia nunca. Cada variable es opcional: si falta
o está vacía se usa el valor por defecto de ``TenantPolicies``. Un valor inválido impide crear el
tenant con un error claro, en vez de vender con plazos o en una moneda equivocados.
"""

import os
from collections.abc import Mapping

from orders_inventory.domain.errors import InvalidMoneyError, InvalidTenantError
from orders_inventory.domain.tenant import Tenant, TenantPolicies

PAYMENT_WINDOW = "ORDER_PAYMENT_WINDOW_MINUTES"
RETRACT_DAYS = "ORDER_RETRACT_DAYS"
LEGAL_TIMEZONE = "ORDER_LEGAL_TIMEZONE"
CART_TTL = "CART_TTL_MINUTES"
TENANT_CURRENCY = "TENANT_CURRENCY"


class TenantConfigError(RuntimeError):
    """Alguna variable con los valores iniciales del tenant es inválida."""


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise TenantConfigError(f"{name} debe ser un número entero: {raw!r}") from exc


def initial_tenant(environ: Mapping[str, str] | None = None) -> Tenant:
    """El tenant por defecto con su moneda y sus políticas iniciales."""
    env = os.environ if environ is None else environ
    defaults = TenantPolicies()
    try:
        policies = TenantPolicies(
            timezone=env.get(LEGAL_TIMEZONE, "").strip() or defaults.timezone,
            payment_window_minutes=_int(env, PAYMENT_WINDOW, defaults.payment_window_minutes),
            retract_days=_int(env, RETRACT_DAYS, defaults.retract_days),
            cart_ttl_minutes=_int(env, CART_TTL, defaults.cart_ttl_minutes),
        )
    except InvalidTenantError as exc:
        names = ", ".join((LEGAL_TIMEZONE, PAYMENT_WINDOW, RETRACT_DAYS, CART_TTL))
        raise TenantConfigError(f"{exc} (revise {names})") from exc
    currency = env.get(TENANT_CURRENCY, "").strip() or "CLP"
    try:
        return Tenant(currency, policies=policies)
    except InvalidMoneyError as exc:
        raise TenantConfigError(
            f"{TENANT_CURRENCY} no es un código de moneda ISO 4217: {currency!r}"
        ) from exc
