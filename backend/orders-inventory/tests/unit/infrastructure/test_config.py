"""Valores iniciales del tenant desde variables de entorno."""

import pytest

from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.infrastructure.config import TenantConfigError, initial_tenant

NAMES = (
    "TENANT_CURRENCY",
    "ORDER_LEGAL_TIMEZONE",
    "ORDER_PAYMENT_WINDOW_MINUTES",
    "ORDER_RETRACT_DAYS",
    "CART_TTL_MINUTES",
)


@pytest.mark.parametrize("env", [{}, dict.fromkeys(NAMES, " ")], ids=["missing", "blank"])
def test_without_variables_the_tenant_uses_the_default_values(env):
    assert initial_tenant(env) == Tenant("CLP", "default", TenantPolicies())


def test_every_variable_sets_its_value():
    tenant = initial_tenant(
        {
            "TENANT_CURRENCY": " usd ",
            "ORDER_LEGAL_TIMEZONE": " America/Santiago ",
            "ORDER_PAYMENT_WINDOW_MINUTES": "45",
            "ORDER_RETRACT_DAYS": "90",
            "CART_TTL_MINUTES": "30",
        }
    )

    assert tenant == Tenant(
        "USD",
        policies=TenantPolicies(
            timezone="America/Santiago",
            payment_window_minutes=45,
            retract_days=90,
            cart_ttl_minutes=30,
        ),
    )


def test_the_process_environment_is_used_by_default(monkeypatch):
    monkeypatch.setenv("TENANT_CURRENCY", "PEN")
    assert initial_tenant().currency == "PEN"


@pytest.mark.parametrize("raw", ["pesos", "CPL", "1"])
def test_an_invalid_currency_is_explained(raw):
    with pytest.raises(
        TenantConfigError, match=f"TENANT_CURRENCY no es un código de moneda ISO 4217: '{raw}'"
    ):
        initial_tenant({"TENANT_CURRENCY": raw})


@pytest.mark.parametrize("name", NAMES[2:])
def test_a_number_must_be_an_integer(name):
    with pytest.raises(TenantConfigError, match=f"{name} debe ser un número entero: '1.5'"):
        initial_tenant({name: "1.5"})


@pytest.mark.parametrize(
    ("name", "raw", "reason"),
    [
        ("ORDER_LEGAL_TIMEZONE", "America/Nowhere", "La zona horaria no existe"),
        ("ORDER_PAYMENT_WINDOW_MINUTES", "0", "El plazo de pago"),
        ("ORDER_RETRACT_DAYS", "-1", "El plazo de retracto"),
        ("CART_TTL_MINUTES", "999999", "La vigencia del carrito"),
    ],
)
def test_a_value_out_of_range_names_the_variables_to_review(name, raw, reason):
    with pytest.raises(TenantConfigError, match=f"^{reason}.*{raw}.*revise .*{name}"):
        initial_tenant({name: raw})
