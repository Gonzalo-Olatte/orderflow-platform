"""Protocolo de mensajes JSON de ``/ws`` (documentado en ``docs/live-protocol.md``).

Cada mensaje es un objeto JSON en un frame de texto con un campo ``type``.

Cliente → servidor: ``subscribe`` y ``unsubscribe`` (``channel`` ``order`` con ``order_id``,
``stock``, o ``cart`` con los ``skus`` del carrito), ``resume`` (el último ``event_id`` recibido y
las suscripciones a restaurar), ``ack`` (``event_id`` del último evento procesado) y ``ping``.
Servidor → cliente: ``subscribed``, ``unsubscribed``, ``resumed``, ``event``, ``price_changed`` y
``stock_changed`` (canal ``cart``), ``error`` (con ``code``) y ``pong``. ``id`` es opcional en los
mensajes del cliente: la respuesta lo repite, para que el cliente sepa a qué pedido responde.

Un mensaje inválido recibe un ``error`` y la conexión sigue abierta. El detalle del error nombra
el campo, pero nunca repite el valor recibido.
"""

import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import ErrorDetails

from audit_catalog.application.live import Channel, ChannelKind, Subscription, SubscriptionKind
from audit_catalog.domain.catalog import Sku
from audit_catalog.domain.errors import DomainError
from audit_catalog.domain.events import AuditEvent

MAX_ID_LENGTH = 64
MAX_ORDER_ID_LENGTH = 64
MAX_SKU_LENGTH = 64
MAX_CART_SKUS = 150
"""Los productos distintos que admite un carrito en orders-inventory."""
MAX_RESUME_SUBSCRIPTIONS = 50
_CHANNEL_KIND = {
    SubscriptionKind.ORDER: ChannelKind.ORDER,
    SubscriptionKind.STOCK: ChannelKind.STOCK,
    SubscriptionKind.CART: ChannelKind.PRODUCT,
}
"""Por qué clase de canal llega lo que pide cada suscripción."""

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
    RESUME_NOT_ALLOWED = "resume_not_allowed"


class _ClientMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: RequestId = None


