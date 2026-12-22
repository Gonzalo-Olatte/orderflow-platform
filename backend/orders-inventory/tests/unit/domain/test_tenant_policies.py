"""Políticas del tenant: valores por defecto, rangos y las reglas de venta que producen."""

from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from orders_inventory.domain.cart import CartPolicy
from orders_inventory.domain.errors import InvalidTenantError
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from tests.unit.domain.helpers import raises_exactly


@pytest.mark.parametrize("tenant_id", ["a", "7", "tienda-b", "a" * 32])
def test_a_tenant_has_a_short_lowercase_id(tenant_id):
    assert Tenant("CLP", tenant_id).id == tenant_id


@pytest.mark.parametrize("tenant_id", ["", "Tienda", "-a", "a-", "a b", "a" * 33, "a\n", "a\x00"])
def test_rejects_an_invalid_id(tenant_id):
    with raises_exactly(
        InvalidTenantError,
        f"El tenant debe tener de 1 a 32 minúsculas, números o guiones: {tenant_id!r}",
    ):
        Tenant("CLP", tenant_id)


def test_changing_its_policies_keeps_its_id_and_currency():
    tenant = Tenant("USD", "tienda-b")
    changed = tenant.with_policies(TenantPolicies(retract_days=15))

    assert (changed.id, changed.currency) == ("tienda-b", "USD")
    assert (changed.policies.retract_days, tenant.policies.retract_days) == (15, 30)


def test_the_default_values():
    assert Tenant().id == "default"
    assert Tenant().policies == TenantPolicies(
        timezone="UTC",
        locale="es-CL",
        payment_window_minutes=20,
        retract_days=30,
        cart_ttl_minutes=120,
        max_order_lines=None,
        couriers=(),
        low_stock_threshold=5,
    )


def test_the_order_policy_uses_every_term():
    policies = TenantPolicies(
        timezone="America/Santiago",
        payment_window_minutes=45,
        retract_days=90,
        max_order_lines=7,
        couriers=("Starken",),
    )
    assert policies.order_policy == OrderPolicy(
        payment_window=timedelta(minutes=45),
        retract_days=90,
        legal_timezone=ZoneInfo("America/Santiago"),
        max_lines=7,
        couriers=("Starken",),
    )


def test_the_cart_policy_uses_its_term_and_the_same_maximum():
    policies = TenantPolicies(cart_ttl_minutes=30, max_order_lines=7)
    assert policies.cart_policy == CartPolicy(ttl=timedelta(minutes=30), max_items=7)


def test_without_its_own_maximum_only_the_platform_limit_applies():
    policies = TenantPolicies(max_order_lines=None)
    assert policies.effective_max_lines == 150
    assert policies.order_policy.max_lines == policies.cart_policy.max_items == 150


@pytest.mark.parametrize(
    ("name", "label", "low", "high"),
    [
        ("payment_window_minutes", "El plazo de pago (minutos)", 1, 43_200),
        ("retract_days", "El plazo de retracto (días)", 1, 365),
        ("cart_ttl_minutes", "La vigencia del carrito (minutos)", 1, 43_200),
        ("max_order_lines", "El máximo de líneas por orden", 1, 150),
        ("low_stock_threshold", "El umbral de pocas unidades", 0, 10_000),
    ],
)
def test_every_number_has_a_range(name, label, low, high):
    for accepted in (low, high):
        assert getattr(TenantPolicies(**{name: accepted}), name) == accepted
    invalid: tuple[Any, ...] = (low - 1, high + 1, True, "5", 1.5)
    for rejected in invalid:
        with raises_exactly(
            InvalidTenantError, f"{label} debe ser un entero entre {low} y {high}: {rejected!r}"
        ):
            TenantPolicies(**{name: rejected})


@pytest.mark.parametrize(
    "name",
    [
        "",
        "America",
        "America/Nowhere",
        "../etc",
        "a\x00",
        "utc",
        "America/Santiago.",
        "America\\Santiago",
        "America.Argentina/Buenos_Aires",
        "localtime",
        "Factory",
        "a/" * 500 + "a",
    ],
)
def test_rejects_an_unknown_timezone(name):
    with raises_exactly(InvalidTenantError, f"La zona horaria no existe: {name!r}"):
        TenantPolicies(timezone=name)


@pytest.mark.parametrize("locale", ["es", "es-CL", "en-US", "es-419", "arn-CL"])
def test_accepts_a_locale(locale):
    assert TenantPolicies(locale=locale).locale == locale


@pytest.mark.parametrize("locale", ["", "e", "ES", "es_CL", "es-cl", "es-CL ", "español"])
def test_rejects_an_invalid_locale(locale):
    with raises_exactly(InvalidTenantError, f"El locale no es válido: {locale!r}"):
        TenantPolicies(locale=locale)


def test_couriers_are_trimmed_and_keep_their_order():
    policies = TenantPolicies(couriers=(" Starken ", "Chilexpress"))
    assert policies.couriers == ("Starken", "Chilexpress")


@pytest.mark.parametrize("name", ["", "  ", "\u200b", "-", "C" * 81, "Star\nken"])
def test_rejects_an_invalid_courier(name):
    with raises_exactly(
        InvalidTenantError, f"El nombre del courier no es válido: {name.strip()!r}"
    ):
        TenantPolicies(couriers=("Chilexpress", name))


def test_accepts_couriers_up_to_the_limits():
    names = tuple(f"{n:080}" for n in range(20))
    assert TenantPolicies(couriers=names).couriers == names
    with raises_exactly(InvalidTenantError, "Se admiten hasta 20 couriers: hay 21"):
        TenantPolicies(couriers=(*names, "Starken"))


def test_rejects_a_repeated_courier():
    with raises_exactly(InvalidTenantError, "Cada courier puede aparecer una sola vez"):
        TenantPolicies(couriers=("Starken", "STARKEN"))
