"""Traducción de los errores a respuestas HTTP, con el mismo cuerpo que orders-inventory.

Todo error de la petición responde ``{"error", "detail"}``: los de dominio (con el estado que fija
``STATUS_BY_ERROR``, buscando la clase del error y luego sus bases), los de validación del esquema
(422, ``InvalidRequestError``) y los del propio framework (un JSON ilegible, una ruta o un método
que no existen). El mensaje de validación nombra el campo, pero nunca repite el valor recibido.

Un almacén que no responde da 503. El detalle del driver puede nombrar hosts internos: queda en el
log de la sección de la API que falló (según el tag de la ruta), no en la respuesta. Una ruta
sin un tag conocido usa ``UNAVAILABLE_DEFAULT``.
"""

import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.errors import (
    CatalogAttributeNotFoundError,
    CatalogProductAlreadyExistsError,
    CatalogProductNotFoundError,
    CatalogUpdateConflictError,
    DomainError,
    OrderTimelineNotFoundError,
)

TIMELINE_TAG = "auditoría"
CATALOG_TAG = "catálogo"
BRAND_TAG = "marca"

STATUS_BY_ERROR: dict[type[DomainError], int] = {
    OrderTimelineNotFoundError: 404,
    CatalogProductNotFoundError: 404,
    CatalogAttributeNotFoundError: 404,
    CatalogProductAlreadyExistsError: 409,
    CatalogUpdateConflictError: 409,
    DomainError: 422,
}

# Por tag de la ruta: logger, mensaje del log y detalle de la respuesta 503.
UNAVAILABLE = {
    TIMELINE_TAG: (
        logging.getLogger("audit_catalog.timeline"),
        "timeline.store.unavailable",
        "La auditoría no está disponible; reintentar",
    ),
    CATALOG_TAG: (
        logging.getLogger("audit_catalog.catalog"),
        "catalog.store.unavailable",
        "El catálogo no está disponible; reintentar",
    ),
    BRAND_TAG: (
        logging.getLogger("audit_catalog.brand"),
        "brand.store.unavailable",
        "La marca no está disponible; reintentar",
    ),
}


UNAVAILABLE_DEFAULT = (
    logging.getLogger("audit_catalog.api"),
    "api.store.unavailable",
    "El servicio no está disponible; reintentar",
)


BODY_ERRORS = {
    "400": "El cuerpo no es JSON legible",
    "413": "El cuerpo supera el tamaño máximo",
}


class ErrorResponse(BaseModel):
    """Cuerpo de toda respuesta a una petición que no se pudo cumplir."""

    error: str = Field(description="Tipo del error", examples=["CatalogProductNotFoundError"])
    detail: str = Field(description="Mensaje para el cliente")


def error_responses(*statuses: int) -> dict[int | str, dict[str, object]]:
    """Respuestas de error que una ruta declara en OpenAPI."""
    descriptions = {
        404: "No existe",
        409: "Conflicto con el estado actual; nada cambia",
        422: "La petición no cumple una regla del negocio o del esquema",
        503: "MongoDB no responde; reintentar",
    }
    return {
        status: {"model": ErrorResponse, "description": descriptions[status]} for status in statuses
    }


def status_for(error: DomainError) -> int:
    """El estado de la clase más específica del error que figure en la tabla."""
    return next(STATUS_BY_ERROR[cls] for cls in type(error).__mro__ if cls in STATUS_BY_ERROR)


def _response(status: int, error: str, detail: str) -> JSONResponse:
    body = ErrorResponse(error=error, detail=detail)
    return JSONResponse(status_code=status, content=body.model_dump())


def domain_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, DomainError)
    return _response(status_for(error), type(error).__name__, str(error))


def validation_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    detail = "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors()
    )
    return _response(422, "InvalidRequestError", detail)


def http_error_handler(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    name = HTTPStatus(error.status_code).phrase.replace(" ", "")
    response = _response(error.status_code, name, str(error.detail))
    response.headers.update(error.headers or {})  # Allow en un 405
    return response


def unavailable_handler(request: Request, error: Exception) -> JSONResponse:
    route = request.scope.get("route")
    tags = getattr(route, "tags", None) or []
    logger, message, detail = next(
        (UNAVAILABLE[tag] for tag in tags if tag in UNAVAILABLE), UNAVAILABLE_DEFAULT
    )
    logger.warning(message, extra={"error": str(error)})
    return _response(503, type(error).__name__, detail)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(HTTPException, http_error_handler)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(StoreUnavailableError, unavailable_handler)


def document_body_errors(app: FastAPI) -> None:
    """Declara en OpenAPI lo que toda ruta con cuerpo puede responder antes de validarlo."""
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
        return document

    app.openapi = openapi  # type: ignore[method-assign]
