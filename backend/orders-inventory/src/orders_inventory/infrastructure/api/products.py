"""Rutas del catálogo y el stock de productos."""

from fastapi import APIRouter, Response, status

from orders_inventory.application.use_cases import products
from orders_inventory.infrastructure.api.dependencies import CurrentTenant, Uow
from orders_inventory.infrastructure.api.errors import RETRY_AFTER, ErrorResponse, error_responses
from orders_inventory.infrastructure.api.idempotency import REPLAYED, IdempotencyKey, answered
from orders_inventory.infrastructure.api.schemas import (
    PriceIn,
    ProductIn,
    ProductOut,
    StockAdjustmentIn,
)

router = APIRouter(prefix="/products", tags=["productos"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ProductOut,
    responses=error_responses(409, 422, 503),
)
def create_product(body: ProductIn, uow: Uow, tenant: CurrentTenant) -> products.ProductView:
    """Da de alta un producto; 409 si el SKU ya existe y 422 si el precio no está en la moneda
    de la tienda, que es una sola."""
    command = products.CreateProduct(**body.model_dump())
    return products.create_product(uow, command, tenant)


@router.get("", response_model=list[ProductOut])
def list_products(uow: Uow) -> list[products.ProductView]:
    """Catálogo completo con el stock actual, por SKU."""
    return list(products.list_products(uow))


@router.get("/{sku}", response_model=ProductOut, responses=error_responses(404, 422))
def get_product(sku: str, uow: Uow) -> products.ProductView:
    return products.get_product(uow, sku)


@router.post(
    "/{sku}/stock-adjustments",
    status_code=products.STOCK_ADJUSTED,
    response_model=ProductOut,
    responses={
        **error_responses(400, 404, 422),
        200: {"headers": REPLAYED},
        409: {
            "model": ErrorResponse,
            "description": (
                "Se intenta bajar de lo reservado (InsufficientStockError) u otra petición con la "
                "misma clave sigue en curso (IdempotencyKeyInProgressError, con Retry-After); esta "
                "petición no cambia nada"
            ),
            "headers": RETRY_AFTER,
        },
    },
)
def adjust_stock(
    sku: str,
    body: StockAdjustmentIn,
    response: Response,
    uow: Uow,
    idempotency_key: IdempotencyKey = None,
) -> products.ProductView:
    """Suma o resta unidades en bodega, una sola vez por ``Idempotency-Key``.

    400 sin la clave; 409 si se intenta bajar de lo reservado; 422 si la clave ya se usó con otra
    cantidad, otro producto u otra operación. Repetir el ajuste con la misma clave no vuelve a mover
    unidades: responde el producto con su stock actual e ``Idempotent-Replayed: true``. Un ajuste
    rechazado no guarda la clave. Si el primero sigue en curso, responde 409
    ``IdempotencyKeyInProgressError``: hay que repetir la misma petición, con la misma clave,
    después de los segundos de ``Retry-After``.
    """
    command = products.AdjustStock(
        idempotency_key=idempotency_key or "", sku=sku, change=body.change
    )
    return answered(products.adjust_stock(uow, command), response)


@router.put("/{sku}/price", response_model=ProductOut, responses=error_responses(404, 422))
def change_price(sku: str, body: PriceIn, uow: Uow) -> products.ProductView:
    """Cambia el precio; la moneda del producto no cambia nunca."""
    return products.change_price(uow, products.ChangePrice(sku=sku, price=body.price))
