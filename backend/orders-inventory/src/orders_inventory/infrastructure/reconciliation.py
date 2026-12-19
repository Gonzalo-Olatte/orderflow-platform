"""Proceso que concilia con la pasarela los cobros que la tienda no registró.

Se levanta con ``uv run orders-inventory-reconciler`` (``make reconcile`` desde la raíz).

Un cobro queda sin registrar si la pasarela lo hizo y la tienda falló justo después (se cayó la
base o el proceso) y el cliente no volvió a intentar. Cada pasada pregunta a la pasarela por todas
las transacciones abiertas, cada una en su propia transacción de base de datos, y deja un log
``payments.reconciliation.run``. Se pueden levantar varios procesos a la vez, y a la vez que la
API: el registro se hace una sola vez por referencia de pago.

Una transacción que la pasarela no responde, o que responde con datos que no calzan, deja un log
``payments.reconciliation.failed`` con su orden y no detiene a las demás; se vuelve a intentar en la
pasada siguiente. Si PostgreSQL falla, la pasada se corta, registra
``payments.reconciliation.database_unavailable`` y reintenta tras
``PAYMENT_RECONCILIATION_INTERVAL_SECONDS`` (60 por defecto). Se detiene con Ctrl+C o SIGTERM al
terminar la transacción en curso.
"""

import logging
import os
import signal
import threading
import uuid
from collections.abc import Callable, Mapping

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.application.ports import PaymentGateway, UnitOfWork
from orders_inventory.application.use_cases.orders import (
    open_payment_transactions,
    reconcile_payment,
)
from orders_inventory.domain.errors import DomainError
from orders_inventory.infrastructure.job_settings import positive_number
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.payments import SimulatedWebpay
from orders_inventory.infrastructure.persistence.database import (
    DATABASE_UNAVAILABLE,
    create_database_engine,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

logger = logging.getLogger("orders_inventory.reconciliation")

INTERVAL = "PAYMENT_RECONCILIATION_INTERVAL_SECONDS"
DEFAULT_INTERVAL_SECONDS = 60.0
MAX_INTERVAL_SECONDS = 86_400


class ReconciliationConfigError(RuntimeError):
    """Alguna variable del proceso de conciliación es inválida."""


def reconciliation_interval(environ: Mapping[str, str] | None = None) -> float:
    env = os.environ if environ is None else environ
    return positive_number(
        env,
        INTERVAL,
        float,
        DEFAULT_INTERVAL_SECONDS,
        MAX_INTERVAL_SECONDS,
        ReconciliationConfigError,
    )


def reconcile_once(
    new_uow: Callable[[], UnitOfWork],
    gateway: PaymentGateway,
    stopped: Callable[[], bool] = lambda: False,
) -> int:
    """Una pasada con su propio ``correlation_id``; devuelve cuántos cobros registró.

    Pregunta ``stopped`` antes de cada transacción: detener el proceso no espera a las que faltan.
    """
    run_id = str(uuid.uuid4())
    context = bind_request_id(run_id)
    try:
        transactions = open_payment_transactions(new_uow())
        registered: list[dict[str, str]] = []
        failed = 0
        for transaction in transactions:
            if stopped():
                break
            try:
                view = reconcile_payment(new_uow(), gateway, transaction)
            except DomainError as error:
                failed += 1
                logger.warning(
                    "payments.reconciliation.failed",
                    extra={"order_id": transaction.order_id, "error": type(error).__name__},
                )
                continue
            if view is not None:
                registered.append(
                    {
                        "order_id": view.order.order_id,
                        "payment_ref": view.payment_ref,
                        "result": view.result,
                    }
                )
        logger.info(
            "payments.reconciliation.run",
            extra={
                "open_count": len(transactions),
                "registered_count": len(registered),
                "registered": registered,
                "failed_count": failed,
            },
        )
    finally:
        unbind_request_id(context)
    return len(registered)


def run(
    new_uow: Callable[[], UnitOfWork],
    gateway: PaymentGateway,
    stop: threading.Event,
    interval: float,
) -> None:
    """Pasadas hasta que se pida detenerse; una que falla por la base conserva lo ya registrado."""
    logger.info("payments.reconciliation.started", extra={"interval_seconds": interval})
    while not stop.is_set():
        try:
            reconcile_once(new_uow, gateway, stop.is_set)
        except DATABASE_UNAVAILABLE as error:
            logger.error(
                "payments.reconciliation.database_unavailable", extra={"error": str(error.orig)}
            )
        stop.wait(interval)
    logger.info("payments.reconciliation.stopped")


def main(stop: threading.Event | None = None) -> None:
    configure_logging()
    interval = reconciliation_interval()
    engine = create_database_engine()
    if stop is None:
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        run(lambda: SqlAlchemyUnitOfWork(engine), SimulatedWebpay(lambda: engine), stop, interval)
    finally:
        engine.dispose()
