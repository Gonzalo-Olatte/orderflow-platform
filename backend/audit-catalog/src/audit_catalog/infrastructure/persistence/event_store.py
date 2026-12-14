"""Eventos de auditoría en la colección ``events`` de MongoDB.

El índice único por ``event_id`` hace idempotente el registro: insertar un evento repetido falla
con ``DuplicateKeyError`` y se informa como ya registrado. La escritura se confirma cuando quedó
en el journal del disco (``j=True``), porque después de ella se hace el ack y RabbitMQ descarta
el mensaje.
"""

from datetime import UTC, datetime
from typing import Any

from pymongo import MongoClient, WriteConcern
from pymongo.errors import DuplicateKeyError, PyMongoError, WriteError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.events import AuditEvent
from audit_catalog.infrastructure.persistence.settings import MongoSettings

EVENTS = "events"
DURABLE = WriteConcern(w="majority", j=True)
DEFAULT_TIMEOUT_SECONDS = 5.0

type Document = dict[str, Any]


def create_client(
    settings: MongoSettings, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> MongoClient[Document]:
    """Cliente que no conecta hasta la primera operación; ninguna espera más que ``timeout``."""
    milliseconds = int(timeout * 1000)
    return MongoClient(
        host=settings.host,
        port=settings.port,
        username=settings.username,
        password=settings.password,
        timeoutMS=milliseconds,
        serverSelectionTimeoutMS=milliseconds,
        connect=False,
        tz_aware=True,
        appname="audit-catalog",
    )


def to_document(event: AuditEvent, recorded_at: datetime) -> Document:
    return {
        "event_id": str(event.event_id),
        "event_type": event.event_type,
        "event_version": event.event_version,
        "aggregate_id": event.aggregate_id,
        "order_id": event.order_id,
        "occurred_at": event.occurred_at.astimezone(UTC),
        "correlation_id": event.correlation_id,
        "payload": dict(event.payload),
        "recorded_at": recorded_at,
    }


class MongoEventStore:
    """Implementa el puerto ``EventStore``."""

    def __init__(self, client: MongoClient[Document], database: str) -> None:
        self._events = client[database].get_collection(EVENTS, write_concern=DURABLE)

    def prepare(self) -> None:
        """Crea el índice único si falta; sin él no se debe consumir ningún evento."""
        try:
            self._events.create_index("event_id", unique=True, name="uq_events_event_id")
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no está disponible: {error}") from error

    def add(self, event: AuditEvent, recorded_at: datetime) -> bool:
        try:
            self._events.insert_one(to_document(event, recorded_at))
        except DuplicateKeyError:
            return False
        except WriteError:
            # MongoDB respondió y rechazó este documento: reintentarlo daría lo mismo.
            raise
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no confirmó el evento: {error}") from error
        return True
