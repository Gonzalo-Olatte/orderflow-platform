"""Implementaciones en memoria de los puertos, para pruebas de casos de uso.

Cumplen el mismo contrato que los adaptadores SQLAlchemy (tests/contracts): cada unidad de
trabajo entrega copias de lo confirmado, guarda solo lo que cambió y deja los eventos en un
outbox en memoria con el mismo formato que la tabla ``outbox``.
"""

import copy
import json
import uuid
from collections.abc import Callable, Collection, Hashable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import TracebackType
from typing import Any, Self

from orders_inventory.application.correlation import current_request_id
from orders_inventory.application.idempotency import IdempotencyKeyInProgressError
from orders_inventory.application.ports import (
    DuplicateAggregateError,
    GatewayPayment,
    GatewayTransaction,
    IdempotencyRecord,
    OutboxMessage,
    PaymentNotCompletedError,
    PaymentRecord,
    PaymentTransaction,
    PublishError,
)
from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.cart import Cart, CartId
from orders_inventory.domain.order import Order, OrderId, OrderStatus
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.domain.value_objects import Money, Sku
from orders_inventory.infrastructure.persistence.mappers import (
    AggregateValues,
    cart_values,
    order_values,
    outbox_values,
    product_values,
)
from orders_inventory.infrastructure.persistence.tracking import (
    AggregateTracker,
    PersistenceUsageError,
)
from orders_inventory.infrastructure.persistence.unit_of_work import collect_events


@dataclass
class InMemoryStore:
    """Lo confirmado: sobrevive entre unidades de trabajo, como la base de datos."""

    tenants: dict[str, Tenant] = field(default_factory=dict)
    products: dict[Sku, Product] = field(default_factory=dict)
    orders: dict[OrderId, Order] = field(default_factory=dict)
    carts: dict[CartId, Cart] = field(default_factory=dict)
    idempotency_keys: dict[str, IdempotencyRecord] = field(default_factory=dict)
    keys_in_progress: set[str] = field(default_factory=set)
    payments: dict[str, PaymentRecord] = field(default_factory=dict)
    payment_transactions: dict[str, PaymentTransaction] = field(default_factory=dict)
    outbox: list[dict[str, Any]] = field(default_factory=list)


def open_store(policies: TenantPolicies | None = None, currency: str = "CLP") -> InMemoryStore:
    """Una tienda lista para vender: con su tenant por defecto ya creado."""
    tenant = Tenant(currency, policies=policies or TenantPolicies())
    return InMemoryStore(tenants={tenant.id: tenant})


class _InMemoryRepository[K: Hashable, A: AggregateRoot]:
    def __init__(
        self, stored: dict[K, A], kind: str, values: Callable[[A], AggregateValues]
    ) -> None:
        self._stored = stored
        self._kind = kind
        self.tracker: AggregateTracker[K, A] = AggregateTracker(kind, values)
        self.locked: list[K] = []

    def _read(self, key: K, *, locked: bool) -> A | None:
        if locked:
            self.locked.append(key)
        cached = self.tracker.cached(key, locked=locked)
        if cached is not None:
            return cached
        stored = self._stored.get(key)
        if stored is None:
            return None
        return self.tracker.loaded(key, lambda: copy.deepcopy(stored), locked=locked)

    def get(self, key: K) -> A | None:
        return self._read(key, locked=False)

    def get_for_update(self, key: K) -> A | None:
        return self._read(key, locked=True)

    def _key(self, aggregate: A) -> K:
        raise NotImplementedError

    def add(self, aggregate: A) -> None:
        self.tracker.added(self._key(aggregate), aggregate)

    def validate(self) -> list[A]:
        """Comprueba las reglas de escritura y devuelve lo que hay que guardar."""
        changed = []
        for change in self.tracker.changes():
            key = self._key(change.aggregate)
            if change.snapshot is None and key in self._stored:
                raise DuplicateAggregateError(f"{self._kind} ya existe")
            changed.append(change.aggregate)
        return changed

    def save(self, aggregates: Iterable[A]) -> None:
        for aggregate in aggregates:
            self._stored[self._key(aggregate)] = copy.deepcopy(aggregate)


