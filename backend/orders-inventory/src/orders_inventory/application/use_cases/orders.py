"""Casos de uso de las órdenes.

``create_order`` es el corazón de la prevención de sobreventa: bloquea todos los productos de
la orden en una sola consulta ``SELECT ... FOR UPDATE`` ordenada por SKU (dos órdenes con los
mismos productos siempre los bloquean en el mismo orden, así que no se interbloquean) y, con
las filas ya bloqueadas, vuelve a validar precio y stock: el precio de cada línea es el actual
del producto, aunque el cliente haya visto otro antes. Si alguna línea no tiene stock, no se
reserva nada (todo o nada).

La creación exige una ``Idempotency-Key`` (ver ``application.idempotency``): antes de bloquear
productos se toma la clave; si ya tiene una respuesta guardada, se devuelve esa misma (o se
rechaza si el cuerpo es otro) sin crear otra orden. La clave se guarda en la misma transacción
que la orden.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from orders_inventory.application.idempotency import (
    IdempotencyKeyReusedError,
    request_hash,
    validated_key,
)
from orders_inventory.application.ports import (
    DuplicateAggregateError,
    IdempotencyRecord,
    UnitOfWork,
)
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.order import Order, OrderId, OrderPolicy
from orders_inventory.domain.services import place_order
from orders_inventory.domain.value_objects import Quantity, Sku

Clock = Callable[[], datetime]

ORDER_CREATED = 201
"""Estado HTTP con que la API (2.7) responde una creación; se guarda con la clave para
repetir exactamente la misma respuesta."""


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderItem:
    sku: str
    quantity: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateOrder:
    """Lo que pide el cliente: SKU y cantidad de cada línea; los precios los pone la tienda.

    ``idempotency_key`` es obligatoria y no forma parte del cuerpo que se compara.
    """

    idempotency_key: str
    items: Sequence[OrderItem]

    def body(self) -> dict[str, Any]:
        return {"items": [{"sku": item.sku, "quantity": item.quantity} for item in self.items]}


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

    def to_json(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "status": self.status,
            "lines": [
                {
                    "sku": line.sku,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "subtotal": line.subtotal,
                }
                for line in self.lines
            ],
            "total": self.total,
            "currency": self.currency,
            "pay_until": self.pay_until.isoformat(),
        }

    @classmethod
    def from_json(cls, body: Mapping[str, Any]) -> "OrderView":
        return cls(
            order_id=body["order_id"],
            status=body["status"],
            lines=tuple(OrderLineView(**line) for line in body["lines"]),
            total=body["total"],
            currency=body["currency"],
            pay_until=datetime.fromisoformat(body["pay_until"]),
        )


def _replay(stored: IdempotencyRecord, body_hash: str) -> OrderView:
    if stored.request_hash != body_hash:
        raise IdempotencyKeyReusedError(
            f"La clave de idempotencia {stored.key} ya se usó con otro cuerpo"
        )
    return OrderView.from_json(stored.response_body)


@logged_use_case("create_order")
def create_order(
    uow: UnitOfWork, command: CreateOrder, policy: OrderPolicy, clock: Clock = utc_now
) -> OrderView:
    """Crea la orden en PENDING_PAYMENT con su stock reservado hasta ``now + payment_window``.

    ``policy`` llega desde la configuración (``infrastructure.config.order_policy``). Con una
    clave ya usada devuelve la respuesta guardada, sin bloquear productos ni crear otra orden.
    """
    key = validated_key(command.idempotency_key)
    body_hash = request_hash(command.body())
    items = [(Sku(item.sku), Quantity(item.quantity)) for item in command.items]
    with uow:
        stored = uow.idempotency_keys.claim(key)
        if stored is not None:
            return _replay(stored, body_hash)
        products = uow.products.get_many_for_update(sku for sku, _ in items)
        order = place_order(OrderId.new(), items, products, clock(), policy)
        view = OrderView.of(order)
        uow.orders.add(order)
        uow.idempotency_keys.add(
            IdempotencyRecord(key, body_hash, ORDER_CREATED, view.to_json(), view.order_id)
        )
        try:
            uow.commit()
        except DuplicateAggregateError:
            # Respaldo de la clave primaria: otra petición guardó la clave primero.
            stored = uow.idempotency_keys.claim(key)
            if stored is None:
                raise
            return _replay(stored, body_hash)
    return view
