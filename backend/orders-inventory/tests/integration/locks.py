"""Esperar a que otra transacción quede detenida por un bloqueo, sin depender del tiempo."""

import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, text

WAITING = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
)
PRODUCT_QUEUE = text(
    "SELECT application_name, count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND wait_event_type = 'Lock' "
    "AND query LIKE '%FROM products%' GROUP BY application_name"
)


def wait_until_blocked(engine: Engine, timeout: float = 4.0) -> None:
    """Vuelve cuando PostgreSQL informa una sesión de esta base esperando un bloqueo."""
    deadline = time.monotonic() + timeout
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        while not observer.scalar(WAITING):
            assert time.monotonic() < deadline, "nadie llegó a esperar un bloqueo"
            time.sleep(0.01)


@contextmanager
def hold_product(engine: Engine, sku: str) -> Iterator[None]:
    """Retiene la fila del producto: quien la necesite queda en la cola hasta salir del bloque."""
    with engine.begin() as connection:
        connection.execute(text("SELECT 1 FROM products WHERE sku = :sku FOR UPDATE"), {"sku": sku})
        yield


def wait_for_product_queue(
    engine: Engine, ready: Callable[[Counter[str]], bool], timeout: float = 20.0
) -> None:
    """Vuelve cuando ``ready`` acepta la cola de sesiones que esperan un producto, contadas por
    ``application_name`` (cada proceso lleva el suyo en ``PGAPPNAME``)."""
    deadline = time.monotonic() + timeout
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        while True:
            queue = Counter[str]()
            for name, waiting in observer.execute(PRODUCT_QUEUE):
                queue[name] = waiting
            if ready(queue):
                return
            assert time.monotonic() < deadline, f"la cola del producto quedó en {dict(queue)}"
            time.sleep(0.01)
