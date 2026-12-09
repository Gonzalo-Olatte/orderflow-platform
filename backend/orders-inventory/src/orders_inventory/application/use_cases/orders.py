"""Casos de uso de las órdenes.

``create_order`` es el corazón de la prevención de sobreventa: bloquea todos los productos de
la orden en una sola consulta ``SELECT ... FOR UPDATE`` ordenada por SKU (dos órdenes con los
mismos productos siempre los bloquean en el mismo orden, así que no se interbloquean) y, con
las filas ya bloqueadas, vuelve a validar precio y stock: el precio de cada línea es el actual
del producto, aunque el cliente haya visto otro antes. Si alguna línea no tiene stock, no se
reserva nada (todo o nada).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from orders_inventory.application.ports import UnitOfWork
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.order import Order, OrderId, OrderPolicy
from orders_inventory.domain.services import place_order
from orders_inventory.domain.value_objects import Quantity, Sku

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderItem:
    sku: str
    quantity: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateOrder:
    """Lo que pide el cliente: SKU y cantidad de cada línea; los precios los pone la tienda."""

    items: Sequence[OrderItem]


@dataclass(frozen=True, slots=True)
class OrderLineView:
    sku: str
    quantity: int
    unit_price: str
    subtotal: str


@dataclass(frozen=True, slots=True)
class OrderView:
    """Una orden lista para responder: estado, líneas con su precio congelado y plazo de pago."""

    order_id: str
    status: str
    lines: tuple[OrderLineView, ...]
    total: str
    currency: str
    pay_until: datetime

    @classmethod
    def of(cls, order: Order) -> "OrderView":
        return cls(
            order_id=str(order.id),
            status=order.status.value,
            lines=tuple(
                OrderLineView(
                    sku=line.sku.value,
                    quantity=line.quantity.value,
                    unit_price=str(line.unit_price.amount),
                    subtotal=str(line.subtotal.amount),
                )
                for line in order.lines
            ),
            total=str(order.total.amount),
            currency=order.currency,
            pay_until=order.pay_until,
        )


@logged_use_case("create_order")
def create_order(
    uow: UnitOfWork, command: CreateOrder, policy: OrderPolicy, clock: Clock = utc_now
) -> OrderView:
    """Crea la orden en PENDING_PAYMENT con su stock reservado hasta ``now + payment_window``.

    ``policy`` llega desde la configuración (``infrastructure.config.order_policy``).
    """
    items = [(Sku(item.sku), Quantity(item.quantity)) for item in command.items]
    with uow:
        products = uow.products.get_many_for_update(sku for sku, _ in items)
        order = place_order(OrderId.new(), items, products, clock(), policy)
        uow.orders.add(order)
        uow.commit()
    return OrderView.of(order)
