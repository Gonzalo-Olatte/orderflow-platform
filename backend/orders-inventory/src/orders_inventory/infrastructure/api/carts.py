"""Rutas del carrito: armarlo, ver los avisos de cambio de precio, aceptarlos y comprarlo.

Un carrito vencido responde 410 en todas sus rutas; uno ya comprado se puede consultar (trae
su ``order_id``), pero cambiarlo o volver a comprarlo responde 409.
"""

from fastapi import APIRouter, Response, status

from orders_inventory.application.use_cases import carts, orders
from orders_inventory.infrastructure.api.dependencies import CurrentTenant, Uow
from orders_inventory.infrastructure.api.errors import (
    RETRY_AFTER,
    ErrorResponse,
    PriceChangedResponse,
    error_responses,
)
from orders_inventory.infrastructure.api.idempotency import REPLAYED, IdempotencyKey, answered
from orders_inventory.infrastructure.api.schemas import (
    CartItemIn,
    CartOut,
    OrderOut,
    PriceAcceptanceIn,
    QuantityIn,
)

router = APIRouter(prefix="/carts", tags=["carrito"])

CHANGES = error_responses(404, 409, 410, 422, 503)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=CartOut,
    responses=error_responses(503),
)
def create_cart(uow: Uow, tenant: CurrentTenant) -> carts.CartView:
    """Abre un carrito vacío; vence si pasa la vigencia que fija la tienda sin cambios."""
    return carts.create_cart(uow, tenant.policies.cart_policy)


@router.get("/{cart_id}", response_model=CartOut, responses=error_responses(404, 410, 422))
def get_cart(cart_id: str, uow: Uow) -> carts.CartView:
    """Cada ítem trae el precio que vio el cliente, el actual y si subió o bajó."""
    return carts.get_cart(uow, cart_id)


@router.post("/{cart_id}/items", response_model=CartOut, responses=CHANGES)
def add_item(cart_id: str, body: CartItemIn, uow: Uow, tenant: CurrentTenant) -> carts.CartView:
    """Agrega el producto al precio actual; si ya estaba, suma la cantidad.

    Un producto que ya estaba conserva el precio que vio el cliente: si cambió, `price_change`
    sigue hasta aceptarlo con `POST /carts/{id}/items/{sku}/price-acceptance`.
    """
    command = carts.CartItemChange(cart_id=cart_id, sku=body.sku, quantity=body.quantity)
    return carts.add_item(uow, command, tenant.policies.cart_policy)


@router.put("/{cart_id}/items/{sku}", response_model=CartOut, responses=CHANGES)
def change_quantity(
    cart_id: str, sku: str, body: QuantityIn, uow: Uow, tenant: CurrentTenant
) -> carts.CartView:
    """Fija la cantidad de un producto del carrito; para quitarlo se usa DELETE."""
    command = carts.CartItemChange(cart_id=cart_id, sku=sku, quantity=body.quantity)
    return carts.change_quantity(uow, command, tenant.policies.cart_policy)


@router.delete("/{cart_id}/items/{sku}", response_model=CartOut, responses=CHANGES)
def remove_item(cart_id: str, sku: str, uow: Uow, tenant: CurrentTenant) -> carts.CartView:
    return carts.remove_item(uow, cart_id, sku, tenant.policies.cart_policy)


@router.post(
    "/{cart_id}/items/{sku}/price-acceptance",
    response_model=CartOut,
    responses={
        **CHANGES,
        409: {
            "model": PriceChangedResponse | ErrorResponse,
            "description": (
                "El precio volvió a cambiar (CartPriceChangedError, con el actual en "
                "`current_price`) o el carrito ya se compró; el carrito no cambia"
            ),
        },
    },
)
def accept_price(
    cart_id: str, sku: str, body: PriceAcceptanceIn, uow: Uow, tenant: CurrentTenant
) -> carts.CartView:
    """El cliente acepta el precio nuevo que vio y el aviso desaparece.

    Si ese precio ya no es el actual, responde 409 con el actual y el carrito no cambia: el cliente
    debe verlo antes de aceptarlo. Repetir la petición es seguro.
    """
    command = carts.AcceptPrice(cart_id=cart_id, sku=sku, price=body.price)
    return carts.accept_price(uow, command, tenant.policies.cart_policy)


@router.post(
    "/{cart_id}/checkout",
    status_code=orders.ORDER_CREATED,
    response_model=OrderOut,
    responses={
        **error_responses(400, 404, 410, 422, 503),
        201: {"headers": REPLAYED},
        409: {
            "model": PriceChangedResponse | ErrorResponse,
            "description": (
                "Cambió algún precio (CartPriceChangedError, con la lista de cambios), falta "
                "stock, el carrito ya se compró u otra petición con la misma clave sigue en curso "
                "(IdempotencyKeyInProgressError, con Retry-After); esta petición no crea ninguna "
                "orden ni reserva nada"
            ),
            "headers": RETRY_AFTER,
        },
    },
)
def checkout(
    cart_id: str,
    tenant: CurrentTenant,
    response: Response,
    uow: Uow,
    idempotency_key: IdempotencyKey = None,
) -> orders.OrderView:
    """Compra el carrito: crea la orden en PENDING_PAYMENT y reserva su stock (todo o nada).

    Exige ``Idempotency-Key`` como ``POST /orders``: repetir la compra con la misma clave
    devuelve la misma orden, con su estado actual y ``Idempotent-Replayed: true``. Si la primera
    sigue en curso, responde 409 ``IdempotencyKeyInProgressError`` con ``Retry-After``.
    """
    command = carts.CheckoutCart(cart_id=cart_id, idempotency_key=idempotency_key or "")
    return answered(carts.checkout_cart(uow, command, tenant.policies.order_policy), response)
