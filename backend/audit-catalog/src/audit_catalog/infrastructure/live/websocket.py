"""``/ws``: la conexión en vivo de un cliente.

Cada conexión tiene una cola de salida: las respuestas y los eventos se envían de a uno, en el
orden en que se encolaron, y repartir un evento nunca espera a un cliente lento.

Cierres del servidor (además de los normales del cliente):

- ``4408`` (sin heartbeat): el cliente no envió ningún mensaje en ``heartbeat_timeout``
  segundos. El cliente envía ``ping`` cada 15 s; cualquier mensaje cuenta como señal de vida.
- ``4429`` (cliente lento): tiene ``max_pending`` mensajes (eventos o respuestas) sin enviar
  porque no los está leyendo.

Un cliente que se reconecta envía ``resume`` con el último ``event_id`` que recibió y las
suscripciones que tenía: el servidor restaura las que puede, dice cuáles fallaron y le reenvía el
estado de lo que cambió (el último precio y disponible de cada SKU y los eventos de cada orden),
antes de cualquier evento nuevo (todo ocurre sin ceder el bucle de eventos entre medio).

El navegador dice en ``Origin`` qué página abre la conexión: si no es de las permitidas, el servidor
responde 403 sin aceptarla. Un cliente que no es un navegador no envía esa cabecera y sí entra.

Los comandos que cambian datos (crear, pagar, despachar o cancelar órdenes) no pasan por aquí:
siguen por la API REST de orders-inventory con ``Idempotency-Key``.
"""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from audit_catalog.application.live import (
    Channel,
    ChannelKind,
    LiveHub,
    ResumeUnavailableError,
    Subscription,
    SubscriptionKind,
    find_order_channel,
    replay_key,
)
from audit_catalog.application.ports import OrderEventReader, StoreUnavailableError
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.live import protocol
from audit_catalog.infrastructure.live.protocol import (
    Ack,
    ErrorCode,
    Ping,
    ProtocolError,
    Resume,
    Subscribe,
    Unsubscribe,
)

logger = logging.getLogger("audit_catalog.live")

HEARTBEAT_TIMEOUT_CLOSE = 4408
SLOW_CLIENT_CLOSE = 4429
CLOSE_TIMEOUT_SECONDS = 5.0
MAX_LOGGED_ORIGIN = 200


