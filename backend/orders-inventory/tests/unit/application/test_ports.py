"""Los puertos son contratos: mypy verifica que las implementaciones los cumplan."""

import pytest

from orders_inventory.application.ports import (
    EventPublisher,
    OrderRepository,
    ProductRepository,
    UnitOfWork,
)
from orders_inventory.domain.events import StockAdjusted
from orders_inventory.domain.order import Order, OrderId, OrderLine
from orders_inventory.domain.product import Product
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.application.fakes import (
    InMemoryOrderRepository,
    InMemoryProductRepository,
    InMemoryUnitOfWork,
    RecordingEventPublisher,
)
from tests.unit.domain.helpers import NOW, POLICY

SKU = Sku("TSH-001")


def test_product_repository_contract():
    repo: ProductRepository = InMemoryProductRepository()
    product = Product(SKU, "Camiseta", Money.of("10", "USD"))
    repo.add(product)
    assert repo.get(SKU) is product
    assert repo.get_for_update(SKU) is product
    assert repo.list() == [product]
    assert repo.get(Sku("NOPE-1")) is None


def test_order_repository_contract():
    repo: OrderRepository = InMemoryOrderRepository()
    lines = [OrderLine(SKU, Quantity(1), Money.of("10", "USD"))]
    order = Order.create(OrderId.new(), lines, NOW, POLICY)
    repo.add(order, idempotency_key="key-1")
    assert repo.get(order.id) is order
    assert repo.get_by_idempotency_key("key-1") is order
    assert repo.get_by_idempotency_key("key-2") is None


def test_event_publisher_contract():
    publisher = RecordingEventPublisher()
    port: EventPublisher = publisher
    event = StockAdjusted(sku="TSH-001", change=1, on_hand=1, reserved=0, available=1)
    port.publish([event])
    assert publisher.published == [event]


def test_unit_of_work_commits():
    uow = InMemoryUnitOfWork()
    port: UnitOfWork = uow
    with port as active:
        active.commit()
    assert uow.committed
    assert not uow.rolled_back


def test_unit_of_work_rolls_back_on_error():
    uow = InMemoryUnitOfWork()
    port: UnitOfWork = uow
    with pytest.raises(RuntimeError), port:
        raise RuntimeError("fallo en el caso de uso")
    assert uow.rolled_back
    assert not uow.committed
