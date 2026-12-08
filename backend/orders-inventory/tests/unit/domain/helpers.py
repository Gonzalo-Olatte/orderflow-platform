"""Utilidades compartidas por las pruebas del dominio."""

import re

import pytest


def raises_exactly(error: type[Exception], message: str):
    """Exige el tipo de error y su mensaje completo.

    Los mensajes del dominio se tratan como contrato porque la API los devolverá al cliente
    en sus respuestas de error, así que se comparan enteros (anclados al inicio y al fin).
    """
    return pytest.raises(error, match=f"^{re.escape(message)}$")
