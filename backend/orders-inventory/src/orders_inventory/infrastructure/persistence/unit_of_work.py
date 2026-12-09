"""Unidad de trabajo SQLAlchemy: una transacción de PostgreSQL por caso de uso.

``commit`` escribe en este orden (el que piden las claves foráneas): productos, órdenes y sus
líneas, carritos y sus ítems y, al final, los eventos de dominio en el outbox, todo en la
misma transacción. Así un evento queda guardado si y solo si quedó guardado el cambio que lo
produjo; la tarea 2.8 los publica después.
"""

from collections.abc import Callable, Iterable
from types import TracebackType
from typing import Self

from sqlalchemy import Connection, Engine, RootTransaction, insert

from orders_inventory.application.correlation import current_request_id
from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.events import DomainEvent
from orders_inventory.infrastructure.persistence.mappers import outbox_values
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.repositories import (
    SqlCartRepository,
    SqlOrderRepository,
    SqlProductRepository,
)
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError

OUTBOX = metadata.tables["outbox"]


def collect_events(aggregates: Iterable[AggregateRoot]) -> list[DomainEvent]:
    """Retira los eventos pendientes y los ordena por ``occurred_at`` (orden estable).

    Los eventos de un mismo agregado conservan siempre su orden (es la garantía que importa a
    los consumidores, que ordenan por orden o por producto). Entre agregados distintos el orden
    sigue ``occurred_at``; con instantes iguales queda el de carga: productos, órdenes, carritos.
    """
    events = [event for aggregate in aggregates for event in aggregate.pull_events()]
    return sorted(events, key=lambda event: event.occurred_at)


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
        self._products: SqlProductRepository | None = None
        self._orders: SqlOrderRepository | None = None
        self._carts: SqlCartRepository | None = None

    def _active[R](self, repository: R | None) -> R:
        if repository is None:
            raise PersistenceUsageError("La unidad de trabajo no está abierta: usa `with uow:`")
        return repository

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
    def connection(self) -> Connection:
        """Conexión de la transacción en curso, para adaptadores que deben compartirla
        (por ejemplo, el registro de claves de idempotencia de la 2.5)."""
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
        self._products = SqlProductRepository(connection)
        self._orders = SqlOrderRepository(connection)
        self._carts = SqlCartRepository(connection)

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
            self._products = self._orders = self._carts = None

    def commit(self) -> None:
        products, orders, carts = self.products, self.orders, self.carts
        products.flush()
        orders.flush()
        carts.flush()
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
        for tracker in (products.tracker, orders.tracker, carts.tracker):
            tracker.mark_saved()
        self._transaction = self.connection.begin()

    def rollback(self) -> None:
        """Descarta lo hecho y sigue abierta con una transacción y repositorios nuevos."""
        self._discard()
        self._start(self.connection)

    def _discard(self) -> None:
        self._active(self._transaction).rollback()
