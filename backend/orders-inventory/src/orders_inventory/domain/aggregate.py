"""Base de las raíces de agregado: acumula los eventos de dominio que producen."""

from orders_inventory.domain.events import DomainEvent


class AggregateRoot:
    """Guarda los eventos ocurridos hasta que la aplicación los retira para publicarlos."""

    __slots__ = ("_pending_events",)

    def __init__(self) -> None:
        self._pending_events: list[DomainEvent] = []

    def _record(self, event: DomainEvent) -> None:
        self._pending_events.append(event)

    def pull_events(self) -> list[DomainEvent]:
        """Devuelve los eventos pendientes en orden y vacía la lista."""
        events, self._pending_events = self._pending_events, []
        return events
