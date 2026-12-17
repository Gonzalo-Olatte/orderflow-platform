"""Actualizaciones en vivo: a qué canal pertenece cada evento y quién lo recibe.

Hay dos clases de canal: el de una orden (sus eventos de ``ORDER_EVENTS``) y el de stock (los
``StockAdjusted`` de todos los productos). ``LiveHub`` guarda las suscripciones de las conexiones
de una instancia y reparte cada evento entre los suscriptores de su canal. Todo ocurre en el mismo
bucle de eventos, así que no necesita bloqueos.

La reanudación tras una desconexión y el reparto entre varias instancias son de la 3.9: un
suscriptor solo recibe los eventos que llegan mientras está suscrito.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, Self

from audit_catalog.application.ports import OrderEventReader
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import AuditEvent, canonical_order_id

STOCK_EVENTS = frozenset({"StockAdjusted"})


class ChannelKind(StrEnum):
    ORDER = "order"
    STOCK = "stock"


@dataclass(frozen=True, slots=True)
class Channel:
    """``order_id`` va solo en el canal de una orden, ya en su forma canónica."""

    kind: ChannelKind
    order_id: str | None = None

    @classmethod
    def of_order(cls, order_id: str) -> Self:
        return cls(ChannelKind.ORDER, canonical_order_id(order_id))


STOCK = Channel(ChannelKind.STOCK)


def channel_of(event: AuditEvent) -> Channel | None:
    """El canal al que va el evento, o ``None`` si ninguno lo reparte (p. ej. un cambio de precio,
    que llegará a los carritos por SKU en la 3.9)."""
    if event.order_id is not None:
        return Channel.of_order(event.order_id)
    if event.event_type in STOCK_EVENTS:
        return STOCK
    return None


@logged_use_case("find_order_channel")
def find_order_channel(reader: OrderEventReader, order_id: str) -> Channel:
    """El canal de una orden que la auditoría conoce.

    Lanza ``OrderTimelineNotFoundError`` si no tiene eventos registrados (la auditoría no distingue
    una orden inexistente de una cuyos eventos todavía no llegan) y ``StoreUnavailableError`` si el
    almacén no responde.
    """
    order_id = canonical_order_id(order_id)
    if not reader.events_of_order(order_id):
        raise OrderTimelineNotFoundError(f"No hay eventos registrados de la orden {order_id!r}")
    return Channel(ChannelKind.ORDER, order_id)


class Subscriber(Protocol):
    def deliver(self, channel: Channel, event: AuditEvent) -> None:
        """Recibe un evento de un canal al que está suscrito. No debe bloquear."""
        ...


class LiveHub:
    """Suscripciones de los clientes conectados a esta instancia."""

    def __init__(self) -> None:
        self._subscribers: dict[Channel, set[Subscriber]] = {}

    def subscribe(self, subscriber: Subscriber, channel: Channel) -> None:
        self._subscribers.setdefault(channel, set()).add(subscriber)

    def unsubscribe(self, subscriber: Subscriber, channel: Channel) -> None:
        subscribers = self._subscribers.get(channel)
        if subscribers is None:
            return
        subscribers.discard(subscriber)
        if not subscribers:
            del self._subscribers[channel]

    def drop(self, subscriber: Subscriber, channels: Iterable[Channel]) -> None:
        """Quita las suscripciones (``channels``) de un cliente que se desconectó."""
        for channel in list(channels):
            self.unsubscribe(subscriber, channel)

    def channels(self) -> int:
        """Cuántos canales tienen al menos un suscriptor."""
        return len(self._subscribers)

    def publish(self, event: AuditEvent) -> int:
        """Entrega el evento a los suscriptores de su canal; devuelve a cuántos."""
        channel = channel_of(event)
        subscribers = self._subscribers.get(channel) if channel is not None else None
        if channel is None or not subscribers:
            return 0
        # Copia: un suscriptor puede desuscribirse mientras se reparte.
        recipients = list(subscribers)
        for subscriber in recipients:
            subscriber.deliver(channel, event)
        return len(recipients)
