"""Rutas de las órdenes: crear (con ``Idempotency-Key``), consultar y cancelar."""

from typing import Annotated

from fastapi import APIRouter, Header, Request, status

from orders_inventory.application.use_cases import orders
from orders_inventory.infrastructure.api.dependencies import Uow
from orders_inventory.infrastructure.api.errors import error_responses
from orders_inventory.infrastructure.api.schemas import CancellationIn, OrderIn, OrderOut

router = APIRouter(prefix="/orders", tags=["órdenes"])

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "Obligatoria. Clave única del cliente (1 a 255 caracteres ASCII visibles): repetir "
            "la petición con la misma clave y el mismo cuerpo devuelve la misma orden; con otro "
            "cuerpo, 422."
        ),
        examples=["9b2f7c1e-checkout-42"],
    ),
]


@router.post(
    "",
    status_code=orders.ORDER_CREATED,
    response_model=OrderOut,
    responses=error_responses(400, 404, 409, 422),
)
def create_order(
    body: OrderIn, request: Request, uow: Uow, idempotency_key: IdempotencyKey = None
) -> orders.OrderView:
    """Crea la orden en PENDING_PAYMENT y reserva su stock (todo o nada).

    400 sin ``Idempotency-Key``; 404 si un SKU no existe; 409 si falta stock (nada se
    reserva); 422 si la clave ya se usó con otro cuerpo.
    """
    command = orders.CreateOrder(
        idempotency_key=idempotency_key or "",
        items=[orders.OrderItem(sku=item.sku, quantity=item.quantity) for item in body.items],
    )
    return orders.create_order(uow, command, request.app.state.order_policy)


@router.get("/{order_id}", response_model=OrderOut, responses=error_responses(404, 422))
def get_order(order_id: str, uow: Uow) -> orders.OrderView:
    return orders.get_order(uow, order_id)


@router.post(
    "/{order_id}/cancellation",
    response_model=OrderOut,
    status_code=status.HTTP_200_OK,
    responses=error_responses(404, 409, 422),
)
def cancel_order(order_id: str, body: CancellationIn, uow: Uow) -> orders.OrderView:
    """Cancela y libera la reserva; 409 si ya estaba cancelada o en un estado que no lo permite."""
    return orders.cancel_order(uow, orders.CancelOrder(order_id=order_id, reason=body.reason))
