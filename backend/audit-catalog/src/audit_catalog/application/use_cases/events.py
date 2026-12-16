"""Registro de los eventos de auditoría."""

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from audit_catalog.application.ports import EventStore
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.events import AuditEvent


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordEvent:
    event_id: uuid.UUID
    event_type: str
    event_version: int
    aggregate_id: str
    occurred_at: datetime
    position: int | None
    payload: Mapping[str, object]
    correlation_id: str | None


@logged_use_case("record_event")
def record_event(
    store: EventStore, command: RecordEvent, clock: Callable[[], datetime] = utc_now
) -> bool:
    """Registra el evento una sola vez; devuelve ``False`` si ya estaba registrado.

    No consulta antes de escribir: la unicidad la decide el almacén al insertar, así que dos
    entregas simultáneas del mismo evento tampoco lo duplican.
    """
    event = AuditEvent(
        event_id=command.event_id,
        event_type=command.event_type,
        event_version=command.event_version,
        aggregate_id=command.aggregate_id,
        occurred_at=command.occurred_at,
        position=command.position,
        payload=command.payload,
        correlation_id=command.correlation_id,
    )
    return store.add(event, clock())
