"""Esperar a que otra transacción quede detenida por un bloqueo, sin depender del tiempo."""

import time

from sqlalchemy import Engine, text

WAITING = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
)


def wait_until_blocked(engine: Engine, timeout: float = 4.0) -> None:
    """Vuelve cuando PostgreSQL informa una sesión de esta base esperando un bloqueo."""
    deadline = time.monotonic() + timeout
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        while not observer.scalar(WAITING):
            assert time.monotonic() < deadline, "nadie llegó a esperar un bloqueo"
            time.sleep(0.01)
