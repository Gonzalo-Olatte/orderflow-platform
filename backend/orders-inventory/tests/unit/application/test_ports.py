"""Los puertos son contratos: mypy verifica que las implementaciones los cumplan.

El comportamiento de los repositorios y la unidad de trabajo se prueba con el contrato
compartido (tests/contracts), contra el fake y contra SQLAlchemy.
"""

from orders_inventory.application.ports import (
    CartRepository,
    EventPublisher,
    OrderRepository,
    ProductRepository,
    UnitOfWork,
)
from orders_inventory.domain.events import StockAdjusted
from orders_inventory.infrastructure.persistence.repositories import (
    SqlCartRepository,
    SqlOrderRepository,
    SqlProductRepository,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.application.fakes import (
    InMemoryCartRepository,
    InMemoryOrderRepository,
    InMemoryProductRepository,
    InMemoryUnitOfWork,
    RecordingEventPublisher,
)


def test_fakes_satisfy_the_ports():
    products: ProductRepository = InMemoryProductRepository()
    orders: OrderRepository = InMemoryOrderRepository()
    carts: CartRepository = InMemoryCartRepository()
    uow: UnitOfWork = InMemoryUnitOfWork()
    assert all(port is not None for port in (products, orders, carts, uow))


def test_sql_adapters_satisfy_the_ports():
    """Asignaciones verificadas por mypy; en ejecución basta con que existan."""
    adapters: list[type[object]] = [
        SqlProductRepository,
        SqlOrderRepository,
        SqlCartRepository,
        SqlAlchemyUnitOfWork,
    ]

    def typed(
        product: SqlProductRepository,
        order: SqlOrderRepository,
        cart: SqlCartRepository,
        uow: SqlAlchemyUnitOfWork,
    ) -> tuple[ProductRepository, OrderRepository, CartRepository, UnitOfWork]:
        return product, order, cart, uow

    assert typed.__name__ == "typed"
    assert len(adapters) == 4


def test_event_publisher_contract():
    publisher = RecordingEventPublisher()
    port: EventPublisher = publisher
    event = StockAdjusted(sku="TSH-001", change=1, on_hand=1, reserved=0, available=1)
    port.publish([event])
    assert publisher.published == [event]
