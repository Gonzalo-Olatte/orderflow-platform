"""Puertos de salida de orders-inventory.

Los casos de uso dependen solo de estos protocolos; la infraestructura los implementa
(SQLAlchemy para los repositorios y la unidad de trabajo, RabbitMQ para el publicador).
"""

from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self

from orders_inventory.domain.events import DomainEvent
from orders_inventory.domain.order import Order, OrderId
from orders_inventory.domain.product import Product
from orders_inventory.domain.value_objects import Sku


class ProductRepository(Protocol):
    def get(self, sku: Sku) -> Product | None:
        """Lee un producto sin bloquearlo (consultas)."""
        ...

    def get_for_update(self, sku: Sku) -> Product | None:
        """Lee un producto bloqueando su fila hasta el fin de la transacción.

        Es la base de la prevención de sobreventa (``SELECT ... FOR UPDATE``).
        """
        ...

    def list(self) -> Sequence[Product]: ...

    def add(self, product: Product) -> None: ...


class OrderRepository(Protocol):
    def get(self, order_id: OrderId) -> Order | None: ...

    def get_by_idempotency_key(self, key: str) -> Order | None:
        """Devuelve la orden creada antes con la misma ``Idempotency-Key``, si existe."""
        ...

    def add(self, order: Order, idempotency_key: str) -> None: ...


class EventPublisher(Protocol):
    def publish(self, events: Sequence[DomainEvent]) -> None: ...


class UnitOfWork(Protocol):
    """Transacción que agrupa los repositorios: todo se confirma o nada."""

    @property
    def products(self) -> ProductRepository: ...

    @property
    def orders(self) -> OrderRepository: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...
