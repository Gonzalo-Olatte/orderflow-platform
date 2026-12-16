"""``GET /orders/{order_id}/timeline``: la línea de tiempo de auditoría de una orden.

Los errores (``errors.py``) responden con el mismo cuerpo que orders-inventory,
``{"error", "detail"}``: 404 si no hay eventos de la orden y 503 si MongoDB no responde dentro del
tope de tiempo del cliente.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, Field

from audit_catalog.application.ports import OrderEventReader
from audit_catalog.application.use_cases.timeline import get_order_timeline
from audit_catalog.domain.events import RecordedEvent, canonical_order_id
from audit_catalog.infrastructure.api.errors import TIMELINE_TAG, ErrorResponse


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


def timeline_router(reader: OrderEventReader) -> APIRouter:
    router = APIRouter(tags=[TIMELINE_TAG])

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
