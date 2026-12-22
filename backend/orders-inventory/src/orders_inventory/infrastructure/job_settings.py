"""Lectura de las variables numéricas de los procesos periódicos."""

from collections.abc import Mapping


def positive_number[N: (int, float)](
    env: Mapping[str, str],
    name: str,
    kind: type[N],
    default: N,
    maximum: int,
    error: type[RuntimeError],
) -> N:
    """El valor de ``name``, mayor que cero y a lo más ``maximum``; vacía usa ``default``."""
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = kind(raw)
    except ValueError as exc:
        raise error(f"{name} debe ser un número: {raw!r}") from exc
    # La comparación en positivo también descarta nan e inf, que float() acepta.
    if not 0 < value <= maximum:
        raise error(f"{name} debe ser mayor que cero y a lo más {maximum}: {value}")
    return value
