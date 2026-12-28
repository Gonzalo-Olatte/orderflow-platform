"""Actualizaciones en vivo: a qué canales pertenece cada evento, quién lo recibe y qué se perdió.

Hay tres clases de canal: el de una orden (sus eventos de ``ORDER_EVENTS``), el de stock (los
``STOCK_EVENTS`` de todos los productos) y el de un producto (sus ``STOCK_EVENTS`` y su
``ProductPriceChanged``). Un cliente sigue los productos de su carrito con una sola suscripción,
``Subscription.cart``, que abarca un canal por SKU.

``LiveHub`` guarda las suscripciones de las conexiones de una instancia, reparte cada evento entre
los suscriptores de sus canales y recuerda los últimos en ``RecentEvents``: con ellos un cliente
que se reconecta recupera lo que se perdió (``LiveHub.missed``). Todo ocurre en el mismo bucle de
eventos, así que no necesita bloqueos.

Los avisos de un producto (precio y stock) nunca retroceden respecto del último que repartió esta
instancia: si llega uno con una ``position`` menor que la del último de esa clase (``notice_kind``)
y SKU, se descarta (3.8.1). Los eventos de stock son una sola clase: un ajuste viejo no puede
pisar el disponible que dejó una reserva posterior. Pasa cuando MongoDB se cae y los reintentos
del consumidor guardan, y anuncian, en otro orden. Por SKU la ``position`` sí sigue el orden
real: orders-inventory escribe cada cambio de un producto con su fila bloqueada. Los eventos de
una orden no se descartan nunca: son su línea de tiempo y el panel los ordena por ``position``.
"""

import contextlib
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Protocol, Self
from uuid import UUID

from audit_catalog.application.ports import OrderEventReader
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.catalog import Sku
from audit_catalog.domain.errors import DomainError, OrderTimelineNotFoundError
from audit_catalog.domain.events import STOCK_EVENTS, AuditEvent, canonical_order_id


class ChannelKind(StrEnum):
    ORDER = "order"
    STOCK = "stock"
    PRODUCT = "product"


@dataclass(frozen=True, slots=True)
class Channel:
    """``order_id`` va solo en el canal de una orden y ``sku`` solo en el de un producto, ya en su
    forma canónica."""

    kind: ChannelKind
    order_id: str | None = None
    sku: str | None = None

    @classmethod
    def of_order(cls, order_id: str) -> Self:
        return cls(ChannelKind.ORDER, order_id=canonical_order_id(order_id))

    @classmethod
    def of_product(cls, sku: str) -> Self:
        """``InvalidCatalogProductError`` si no es un SKU válido."""
        return cls(ChannelKind.PRODUCT, sku=Sku(sku).value)


STOCK = Channel(ChannelKind.STOCK)


def channels_of(event: AuditEvent) -> tuple[Channel, ...]:
    """Los canales a los que va el evento: ninguno, uno o, en los de stock, el de stock y el de
    su producto."""
    if event.order_id is not None:
        return (Channel.of_order(event.order_id),)
    # Los demás eventos son de un producto (``PRODUCT_EVENTS`` del dominio).
    channels = [STOCK] if event.event_type in STOCK_EVENTS else []
    # Un SKU que orders-inventory nunca aceptaría no tiene canal: ningún carrito lo contiene.
    with contextlib.suppress(DomainError):
        channels.append(Channel.of_product(event.aggregate_id))
    return tuple(channels)


def notice_kind(event: AuditEvent) -> str:
    """De qué avisa un evento de producto: ``stock`` o, si no es de stock, su propio tipo.

    Dos eventos de la misma clase y SKU informan el mismo dato (el disponible, el precio): el más
    nuevo reemplaza al anterior aunque sean de tipos distintos.
    """
    return "stock" if event.event_type in STOCK_EVENTS else event.event_type


class SubscriptionKind(StrEnum):
    ORDER = "order"
    STOCK = "stock"
    CART = "cart"


