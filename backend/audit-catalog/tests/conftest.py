"""Marca cada test según su carpeta: tests/unit -> unit, tests/integration -> integration."""

from pathlib import Path

import pytest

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
