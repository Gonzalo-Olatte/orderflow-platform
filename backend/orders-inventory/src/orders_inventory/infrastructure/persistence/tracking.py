"""Registro de los agregados que entrega una unidad de trabajo.

Lo usan los repositorios SQLAlchemy y los repositorios en memoria de las pruebas, para que
ambos cumplan las mismas reglas: mapa de identidad, bloquear antes de leer y escribir solo lo
que cambió.
"""

from collections.abc import Callable, Hashable
from dataclasses import dataclass

from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.infrastructure.persistence.mappers import AggregateValues


class PersistenceUsageError(RuntimeError):
    """Uso incorrecto de un repositorio que podría perder o pisar datos."""


@dataclass(slots=True)
class Tracked[A: AggregateRoot]:
    """Un agregado entregado en esta unidad de trabajo.

    ``snapshot`` es None para un agregado nuevo (``add``); si no, son sus valores al cargarlo.
    """

    aggregate: A
    snapshot: AggregateValues | None
    locked: bool


@dataclass(frozen=True, slots=True)
class Change[A: AggregateRoot]:
    """Agregado por escribir: ``snapshot`` es None si es nuevo."""

    aggregate: A
    current: AggregateValues
    snapshot: AggregateValues | None


class AggregateTracker[K: Hashable, A: AggregateRoot]:
    """Mapa de identidad y fotos de los agregados de un tipo."""

    def __init__(self, kind: str, values: Callable[[A], AggregateValues]) -> None:
        self._kind = kind
        self._values = values
        self.entries: dict[K, Tracked[A]] = {}

    def loaded(self, key: K, build: Callable[[], A], *, locked: bool) -> A:
        """Registra un agregado leído; si ya estaba, devuelve la misma instancia."""
        entry = self.entries.get(key)
        if entry is not None:
            if locked and not entry.locked:
                raise PersistenceUsageError(
                    f"{self._kind} {key} ya se leyó sin bloqueo en esta unidad de trabajo: "
                    "bloquéalo antes de leerlo"
                )
            return entry.aggregate
        aggregate = build()
        self.entries[key] = Tracked(aggregate, self._values(aggregate), locked)
        return aggregate

    def cached(self, key: K, *, locked: bool) -> A | None:
        """Instancia ya registrada que sirve para esta lectura, sin consultar la base."""
        entry = self.entries.get(key)
        if entry is None or (locked and not entry.locked):
            return None
        return entry.aggregate

    def added(self, key: K, aggregate: A) -> None:
        if key in self.entries:
            raise PersistenceUsageError(f"{self._kind} {key} ya existe en esta unidad de trabajo")
        self.entries[key] = Tracked(aggregate, None, locked=True)

    def changes(self) -> list[Change[A]]:
        """Agregados nuevos o modificados desde que se cargaron, en orden de registro.

        Un agregado leído sin bloqueo no se puede escribir: podría pisar el cambio de otra
        transacción que sí lo bloqueó.
        """
        pending: list[Change[A]] = []
        for key, entry in self.entries.items():
            current = self._values(entry.aggregate)
            if current == entry.snapshot:
                continue
            if not entry.locked:
                raise PersistenceUsageError(
                    f"{self._kind} {key} cambió pero se leyó sin bloqueo: usa get_for_update"
                )
            pending.append(Change(entry.aggregate, current, entry.snapshot))
        return pending

    def aggregates(self) -> list[A]:
        return [entry.aggregate for entry in self.entries.values()]

    def mark_saved(self) -> None:
        for entry in self.entries.values():
            entry.snapshot = self._values(entry.aggregate)
