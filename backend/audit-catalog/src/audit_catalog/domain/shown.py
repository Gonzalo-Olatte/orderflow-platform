"""Cómo se muestra un valor recibido en un mensaje de error."""

MAX_SHOWN = 60


def shown(raw: object) -> str:
    """``repr`` del valor recibido, recortado a ``MAX_SHOWN`` caracteres."""
    try:
        text = repr(raw)
    except ValueError:  # un entero de miles de dígitos supera el tope de conversión de Python
        text = f"<{type(raw).__name__} demasiado largo>"
    return text if len(text) <= MAX_SHOWN else f"{text[: MAX_SHOWN - 1]}…"
