"""Fixtures compartidas de las pruebas unitarias."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from orders_inventory.infrastructure.observability.json_logging import (
    JsonStreamHandler,
    configure_logging,
)


class JsonLogs:
    """Captura en memoria de los logs JSON; llamarla devuelve las líneas nuevas parseadas."""

    def __init__(self) -> None:
        self.stream = io.StringIO()

    def __call__(self) -> list[dict[str, Any]]:
        lines = self.stream.getvalue().splitlines()
        self.stream.seek(0)
        self.stream.truncate()
        return [json.loads(line) for line in lines if line]


def _remove_json_handlers() -> None:
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, JsonStreamHandler)]:
        root.removeHandler(handler)


@pytest.fixture
def json_logs() -> Iterator[JsonLogs]:
    """Configura los logs JSON en nivel DEBUG sobre un flujo en memoria."""
    logs = JsonLogs()
    configure_logging("DEBUG", logs.stream)
    yield logs
    _remove_json_handlers()
    logging.getLogger().setLevel(logging.WARNING)
