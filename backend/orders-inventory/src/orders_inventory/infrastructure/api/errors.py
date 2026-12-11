"""Traducción de los errores de dominio a respuestas HTTP.

Una sola tabla decide el estado de cada error. Se busca la clase del error y, si no está, sus
clases base en orden: un error de dominio nuevo que no figure aquí responde 422 (la petición
no cumple una regla del negocio) hasta que se le asigne otro estado. Los errores de
validación de FastAPI (cuerpo o parámetros con forma incorrecta) también responden 422, con
su propio formato ``{"detail": [...]}``.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from orders_inventory.application.idempotency import InvalidIdempotencyKeyError
from orders_inventory.domain.errors import (
    CartExpiredError,
    CartNotFoundError,
    CartPriceChangedError,
    DomainError,
    InsufficientStockError,
    InvalidCartStateError,
    InvalidOrderTransitionError,
    InvalidStockOperationError,
    OrderNotFoundError,
    PaymentConflictError,
    ProductAlreadyExistsError,
    ProductNotFoundError,
    RetractPeriodExpiredError,
)

STATUS_BY_ERROR: dict[type[DomainError], int] = {
    InvalidIdempotencyKeyError: 400,
    ProductNotFoundError: 404,
    OrderNotFoundError: 404,
    CartNotFoundError: 404,
    InsufficientStockError: 409,
    InvalidStockOperationError: 409,
    InvalidOrderTransitionError: 409,
    ProductAlreadyExistsError: 409,
    InvalidCartStateError: 409,
    CartPriceChangedError: 409,
    RetractPeriodExpiredError: 409,
    PaymentConflictError: 409,
    CartExpiredError: 410,
    DomainError: 422,
}


class ErrorResponse(BaseModel):
    """Cuerpo de toda respuesta de error de dominio."""

    error: str = Field(description="Tipo del error", examples=["InsufficientStockError"])
    detail: str = Field(
        description="Mensaje para el cliente",
        examples=["Stock insuficiente para MUG-002: pedido 3, disponible 1"],
    )


class PriceChangeOut(BaseModel):
    sku: str = Field(examples=["TSH-001"])
    seen_price: str = Field(description="Precio que vio el cliente", examples=["9990"])
    seen_currency: str = Field(examples=["CLP"])
    current_price: str = Field(description="Precio actual del catálogo", examples=["10990"])
    current_currency: str = Field(examples=["CLP"])


class PriceChangedResponse(ErrorResponse):
    """409 al comprar un carrito con precios desactualizados: qué cambió en cada producto."""

    changes: list[PriceChangeOut]


def status_for(error: DomainError) -> int:
    """El estado de la clase más específica del error que figure en la tabla."""
    return next(STATUS_BY_ERROR[cls] for cls in type(error).__mro__ if cls in STATUS_BY_ERROR)


def error_responses(*statuses: int) -> dict[int | str, dict[str, object]]:
    """Respuestas de error que una ruta declara en OpenAPI."""
    descriptions = {
        400: "Falta el header o no es válido",
        404: "No existe",
        409: "Conflicto con el estado actual; nada cambia",
        410: "El carrito venció",
        422: "La petición no cumple una regla del negocio o del esquema",
    }
    return {
        status: {"model": ErrorResponse, "description": descriptions[status]} for status in statuses
    }


def domain_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, DomainError)
    body = ErrorResponse(error=type(error).__name__, detail=str(error))
    if isinstance(error, CartPriceChangedError):
        changes = [
            PriceChangeOut(
                sku=change.sku.value,
                seen_price=str(change.seen.amount),
                seen_currency=change.seen.currency,
                current_price=str(change.current.amount),
                current_currency=change.current.currency,
            )
            for change in error.changes
        ]
        body = PriceChangedResponse(**body.model_dump(), changes=changes)
    return JSONResponse(status_code=status_for(error), content=body.model_dump())


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error_handler)
