import re

import pytest

from audit_catalog.domain.errors import DomainError, InvalidTenantError
from audit_catalog.domain.tenant import TenantId


@pytest.mark.parametrize("value", ["default", "a", "9", "tienda-2", "a" * 32, "0-z"])
def test_valid_tenants(value):
    assert TenantId(value).value == value
    assert str(TenantId(value)) == value


@pytest.mark.parametrize(
    "value",
    ["", "Default", "-a", "a-", "a" * 33, "a/b", "a b", "a_b", " a", "a\n", "ñandu", 7, None],
)
def test_invalid_tenants(value):
    assert issubclass(InvalidTenantError, DomainError)
    with pytest.raises(InvalidTenantError, match=f"^{re.escape(f'Tenant inválido: {value!r}')}$"):
        TenantId(value)


def test_a_long_tenant_is_shown_cut():
    with pytest.raises(InvalidTenantError) as raised:
        TenantId("t" * 100)
    assert str(raised.value) == f"Tenant inválido: '{'t' * 58}…"
