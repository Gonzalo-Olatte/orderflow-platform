"""Proceso que vence las órdenes impagas y libera su stock.

Se levanta con ``uv run orders-inventory-expirer`` (``make expire`` desde la raíz).

Cada pasada vence hasta ``ORDER_EXPIRATION_BATCH_SIZE`` órdenes (100 por defecto) y deja un
log ``orders.expiration.run`` con los ids vencidos. Si la pasada llenó el lote sigue sin
esperar; si no, espera ``ORDER_EXPIRATION_INTERVAL_SECONDS`` (30 por defecto). Se pueden
levantar varios procesos a la vez: ``SKIP LOCKED`` reparte las órdenes entre ellos. Si
PostgreSQL no responde, registra ``orders.expiration.database_unavailable`` y reintenta tras la
misma espera: el proceso no se cae. Se detiene con Ctrl+C o SIGTERM al terminar la pasada en
curso.
"""

import logging
import os
import signal
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.application.ports import UnitOfWork
from orders_inventory.application.use_cases.orders import (
    DEFAULT_EXPIRATION_BATCH_SIZE,
    expire_unpaid_orders,
)
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import (
    DATABASE_UNAVAILABLE,
    create_database_engine,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

logger = logging.getLogger("orders_inventory.expiration")

INTERVAL = "ORDER_EXPIRATION_INTERVAL_SECONDS"
BATCH_SIZE = "ORDER_EXPIRATION_BATCH_SIZE"
DEFAULT_INTERVAL_SECONDS = 30.0
MAX_INTERVAL_SECONDS = 86_400
MAX_BATCH_SIZE = 10_000


class ExpirationConfigError(RuntimeError):
    """Alguna variable del proceso de vencimiento es inválida."""


@dataclass(frozen=True, slots=True)
class ExpirationSettings:
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS
    batch_size: int = DEFAULT_EXPIRATION_BATCH_SIZE


def _positive[N: (int, float)](
    env: Mapping[str, str], name: str, kind: type[N], default: N, maximum: int
) -> N:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = kind(raw)
    except ValueError as exc:
        raise ExpirationConfigError(f"{name} debe ser un número: {raw!r}") from exc
    # La comparación en positivo también descarta nan e inf, que float() acepta.
    if not 0 < value <= maximum:
        raise ExpirationConfigError(f"{name} debe ser mayor que cero y a lo más {maximum}: {value}")
    return value


def expiration_settings(environ: Mapping[str, str] | None = None) -> ExpirationSettings:
    """La configuración del proceso; sin variables, los valores por defecto."""
    env = os.environ if environ is None else environ
    return ExpirationSettings(
        interval_seconds=_positive(
            env, INTERVAL, float, DEFAULT_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS
        ),
        batch_size=_positive(env, BATCH_SIZE, int, DEFAULT_EXPIRATION_BATCH_SIZE, MAX_BATCH_SIZE),
    )


def expire_once(new_uow: Callable[[], UnitOfWork], batch_size: int) -> int:
    """Una pasada con su propio ``correlation_id``: lo llevan sus logs y los
    ``OrderCancelled`` que deja en el outbox, así se sigue qué pasada venció cada orden."""
    run_id = str(uuid.uuid4())
    token = bind_request_id(run_id)
    try:
        expired = expire_unpaid_orders(new_uow(), batch_size)
        logger.info(
            "orders.expiration.run",
            extra={
                "expired_count": len(expired),
                "expired_order_ids": list(expired),
                "batch_size": batch_size,
            },
        )
    finally:
        unbind_request_id(token)
    return len(expired)


def run(
    new_uow: Callable[[], UnitOfWork], stop: threading.Event, settings: ExpirationSettings
) -> None:
    """Pasadas hasta que se pida detenerse; un lote lleno sigue sin esperar.

    Una pasada que falla por la base no venció nada (es una sola transacción) y espera como una
    pasada vacía.
    """
    logger.info(
        "orders.expiration.started",
        extra={"interval_seconds": settings.interval_seconds, "batch_size": settings.batch_size},
    )
    while not stop.is_set():
        expired = 0
        try:
            expired = expire_once(new_uow, settings.batch_size)
        except DATABASE_UNAVAILABLE as error:
            logger.error("orders.expiration.database_unavailable", extra={"error": str(error.orig)})
        if expired < settings.batch_size:
            stop.wait(settings.interval_seconds)
    logger.info("orders.expiration.stopped")


def main(stop: threading.Event | None = None) -> None:
    configure_logging()
    settings = expiration_settings()
    engine = create_database_engine()
    if stop is None:
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        run(lambda: SqlAlchemyUnitOfWork(engine), stop, settings)
    finally:
        engine.dispose()
