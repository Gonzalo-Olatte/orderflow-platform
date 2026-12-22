"""Proceso que concilia los pagos que quedaron a medias.

Se levanta con ``uv run orders-inventory-reconciler`` (``make reconcile`` desde la raíz).

La tienda deja la orden con su pago en curso antes de cobrar. Si falla antes de registrar el
resultado (se cayó la base, el proceso o la pasarela) y el cliente no vuelve a intentar, la orden
sigue así. Cada pasada termina esos pagos, cada uno en sus propias transacciones de base de datos,
y deja un log ``payments.reconciliation.run``. Se pueden levantar varios procesos a la vez, y a la
vez que la API: la pasarela cobra una sola vez por token y el pago se registra una sola vez.

Un pago que la pasarela no responde deja un log ``payments.reconciliation.failed`` con su orden y
no detiene a los demás; se vuelve a intentar en la pasada siguiente. Si responde por otra orden u
otro monto, el log es ``payments.reconciliation.mismatch`` (ERROR, con el detalle): falló la
pasarela y hay que revisarlo a mano. Si PostgreSQL falla, la pasada se corta, registra
``payments.reconciliation.database_unavailable`` y reintenta tras
``PAYMENT_RECONCILIATION_INTERVAL_SECONDS`` (60 por defecto). Se detiene con Ctrl+C o SIGTERM al
terminar el pago en curso.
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
    payments_in_progress,
    reconcile_payment,
)
from orders_inventory.domain.errors import DomainError, PaymentMismatchError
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
    """Una pasada con su propio ``correlation_id``; devuelve cuántos pagos registró.

    Pregunta ``stopped`` antes de cada pago: detener el proceso no espera a los que faltan.
    """
    run_id = str(uuid.uuid4())
    context = bind_request_id(run_id)
    try:
        transactions = payments_in_progress(new_uow())
        registered: list[dict[str, str]] = []
        failed = 0
        for transaction in transactions:
            if stopped():
                break
            try:
                view = reconcile_payment(new_uow(), gateway, transaction)
            except PaymentMismatchError as error:
                failed += 1
                logger.error(
                    "payments.reconciliation.mismatch",
                    extra={"order_id": transaction.order_id, "detail": str(error)},
                )
                continue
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
                "in_progress_count": len(transactions),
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
