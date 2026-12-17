"""``/ws``: la conexión en vivo de un cliente.

Cada conexión tiene una cola de salida: las respuestas y los eventos se envían de a uno, en el
orden en que se encolaron, y repartir un evento nunca espera a un cliente lento.

Cierres del servidor (además de los normales del cliente):

- ``4408`` (sin heartbeat): el cliente no envió ningún mensaje en ``heartbeat_timeout``
  segundos. El cliente envía ``ping`` cada 15 s; cualquier mensaje cuenta como señal de vida.
- ``4429`` (cliente lento): tiene ``max_pending`` mensajes (eventos o respuestas) sin enviar
  porque no los está leyendo.

Los comandos que cambian datos (crear, pagar, despachar o cancelar órdenes) no pasan por aquí:
siguen por la API REST de orders-inventory con ``Idempotency-Key``.
"""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect

from audit_catalog.application.live import Channel, ChannelKind, LiveHub, find_order_channel
from audit_catalog.application.ports import OrderEventReader, StoreUnavailableError
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.live import protocol
from audit_catalog.infrastructure.live.protocol import (
    Ack,
    ErrorCode,
    Ping,
    ProtocolError,
    Subscribe,
    Unsubscribe,
)

logger = logging.getLogger("audit_catalog.live")

HEARTBEAT_TIMEOUT_CLOSE = 4408
SLOW_CLIENT_CLOSE = 4429
CLOSE_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class LiveSettings:
    heartbeat_timeout: float = 45.0
    max_pending: int = 500
    max_subscriptions: int = 50
    max_message_bytes: int = 4096


@dataclass(frozen=True, slots=True)
class _Closed:
    """El servidor decidió cerrar la conexión con ``code``."""

    code: int
    reason: str