class SubscriptionRequest(BaseModel):
    """Una suscripción pedida: en ``subscribe`` y en cada elemento de ``resume``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    channel: SubscriptionKind
    order_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ORDER_ID_LENGTH,
        description="Obligatorio en el canal order; no va en los demás",
    )
    skus: tuple[Annotated[str, Field(max_length=MAX_SKU_LENGTH)], ...] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_CART_SKUS,
        description="Los SKU del carrito: obligatorio en el canal cart; no va en los demás",
    )

    @field_validator("skus")
    @classmethod
    def _valid_skus(cls, skus: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if skus is None:
            return None
        try:
            return tuple(Sku(sku).value for sku in skus)
        except DomainError:
            raise ValueError(
                "cada SKU debe tener de 3 a 32 caracteres: letras, dígitos o guiones"
            ) from None

    @model_validator(mode="after")
    def _fields_match_channel(self) -> Self:
        if (self.channel is SubscriptionKind.ORDER) != (self.order_id is not None):
            raise ValueError("order_id va solo, y siempre, con channel order")
        if (self.channel is SubscriptionKind.CART) != (self.skus is not None):
            raise ValueError("skus va solo, y siempre, con channel cart")
        return self

    def to_subscription(self) -> Subscription:
        """La suscripción pedida, con la orden y los SKU ya en su forma canónica."""
        match self.channel:
            case SubscriptionKind.ORDER:
                assert self.order_id is not None
                return Subscription.order(self.order_id)
            case SubscriptionKind.STOCK:
                return Subscription.stock()
            case SubscriptionKind.CART:  # pragma: no branch (la enumeración es cerrada)
                assert self.skus is not None
                return Subscription.cart(self.skus)


class Subscribe(_ClientMessage, SubscriptionRequest):
    type: Literal["subscribe"]


class Unsubscribe(_ClientMessage):
    type: Literal["unsubscribe"]
    channel: SubscriptionKind
    order_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ORDER_ID_LENGTH,
        description="Obligatorio en el canal order; no va en los demás",
    )

    @model_validator(mode="after")
    def _order_id_matches_channel(self) -> Self:
        if (self.channel is SubscriptionKind.ORDER) != (self.order_id is not None):
            raise ValueError("order_id va solo, y siempre, con channel order")
        return self

    def to_subscription(self) -> Subscription:
        """La suscripción a quitar; en el carrito, sin SKU (se quita entera)."""
        if self.order_id is not None:
            return Subscription.order(self.order_id)
        return Subscription(self.channel)


class Resume(_ClientMessage):
    type: Literal["resume"]
    event_id: uuid.UUID = Field(description="El último evento que el cliente recibió")
    subscriptions: tuple[SubscriptionRequest, ...] = Field(
        min_length=1,
        max_length=MAX_RESUME_SUBSCRIPTIONS,
        description="Las suscripciones que tenía el cliente, a restaurar",
    )
    channel: SubscriptionKind | None = Field(
        default=None,
        description=(
            "El canal por el que llegó event_id; un StockAdjusted llega por stock y luego por "
            "cart, y con él se reenvía también la entrega que siguió en el mismo evento"
        ),
    )

    def received_on(self) -> ChannelKind | None:
        """La clase de canal por la que el cliente recibió ``event_id``."""
        if self.channel is None:
            return None
        return _CHANNEL_KIND[self.channel]

    @model_validator(mode="after")
    def _no_repeated_subscriptions(self) -> Self:
        keys = [request.to_subscription().key for request in self.subscriptions]
        if len(set(keys)) != len(keys):
            raise ValueError("subscriptions: hay una suscripción repetida")
        return self


class Ack(_ClientMessage):
    type: Literal["ack"]
    event_id: uuid.UUID = Field(description="El último evento que el cliente procesó")


class Ping(_ClientMessage):
    type: Literal["ping"]


ClientMessage = Annotated[
    Subscribe | Unsubscribe | Resume | Ack | Ping, Field(discriminator="type")
]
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


class SubscriptionReply(BaseModel):
    channel: SubscriptionKind
    order_id: str | None
    skus: list[str] | None = Field(
        default=None, description="Solo al suscribirse al canal cart, ordenados"
    )

    @classmethod
    def of(cls, subscription: Subscription) -> Self:
        skus = sorted(subscription.skus) if subscription.skus else None
        return cls(channel=subscription.kind, order_id=subscription.order_id, skus=skus)

    def fields(self) -> dict[str, Any]:
        """``skus`` aparece solo en el carrito."""
        fields = self.model_dump(mode="json")
        if fields["skus"] is None:
            del fields["skus"]
        return fields


class _ChannelReply(_ServerMessage):
    message_type: ClassVar[str]
    subscription: SubscriptionReply
    id: str | None

    def to_json(self) -> str:
        return json.dumps(
            {"type": self.message_type, **self.subscription.fields(), "id": self.id},
            ensure_ascii=False,
            separators=(",", ":"),
        )


class Subscribed(_ChannelReply):
    message_type = "subscribed"


class Unsubscribed(_ChannelReply):
    message_type = "unsubscribed"


class Resumed(_ServerMessage):
    type: Literal["resumed"] = "resumed"
    complete: bool = Field(
        description="false: la instancia no sabe qué se perdió; el cliente vuelve a leer por REST"
    )
    replayed: int = Field(
        description="Cuántos mensajes siguen a este: el estado de lo que cambió, ya compactado"
    )
    subscriptions: list[dict[str, Any]] = Field(description="Las que quedaron activas")
    failed: list[dict[str, Any]] = Field(
        description="Las órdenes que no se pudieron restaurar, con code y detail; reintentar con "
        "subscribe"
    )
    id: str | None


class EventMessage(_ServerMessage):
    type: Literal["event"] = "event"
    channel: ChannelKind
    order_id: str | None
    event: LiveEvent
    seconds_left: int | None = Field(
        description="En OrderCreated, los segundos que quedan para pagar, calculados al enviar el "
        "mensaje (nunca negativos); null en los demás. El panel cuenta hacia atrás desde aquí "
        "con un reloj monótono"
    )


class _CartMessage(_ServerMessage):
    """Aviso del carrito: los datos de un evento de un producto, más su ``event_id`` para
    reanudar."""

    sku: str
    event_id: str
    position: int | None
    occurred_at: datetime


class PriceChanged(_CartMessage):
    type: Literal["price_changed"] = "price_changed"
    old_price: StrictStr
    old_currency: StrictStr
    new_price: StrictStr
    new_currency: StrictStr


class StockChanged(_CartMessage):
    type: Literal["stock_changed"] = "stock_changed"
    available: StrictInt = Field(description="Unidades disponibles para nuevas órdenes")


class ErrorMessage(_ServerMessage):
    type: Literal["error"] = "error"
    code: ErrorCode
    detail: str
    id: str | None


class Pong(_ServerMessage):
    type: Literal["pong"] = "pong"
    id: str | None
    server_time: datetime = Field(
        description="Hora del servidor, para corregir el reloj del navegador en las cuentas "
        "regresivas"
    )


def subscribed(subscription: Subscription, request_id: str | None) -> str:
    return Subscribed(subscription=SubscriptionReply.of(subscription), id=request_id).to_json()


def unsubscribed(subscription: Subscription, request_id: str | None) -> str:
    return Unsubscribed(subscription=SubscriptionReply.of(subscription), id=request_id).to_json()


def resumed(
    subscriptions: list[Subscription],
    failed: list[tuple[Subscription, ProtocolError]],
    complete: bool,
    replayed: int,
    request_id: str | None,
) -> str:
    return Resumed(
        complete=complete,
        replayed=replayed,
        subscriptions=[
            SubscriptionReply.of(subscription).fields() for subscription in subscriptions
        ],
        failed=[
            {
                **SubscriptionReply.of(subscription).fields(),
                "code": problem.code.value,
                "detail": problem.detail,
            }
            for subscription, problem in failed
        ],
        id=request_id,
    ).to_json()


def pong(request_id: str | None, now: datetime | None = None) -> str:
    return Pong(id=request_id, server_time=now or datetime.now(UTC)).to_json()


def error(problem: ProtocolError) -> str:
    return ErrorMessage(code=problem.code, detail=problem.detail, id=problem.request_id).to_json()


def seconds_left(event: AuditEvent, now: datetime | None = None) -> int | None:
    """Lo que falta del plazo de pago de un ``OrderCreated``; ``None`` en otros eventos o si su
    ``pay_until`` no es un instante con zona horaria."""
    if event.event_type != "OrderCreated":
        return None
    raw = event.payload.get("pay_until")
    try:
        pay_until = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    if pay_until is None or pay_until.utcoffset() is None:
        return None
    remaining = (pay_until - (now or datetime.now(UTC))).total_seconds()
    return max(0, int(remaining))


def event_message(channel: Channel, event: AuditEvent, now: datetime | None = None) -> str:
    return EventMessage(
        seconds_left=seconds_left(event, now),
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


def cart_message(channel: Channel, event: AuditEvent) -> str:
    """``price_changed`` o ``stock_changed`` de un SKU del carrito.

    ``ValidationError`` si al ``payload`` le falta un dato del aviso o tiene otro tipo.
    """
    assert channel.sku is not None
    common: dict[str, Any] = {
        "sku": channel.sku,
        "event_id": str(event.event_id),
        "position": event.position,
        "occurred_at": event.occurred_at,
    }
    payload = event.payload
    if event.event_type == "ProductPriceChanged":
        return PriceChanged.model_validate(
            {
                **common,
                "old_price": payload.get("old_price"),
                "old_currency": payload.get("old_currency"),
                "new_price": payload.get("new_price"),
                "new_currency": payload.get("new_currency"),
            }
        ).to_json()
    return StockChanged.model_validate({**common, "available": payload.get("available")}).to_json()
