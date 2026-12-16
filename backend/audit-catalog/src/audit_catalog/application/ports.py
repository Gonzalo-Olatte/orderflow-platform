"""Puertos de la aplicación: lo que los casos de uso necesitan de la infraestructura."""

from datetime import datetime
from typing import Protocol

from audit_catalog.domain.events import AuditEvent, RecordedEvent


class StoreUnavailableError(Exception):
    """El almacén no respondió o no confirmó la operación: hay que reintentar más tarde.

    Cualquier otra excepción de ``EventStore.add`` significa que ese evento en particular no se
    puede guardar, y reintentarlo daría lo mismo.
    """


class EventStore(Protocol):
    """Registro de eventos de auditoría, único por ``event_id``."""

    def add(self, event: AuditEvent, recorded_at: datetime) -> bool:
        """Guarda el evento de forma durable; ``False`` si ese ``event_id`` ya estaba."""
        ...


class OrderEventReader(Protocol):
    """Lectura de los eventos registrados de una orden."""

    def events_of_order(self, order_id: str) -> list[RecordedEvent]:
        """Todos los eventos de esa orden, en cualquier orden; vacío si no hay ninguno.

        Lanza ``StoreUnavailableError`` si el almacén no responde.
        """
        ...