@dataclass(frozen=True, slots=True)
class Subscription:
    """Lo que pidió un cliente: una orden, el stock o los SKU de su carrito.

    Una conexión tiene a lo sumo una suscripción por orden, una al stock y una al carrito:
    suscribirse de nuevo al carrito reemplaza sus SKU.
    """

    kind: SubscriptionKind
    order_id: str | None = None
    skus: frozenset[str] = frozenset()

    @classmethod
    def order(cls, order_id: str) -> Self:
        return cls(SubscriptionKind.ORDER, order_id=canonical_order_id(order_id))

    @classmethod
    def stock(cls) -> Self:
        return cls(SubscriptionKind.STOCK)

    @classmethod
    def cart(cls, skus: Iterable[str]) -> Self:
        """``InvalidCatalogProductError`` si algún SKU no es válido."""
        return cls(SubscriptionKind.CART, skus=frozenset(Sku(sku).value for sku in skus))

    @property
    def key(self) -> tuple[SubscriptionKind, str | None]:
        """Identifica la suscripción dentro de una conexión (el carrito, sin sus SKU)."""
        return (self.kind, self.order_id)

    def channels(self) -> frozenset[Channel]:
        match self.kind:
            case SubscriptionKind.ORDER:
                assert self.order_id is not None
                return frozenset({Channel(ChannelKind.ORDER, order_id=self.order_id)})
            case SubscriptionKind.STOCK:
                return frozenset({STOCK})
            case SubscriptionKind.CART:  # pragma: no branch (la enumeración es cerrada)
                return frozenset(Channel(ChannelKind.PRODUCT, sku=sku) for sku in self.skus)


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
    return Channel(ChannelKind.ORDER, order_id=order_id)


class Subscriber(Protocol):
    def deliver(self, channel: Channel, event: AuditEvent) -> None:
        """Recibe un evento de un canal al que está suscrito. No debe bloquear."""
        ...


class ResumeUnavailableError(Exception):
    """La instancia no puede decir qué se perdió el cliente: debe volver a leer por REST."""


class RecentEvents:
    """Los últimos ``capacity`` eventos que leyó la instancia, en el orden en que los leyó.

    Cada instancia lee todos los eventos de su propia cola, a la que RabbitMQ los entrega en el
    orden en que el consumidor los anunció (el orden en que los guardó): el orden es el mismo en
    todas, y un ``event_id`` marca el mismo punto en cualquiera de ellas. ``position`` no sirve de
    cursor: una transacción de orders-inventory puede confirmarse después que otra con una
    posición mayor.

    Si la instancia deja de leer (RabbitMQ se cayó y su cola en vivo se borró), los eventos de ese
    intervalo no están; ``forget`` vacía el historial, para no responder nunca con un hueco.
    """

    def __init__(self, capacity: int) -> None:
        self._events: deque[tuple[int, AuditEvent]] = deque(maxlen=capacity)
        self._sequence_of: dict[UUID, int] = {}
        self._next = 0

    def append(self, event: AuditEvent) -> bool:
        """``False`` si ya lo conocía: es una reentrega del mismo evento."""
        if event.event_id in self._sequence_of:
            return False
        if len(self._events) == self._events.maxlen:
            _, oldest = self._events[0]
            del self._sequence_of[oldest.event_id]
        self._events.append((self._next, event))
        self._sequence_of[event.event_id] = self._next
        self._next += 1
        return True

    def find(self, event_id: UUID) -> AuditEvent:
        """El evento ``event_id``; ``ResumeUnavailableError`` si no está."""
        return self._events[self._index_of(event_id)][1]

    def after(self, event_id: UUID) -> list[AuditEvent]:
        """Los eventos leídos después de ``event_id``; ``ResumeUnavailableError`` si no está."""
        index = self._index_of(event_id)
        return [event for _, event in islice(self._events, index + 1, None)]

    def _index_of(self, event_id: UUID) -> int:
        sequence = self._sequence_of.get(event_id)
        if sequence is None:
            raise ResumeUnavailableError(
                "La instancia no conserva ese evento: es muy antiguo, no lo leyó o se reinició"
            )
        return sequence - self._events[0][0]

    def forget(self) -> None:
        self._events.clear()
        self._sequence_of.clear()

    def __len__(self) -> int:
        return len(self._events)


