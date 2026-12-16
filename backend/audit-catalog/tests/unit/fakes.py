"""Dobles de prueba en memoria."""

import json
import uuid
from datetime import datetime
from typing import Any

from audit_catalog.domain.events import AuditEvent, RecordedEvent

EVENT_ID = "12345678-1234-5678-1234-567812345678"


class InMemoryEventStore:
    """Implementa ``EventStore``; ``failures`` son las excepciones de los próximos ``add``."""

    def __init__(self, *failures: Exception) -> None:
        self.events: dict[uuid.UUID, tuple[AuditEvent, datetime]] = {}
        self._failures = list(failures)

    def add(self, event: AuditEvent, recorded_at: datetime) -> bool:
        if self._failures:
            raise self._failures.pop(0)
        if event.event_id in self.events:
            return False
        self.events[event.event_id] = (event, recorded_at)
        return True

    def events_of_order(self, order_id: str) -> list[RecordedEvent]:
        if self._failures:
            raise self._failures.pop(0)
        return [
            RecordedEvent(event=event, recorded_at=recorded_at)
            for event, recorded_at in self.events.values()
            if event.order_id == order_id
        ]


def envelope(**changes: Any) -> dict[str, Any]:
    """Sobre tal como lo publica orders-inventory."""
    return {
        "event_id": EVENT_ID,
        "event_type": "OrderCreated",
        "event_version": 1,
        "aggregate_id": "order-1",
        "occurred_at": "2026-12-14T15:00:00.123456+00:00",
        "position": 41,
        "payload": {"order_id": "order-1", "total": "9990", "currency": "CLP"},
        **changes,
    }


def body(**changes: Any) -> bytes:
    return json.dumps(envelope(**changes)).encode()