class InMemoryProductRepository(_InMemoryRepository[Sku, Product]):
    def __init__(self, stored: dict[Sku, Product] | None = None) -> None:
        super().__init__({} if stored is None else stored, "El producto", product_values)

    def _key(self, aggregate: Product) -> Sku:
        return aggregate.sku

    def get_many_for_update(self, skus: Iterable[Sku]) -> dict[Sku, Product]:
        found: dict[Sku, Product] = {}
        for sku in sorted(set(skus), key=lambda sku: sku.value):
            product = self.get_for_update(sku)
            if product is not None:
                found[sku] = product
        return found

    def list(self) -> Sequence[Product]:
        skus = sorted(self._stored, key=lambda sku: sku.value)
        return [product for sku in skus if (product := self.get(sku)) is not None]

    def other_currency_in_use(self, currency: str) -> str | None:
        used = (product.price.currency for product in self._stored.values())
        return next((other for other in used if other != currency), None)


class InMemoryOrderRepository(_InMemoryRepository[OrderId, Order]):
    def __init__(self, stored: dict[OrderId, Order] | None = None) -> None:
        super().__init__({} if stored is None else stored, "La orden", order_values)

    def _key(self, aggregate: Order) -> OrderId:
        return aggregate.id

    def lock_expired_unpaid(self, now: datetime, limit: int) -> Sequence[Order]:
        """Sin concurrencia en memoria, ``SKIP LOCKED`` no aplica: toma las vencidas en orden."""
        due = sorted(
            (
                order
                for order in self._stored.values()
                if order.status is OrderStatus.PENDING_PAYMENT
                and order.payment_expired(now)
                and order.payment_token is None
            ),
            key=lambda order: (order.pay_until, str(order.id)),
        )
        locked = []
        for stored in due[:limit]:
            self.locked.append(stored.id)
            locked.append(
                self.tracker.loaded(stored.id, partial(copy.deepcopy, stored), locked=True)
            )
        return locked

    def newest_first(
        self, statuses: Collection[OrderStatus], after: Order | None, limit: int
    ) -> Sequence[Order]:
        def position(order: Order) -> tuple[datetime, uuid.UUID]:
            return order.created_at, order.id.value

        found = [
            order
            for order in self._stored.values()
            if (not statuses or order.status in statuses)
            and (after is None or position(order) < position(after))
        ]
        return [
            self.tracker.loaded(stored.id, partial(copy.deepcopy, stored), locked=False)
            for stored in sorted(found, key=position, reverse=True)[:limit]
        ]


class InMemoryCartRepository(_InMemoryRepository[CartId, Cart]):
    def __init__(self, stored: dict[CartId, Cart] | None = None) -> None:
        super().__init__({} if stored is None else stored, "El carrito", cart_values)

    def _key(self, aggregate: Cart) -> CartId:
        return aggregate.id


class InMemoryTenantRepository:
    def __init__(self, stored: dict[str, Tenant] | None = None) -> None:
        self._stored = {} if stored is None else stored
        self._added: list[Tenant] = []
        self._changed: list[Tenant] = []

    def get(self, tenant_id: str) -> Tenant | None:
        return self._stored.get(tenant_id)

    def add(self, tenant: Tenant) -> None:
        self._added.append(tenant)

    def save_policies(self, tenant: Tenant) -> None:
        self._changed.append(tenant)

    def validate(self) -> None:
        if any(tenant.id in self._stored for tenant in self._added):
            raise DuplicateAggregateError("El tenant ya existe")

    def save(self) -> None:
        for tenant in self._added:
            self._stored[tenant.id] = tenant
        for tenant in self._changed:
            stored = self._stored[tenant.id]
            self._stored[tenant.id] = stored.with_policies(tenant.policies)


class InMemoryIdempotencyKeyRepository:
    """Guarda el cuerpo de la respuesta pasando por JSON, como la columna JSONB.

    ``in_progress`` son las claves tomadas por alguna transacción abierta, como los bloqueos de
    asesoría: ``release`` devuelve las propias.
    """

    def __init__(
        self,
        stored: dict[str, IdempotencyRecord] | None = None,
        in_progress: set[str] | None = None,
    ) -> None:
        self._stored = {} if stored is None else stored
        self._in_progress = set() if in_progress is None else in_progress
        self._taken: set[str] = set()
        self.added: dict[str, IdempotencyRecord] = {}
        self.claimed: list[str] = []

    def claim(self, key: str) -> IdempotencyRecord | None:
        self.claimed.append(key)
        free = key in self._taken or key not in self._in_progress
        if free:
            self._taken.add(key)
            self._in_progress.add(key)
        elif key not in self._stored:
            raise IdempotencyKeyInProgressError(
                f"Otra petición con la clave de idempotencia {key} sigue en curso"
            )
        return self._stored.get(key)

    def release(self) -> None:
        self._in_progress -= self._taken

    def add(self, record: IdempotencyRecord) -> None:
        if record.key in self.added:
            raise PersistenceUsageError(
                f"La clave de idempotencia {record.key} ya existe en esta unidad de trabajo"
            )
        self.added[record.key] = record

    def validate(self) -> None:
        if any(key in self._stored for key in self.added):
            raise DuplicateAggregateError("La clave de idempotencia ya existe")

    def save(self) -> None:
        for key, record in self.added.items():
            body = json.loads(json.dumps(dict(record.response_body)))
            self._stored[key] = IdempotencyRecord(
                record.key, record.request_hash, record.response_status, body, record.order_id
            )