class LiveHub:
    """Suscripciones de los clientes conectados a esta instancia y sus eventos recientes.

    Solo responde ``missed`` mientras lee su cola (``start_reading``/``stop_reading``): durante un
    corte de RabbitMQ no sabe qué eventos se está perdiendo.
    """

    def __init__(self, history: int = 10_000) -> None:
        self._subscribers: dict[Channel, set[Subscriber]] = {}
        self.recent = RecentEvents(history)
        self._reading = False
        # Última ``position`` repartida por (clase, SKU) de los avisos de producto. Sobrevive a los
        # cortes: una posición vieja sigue siendo vieja después de reconectar.
        self._latest_position: dict[tuple[str, str], int] = {}

    @property
    def reading(self) -> bool:
        return self._reading

    def start_reading(self) -> None:
        """La cola en vivo acaba de declararse: lo anterior pudo perderse, se olvida."""
        self.recent.forget()
        self._reading = True

    def stop_reading(self) -> None:
        """Se perdió la cola en vivo: hasta volver a leer no puede decir qué se perdió nadie."""
        self._reading = False
        self.recent.forget()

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
        """Lo recuerda y lo entrega a los suscriptores de sus canales; devuelve cuántas entregas
        hizo (un cliente suscrito a dos de sus canales lo recibe por cada uno). Una reentrega de
        un evento que ya repartió no se entrega de nuevo, ni un aviso de producto más viejo que el
        último repartido de su clase y SKU (no entra al historial: ``resume`` tampoco lo reenvía).
        """
        if self._is_stale(event) or not self.recent.append(event):
            return 0
        delivered = 0
        for channel in channels_of(event):
            # Copia: un suscriptor puede desuscribirse mientras se reparte.
            recipients = list(self._subscribers.get(channel, ()))
            for subscriber in recipients:
                subscriber.deliver(channel, event)
            delivered += len(recipients)
        return delivered

    def _is_stale(self, event: AuditEvent) -> bool:
        """Si es un aviso de producto con una ``position`` que no supera la del último repartido de
        su clase y SKU; si no, anota su ``position`` como la última."""
        if event.order_id is not None or event.position is None:
            return False
        sku = event.aggregate_id
        with contextlib.suppress(DomainError):
            sku = Sku(sku).value  # la misma forma que el canal del producto
        key = (notice_kind(event), sku)
        latest = self._latest_position.get(key)
        # Igual también: la position es única, así que es el mismo evento anunciado otra vez.
        if latest is not None and event.position <= latest:
            return True
        self._latest_position[key] = event.position
        return False

    def missed(
        self,
        after: UUID,
        channels: frozenset[Channel],
        received_on: ChannelKind | None = None,
    ) -> list[tuple[Channel, AuditEvent]]:
        """Lo que recibió esta instancia después de ``after`` en esos canales, en orden.

        ``received_on`` es la clase de canal por la que el cliente recibió ``after``: un
        evento de stock sale primero por el canal de stock y después por el de su producto, y
        si la conexión se cortó entre las dos entregas, la segunda también se perdió.

        ``ResumeUnavailableError`` si no está leyendo su cola o si no conserva ``after``. El tope
        de lo que se reenvía se aplica después de compactar (``replay_key``).
        """
        if not self._reading:
            raise ResumeUnavailableError("La instancia no está leyendo eventos (RabbitMQ caído)")
        cursor = self.recent.find(after)
        later = list(channels_of(cursor))
        kinds = [channel.kind for channel in later]
        pending = (
            later[kinds.index(received_on) + 1 :]
            if received_on is not None and received_on in kinds
            else []
        )
        return [(channel, cursor) for channel in pending if channel in channels] + [
            (channel, event)
            for event in self.recent.after(after)
            for channel in channels_of(event)
            if channel in channels
        ]


def replay_key(channel: Channel, event: AuditEvent) -> tuple[Channel, str, str] | None:
    """Qué entrega reemplaza a cuál al reanudar: en el stock y en los productos solo importa el
    último evento de cada clase por SKU y canal (el último precio, el último disponible); los
    eventos de una orden son su línea de tiempo y se reenvían todos (``None``)."""
    if channel.kind is ChannelKind.ORDER:
        return None
    return (channel, notice_kind(event), event.aggregate_id)
