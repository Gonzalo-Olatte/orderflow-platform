"""Middleware ASGI que limita el tamaño del cuerpo de cada petición HTTP.

Sin él, el servidor guarda en memoria el cuerpo completo antes de validarlo: unas pocas peticiones
enormes bastarían para agotarla. Lee el cuerpo hasta ``MAX_BODY_BYTES`` y, si no terminó, responde
413 sin leer el resto; cuenta los bytes recibidos porque ``Content-Length`` puede faltar.

El mayor producto válido ocupa casi 6 MB: 50 atributos de 20 textos de 500 emojis, si el cliente
los escapa (``\\ud83d\\ude00``, como hace ``json.dumps``). El tope lo deja pasar.
"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from audit_catalog.infrastructure.api.errors import ErrorResponse

MAX_BODY_BYTES = 6 * 1024 * 1024


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        pending: list[Message] = []
        size, more = 0, True
        while more:
            message = await receive()
            pending.append(message)
            size += len(message.get("body", b""))
            if size > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            more = message.get("more_body", False)

        async def replay() -> Message:
            return pending.pop(0) if pending else await receive()

        await self.app(scope, replay, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = ErrorResponse(
            error="ContentTooLarge", detail=f"El cuerpo supera {self.max_bytes} bytes"
        )
        # Cierra la conexión: lo que falta del cuerpo no se va a leer.
        response = JSONResponse(body.model_dump(), status_code=413, headers={"Connection": "close"})
        await response(scope, receive, send)
