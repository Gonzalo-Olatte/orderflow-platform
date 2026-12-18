"""Política de órdenes desde variables de entorno."""

from datetime import UTC, timedelta
from zoneinfo import ZoneInfo

import pytest

from orders_inventory.domain.cart import CartPolicy
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.config import (
    OrderPolicyConfigError,
    cart_policy,
    order_policy,
    tenant,
)


def test_without_variables_uses_the_default_policy():
    assert order_policy({}) == OrderPolicy()
    assert order_policy({}).payment_window == timedelta(minutes=20)


def test_empty_values_count_as_missing():
    env = {
        "ORDER_PAYMENT_WINDOW_MINUTES": " ",
        "ORDER_RETRACT_DAYS": "",
        "ORDER_LEGAL_TIMEZONE": "",
    }
    assert order_policy(env) == OrderPolicy()


def test_reads_every_variable():
    policy = order_policy(
        {
            "ORDER_PAYMENT_WINDOW_MINUTES": "45",
            "ORDER_RETRACT_DAYS": " 15 ",
            "ORDER_LEGAL_TIMEZONE": "America/Santiago",
        }
    )
    assert policy.payment_window == timedelta(minutes=45)
    assert policy.retract_days == 15
    assert policy.legal_timezone == ZoneInfo("America/Santiago")


def test_reads_the_process_environment_by_default(monkeypatch):
    monkeypatch.setenv("ORDER_PAYMENT_WINDOW_MINUTES", "5")
    monkeypatch.delenv("ORDER_RETRACT_DAYS", raising=False)
    monkeypatch.delenv("ORDER_LEGAL_TIMEZONE", raising=False)
    policy = order_policy()
    assert policy.payment_window == timedelta(minutes=5)
    assert policy.legal_timezone is UTC


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"ORDER_PAYMENT_WINDOW_MINUTES": "veinte"}, "debe ser un número entero: 'veinte'"),
        ({"ORDER_PAYMENT_WINDOW_MINUTES": "0"}, "debe ser mayor que cero: 0"),
        ({"ORDER_RETRACT_DAYS": "-3"}, "ORDER_RETRACT_DAYS debe ser mayor que cero"),
        ({"ORDER_LEGAL_TIMEZONE": "Marte/Olympus"}, "no es una zona horaria: 'Marte/Olympus'"),
        ({"ORDER_LEGAL_TIMEZONE": "../etc"}, "no es una zona horaria"),
    ],
    ids=["not_a_number", "zero", "negative", "unknown_zone", "malformed_zone"],
)
def test_invalid_values_stop_with_a_clear_error(env, message):
    with pytest.raises(OrderPolicyConfigError, match=message):
        order_policy(env)


def test_the_cart_lasts_two_hours_by_default():
    assert cart_policy({}) == CartPolicy()
    assert cart_policy({"CART_TTL_MINUTES": " "}).ttl == timedelta(hours=2)


def test_the_cart_duration_is_read_from_the_environment(monkeypatch):
    assert cart_policy({"CART_TTL_MINUTES": "30"}).ttl == timedelta(minutes=30)
    monkeypatch.setenv("CART_TTL_MINUTES", "15")
    assert cart_policy().ttl == timedelta(minutes=15)


@pytest.mark.parametrize("raw", ["dos", "0"])
def test_an_invalid_cart_duration_stops_the_start(raw):
    with pytest.raises(OrderPolicyConfigError, match="CART_TTL_MINUTES"):
        cart_policy({"CART_TTL_MINUTES": raw})


def test_the_tenant_sells_in_clp_by_default():
    assert tenant({}) == tenant({"TENANT_CURRENCY": " "}) == Tenant("CLP")


def test_the_tenant_currency_is_read_from_the_environment(monkeypatch):
    assert tenant({"TENANT_CURRENCY": " usd "}) == Tenant("USD")
    monkeypatch.setenv("TENANT_CURRENCY", "PEN")
    assert tenant() == Tenant("PEN")


@pytest.mark.parametrize("raw", ["pesos", "CPL"])
def test_an_invalid_tenant_currency_stops_the_start(raw):
    with pytest.raises(
        OrderPolicyConfigError, match=f"TENANT_CURRENCY no es un código de moneda ISO 4217: '{raw}'"
    ):
        tenant({"TENANT_CURRENCY": raw})
