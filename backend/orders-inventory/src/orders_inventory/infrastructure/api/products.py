"""Rutas del catálogo y el stock de productos."""

from fastapi import APIRouter, Request, status

from orders_inventory.application.use_cases import products
from orders_inventory.infrastructure.api.dependencies import Uow
from orders_inventory.infrastructure.api.errors import error_responses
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
    responses=error_responses(409, 422),
)
def create_product(body: ProductIn, uow: Uow, request: Request) -> products.ProductView:
    """Da de alta un producto; 409 si el SKU ya existe y 422 si el precio no está en la moneda
    de la tienda, que es una sola."""
    command = products.CreateProduct(**body.model_dump())
    return products.create_product(uow, command, request.app.state.tenant)


@router.get("", response_model=list[ProductOut])
def list_products(uow: Uow) -> list[products.ProductView]:
    """Catálogo completo con el stock actual, por SKU."""
    return list(products.list_products(uow))


@router.get("/{sku}", response_model=ProductOut, responses=error_responses(404, 422))
def get_product(sku: str, uow: Uow) -> products.ProductView:
    return products.get_product(uow, sku)


@router.post(
    "/{sku}/stock-adjustments",
    response_model=ProductOut,
    responses=error_responses(404, 409, 422),
)
def adjust_stock(sku: str, body: StockAdjustmentIn, uow: Uow) -> products.ProductView:
    """Suma o resta unidades en bodega; 409 si se intenta bajar de lo reservado."""
    return products.adjust_stock(uow, products.AdjustStock(sku=sku, change=body.change))


@router.put("/{sku}/price", response_model=ProductOut, responses=error_responses(404, 422))
def change_price(sku: str, body: PriceIn, uow: Uow) -> products.ProductView:
    """Cambia el precio; la moneda del producto no cambia nunca."""
    return products.change_price(uow, products.ChangePrice(sku=sku, price=body.price))
