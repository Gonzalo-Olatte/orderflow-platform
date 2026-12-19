"""Identificador del tenant, el mismo que usa orders-inventory."""

import re
from dataclasses import dataclass

from audit_catalog.domain.errors import InvalidTenantError
from audit_catalog.domain.shown import shown

_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


@dataclass(frozen=True, slots=True)
class TenantId:
    """Cliente de la plataforma: 1 a 32 minúsculas, dígitos o guiones, sin guion a los extremos."""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _PATTERN.fullmatch(self.value):
            raise InvalidTenantError(f"Tenant inválido: {shown(self.value)}")

    def __str__(self) -> str:
        return self.value
