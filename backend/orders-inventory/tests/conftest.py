"""Marca cada test según su carpeta: tests/unit -> unit, tests/integration -> integration."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from orders_inventory.infrastructure.api import schemas

_TESTS_ROOT = Path(__file__).parent
_MARKERS = {"unit": pytest.mark.unit, "integration": pytest.mark.integration}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        layer = item.path.relative_to(_TESTS_ROOT).parts[0]
        marker = _MARKERS.get(layer)
        if marker is None:
            raise pytest.UsageError(
                f"{item.nodeid}: los tests deben vivir en tests/unit o tests/integration"
            )
        item.add_marker(marker)


TENANT_VARIABLES = (
    "TENANT_CURRENCY",
    "ORDER_PAYMENT_WINDOW_MINUTES",
    "ORDER_RETRACT_DAYS",
    "ORDER_LEGAL_TIMEZONE",
    "CART_TTL_MINUTES",
)


@pytest.fixture(autouse=True)
def default_tenant_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Los valores iniciales del tenant no dependen del ``.env`` de quien corre las pruebas."""
    for name in TENANT_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def response_instant(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Fija el instante con que las respuestas calculan ``seconds_left`` al de inicio del test:
    dos lecturas de lo mismo responden igual aunque entre ellas cambie el segundo."""
    instant = datetime.now(UTC)
    monkeypatch.setattr(schemas, "now", lambda: instant)
    return instant
