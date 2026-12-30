"""Puertos de salida de orders-inventory.

Los casos de uso dependen solo de estos protocolos; la infraestructura los implementa
(SQLAlchemy para los repositorios y la unidad de trabajo, RabbitMQ para el publicador).

Reglas que cumple toda implementación de los repositorios:

- Dentro de una unidad de trabajo, un mismo agregado se devuelve siempre como la misma
  instancia (mapa de identidad).
- Las lecturas ``get`` no bloquean y sirven para consultar. Para modificar un agregado se lee
  con ``get_for_update`` (o ``get_many_for_update``), que bloquea su fila hasta el fin de la
  transacción; bloquear un agregado ya leído sin bloqueo en la misma unidad de trabajo es un
  error de programación (podría estar desactualizado).
- Al confirmar, la unidad de trabajo guarda solo los agregados que cambiaron y deja sus
  eventos de dominio en el outbox, en la misma transacción.
- ``add`` de un agregado cuya clave ya está guardada (por ejemplo, otro proceso creó el mismo
  SKU) falla al confirmar con ``DuplicateAggregateError``: no se guarda nada y la unidad de
  trabajo sigue abierta con una transacción y repositorios nuevos, como tras ``rollback``.

La pasarela de pago (``PaymentGateway``) es un puerto aparte: se consulta fuera de la unidad de
trabajo, así una llamada de red lenta no mantiene bloqueos en la base.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from types import TracebackType
from typing import Any, Protocol, Self

from orders_inventory.domain.cart import Cart, CartId
from orders_inventory.domain.errors import DomainError
from orders_inventory.domain.order import Order, OrderId, OrderStatus
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Sku


class DuplicateAggregateError(Exception):
    """Se intentó guardar un agregado nuevo con una clave que ya existe.

    Es un error de la persistencia, no del dominio: cada caso de uso lo traduce al error de
    dominio que corresponda (por ejemplo, ``ProductAlreadyExistsError``).
    """


class ProductRepository(Protocol):
    def get(self, sku: Sku) -> Product | None:
        """Lee un producto sin bloquearlo (consultas)."""
        ...

    def get_for_update(self, sku: Sku) -> Product | None:
        """Lee un producto bloqueando su fila hasta el fin de la transacción.

        Es la base de la prevención de sobreventa: dos transacciones no pueden tenerlo a la vez.
        """
        ...

    def get_many_for_update(self, skus: Iterable[Sku]) -> dict[Sku, Product]:
        """Bloquea todos los productos pedidos en una sola consulta ordenada por SKU.

        El orden fijo evita interbloqueos entre órdenes con los mismos productos, y guardar un
        carrito con esos productos no espera por este bloqueo ni lo frena. Un SKU que no
        existe no aparece en el resultado: el dominio decide qué hacer (``ProductNotFoundError``).
        """
        ...

    def list(self) -> Sequence[Product]:
        """Todos los productos, ordenados por SKU, sin bloquear."""
        ...

    def other_currency_in_use(self, currency: str) -> str | None:
        """Una moneda distinta de ``currency`` en la que ya haya productos, o ``None``."""
        ...

    def add(self, product: Product) -> None: ...


class OrderRepository(Protocol):
    def get(self, order_id: OrderId) -> Order | None: ...

    def get_for_update(self, order_id: OrderId) -> Order | None:
        """Bloquea la orden: dos transiciones simultáneas (por ejemplo, dos cancelaciones)
        no pueden liberar su stock dos veces."""
        ...

    def lock_expired_unpaid(self, now: datetime, limit: int) -> Sequence[Order]:
        """Hasta ``limit`` órdenes en PENDING_PAYMENT con ``pay_until <= now``, bloqueadas.

        Una orden con un pago en curso no vence, así que no aparece.

        Las más antiguas primero (por ``pay_until`` y luego por id). Una orden que otra
        transacción tiene bloqueada se salta (``SELECT ... FOR UPDATE SKIP LOCKED``): dos
        procesos que vencen órdenes a la vez se reparten el trabajo sin esperarse ni tomar la
        misma orden.
        """
        ...

    def newest_first(
        self, statuses: Collection[OrderStatus], after: Order | None, limit: int
    ) -> Sequence[Order]:
        """Hasta ``limit`` órdenes, de la más nueva a la más antigua, sin bloquear.

        Solo las que están en alguno de ``statuses``; vacío las incluye todas. ``after`` es la
        última orden de la página anterior: siguen las creadas antes que ella y, con la misma
        fecha, las de id menor. Esa posición no cambia aunque se creen órdenes o ``after`` pase a
        otro estado.
        """
        ...

    def add(self, order: Order) -> None: ...


class CartRepository(Protocol):
    def get(self, cart_id: CartId) -> Cart | None: ...

    def get_for_update(self, cart_id: CartId) -> Cart | None: ...

    def add(self, cart: Cart) -> None: ...


class TenantRepository(Protocol):
    """Tenants con su moneda y sus políticas. Un ``Tenant`` es inmutable: se guarda otro valor."""

    def get(self, tenant_id: str) -> Tenant | None:
        """Lee el tenant sin bloquearlo: vender no espera a quien cambia las políticas."""
        ...

    def add(self, tenant: Tenant) -> None:
        """Lo guarda al confirmar; si el id ya existe, ``commit`` falla con
        ``DuplicateAggregateError``."""
        ...

    def save_policies(self, tenant: Tenant) -> None:
        """Reemplaza al confirmar las políticas de un tenant guardado; nunca su moneda."""
        ...


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    """Respuesta guardada de una petición, por su ``Idempotency-Key``.

    ``request_hash`` es el SHA-256 de los datos de la petición: la misma clave con otros datos
    se detecta comparándolo. ``response_body`` se guarda como JSON. ``order_id`` es la orden que
    creó, si creó una.
    """

    key: str
    request_hash: str
    response_status: int
    response_body: Mapping[str, Any]
    order_id: str | None = None


class IdempotencyKeyRepository(Protocol):
    def claim(self, key: str) -> IdempotencyRecord | None:
        """Toma la clave hasta el fin de la transacción y devuelve lo guardado con ella.

        Nunca espera. Si no hay nada guardado y otra transacción tiene la clave, lanza
        ``IdempotencyKeyInProgressError``. Lo ya guardado se devuelve siempre, aunque otra
        petición lo esté leyendo a la vez.
        """
        ...

    def add(self, record: IdempotencyRecord) -> None:
        """Guarda la clave al confirmar, en la misma transacción que lo que hizo la petición.

        Si la clave ya estaba guardada, ``commit`` falla con ``DuplicateAggregateError``.
        """
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class OutboxMessage:
    """Un evento guardado en el outbox, listo para publicarse tal como quedó en la fila.

    ``position`` da el orden de publicación; ``correlation_id`` es el de la petición que
    originó el cambio (puede faltar si el cambio no vino de una petición HTTP).
    """

    event_id: str
    position: int
    event_type: str
    event_version: int
    aggregate_id: str
    payload: Mapping[str, Any]
    correlation_id: str | None
    occurred_at: datetime


class PublishError(Exception):
    """El broker no confirmó el mensaje (caído, sin ruta o sin respuesta a tiempo).

    El evento sigue pendiente en el outbox y se reintenta en la próxima pasada del relay.
    """


class EventPublisher(Protocol):
    def publish(self, message: OutboxMessage) -> None:
        """Vuelve solo cuando el broker confirmó el mensaje; si no, lanza ``PublishError``."""
        ...


class Outbox(Protocol):
    """Los eventos pendientes de publicar, leídos y marcados en una transacción propia.

    Fuera de ``with`` sin ``commit`` no se marca nada: los eventos siguen pendientes.
    """

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    def claim(self, limit: int) -> Sequence[OutboxMessage]:
        """Hasta ``limit`` eventos pendientes, en orden de ``position``, bloqueados hasta el
        fin de la transacción. Vacío si otro relay está publicando: un solo relay a la vez
        mantiene el orden de los eventos."""
        ...

    def mark_published(self, event_ids: Sequence[str], at: datetime) -> None: ...

    def commit(self) -> None: ...


class InvalidPaymentTokenError(DomainError):
    """El token no corresponde a ninguna transacción de pago."""


class PaymentNotCompletedError(DomainError):
    """La transacción no se cobró y ya no se cobrará: el cliente no respondió o venció."""


class PaymentGatewayUnavailableError(DomainError):
    """La pasarela no respondió: no se sabe si hizo lo pedido, pero repetirlo es seguro."""


@dataclass(frozen=True, slots=True)
class GatewayTransaction:
    """Transacción recién creada: el cliente va a ``url`` con ``token`` a pagarla.

    Después de ``expires_at`` la pasarela ya no la cobra.
    """

    token: str
    url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class GatewayPayment:
    """Resultado de una transacción confirmada, según la pasarela.

    ``payment_ref`` identifica el pago en la pasarela y es estable: confirmar dos veces la
    misma transacción devuelve la misma referencia. ``order_id`` es la orden para la que se
    creó la transacción (el ``buy_order`` de Webpay). ``charged`` es lo que la pasarela dice
    haber cobrado (cero si rechazó el pago): la tienda comprueba que sea el total de la orden.
    """

    payment_ref: str
    approved: bool
    order_id: str
    charged: Money


class PaymentGateway(Protocol):
    """La pasarela, con los pasos de Webpay: *create*, el pago del cliente y *commit*.

    Si no responde, ambos métodos lanzan ``PaymentGatewayUnavailableError``.
    """

    def create(self, order_id: str, amount: Money) -> GatewayTransaction:
        """Crea una transacción por ``amount`` para la orden. No cobra nada."""
        ...

    def commit(self, token: str) -> GatewayPayment:
        """Confirma la transacción que el cliente ya respondió: si la aprobó, aquí se cobra.

        Confirmarla otra vez devuelve el mismo resultado sin cobrar de nuevo.
        ``InvalidPaymentTokenError`` si la pasarela no reconoce el token y
        ``PaymentNotCompletedError`` si el cliente no ha respondido o la transacción venció.
        Los dos son definitivos: ese token no se cobrará nunca.
        """
        ...


@dataclass(frozen=True, slots=True)
class PaymentTransaction:
    """Una transacción que la tienda creó en la pasarela, guardada antes de entregar el token.

    ``amount`` y ``currency`` son lo que se pidió cobrar; quedan para revisar el pago después.
    ``payment_ref`` es la del pago registrado (``payments``); ``None`` si no se registró ninguno.
    """

    token: str
    order_id: str
    amount: Decimal
    currency: str
    created_at: datetime
    payment_ref: str | None = None


class PaymentTransactionRepository(Protocol):
    def get(self, token: str) -> PaymentTransaction | None: ...

    def list_in_progress(self) -> Sequence[PaymentTransaction]:
        """Las que son el pago en curso de su orden, de la más antigua a la más nueva."""
        ...

    def add(self, transaction: PaymentTransaction) -> None: ...

    def register(self, token: str, payment_ref: str) -> None:
        """Anota al confirmar con qué referencia quedó registrado su pago."""
        ...


class PaymentResult(StrEnum):
    """Qué se hizo con una confirmación de pago (columna ``payments.outcome``)."""

    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class PaymentRecord:
    """Un pago que la pasarela aprobó, por el total de la orden, o rechazó, con monto cero."""

    payment_ref: str
    order_id: str
    amount: Decimal
    currency: str
    result: PaymentResult
    received_at: datetime


class PaymentRepository(Protocol):
    def claim(self, payment_ref: str) -> PaymentRecord | None:
        """Toma la referencia hasta el fin de la transacción y devuelve lo registrado con ella.

        Dos confirmaciones con la misma referencia se atienden de a una: la segunda espera a
        que la primera confirme o revierta y después lee lo que la primera registró.
        """
        ...

    def add(self, record: PaymentRecord) -> None:
        """Registra la confirmación al confirmar la unidad de trabajo.

        Si la referencia ya estaba registrada, ``commit`` falla con ``DuplicateAggregateError``.
        """
        ...


class UnitOfWork(Protocol):
    """Una transacción por caso de uso: todo se confirma o nada.

    Salir del bloque ``with`` sin llamar a ``commit`` descarta los cambios.
    """

    @property
    def products(self) -> ProductRepository: ...

    @property
    def orders(self) -> OrderRepository: ...

    @property
    def carts(self) -> CartRepository: ...

    @property
    def tenants(self) -> TenantRepository: ...

    @property
    def idempotency_keys(self) -> IdempotencyKeyRepository: ...

    @property
    def payments(self) -> PaymentRepository: ...

    @property
    def payment_transactions(self) -> PaymentTransactionRepository: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...
