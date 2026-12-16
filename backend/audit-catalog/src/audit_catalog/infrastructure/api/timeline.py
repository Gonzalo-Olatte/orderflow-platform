"""``GET /orders/{order_id}/timeline``: la línea de tiempo de auditoría de una orden.

Los errores responden con el mismo cuerpo que orders-inventory, ``{"error", "detail"}``: 404 si
no hay eventos de la orden y 503 si MongoDB no responde dentro del tope de tiempo del cliente.
"""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from audit_catalog.application.ports import OrderEventReader, StoreUnavailableError
from audit_catalog.application.use_cases.timeline import get_order_timeline
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import RecordedEvent, canonical_order_id

logger = logging.getLogger("audit_catalog.timeline")


class ErrorResponse(BaseModel):
    """Cuerpo de toda respuesta a una petición que no se pudo cumplir."""

    error: str = Field(description="Tipo del error", examples=["OrderTimelineNotFoundError"])
    detail: str = Field(description="Mensaje para el cliente")


class TimelineEvent(BaseModel):
    event_id: str
    event_type: str = Field(examples=["OrderCancelled"])
    event_version: int
    position: int | None = Field(
        description="Orden de publicación en orders-inventory; null en eventos antiguos"
    )
    occurred_at: datetime = Field(description="Cuándo ocurrió en orders-inventory")
    recorded_at: datetime = Field(description="Cuándo lo registró la auditoría")
    correlation_id: str | None = Field(description="Petición que originó el cambio")
    payload: dict[str, Any]


class OrderTimeline(BaseModel):
    order_id: str
    events: list[TimelineEvent] = Field(description="En el orden en que ocurrieron")


def to_timeline_event(recorded: RecordedEvent) -> TimelineEvent:
    event = recorded.event
    return TimelineEvent(
        event_id=str(event.event_id),
        event_type=event.event_type,
        event_version=event.event_version,
        position=event.position,
        occurred_at=event.occurred_at,
        recorded_at=recorded.recorded_at,
        correlation_id=event.correlation_id,
        payload=dict(event.payload),
    )


def not_found_handler(_: Request, error: Exception) -> JSONResponse:
    body = ErrorResponse(error=type(error).__name__, detail=str(error))
    return JSONResponse(status_code=404, content=body.model_dump())


def unavailable_handler(_: Request, error: Exception) -> JSONResponse:
    # El detalle del driver puede nombrar hosts internos: queda en el log, no en la respuesta.
    logger.warning("timeline.store.unavailable", extra={"error": str(error)})
    body = ErrorResponse(
        error=type(error).__name__, detail="La auditoría no está disponible; reintentar"
    )
    return JSONResponse(status_code=503, content=body.model_dump())


def timeline_router(reader: OrderEventReader) -> APIRouter:
    router = APIRouter(tags=["auditoría"])

    @router.get(
        "/orders/{order_id}/timeline",
        responses={
            404: {"model": ErrorResponse, "description": "No hay eventos de la orden"},
            503: {"model": ErrorResponse, "description": "MongoDB no responde"},
        },
    )
    def order_timeline(order_id: str) -> OrderTimeline:
        """Los eventos de la orden en el orden en que ocurrieron (por ``position``).

        404 cuando no hay ningún evento: la auditoría no distingue una orden inexistente de una
        cuyos eventos todavía no llegan.
        """
        events = get_order_timeline(reader, order_id)
        return OrderTimeline(
            order_id=canonical_order_id(order_id),
            events=[to_timeline_event(event) for event in events],
        )

    return router


def register_timeline(app: FastAPI, reader: OrderEventReader) -> None:
    app.include_router(timeline_router(reader))
    app.add_exception_handler(OrderTimelineNotFoundError, not_found_handler)
    app.add_exception_handler(StoreUnavailableError, unavailable_handler)
