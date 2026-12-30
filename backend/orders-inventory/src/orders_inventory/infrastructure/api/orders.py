"""Rutas de las órdenes: crear (con ``Idempotency-Key``), listar, consultar, cancelar y su ciclo de
vida (pago, despacho, entrega, entrega fallida, retracto y devolución)."""

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from orders_inventory.application.use_cases import orders
from orders_inventory.domain.order import OrderStatus
from orders_inventory.infrastructure.api.dependencies import CurrentTenant, Gateway, Uow
from orders_inventory.infrastructure.api.errors import (
    GATEWAY_UNAVAILABLE,
    RETRY_AFTER,
    ErrorResponse,
    error_responses,
)
from orders_inventory.infrastructure.api.idempotency import REPLAYED, IdempotencyKey, answered
from orders_inventory.infrastructure.api.schemas import (
    CancellationIn,
    DeliveryFailureIn,
    DispatchIn,
    OrderIn,
    OrderOut,
    OrderPageOut,
    PaymentIn,
    PaymentOut,
    PaymentTransactionOut,
)

router = APIRouter(prefix="/orders", tags=["órdenes"])

MAX_PAGE_SIZE = 100


@router.post(
    "",
    status_code=orders.ORDER_CREATED,
    response_model=OrderOut,
    responses={
        **error_responses(400, 404, 422, 503),
        201: {"headers": REPLAYED},
        409: {
            "model": ErrorResponse,
            "description": (
                "Falta stock (InsufficientStockError) u otra petición con la misma clave sigue en "
                "curso (IdempotencyKeyInProgressError, con Retry-After); nada cambia"
            ),
            "headers": RETRY_AFTER,
        },
    },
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
    reserva); 422 si la clave ya se usó con otros datos o hay más líneas que el máximo de la
    tienda. Con una clave ya usada responde la misma orden con su estado actual y el encabezado
    ``Idempotent-Replayed: true``. Si la primera petición con esa clave sigue en curso, responde
    409 ``IdempotencyKeyInProgressError`` sin esperarla: hay que repetir la misma petición, con la
    misma clave, después de los segundos de ``Retry-After``.
    """
    command = orders.CreateOrder(
        idempotency_key=idempotency_key or "",
        items=[orders.OrderItem(sku=item.sku, quantity=item.quantity) for item in body.items],
    )
    return answered(orders.create_order(uow, command, tenant.policies.order_policy), response)


@router.get("", response_model=OrderPageOut, responses=error_responses(422))
def list_orders(
    uow: Uow,
    statuses: Annotated[
        list[OrderStatus],
        Query(
            alias="status",
            default_factory=list,
            description="Solo las órdenes en este estado; se repite para pedir varios "
            "(`status=DELIVERED&status=RETURNED`). Sin él, todas",
        ),
    ],
    after: Annotated[
        str | None,
        Query(description="`next_after` de la página anterior: el id de su última orden"),
    ] = None,
    limit: Annotated[
        int, Query(ge=1, le=MAX_PAGE_SIZE, description="Órdenes por página")
    ] = orders.DEFAULT_PAGE_SIZE,
) -> orders.OrderPage:
    """Las órdenes de la más nueva a la más antigua, por páginas.

    Una orden nueva aparece al volver a pedir la primera página: no hace que se repitan ni se
    salten las que ya estaban. Con un filtro, una orden que cambia de estado entre dos páginas
    entra o sale de la lista. 422 si `after` no es una orden.
    """
    return orders.list_orders(uow, orders.ListOrders(statuses=statuses, after=after, limit=limit))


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
    """Cancela y libera la reserva.

    409 si ya estaba cancelada, si su estado no lo permite o si tiene un pago en curso.
    """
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
    `POST /orders/{id}/payment`. 409 si la orden no espera pago, su plazo venció o tiene un pago
    en curso. Cada llamada crea otra transacción: sirve para reintentar.
    """
    return orders.start_payment(uow, gateway, order_id)


@router.post(
    "/{order_id}/payment",
    response_model=PaymentOut,
    responses={
        **error_responses(404, 409, 422),
        409: {
            "model": ErrorResponse,
            "description": "La orden no se puede pagar (cancelada, vencida, pagada u otro pago en "
            "curso), la transacción es de otra orden, el cliente no respondió en la pasarela o la "
            "transacción venció: no se cobra nada",
        },
        502: {
            "model": ErrorResponse,
            "description": "La pasarela informó un pago de otra orden o por otro monto: no se "
            "registra y la orden queda con el pago en curso hasta revisarlo",
        },
        503: GATEWAY_UNAVAILABLE,
    },
)
def confirm_payment(
    order_id: str, body: PaymentIn, uow: Uow, gateway: Gateway
) -> orders.PaymentView:
    """Cobra la transacción que el cliente respondió en la pasarela y aplica el resultado.

    `ACCEPTED` deja la orden en AWAITING_DISPATCH; `REJECTED` la cancela y libera su reserva.
    Antes de cobrar comprueba que la orden se pueda pagar y la deja con el pago en curso: hasta
    el resultado no vence, no se cancela y no admite otro pago. Repetir la misma confirmación
    devuelve el resultado ya registrado. 422 si la tienda no creó una transacción con ese token.
    """
    return orders.confirm_payment(
        uow, gateway, orders.ConfirmPayment(order_id=order_id, token=body.token)
    )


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
    "/{order_id}/fail-delivery",
    response_model=OrderOut,
    responses=error_responses(404, 409, 422),
)
def fail_delivery(order_id: str, body: DeliveryFailureIn, uow: Uow) -> orders.OrderView:
    """El courier dio la entrega por fallida (DELIVERY_FAILED). El stock no cambia.

    Los nuevos intentos del courier no se registran: la orden sigue en IN_DISPATCH. Un paquete
    perdido (LOST) se reembolsa ahora; los demás, cuando vuelven y se registran con
    `POST /orders/{id}/receive-return`. Si se pierde en el viaje de vuelta, se registra aquí con
    LOST. 409 si la orden no está en despacho ni esperando ese paquete.
    """
    return orders.fail_delivery(uow, orders.FailDelivery(order_id=order_id, reason=body.reason))


@router.post(
    "/{order_id}/retract", response_model=OrderOut, responses=error_responses(404, 409, 422)
)
def retract_order(order_id: str, uow: Uow) -> orders.OrderView:
    """Acepta el retracto (RETURN_PENDING): el cliente debe devolver el producto.

    El reembolso se pide y las unidades vuelven al stock al recibir el producto, con
    `POST /orders/{id}/receive-return`. 409 si el plazo de retracto terminó o la orden no está
    entregada.
    """
    return orders.retract_order(uow, order_id)


@router.post(
    "/{order_id}/receive-return",
    response_model=OrderOut,
    responses=error_responses(404, 409, 422),
)
def receive_return(order_id: str, uow: Uow) -> orders.OrderView:
    """La bodega recibió y revisó el producto (RETURNED): vuelve al stock y se reembolsa.

    Sirve para un retracto aceptado y para una entrega fallida. Un paquete que se dio por perdido
    ya se reembolsó: solo vuelve al stock.

    409 si la orden no espera una devolución o si ya se recibió.
    """
    return orders.receive_return(uow, order_id)
