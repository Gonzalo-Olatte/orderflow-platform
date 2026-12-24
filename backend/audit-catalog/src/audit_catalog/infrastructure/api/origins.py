"""Orígenes desde los que un navegador puede usar la API (CORS) y abrir ``/ws``.

``ALLOWED_ORIGINS`` es una lista separada por comas, por ejemplo
``http://localhost:4200,https://panel.example.com``. Vacía, no se permite ningún otro origen. Un
valor que el navegador nunca enviaría tal cual (con ruta, barra final, mayúsculas o ``*``) detiene
el arranque: si se aceptara, el panel quedaría bloqueado sin explicación.

CORS lo aplica el navegador: impide que una página de otro sitio lea las respuestas o envíe
peticiones con JSON. No reemplaza la autenticación ni limita a clientes que no son navegadores.
Los navegadores no aplican CORS a un WebSocket: ``/ws`` revisa el origen con la misma lista
(``live/websocket.py``).
"""

import os
import re
from collections.abc import Mapping

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

ALLOWED_ORIGINS = "ALLOWED_ORIGINS"
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
REQUEST_HEADERS = ("X-Request-ID",)
RESPONSE_HEADERS = ("X-Request-ID",)

_ORIGIN = re.compile(r"https?://(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[1-9][0-9]{0,4})?")
_DEFAULT_PORT = re.compile(r"http://.*:80|https://.*:443")


class OriginsConfigError(RuntimeError):
    """``ALLOWED_ORIGINS`` tiene un valor que no es un origen."""


def allowed_origins(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    env = os.environ if environ is None else environ
    listed = [each.strip() for each in env.get(ALLOWED_ORIGINS, "").split(",")]
    origins = frozenset(each for each in listed if each)
    for origin in sorted(origins):
        if not _ORIGIN.fullmatch(origin) or _DEFAULT_PORT.fullmatch(origin):
            raise OriginsConfigError(
                f"{ALLOWED_ORIGINS}: {origin!r} no es un origen. Use esquema://host[:puerto], en "
                "minúsculas, sin ruta ni barra final y sin el puerto por defecto (80 u 443)"
            )
    return origins


def allow_browsers(app: FastAPI, origins: frozenset[str]) -> None:
    """Agrega CORS. Va después de los demás middlewares, así queda afuera de todos: también un 413
    o un 500 llevan sus cabeceras y el panel puede leer el error."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=METHODS,
        allow_headers=REQUEST_HEADERS,
        expose_headers=RESPONSE_HEADERS,
    )
