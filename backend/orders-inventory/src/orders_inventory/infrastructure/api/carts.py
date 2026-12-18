"""Rutas del carrito: armarlo, ver los avisos de cambio de precio, aceptarlos y comprarlo.

Un carrito vencido responde 410 en todas sus rutas; uno ya comprado se puede consultar (trae
su ``order_id``), pero cambiarlo o volver a comprarlo responde 409.
"""

from fastapi import APIRouter, Request, Response, status

from orders_inventory.application.use_cases import carts, orders
from orders_inventory.infrastructure.api.dependencies import Uow
from orders_inventory.infrastructure.api.errors import (
    ErrorResponse,
    PriceChangedResponse,
    error_responses,
)
from orders_inventory.infrastructure.api.orders import REPLAYED, IdempotencyKey, answered
from orders_inventory.infrastructure.api.schemas import (
    CartItemIn,
    CartOut,
    OrderOut,
    QuantityIn,
)

router = APIRouter(prefix="/carts", tags=["carrito"])

CHANGES = error_responses(404, 409, 410, 422)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=CartOut)
def create_cart(request: Request, uow: Uow) -> carts.CartView:
    """Abre un carrito vacío; vence si pasa ``CART_TTL_MINUTES`` sin cambios."""
    return carts.create_cart(uow, request.app.state.cart_policy)


@router.get("/{cart_id}", response_model=CartOut, responses=error_responses(404, 410, 422))
def get_cart(cart_id: str, uow: Uow) -> carts.CartView:
    """Cada ítem trae el precio que vio el cliente, el actual y si subió o bajó."""
    return carts.get_cart(uow, cart_id)


@router.post("/{cart_id}/items", response_model=CartOut, responses=CHANGES)
def add_item(cart_id: str, body: CartItemIn, request: Request, uow: Uow) -> carts.CartView:
    """Agrega el producto al precio actual; si ya estaba, suma la cantidad."""
    command = carts.CartItemChange(cart_id=cart_id, sku=body.sku, quantity=body.quantity)
    return carts.add_item(uow, command, request.app.state.cart_policy)


@router.put("/{cart_id}/items/{sku}", response_model=CartOut, responses=CHANGES)
def change_quantity(
    cart_id: str, sku: str, body: QuantityIn, request: Request, uow: Uow
) -> carts.CartView:
    """Fija la cantidad de un producto del carrito; para quitarlo se usa DELETE."""
    command = carts.CartItemChange(cart_id=cart_id, sku=sku, quantity=body.quantity)
    return carts.change_quantity(uow, command, request.app.state.cart_policy)


@router.delete("/{cart_id}/items/{sku}", response_model=CartOut, responses=CHANGES)
def remove_item(cart_id: str, sku: str, request: Request, uow: Uow) -> carts.CartView:
    return carts.remove_item(uow, cart_id, sku, request.app.state.cart_policy)


@router.post("/{cart_id}/items/{sku}/price-acceptance", response_model=CartOut, responses=CHANGES)
def accept_price(cart_id: str, sku: str, request: Request, uow: Uow) -> carts.CartView:
    """El cliente acepta el precio actual del producto y el aviso desaparece."""
    return carts.accept_price(uow, cart_id, sku, request.app.state.cart_policy)


@router.post(
    "/{cart_id}/checkout",
    status_code=orders.ORDER_CREATED,
    response_model=OrderOut,
    responses={
        **error_responses(400, 404, 410, 422),
        201: {"headers": REPLAYED},
        409: {
            "model": PriceChangedResponse | ErrorResponse,
            "description": (
                "Cambió algún precio (CartPriceChangedError, con la lista de cambios), falta "
                "stock o el carrito ya se compró; no se crea la orden ni se reserva nada"
            ),
        },
    },
)
def checkout(
    cart_id: str,
    request: Request,
    response: Response,
    uow: Uow,
    idempotency_key: IdempotencyKey = None,
) -> orders.OrderView:
    """Compra el carrito: crea la orden en PENDING_PAYMENT y reserva su stock (todo o nada).

    Exige ``Idempotency-Key`` como ``POST /orders``: repetir la compra con la misma clave
    devuelve la misma orden, con su estado actual y ``Idempotent-Replayed: true``.
    """
    command = carts.CheckoutCart(cart_id=cart_id, idempotency_key=idempotency_key or "")
    return answered(carts.checkout_cart(uow, command, request.app.state.order_policy), response)