class InMemoryPaymentRepository:
    def __init__(self, stored: dict[str, PaymentRecord] | None = None) -> None:
        self._stored = {} if stored is None else stored
        self.added: dict[str, PaymentRecord] = {}
        self.claimed: list[str] = []

    def claim(self, payment_ref: str) -> PaymentRecord | None:
        self.claimed.append(payment_ref)
        return self._stored.get(payment_ref)

    def add(self, record: PaymentRecord) -> None:
        if record.payment_ref in self.added:
            raise PersistenceUsageError(
                f"El pago {record.payment_ref} ya existe en esta unidad de trabajo"
            )
        self.added[record.payment_ref] = record

    def validate(self) -> None:
        if any(ref in self._stored for ref in self.added):
            raise DuplicateAggregateError("El pago ya existe")

    def save(self) -> None:
        self._stored.update(self.added)


class InMemoryPaymentTransactionRepository:
    def __init__(self, stored: dict[str, PaymentTransaction], orders: dict[OrderId, Order]) -> None:
        self._stored = stored
        self._orders = orders
        self._added: list[PaymentTransaction] = []
        self._registered: dict[str, str] = {}

    def get(self, token: str) -> PaymentTransaction | None:
        return self._stored.get(token)

    def list_in_progress(self) -> Sequence[PaymentTransaction]:
        tokens = {order.payment_token for order in self._orders.values()}
        found = [t for t in self._stored.values() if t.token in tokens]
        return sorted(found, key=lambda t: (t.created_at, t.token))

    def add(self, transaction: PaymentTransaction) -> None:
        self._added.append(transaction)

    def register(self, token: str, payment_ref: str) -> None:
        self._registered[token] = payment_ref

    def validate(self) -> None:
        if any(transaction.token in self._stored for transaction in self._added):
            raise DuplicateAggregateError("La transacción de pago ya existe")

    def save(self) -> None:
        self._stored.update({transaction.token: transaction for transaction in self._added})
        for token, payment_ref in self._registered.items():
            self._stored[token] = replace(self._stored[token], payment_ref=payment_ref)


GATEWAY_EXPIRES_AT = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)


class FakePaymentGateway:
    """Pasarela de prueba con el resultado de cada token fijado a mano; registra las consultas.

    ``approve`` y ``reject`` dejan una transacción que el cliente ya respondió, también guardada
    en la tienda (``store``) como si hubiera pasado por ``start_payment``.
    """

    def __init__(self, store: InMemoryStore) -> None:
        self.store = store
        self.payments: dict[str, GatewayPayment] = {}
        self.created: list[tuple[str, Money]] = []
        self.committed: list[str] = []
        self.expires_at = GATEWAY_EXPIRES_AT

    def register(self, token: str, order_id: str) -> str:
        """La transacción existe en la tienda; el cliente todavía no responde."""
        number = len(self.store.payment_transactions)
        created_at = GATEWAY_EXPIRES_AT - timedelta(hours=1) + timedelta(seconds=number)
        total = self._total(order_id)
        self.store.payment_transactions[token] = PaymentTransaction(
            token, order_id, total.amount, total.currency, created_at
        )
        return token

    def _total(self, order_id: str) -> Money:
        order = self.store.orders.get(OrderId.parse(order_id))
        return Money.of(0, "CLP") if order is None else order.total

    def approve(
        self,
        token: str,
        order_id: str,
        payment_ref: str | None = None,
        charged: Money | None = None,
    ) -> str:
        """Aprobado por ``charged``; sin él, por el total de la orden."""
        charged = self._total(order_id) if charged is None else charged
        self.payments[token] = GatewayPayment(
            payment_ref or f"ref-{token}", True, order_id, charged
        )
        return self.register(token, order_id)

    def reject(self, token: str, order_id: str) -> str:
        nothing = Money.of(0, self._total(order_id).currency)
        self.payments[token] = GatewayPayment(f"ref-{token}", False, order_id, nothing)
        return self.register(token, order_id)

    def create(self, order_id: str, amount: Money) -> GatewayTransaction:
        self.created.append((order_id, amount))
        token = f"tbk-{len(self.created)}"
        return GatewayTransaction(token, "/pagar", self.expires_at)

    def commit(self, token: str) -> GatewayPayment:
        self.committed.append(token)
        payment = self.payments.get(token)
        if payment is None:
            raise PaymentNotCompletedError("La transacción terminó sin cobrarse")
        return payment


