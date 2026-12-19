"""Unidad de trabajo SQLAlchemy: una transacción de PostgreSQL por caso de uso.

``commit`` escribe en este orden (el que piden las claves foráneas): tenants, productos, órdenes y
sus líneas, carritos y sus ítems, claves de idempotencia, pagos, transacciones de la pasarela y, al
final, los eventos de dominio en el outbox, todo en la misma transacción. Así un evento queda
guardado si y solo si quedó guardado el cambio que lo produjo; el relay del outbox
(``application.outbox_relay``) los publica después.
"""

from collections.abc import Callable, Iterable
from types import TracebackType
from typing import Self

from sqlalchemy import Connection, Engine, RootTransaction, insert
from sqlalchemy.exc import IntegrityError

from orders_inventory.application.correlation import current_request_id
from orders_inventory.application.ports import DuplicateAggregateError
from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.events import DomainEvent
from orders_inventory.infrastructure.persistence.mappers import outbox_values
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.repositories import (
    SqlCartRepository,
    SqlIdempotencyKeyRepository,
    SqlOrderRepository,
    SqlPaymentRepository,
    SqlPaymentTransactionRepository,
    SqlProductRepository,
    SqlTenantRepository,
)
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError

OUTBOX = metadata.tables["outbox"]
PRIMARY_KEYS = {
    "pk_tenants": "El tenant",
    "pk_products": "El producto",
    "pk_orders": "La orden",
    "pk_carts": "El carrito",
    "pk_idempotency_keys": "La clave de idempotencia",
    "uq_payments_payment_ref": "El pago",
    "pk_payment_transactions": "La transacción de pago",
}


def duplicate_of(error: IntegrityError) -> DuplicateAggregateError | None:
    """Traduce la violación de la clave de un agregado o de un pago; otra no se traduce."""
    diagnostic = getattr(error.orig, "diag", None)
    kind = PRIMARY_KEYS.get(getattr(diagnostic, "constraint_name", None) or "")
    if kind is None:
        return None
    return DuplicateAggregateError(f"{kind} ya existe")


def collect_events(aggregates: Iterable[AggregateRoot]) -> list[DomainEvent]:
    """Retira los eventos pendientes de cada agregado, en el orden en que ocurrieron.

    Se garantiza el orden dentro de un mismo agregado, que es el que usan los consumidores
    (la auditoría ordena por orden o por producto). Entre agregados distintos el orden es el
    de carga (productos, órdenes, carritos) y no indica cuál pasó primero: ``occurred_at`` no
    sirve para eso, porque el reloj puede repetir o retroceder instantes.
    """
    return [event for aggregate in aggregates for event in aggregate.pull_events()]


class SqlAlchemyUnitOfWork:
    """Implementa el puerto ``UnitOfWork`` sobre un ``Engine`` de SQLAlchemy.

    Cada ``with`` abre una conexión y una transacción nuevas, con repositorios nuevos. Salir
    del bloque sin ``commit`` (con o sin excepción) revierte y libera los bloqueos.
    """

    def __init__(
        self, engine: Engine, correlation_id: Callable[[], str | None] = current_request_id
    ) -> None:
        self._engine = engine
        self._correlation_id = correlation_id
        self._connection: Connection | None = None
        self._transaction: RootTransaction | None = None
        self._tenants: SqlTenantRepository | None = None
        self._products: SqlProductRepository | None = None
        self._orders: SqlOrderRepository | None = None
        self._carts: SqlCartRepository | None = None
        self._idempotency_keys: SqlIdempotencyKeyRepository | None = None
        self._payments: SqlPaymentRepository | None = None
        self._payment_transactions: SqlPaymentTransactionRepository | None = None

    def _active[R](self, repository: R | None) -> R:
        if repository is None:
            raise PersistenceUsageError("La unidad de trabajo no está abierta: usa `with uow:`")
        return repository

    @property
    def tenants(self) -> SqlTenantRepository:
        return self._active(self._tenants)

    @property
    def products(self) -> SqlProductRepository:
        return self._active(self._products)

    @property
    def orders(self) -> SqlOrderRepository:
        return self._active(self._orders)

    @property
    def carts(self) -> SqlCartRepository:
        return self._active(self._carts)

    @property
    def idempotency_keys(self) -> SqlIdempotencyKeyRepository:
        return self._active(self._idempotency_keys)

    @property
    def payments(self) -> SqlPaymentRepository:
        return self._active(self._payments)

    @property
    def payment_transactions(self) -> SqlPaymentTransactionRepository:
        return self._active(self._payment_transactions)

    @property
    def connection(self) -> Connection:
        """Conexión de la transacción en curso, para adaptadores que deban compartirla."""
        return self._active(self._connection)

    def __enter__(self) -> Self:
        if self._connection is not None:
            raise PersistenceUsageError("La unidad de trabajo ya está abierta")
        connection = self._engine.connect()
        self._connection = connection
        self._start(connection)
        return self

    def _start(self, connection: Connection) -> None:
        self._transaction = connection.begin()
        self._tenants = SqlTenantRepository(connection)
        self._products = SqlProductRepository(connection)
        self._orders = SqlOrderRepository(connection)
        self._carts = SqlCartRepository(connection)
        self._idempotency_keys = SqlIdempotencyKeyRepository(connection)
        self._payments = SqlPaymentRepository(connection)
        self._payment_transactions = SqlPaymentTransactionRepository(connection)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self._discard()
        finally:
            self._active(self._connection).close()
            self._connection = None
            self._transaction = None
            self._tenants = None
            self._products = self._orders = self._carts = None
            self._idempotency_keys = None
            self._payments = None
            self._payment_transactions = None

    def commit(self) -> None:
        products, orders, carts = self.products, self.orders, self.carts
        try:
            self.tenants.flush()
            products.flush()
            orders.flush()
            carts.flush()
            self.idempotency_keys.flush()
            self.payments.flush()
            self.payment_transactions.flush()
        except IntegrityError as error:
            duplicate = duplicate_of(error)
            if duplicate is None:
                raise
            # La transacción quedó abortada: se descarta para que la unidad siga usable.
            self.rollback()
            raise duplicate from error
        aggregates: list[AggregateRoot] = [
            *products.tracker.aggregates(),
            *orders.tracker.aggregates(),
            *carts.tracker.aggregates(),
        ]
        events = collect_events(aggregates)
        if events:
            correlation_id = self._correlation_id()
            self.connection.execute(
                insert(OUTBOX), [outbox_values(event, correlation_id) for event in events]
            )
        self._active(self._transaction).commit()
        # El commit libera los bloqueos: lo cargado ya no está protegido. Se empieza de cero
        # para que un cambio posterior vuelva a leer y bloquear.
        self._start(self.connection)

    def rollback(self) -> None:
        """Descarta lo hecho y sigue abierta con una transacción y repositorios nuevos."""
        self._discard()
        self._start(self.connection)

    def _discard(self) -> None:
        self._active(self._transaction).rollback()