class LiveConnection:
    """Un cliente conectado: es el ``Subscriber`` que ve ``LiveHub``.

    Todo lo que se le envía (eventos y respuestas) pasa por ``_outbox``. Si acumula
    ``max_pending`` mensajes, el cliente no está leyendo: se lo cierra sin esperar a que la cola se
    vacíe, porque con el buffer TCP lleno el envío en curso no termina nunca.
    """

    def __init__(
        self,
        websocket: WebSocket,
        hub: LiveHub,
        reader: OrderEventReader,
        settings: LiveSettings,
    ) -> None:
        self.connection_id = uuid.uuid4().hex[:12]
        self.last_ack: uuid.UUID | None = None
        self._websocket = websocket
        self._hub = hub
        self._reader = reader
        self._settings = settings
        self._channels: set[Channel] = set()
        self._outbox: asyncio.Queue[str] = asyncio.Queue()
        self._overflowed = asyncio.Event()

    def deliver(self, channel: Channel, event: AuditEvent) -> None:
        self._enqueue(protocol.event_message(channel, event))

    def _enqueue(self, text: str) -> None:
        if self._overflowed.is_set():
            return
        if self._outbox.qsize() >= self._settings.max_pending:
            self._overflowed.set()
            return
        self._outbox.put_nowait(text)

    async def serve(self) -> None:
        """Atiende la conexión hasta que el cliente o el servidor la cierran."""
        await self._websocket.accept()
        logger.info("live.connection.opened", extra=self._fields())
        tasks = [
            asyncio.create_task(self._receive()),
            asyncio.create_task(self._send()),
            asyncio.create_task(self._overflow()),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            closed = next(iter(done)).result()
        finally:
            # Primero lo que no espera: si al servidor lo están apagando, lo que sigue a un
            # await puede no ejecutarse.
            self._hub.drop(self, self._channels)
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks)
        if closed is None:
            logger.info("live.connection.closed", extra=self._fields())
            return
        logger.warning(
            "live.connection.closed_by_server",
            extra={**self._fields(), "close_code": closed.code, "reason": closed.reason},
        )
        # Un cliente que no lee puede no aceptar ni el frame de cierre: no se lo espera más de
        # CLOSE_TIMEOUT_SECONDS. Al volver, el servidor corta la conexión igual.
        with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect, TimeoutError):
            async with asyncio.timeout(CLOSE_TIMEOUT_SECONDS):
                await self._websocket.close(closed.code, closed.reason)

    async def _overflow(self) -> _Closed:
        await self._overflowed.wait()
        return _Closed(SLOW_CLIENT_CLOSE, "Cliente lento")

    def _fields(self) -> dict[str, object]:
        return {"connection_id": self.connection_id, "subscriptions": len(self._channels)}

    async def _send(self) -> None:
        while True:
            text = await self._outbox.get()
            try:
                await self._websocket.send_text(text)
            except (WebSocketDisconnect, OSError, RuntimeError):
                # El cliente se fue mientras se le escribía: lo mismo que desconectarse.
                return None

    async def _receive(self) -> _Closed | None:
        """Lee mensajes hasta que el cliente se desconecta o se calla demasiado tiempo."""
        while True:
            try:
                async with asyncio.timeout(self._settings.heartbeat_timeout):
                    message = await self._websocket.receive()
            except TimeoutError:
                return _Closed(HEARTBEAT_TIMEOUT_CLOSE, "Sin heartbeat")
            if message["type"] == "websocket.disconnect":
                return None
            try:
                await self._answer(message.get("text"))
            except ProtocolError as problem:
                logger.info(
                    "live.message.rejected", extra={**self._fields(), "code": problem.code.value}
                )
                self._reply(protocol.error(problem))

    def _reply(self, text: str) -> None:
        self._enqueue(text)

    async def _answer(self, text: str | None) -> None:
        if text is None:
            raise ProtocolError(ErrorCode.INVALID_MESSAGE, "Solo se aceptan mensajes de texto")
        if len(text.encode()) > self._settings.max_message_bytes:
            raise ProtocolError(
                ErrorCode.MESSAGE_TOO_LARGE,
                f"El mensaje supera {self._settings.max_message_bytes} bytes",
            )
        message = protocol.parse_client_message(text)
        match message:
            case Subscribe():
                channel = await self._channel_to_follow(message)
                self._channels.add(channel)
                self._hub.subscribe(self, channel)
                self._reply(protocol.subscribed(channel, message.id))
            case Unsubscribe():
                channel = message.to_channel()
                self._channels.discard(channel)
                self._hub.unsubscribe(self, channel)
                self._reply(protocol.unsubscribed(channel, message.id))
            case Ack():
                self.last_ack = message.event_id
            case Ping():  # pragma: no branch (la unión de mensajes es cerrada)
                self._reply(protocol.pong(message.id))

    async def _channel_to_follow(self, message: Subscribe) -> Channel:
        requested = message.to_channel()
        if requested not in self._channels and len(self._channels) >= (
            self._settings.max_subscriptions
        ):
            raise ProtocolError(
                ErrorCode.TOO_MANY_SUBSCRIPTIONS,
                f"Máximo {self._settings.max_subscriptions} suscripciones por conexión",
                message.id,
            )
        if requested.kind is ChannelKind.STOCK or requested in self._channels:
            return requested
        assert message.order_id is not None
        try:
            # En un hilo: el driver de MongoDB es síncrono.
            return await asyncio.to_thread(find_order_channel, self._reader, message.order_id)
        except OrderTimelineNotFoundError as error:
            raise ProtocolError(
                ErrorCode.ORDER_NOT_FOUND,
                "La auditoría no tiene eventos de esa orden: no existe o aún no llegan",
                message.id,
            ) from error
        except StoreUnavailableError as error:
            logger.warning("live.store.unavailable", extra={**self._fields(), "error": str(error)})
            raise ProtocolError(
                ErrorCode.STORE_UNAVAILABLE,
                "La auditoría no está disponible; reintentar",
                message.id,
            ) from error


def register_live(
    app: FastAPI, hub: LiveHub, reader: OrderEventReader, settings: LiveSettings
) -> None:
    router = APIRouter()

    @router.websocket("/ws")
    async def live(websocket: WebSocket) -> None:
        await LiveConnection(websocket, hub, reader, settings).serve()

    app.include_router(router)
