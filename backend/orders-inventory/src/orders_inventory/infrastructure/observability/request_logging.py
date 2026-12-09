"""Middleware ASGI que registra el inicio y el fin de cada petición HTTP.

- Acepta ``X-Request-ID`` del cliente si es seguro (1 a 128 caracteres ``A-Z a-z 0-9 . _ : -``)
  y, si no, genera uno; lo devuelve siempre en la respuesta.
- Lo fija en el contexto (``application.correlation``) durante toda la petición, así que
  todos los logs de esa petición lo incluyen.
- Registra método, ruta sin query string, código de estado y duración en ms. Nunca registra
  cabeceras ni cuerpos.
- Ante una excepción no controlada responde 500 con el mismo ``X-Request-ID`` y registra la
  traza con nivel ``ERROR``.

Es ASGI puro (no ``BaseHTTPMiddleware``) para que el contexto se propague sin copias extra.
"""

import logging
import re
import time
import uuid

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from orders_inventory.application.correlation import bind_request_id, unbind_request_id

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_HEADER_KEY = REQUEST_ID_HEADER.lower().encode("latin-1")
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")

logger = logging.getLogger("orders_inventory.http")


def incoming_request_id(scope: Scope) -> str | None:
    """Devuelve el ``X-Request-ID`` del cliente solo si cumple el formato seguro."""
    for key, value in scope["headers"]:
        if key.lower() == _REQUEST_ID_HEADER_KEY:
            candidate: str = value.decode("latin-1")
            return candidate if _SAFE_REQUEST_ID.fullmatch(candidate) else None
    return None


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = incoming_request_id(scope) or uuid.uuid4().hex
        request = {"method": scope["method"], "path": scope["path"]}
        token = bind_request_id(request_id)
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = list(message.get("headers", []))
                headers.append((_REQUEST_ID_HEADER_KEY, request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        logger.info("http.request.started", extra=request)
        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception(
                "http.request.completed",
                extra={**request, "status_code": 500, "duration_ms": _elapsed_ms(started)},
            )
            if response_started:
                raise
            error = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
            await error(scope, receive, send_with_request_id)
        else:
            logger.info(
                "http.request.completed",
                extra={**request, "status_code": status_code, "duration_ms": _elapsed_ms(started)},
            )
        finally:
            unbind_request_id(token)


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