@dataclass(frozen=True, slots=True)
class LiveSettings:
    heartbeat_timeout: float = 90.0
    """Mayor que los 61 s que los navegadores dejan entre dos ``ping`` de una pestaña oculta."""
    max_pending: int = 500
    max_subscriptions: int = 50
    max_message_bytes: int = 12_288
    history: int = 10_000
    """Eventos recientes que guarda la instancia para ``resume``."""
    max_replay: int = 50
    """Tope de mensajes reenviados en un ``resume``, ya compactados. Con más, el panel vuelve a
    leer por REST: una lectura cuesta menos que decenas de avisos. Menor que ``max_pending``, para
    que el reenvío nunca cierre la conexión con 4429."""

    def __post_init__(self) -> None:
        if self.history < 1:
            raise ValueError("history debe ser al menos 1")
        if not 0 <= self.max_replay < self.max_pending:
            raise ValueError("max_replay debe ser de 0 a max_pending - 1")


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
        self._subscriptions: dict[tuple[SubscriptionKind, str | None], Subscription] = {}
        self._outbox: asyncio.Queue[str] = asyncio.Queue()
        self._overflowed = asyncio.Event()

    def deliver(self, channel: Channel, event: AuditEvent) -> None:
        text = self._render(channel, event)
        if text is not None:
            self._enqueue(text)

    def _render(self, channel: Channel, event: AuditEvent) -> str | None:
        """El mensaje del evento en ese canal; ``None`` si no se puede avisar."""
        if channel.kind is not ChannelKind.PRODUCT:
            return protocol.event_message(channel, event)
        try:
            return protocol.cart_message(channel, event)
        except ValidationError:
            # orders-inventory siempre manda esos datos: un evento sin ellos no se puede avisar.
            logger.warning(
                "live.cart.event_ignored",
                extra={**self._fields(), "event_id": str(event.event_id)},
            )
            return None

    def _channels(self) -> set[Channel]:
        return {
            channel
            for subscription in self._subscriptions.values()
            for channel in subscription.channels()
        }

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
            self._hub.drop(self, self._channels())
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
        return {
            "connection_id": self.connection_id,
            "subscriptions": len(self._subscriptions),
            "last_ack": None if self.last_ack is None else str(self.last_ack),
        }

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
                await self._subscribe(message)
            case Unsubscribe():
                subscription = message.to_subscription()
                removed = self._subscriptions.pop(subscription.key, None)
                if removed is not None:
                    self._hub.drop(self, removed.channels())
                self._reply(protocol.unsubscribed(subscription, message.id))
            case Resume():
                await self._resume(message)
            case Ack():
                self.last_ack = message.event_id
            case Ping():  # pragma: no branch (la unión de mensajes es cerrada)
                self._reply(protocol.pong(message.id))

    async def _subscribe(self, message: Subscribe) -> None:
        subscription = message.to_subscription()
        current = self._subscriptions.get(subscription.key)
        if current is None:
            self._check_room(len(self._subscriptions) + 1, message.id)
            if subscription.kind is SubscriptionKind.ORDER:
                await self._check_order(subscription, message.id)
        # Recién aquí, sin ceder el bucle hasta encolar la respuesta: lo que sigue es atómico.
        previous = current.channels() if current is not None else frozenset()
        wanted = subscription.channels()
        self._hub.drop(self, previous - wanted)
        for channel in wanted - previous:
            self._hub.subscribe(self, channel)
        self._subscriptions[subscription.key] = subscription
        self._reply(protocol.subscribed(subscription, message.id))

    async def _resume(self, message: Resume) -> None:
        if self._subscriptions:
            raise ProtocolError(
                ErrorCode.RESUME_NOT_ALLOWED,
                "resume va antes de cualquier suscripción de la conexión",
                message.id,
            )
        requested = [request.to_subscription() for request in message.subscriptions]
        self._check_room(len(requested), message.id)
        restored, failed = await self._restorable(requested, message.id)
        # Sin ceder el bucle desde aquí: ningún evento puede llegar entre el cálculo de lo
        # perdido y la suscripción, así que nada se pierde ni se repite.
        channels = frozenset(
            channel for subscription in restored for channel in subscription.channels()
        )
        try:
            replay = self._compacted(
                self._hub.missed(message.event_id, channels, received_on=message.received_on()),
                self._settings.max_replay,
            )
            if len(replay) > self._settings.max_replay:
                raise ResumeUnavailableError(
                    f"Cambiaron más de {self._settings.max_replay} cosas: conviene leer por REST"
                )
            complete = True
        except ResumeUnavailableError as reason:
            replay, complete = [], False
            logger.info("live.resume.incomplete", extra={**self._fields(), "reason": str(reason)})
        for subscription in restored:
            self._subscriptions[subscription.key] = subscription
        for channel in channels:
            self._hub.subscribe(self, channel)
        self._reply(protocol.resumed(restored, failed, complete, len(replay), message.id))
        for text in replay:
            self._enqueue(text)
        logger.info(
            "live.connection.resumed",
            extra={
                **self._fields(),
                "complete": complete,
                "replayed": len(replay),
                "failed": len(failed),
            },
        )

    async def _restorable(
        self, requested: list[Subscription], request_id: str | None
    ) -> tuple[list[Subscription], list[tuple[Subscription, ProtocolError]]]:
        """Las suscripciones que se pueden restaurar y las órdenes que no, con su error.

        Con MongoDB caído, las órdenes que siguen fallan sin consultarlo: cada consulta espera
        hasta su tope y, en serie, atrasarían ``resumed`` y el ``pong`` que espera el panel.
        """
        restored: list[Subscription] = []
        failed: list[tuple[Subscription, ProtocolError]] = []
        store_down: ProtocolError | None = None
        for subscription in requested:
            if subscription.kind is SubscriptionKind.ORDER:
                if store_down is not None:
                    failed.append((subscription, store_down))
                    continue
                try:
                    await self._check_order(subscription, request_id)
                except ProtocolError as problem:
                    failed.append((subscription, problem))
                    if problem.code is ErrorCode.STORE_UNAVAILABLE:
                        store_down = problem
                    continue
            restored.append(subscription)
        return restored, failed

    def _compacted(self, missed: list[tuple[Channel, AuditEvent]], limit: int) -> list[str]:
        """Los mensajes a reenviar: de cada SKU, solo el último de cada tipo que se pueda avisar;
        de cada orden, todos sus eventos. En el orden en que se publicaron.

        Deja de armar mensajes al pasar ``limit``: con más, no se reenvía nada.
        """
        kept: list[str] = []
        superseded: set[tuple[Channel, str, str]] = set()
        for channel, event in reversed(missed):
            key = replay_key(channel, event)
            if key is not None and key in superseded:
                continue
            text = self._render(channel, event)
            if text is None:
                continue
            if key is not None:
                superseded.add(key)
            kept.append(text)
            if len(kept) > limit:
                break
        kept.reverse()
        return kept

    def _check_room(self, wanted: int, request_id: str | None) -> None:
        if wanted > self._settings.max_subscriptions:
            raise ProtocolError(
                ErrorCode.TOO_MANY_SUBSCRIPTIONS,
                f"Máximo {self._settings.max_subscriptions} suscripciones por conexión",
                request_id,
            )

    async def _check_order(self, subscription: Subscription, request_id: str | None) -> None:
        """Que la auditoría conozca la orden; si no, ``order_not_found`` o ``store_unavailable``."""
        assert subscription.order_id is not None
        try:
            # En un hilo: el driver de MongoDB es síncrono.
            await asyncio.to_thread(find_order_channel, self._reader, subscription.order_id)
        except OrderTimelineNotFoundError as error:
            raise ProtocolError(
                ErrorCode.ORDER_NOT_FOUND,
                "La auditoría no tiene eventos de esa orden: no existe o aún no llegan",
                request_id,
            ) from error
        except StoreUnavailableError as error:
            logger.warning("live.store.unavailable", extra={**self._fields(), "error": str(error)})
            raise ProtocolError(
                ErrorCode.STORE_UNAVAILABLE,
                "La auditoría no está disponible; reintentar",
                request_id,
            ) from error


def register_live(
    app: FastAPI,
    hub: LiveHub,
    reader: OrderEventReader,
    settings: LiveSettings,
    origins: frozenset[str],
) -> None:
    router = APIRouter()

    @router.websocket("/ws")
    async def live(websocket: WebSocket) -> None:
        foreign = [each for each in websocket.headers.getlist("origin") if each not in origins]
        if foreign:
            logger.warning(
                "live.connection.rejected", extra={"origin": foreign[0][:MAX_LOGGED_ORIGIN]}
            )
            await websocket.close()  # antes de accept(): el cliente recibe un 403
            return
        await LiveConnection(websocket, hub, reader, settings).serve()

    app.include_router(router)
