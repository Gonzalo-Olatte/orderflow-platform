"""Reglas del ciclo de vida de la orden (``OrderPolicy``) desde variables de entorno.

Cada variable es opcional: si falta o está vacía se usa el valor por defecto de la política
(20 minutos para pagar, 10 días de retracto, plazos contados en UTC). Un valor inválido
detiene el arranque con un error claro, en vez de vender con plazos equivocados.
"""

import os
from collections.abc import Mapping
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from orders_inventory.domain.order import OrderPolicy

PAYMENT_WINDOW = "ORDER_PAYMENT_WINDOW_MINUTES"
RETRACT_DAYS = "ORDER_RETRACT_DAYS"
LEGAL_TIMEZONE = "ORDER_LEGAL_TIMEZONE"


class OrderPolicyConfigError(RuntimeError):
    """Alguna variable de la política de órdenes es inválida."""


def _positive_int(env: Mapping[str, str], name: str) -> int | None:
    raw = env.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise OrderPolicyConfigError(f"{name} debe ser un número entero: {raw!r}") from exc
    if value <= 0:
        raise OrderPolicyConfigError(f"{name} debe ser mayor que cero: {value}")
    return value


def _timezone(env: Mapping[str, str]) -> ZoneInfo | None:
    raw = env.get(LEGAL_TIMEZONE, "").strip()
    if not raw:
        return None
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise OrderPolicyConfigError(f"{LEGAL_TIMEZONE} no es una zona horaria: {raw!r}") from exc


def order_policy(environ: Mapping[str, str] | None = None) -> OrderPolicy:
    """La política de órdenes configurada; sin variables, la política por defecto."""
    env = os.environ if environ is None else environ
    defaults = OrderPolicy()
    minutes = _positive_int(env, PAYMENT_WINDOW)
    days = _positive_int(env, RETRACT_DAYS)
    timezone = _timezone(env)
    return OrderPolicy(
        payment_window=defaults.payment_window if minutes is None else timedelta(minutes=minutes),
        retract_days=defaults.retract_days if days is None else days,
        legal_timezone=defaults.legal_timezone if timezone is None else timezone,
    )
