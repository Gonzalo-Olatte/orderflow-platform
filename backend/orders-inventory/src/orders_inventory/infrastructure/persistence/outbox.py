"""Lectura y marca del outbox en PostgreSQL para el relay (2.8).

Cada pasada es una transacción: toma un candado consultivo de transacción (un solo relay
publica a la vez, así los eventos salen en el orden de ``position`` aunque corran varios
procesos), bloquea el lote con ``SELECT ... FOR UPDATE`` y marca ``published_at`` de lo que
el broker confirmó. Si el relay cae antes del ``commit``, nada queda marcado.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from types import TracebackType
from typing import Self

from sqlalchemy import Connection, Engine, RootTransaction, func, select, update

from orders_inventory.application.ports import OutboxMessage
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError

OUTBOX = metadata.tables["outbox"]
RELAY_LOCK_KEY = 0x0F_0E7B_0C5E
"""Clave del candado consultivo del relay; no la usa nada más en la base."""


class SqlOutbox:
    """Implementa el puerto ``Outbox`` sobre un ``Engine`` de SQLAlchemy."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._connection: Connection | None = None
        self._transaction: RootTransaction | None = None

    def __enter__(self) -> Self:
        if self._connection is not None:
            raise PersistenceUsageError("El outbox ya está abierto")
        self._connection = self._engine.connect()
        self._transaction = self._connection.begin()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        connection, transaction = self._active()
        try:
            if transaction.is_active:
                transaction.rollback()
        finally:
            connection.close()
            self._connection = self._transaction = None

    def _active(self) -> tuple[Connection, RootTransaction]:
        if self._connection is None or self._transaction is None:
            raise PersistenceUsageError("El outbox se usa dentro de un bloque with")
        return self._connection, self._transaction

    def claim(self, limit: int) -> Sequence[OutboxMessage]:
        connection, _ = self._active()
        if not connection.scalar(select(func.pg_try_advisory_xact_lock(RELAY_LOCK_KEY))):
            return []
        rows = connection.execute(
            select(OUTBOX)
            .where(OUTBOX.c.published_at.is_(None))
            .order_by(OUTBOX.c.position)
            .limit(limit)
            .with_for_update()
        ).mappings()
        return [
            OutboxMessage(
                event_id=str(row["event_id"]),
                position=row["position"],
                event_type=row["event_type"],
                event_version=row["event_version"],
                aggregate_id=row["aggregate_id"],
                payload=row["payload"],
                correlation_id=row["correlation_id"],
                occurred_at=row["occurred_at"],
            )
            for row in rows
        ]

    def mark_published(self, event_ids: Sequence[str], at: datetime) -> None:
        connection, _ = self._active()
        connection.execute(
            update(OUTBOX)
            .where(OUTBOX.c.event_id.in_([uuid.UUID(event_id) for event_id in event_ids]))
            .values(published_at=at)
        )

    def commit(self) -> None:
        _, transaction = self._active()
        transaction.commit()
