"""Los puertos son contratos: mypy verifica que las implementaciones los cumplan.

El comportamiento de los repositorios y la unidad de trabajo se prueba con el contrato
compartido (tests/contracts), contra el fake y contra SQLAlchemy.
"""

from orders_inventory.application.ports import (
    CartRepository,
    EventPublisher,
    IdempotencyKeyRepository,
    OrderRepository,
    Outbox,
    ProductRepository,
    UnitOfWork,
)
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from orders_inventory.infrastructure.persistence.repositories import (
    SqlCartRepository,
    SqlIdempotencyKeyRepository,
    SqlOrderRepository,
    SqlProductRepository,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.application.fakes import (
    InMemoryCartRepository,
    InMemoryIdempotencyKeyRepository,
    InMemoryOrderRepository,
    InMemoryOutbox,
    InMemoryProductRepository,
    InMemoryUnitOfWork,
    RecordingEventPublisher,
)


def test_fakes_satisfy_the_ports():
    products: ProductRepository = InMemoryProductRepository()
    orders: OrderRepository = InMemoryOrderRepository()
    carts: CartRepository = InMemoryCartRepository()
    keys: IdempotencyKeyRepository = InMemoryIdempotencyKeyRepository()
    uow: UnitOfWork = InMemoryUnitOfWork()
    assert all(port is not None for port in (products, orders, carts, keys, uow))


def test_sql_adapters_satisfy_the_ports():
    """Asignaciones verificadas por mypy; en ejecución basta con que existan."""
    adapters: list[type[object]] = [
        SqlProductRepository,
        SqlOrderRepository,
        SqlCartRepository,
        SqlIdempotencyKeyRepository,
        SqlAlchemyUnitOfWork,
    ]

    def typed(
        product: SqlProductRepository,
        order: SqlOrderRepository,
        cart: SqlCartRepository,
        keys: SqlIdempotencyKeyRepository,
        uow: SqlAlchemyUnitOfWork,
    ) -> tuple[
        ProductRepository, OrderRepository, CartRepository, IdempotencyKeyRepository, UnitOfWork
    ]:
        return product, order, cart, keys, uow

    assert typed.__name__ == "typed"
    assert len(adapters) == 5


def test_event_publisher_and_outbox_contracts():
    publisher: EventPublisher = RecordingEventPublisher()
    outbox: Outbox = InMemoryOutbox()
    sql_outbox: type[Outbox] = SqlOutbox
    rabbit: type[EventPublisher] = RabbitMqPublisher
    assert all(port is not None for port in (publisher, outbox, sql_outbox, rabbit))
