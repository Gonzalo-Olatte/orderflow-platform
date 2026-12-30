"""Traducción de los errores de dominio a respuestas HTTP.

Una sola tabla decide el estado de cada error. Se busca la clase del error y, si no está, sus
clases base en orden: un error de dominio nuevo que no figure aquí responde 422 (la petición
no cumple una regla del negocio) hasta que se le asigne otro estado.

Todo error de la petición usa el mismo cuerpo, ``ErrorResponse``: también los de validación del
esquema (422, ``InvalidRequestError``) y los del propio framework (un JSON ilegible, una ruta o
un método que no existen). El mensaje nombra el campo, pero nunca repite el valor recibido: un
NaN o un texto con Unicode inválido no se pueden escribir en una respuesta JSON.
"""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from orders_inventory.application.idempotency import (
    IdempotencyKeyInProgressError,
    InvalidIdempotencyKeyError,
)
from orders_inventory.application.ports import (
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
)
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
    PaymentInProgressError,
    PaymentMismatchError,
    ProductAlreadyExistsError,
    ProductNotFoundError,
    RetractPeriodExpiredError,
    TenantNotFoundError,
)

STATUS_BY_ERROR: dict[type[DomainError], int] = {
    InvalidIdempotencyKeyError: 400,
    ProductNotFoundError: 404,
    OrderNotFoundError: 404,
    CartNotFoundError: 404,
    TenantNotFoundError: 404,
    IdempotencyKeyInProgressError: 409,
    InsufficientStockError: 409,
    InvalidStockOperationError: 409,
    InvalidOrderTransitionError: 409,
    ProductAlreadyExistsError: 409,
    InvalidCartStateError: 409,
    CartPriceChangedError: 409,
    RetractPeriodExpiredError: 409,
    PaymentConflictError: 409,
    PaymentInProgressError: 409,
    PaymentMismatchError: 502,
    PaymentNotCompletedError: 409,
    CartExpiredError: 410,
    PaymentGatewayUnavailableError: 503,
    DomainError: 422,
}

RETRY_AFTER_HEADER = "Retry-After"
RETRY_AFTER_SECONDS: dict[type[DomainError], int] = {IdempotencyKeyInProgressError: 1}
"""Errores que se resuelven solos al repetir la misma petición, y cuánto esperar antes. Crear una
orden o ajustar el stock toma milisegundos; un segundo es el mínimo útil que admite la cabecera."""

RETRY_AFTER: dict[str, dict[str, object]] = {
    RETRY_AFTER_HEADER: {
        "description": "Segundos que conviene esperar antes de repetir la misma petición con la "
        "misma clave. Solo viene con `IdempotencyKeyInProgressError`",
        "schema": {"type": "integer", "minimum": 1},
    }
}

BODY_ERRORS = {
    "400": "El cuerpo no es JSON legible",
    "413": "El cuerpo supera el tamaño máximo",
}


class ErrorResponse(BaseModel):
    """Cuerpo de toda respuesta a una petición que no se pudo cumplir."""

    error: str = Field(description="Tipo del error", examples=["InsufficientStockError"])
    detail: str = Field(
        description="Mensaje para el cliente",
        examples=["Stock insuficiente para MUG-002: pedido 3, disponible 1"],
    )


GATEWAY_UNAVAILABLE: dict[str, object] = {
    "model": ErrorResponse,
    "description": "La pasarela no responde; repetir la petición es seguro",
}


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
        503: "El tenant de la tienda aún no se creó (orders-inventory-tenant)",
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
    wait = RETRY_AFTER_SECONDS.get(type(error))
    headers = None if wait is None else {RETRY_AFTER_HEADER: str(wait)}
    return JSONResponse(status_code=status_for(error), content=body.model_dump(), headers=headers)


def validation_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    detail = "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors()
    )
    body = ErrorResponse(error="InvalidRequestError", detail=detail)
    return JSONResponse(status_code=422, content=body.model_dump())


def http_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    name = HTTPStatus(error.status_code).phrase.replace(" ", "")
    body = ErrorResponse(error=name, detail=error.detail)
    return JSONResponse(
        status_code=error.status_code, content=body.model_dump(), headers=error.headers
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(HTTPException, http_error_handler)
    app.add_exception_handler(DomainError, domain_error_handler)


def document_contract(app: FastAPI) -> None:
    """Completa en OpenAPI lo que FastAPI no puede deducir del código.

    Toda ruta con cuerpo puede responder ``BODY_ERRORS`` antes de validarlo. ``Idempotency-Key`` es
    obligatoria: las rutas la reciben opcional solo para responder 400 con un mensaje propio, y sin
    esta corrección un cliente generado dejaría omitirla.
    """
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        document = generate()
        content = {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}
        for path in document["paths"].values():
            for operation in path.values():
                if "requestBody" in operation:
                    for status, description in BODY_ERRORS.items():
                        operation["responses"].setdefault(
                            status, {"description": description, "content": content}
                        )
                for parameter in operation.get("parameters", []):
                    if parameter["name"] == "Idempotency-Key":
                        parameter["required"] = True
                        schema = parameter["schema"]
                        schema.pop("anyOf", None)
                        schema["type"] = "string"
        return document

    app.openapi = openapi  # type: ignore[method-assign]
