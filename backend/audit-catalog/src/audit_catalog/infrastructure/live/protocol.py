"""Protocolo de mensajes JSON de ``/ws`` (documentado en ``docs/live-protocol.md``).

Cada mensaje es un objeto JSON en un frame de texto con un campo ``type``.

Cliente → servidor: ``subscribe`` y ``unsubscribe`` (``channel`` ``order`` con ``order_id``, o
``stock``), ``ack`` (``event_id`` del último evento procesado) y ``ping``.
Servidor → cliente: ``subscribed``, ``unsubscribed``, ``event``, ``error`` (con ``code``) y
``pong``. ``id`` es opcional en los mensajes del cliente: la respuesta lo repite, para que el
cliente sepa a qué pedido responde.

Un mensaje inválido recibe un ``error`` y la conexión sigue abierta. El detalle del error nombra
el campo, pero nunca repite el valor recibido.
"""

import json
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator
from pydantic_core import ErrorDetails

from audit_catalog.application.live import Channel, ChannelKind
from audit_catalog.domain.events import AuditEvent

MAX_ID_LENGTH = 64
MAX_ORDER_ID_LENGTH = 64

RequestId = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=MAX_ID_LENGTH,
        description="Lo elige el cliente; la respuesta lo repite",
    ),
]


class ErrorCode(StrEnum):
    INVALID_MESSAGE = "invalid_message"
    MESSAGE_TOO_LARGE = "message_too_large"
    ORDER_NOT_FOUND = "order_not_found"
    STORE_UNAVAILABLE = "store_unavailable"
    TOO_MANY_SUBSCRIPTIONS = "too_many_subscriptions"


class _ClientMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: RequestId = None


class _ChannelRequest(_ClientMessage):
    channel: ChannelKind
    order_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ORDER_ID_LENGTH,
        description="Obligatorio en el canal order; no va en el canal stock",
    )

    @model_validator(mode="after")
    def _order_id_matches_channel(self) -> Self:
        if (self.channel is ChannelKind.ORDER) != (self.order_id is not None):
            raise ValueError("order_id va solo, y siempre, con channel order")
        return self

    def to_channel(self) -> Channel:
        """El canal pedido; el de una orden con su identificador ya canónico."""
        if self.order_id is None:
            return Channel(ChannelKind.STOCK)
        return Channel.of_order(self.order_id)


class Subscribe(_ChannelRequest):
    type: Literal["subscribe"]


class Unsubscribe(_ChannelRequest):
    type: Literal["unsubscribe"]


class Ack(_ClientMessage):
    type: Literal["ack"]
    event_id: uuid.UUID = Field(description="El último evento que el cliente procesó")


class Ping(_ClientMessage):
    type: Literal["ping"]


ClientMessage = Annotated[Subscribe | Unsubscribe | Ack | Ping, Field(discriminator="type")]
_client_message: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


class ProtocolError(Exception):
    """El mensaje del cliente no cumple el protocolo."""

    def __init__(self, code: ErrorCode, detail: str, request_id: str | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.request_id = request_id


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} no es JSON válido")


def _request_id(raw: object) -> str | None:
    """El ``id`` de un mensaje que no se pudo validar, si al menos ese campo es válido."""
    if not isinstance(raw, dict):
        return None
    value = raw.get("id")
    if isinstance(value, str) and 0 < len(value) <= MAX_ID_LENGTH:
        return value
    return None


# Mensajes propios para los errores cuyo texto de pydantic repetiría el valor recibido.
_MESSAGES = {
    "union_tag_invalid": "type: tipo de mensaje desconocido",
    "union_tag_not_found": "type: falta el tipo del mensaje",
    "model_attributes_type": "mensaje: debe ser un objeto JSON",
}


def _describe(problem: ErrorDetails) -> str:
    if problem["type"] in _MESSAGES:
        return _MESSAGES[problem["type"]]
    # El primer elemento de loc es el tipo de mensaje que pydantic intentó validar.
    field = ".".join(str(part) for part in problem["loc"][1:]) or "mensaje"
    if problem["type"] == "uuid_parsing":
        return f"{field}: debe ser un UUID"
    return f"{field}: {problem['msg'].removeprefix('Value error, ')}"


def parse_client_message(text: str) -> ClientMessage:
    """Lee un mensaje del cliente o lanza ``ProtocolError`` con ``invalid_message``."""
    try:
        raw = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as error:
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, "El mensaje no es JSON válido") from error
    try:
        return _client_message.validate_python(raw)
    except ValidationError as error:
        detail = "; ".join(
            _describe(problem) for problem in error.errors(include_input=False, include_url=False)
        )
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, detail, _request_id(raw)) from error


class LiveEvent(BaseModel):
    event_id: str
    event_type: str = Field(examples=["OrderPaid"])
    event_version: int
    aggregate_id: str = Field(description="La orden, o el SKU en StockAdjusted")
    position: int | None = Field(description="Orden de publicación en orders-inventory")
    occurred_at: datetime
    correlation_id: str | None
    payload: dict[str, Any]


class _ServerMessage(BaseModel):
    def to_json(self) -> str:
        """JSON compacto con ``type`` primero, para que se lea fácil en las herramientas."""
        fields = self.model_dump(mode="json")
        return json.dumps(
            {"type": fields.pop("type"), **fields}, ensure_ascii=False, separators=(",", ":")
        )


class _ChannelReply(_ServerMessage):
    channel: ChannelKind
    order_id: str | None
    id: str | None


class Subscribed(_ChannelReply):
    type: Literal["subscribed"] = "subscribed"


class Unsubscribed(_ChannelReply):
    type: Literal["unsubscribed"] = "unsubscribed"


class EventMessage(_ServerMessage):
    type: Literal["event"] = "event"
    channel: ChannelKind
    order_id: str | None
    event: LiveEvent


class ErrorMessage(_ServerMessage):
    type: Literal["error"] = "error"
    code: ErrorCode
    detail: str
    id: str | None


class Pong(_ServerMessage):
    type: Literal["pong"] = "pong"
    id: str | None


def subscribed(channel: Channel, request_id: str | None) -> str:
    return Subscribed(channel=channel.kind, order_id=channel.order_id, id=request_id).to_json()


def unsubscribed(channel: Channel, request_id: str | None) -> str:
    return Unsubscribed(channel=channel.kind, order_id=channel.order_id, id=request_id).to_json()


def pong(request_id: str | None) -> str:
    return Pong(id=request_id).to_json()


def error(problem: ProtocolError) -> str:
    return ErrorMessage(code=problem.code, detail=problem.detail, id=problem.request_id).to_json()


def event_message(channel: Channel, event: AuditEvent) -> str:
    return EventMessage(
        channel=channel.kind,
        order_id=channel.order_id,
        event=LiveEvent(
            event_id=str(event.event_id),
            event_type=event.event_type,
            event_version=event.event_version,
            aggregate_id=event.aggregate_id,
            position=event.position,
            occurred_at=event.occurred_at,
            correlation_id=event.correlation_id,
            payload=dict(event.payload),
        ),
    ).to_json()
