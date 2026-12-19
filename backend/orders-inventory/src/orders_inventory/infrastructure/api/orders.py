"""Rutas de las órdenes: crear (con ``Idempotency-Key``), consultar, cancelar y su ciclo de
vida (pago, despacho, entrega y retracto)."""

from typing import Annotated

from fastapi import APIRouter, Header, Response, status

from orders_inventory.application.ports import PaymentResult
from orders_inventory.application.use_cases import orders
from orders_inventory.infrastructure.api.dependencies import CurrentTenant, Gateway, Uow
from orders_inventory.infrastructure.api.errors import (
    GATEWAY_UNAVAILABLE,
    ErrorResponse,
    error_responses,
)
from orders_inventory.infrastructure.api.schemas import (
    CancellationIn,
    DispatchIn,
    OrderIn,
    OrderOut,
    PaymentIn,
    PaymentOut,
    PaymentTransactionOut,
)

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

REPLAYED_HEADER = "Idempotent-Replayed"
REPLAYED = {
    REPLAYED_HEADER: {
        "description": "true cuando la clave ya se había usado: la orden es la de entonces, "
        "con su estado actual, y no se creó otra",
        "schema": {"type": "string", "enum": ["true"]},
    }
}


def answered(view: orders.OrderView, response: Response) -> orders.OrderView:
    """Marca con ``Idempotent-Replayed`` la respuesta a una clave repetida."""
    if view.replayed:
        response.headers[REPLAYED_HEADER] = "true"
    return view


@router.post(
    "",
    status_code=orders.ORDER_CREATED,
    response_model=OrderOut,
    responses={**error_responses(400, 404, 409, 422, 503), 201: {"headers": REPLAYED}},
)
def create_order(
    body: OrderIn,
    tenant: CurrentTenant,
    response: Response,
    uow: Uow,
    idempotency_key: IdempotencyKey = None,
) -> orders.OrderView:
    """Crea la orden en PENDING_PAYMENT y reserva su stock (todo o nada).

    400 sin ``Idempotency-Key``; 404 si un SKU no existe; 409 si falta stock (nada se
    reserva); 422 si la clave ya se usó con otro cuerpo o hay más líneas que el máximo de la
    tienda. Con una clave ya usada responde la
    misma orden con su estado actual y el encabezado ``Idempotent-Replayed: true``.
    """
    command = orders.CreateOrder(
        idempotency_key=idempotency_key or "",
        items=[orders.OrderItem(sku=item.sku, quantity=item.quantity) for item in body.items],
    )
    return answered(orders.create_order(uow, command, tenant.policies.order_policy), response)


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


@router.post(
    "/{order_id}/payment-transactions",
    response_model=PaymentTransactionOut,
    status_code=status.HTTP_201_CREATED,
    responses={**error_responses(404, 409, 422), 503: GATEWAY_UNAVAILABLE},
)
def start_payment(order_id: str, uow: Uow, gateway: Gateway) -> orders.PaymentTransactionView:
    """Crea en la pasarela una transacción por el total de la orden, sin cobrar nada.

    El cliente la paga en `url` con el `token` y la tienda la confirma con
    `POST /orders/{id}/payment`. 409 si la orden no espera pago o su plazo venció. Cada llamada
    crea otra transacción: sirve para reintentar.
    """
    return orders.start_payment(uow, gateway, order_id)


@router.post(
    "/{order_id}/payment",
    response_model=PaymentOut,
    responses={
        202: {
            "model": PaymentOut,
            "description": (
                "Pago tardío, sobre una orden cancelada, duplicado o por un monto distinto al "
                "total: se pide devolver lo cobrado (RefundRequested). Con otro monto, la orden "
                "sigue pendiente. Si llegó tarde a una orden que esperaba el pago, la orden "
                "se vence (CANCELLED, PAYMENT_EXPIRED) y libera su reserva"
            ),
        },
        **error_responses(404, 409, 422),
        409: {
            "model": ErrorResponse,
            "description": "La transacción es de otra orden, el cliente aún no responde en la "
            "pasarela o venció: no se cobra nada",
        },
        503: GATEWAY_UNAVAILABLE,
    },
)
def confirm_payment(
    order_id: str, body: PaymentIn, response: Response, uow: Uow, gateway: Gateway
) -> orders.PaymentView:
    """Confirma la transacción en la pasarela, comprueba el monto y lo aplica a la orden.

    200 si el pago se aplicó (AWAITING_DISPATCH) o se rechazó (la orden se cancela y libera su
    reserva); 202 si llegó tarde, la orden ya estaba cancelada o pagada con otro pago, o se cobró
    un monto distinto al total (se pide el reembolso; si llegó tarde a una orden pendiente, la
    orden además se vence). Repetir la misma confirmación devuelve el resultado ya registrado. 422
    si la tienda no creó una transacción con ese token.
    """
    view = orders.confirm_payment(
        uow, gateway, orders.ConfirmPayment(order_id=order_id, token=body.token)
    )
    if view.result == PaymentResult.REFUND_REQUESTED:
        response.status_code = status.HTTP_202_ACCEPTED
    return view


@router.post(
    "/{order_id}/dispatch", response_model=OrderOut, responses=error_responses(404, 409, 422, 503)
)
def dispatch_order(
    order_id: str, body: DispatchIn, uow: Uow, tenant: CurrentTenant
) -> orders.OrderView:
    """Entrega la orden pagada al courier (IN_DISPATCH): sus unidades salen de la bodega.

    422 si la tienda no despacha con ese courier.
    """
    command = orders.DispatchOrder(
        order_id=order_id, courier=body.courier, tracking_number=body.tracking_number
    )
    return orders.dispatch_order(uow, command, tenant.policies.order_policy)


@router.post(
    "/{order_id}/deliver", response_model=OrderOut, responses=error_responses(404, 409, 422, 503)
)
def deliver_order(order_id: str, uow: Uow, tenant: CurrentTenant) -> orders.OrderView:
    """Marca la orden entregada (DELIVERED) y fija ``retract_until`` según la política."""
    return orders.deliver_order(uow, order_id, tenant.policies.order_policy)


@router.post(
    "/{order_id}/retract", response_model=OrderOut, responses=error_responses(404, 409, 422)
)
def retract_order(order_id: str, uow: Uow) -> orders.OrderView:
    """Acepta el retracto (RETURNED): reingresa las unidades y pide el reembolso.

    409 si el plazo de retracto terminó o la orden no está entregada.
    """
    return orders.retract_order(uow, order_id)
