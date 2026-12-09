"""Implementaciones en memoria de los puertos, para pruebas de casos de uso."""

from collections.abc import Sequence
from types import TracebackType
from typing import Self

from orders_inventory.domain.events import DomainEvent
from orders_inventory.domain.order import Order, OrderId
from orders_inventory.domain.product import Product
from orders_inventory.domain.value_objects import Sku


class InMemoryProductRepository:
    def __init__(self) -> None:
        self._items: dict[Sku, Product] = {}
        self.locked: list[Sku] = []

    def get(self, sku: Sku) -> Product | None:
        return self._items.get(sku)

    def get_for_update(self, sku: Sku) -> Product | None:
        self.locked.append(sku)
        return self._items.get(sku)

    def list(self) -> Sequence[Product]:
        return list(self._items.values())

    def add(self, product: Product) -> None:
        self._items[product.sku] = product


class InMemoryOrderRepository:
    def __init__(self) -> None:
        self._items: dict[OrderId, Order] = {}
        self._by_key: dict[str, OrderId] = {}

    def get(self, order_id: OrderId) -> Order | None:
        return self._items.get(order_id)

    def get_by_idempotency_key(self, key: str) -> Order | None:
        order_id = self._by_key.get(key)
        return None if order_id is None else self._items[order_id]

    def add(self, order: Order, idempotency_key: str) -> None:
        self._items[order.id] = order
        self._by_key[idempotency_key] = order.id


class RecordingEventPublisher:
    def __init__(self) -> None:
        self.published: list[DomainEvent] = []

    def publish(self, events: Sequence[DomainEvent]) -> None:
        self.published.extend(events)


class InMemoryUnitOfWork:
    def __init__(self) -> None:
        self.products = InMemoryProductRepository()
        self.orders = InMemoryOrderRepository()
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self.rollback()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True