class RecordingEventPublisher:
    """Confirma todo lo que recibe, salvo los ``event_id`` en ``failing``."""

    def __init__(self, failing: Iterable[str] = ()) -> None:
        self.published: list[OutboxMessage] = []
        self.failing = set(failing)

    def publish(self, message: OutboxMessage) -> None:
        if message.event_id in self.failing:
            raise PublishError(f"RabbitMQ no confirmó {message.event_id}")
        self.published.append(message)


class InMemoryOutbox:
    """Outbox en memoria: lo marcado solo queda si se confirma, como en PostgreSQL."""

    def __init__(self, messages: Iterable[OutboxMessage] = (), *, busy: bool = False) -> None:
        self.messages = list(messages)
        self.published_at: dict[str, datetime] = {}
        self.busy = busy
        self.claimed_limits: list[int] = []
        self.commits = 0
        self._marked: dict[str, datetime] = {}

    def __enter__(self) -> Self:
        self._marked = {}
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._marked = {}

    def claim(self, limit: int) -> Sequence[OutboxMessage]:
        self.claimed_limits.append(limit)
        if self.busy:
            return []
        pending = [m for m in self.messages if m.event_id not in self.published_at]
        return sorted(pending, key=lambda m: m.position)[:limit]

    def mark_published(self, event_ids: Sequence[str], at: datetime) -> None:
        self._marked.update(dict.fromkeys(event_ids, at))

    def commit(self) -> None:
        self.published_at.update(self._marked)
        self._marked = {}
        self.commits += 1


class InMemoryUnitOfWork:
    def __init__(
        self,
        store: InMemoryStore | None = None,
        correlation_id: Callable[[], str | None] = current_request_id,
    ) -> None:
        self.store = InMemoryStore() if store is None else store
        self._correlation_id = correlation_id
        self.commits = 0
        self.rollbacks = 0
        self._start()

    def _start(self) -> None:
        self.tenants = InMemoryTenantRepository(self.store.tenants)
        self.products = InMemoryProductRepository(self.store.products)
        self.orders = InMemoryOrderRepository(self.store.orders)
        self.carts = InMemoryCartRepository(self.store.carts)
        self.idempotency_keys = InMemoryIdempotencyKeyRepository(
            self.store.idempotency_keys, self.store.keys_in_progress
        )
        self.payments = InMemoryPaymentRepository(self.store.payments)
        self.payment_transactions = InMemoryPaymentTransactionRepository(
            self.store.payment_transactions, self.store.orders
        )

    def __enter__(self) -> Self:
        self._start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.rollback()

    def commit(self) -> None:
        try:
            self.tenants.validate()
            products = self.products.validate()
            orders = self.orders.validate()
            carts = self.carts.validate()
            self.idempotency_keys.validate()
            self.payments.validate()
            self.payment_transactions.validate()
        except DuplicateAggregateError:
            self.rollback()
            raise
        aggregates: list[AggregateRoot] = [
            *self.products.tracker.aggregates(),
            *self.orders.tracker.aggregates(),
            *self.carts.tracker.aggregates(),
        ]
        events = collect_events(aggregates)
        correlation_id = self._correlation_id()
        self.store.outbox.extend(outbox_values(event, correlation_id) for event in events)
        self.tenants.save()
        self.products.save(products)
        self.orders.save(orders)
        self.carts.save(carts)
        self.idempotency_keys.save()
        self.payments.save()
        self.payment_transactions.save()
        self.commits += 1
        self.idempotency_keys.release()
        self._start()

    def rollback(self) -> None:
        self.rollbacks += 1
        self.idempotency_keys.release()
        self._start()
