"""Utilidades compartidas por las pruebas del dominio."""

import re

import pytest


def raises_exactly(error: type[Exception], message: str):
    """Exige el tipo de error y su mensaje completo.

    Los mensajes del dominio llegan al cliente en las respuestas de error de la API,
    así que forman parte del contrato y se comparan enteros (anclados al inicio y al fin).
    """
    return pytest.raises(error, match=f"^{re.escape(message)}$")
