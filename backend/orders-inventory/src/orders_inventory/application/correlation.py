"""Identificador de la petición en curso, compartido por todas las capas salvo el dominio.

La API lo fija al recibir cada petición HTTP; los logs lo incluyen automáticamente y el
publicador de eventos (tarea 2.8) lo propagará como ``correlation_id``. Vive en un
``ContextVar``, así que cada petición concurrente ve el suyo, también dentro de hilos de
trabajo lanzados con el contexto copiado.
"""

from contextvars import ContextVar, Token

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def current_request_id() -> str | None:
    """Devuelve el identificador de la petición en curso, o ``None`` fuera de una petición."""
    return _request_id.get()


def bind_request_id(request_id: str) -> Token[str | None]:
    """Fija el identificador para el contexto actual; el token permite restaurar el anterior."""
    return _request_id.set(request_id)


def unbind_request_id(token: Token[str | None]) -> None:
    """Restaura el identificador que había antes de ``bind_request_id``."""
    _request_id.reset(token)
