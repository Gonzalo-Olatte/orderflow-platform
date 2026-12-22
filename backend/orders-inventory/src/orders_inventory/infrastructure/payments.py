"""Pasarela de pago simulada con la forma de Webpay Plus: *create*, pago del cliente y *commit*.

1. La tienda crea la transacción por un monto (``create``) y recibe un token y una URL.
2. El cliente aprueba o rechaza el pago en el sitio de la pasarela. Aquí ese sitio es una ruta de
   esta misma API (``POST /simulated-webpay/payments``), que llama a ``answer``.
3. La tienda confirma el token (``commit``): recién ahí se cobra, y la pasarela dice cuánto.

La simulación guarda su estado en su propia tabla, ``simulated_webpay_transactions``, con
transacciones de base de datos propias. Así se comporta como un sistema externo: varios procesos
de la API la comparten y un cobro queda hecho aunque la tienda falle justo después, al registrarlo.

Una transacción sin confirmar vence a los ``TRANSACTION_TTL`` y desde entonces no se puede
cobrar. Confirmarla antes de que el cliente responda también la vence. Así, cuando la pasarela
dice que no cobró, es definitivo. La hora es la de PostgreSQL, leída con la transacción ya
bloqueada: todos los procesos la comparan con el mismo reloj. El plazo es de la simulación, no de
Webpay.

Solo para desarrollo y demostración: quien tenga el token puede aprobar el pago sin pagar. Una
pasarela real reemplaza este adaptador detrás del mismo puerto.
"""

import hashlib
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, Table, func, insert, select, update

from orders_inventory.application.ports import (
    GatewayPayment,
    GatewayTransaction,
    InvalidPaymentTokenError,
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
)
from orders_inventory.domain.errors import PaymentConflictError
from orders_inventory.domain.value_objects import Money, has_control_characters
from orders_inventory.infrastructure.persistence.database import DATABASE_UNAVAILABLE
from orders_inventory.infrastructure.persistence.models import metadata

TRANSACTIONS: Table = metadata.tables["simulated_webpay_transactions"]
PAYMENT_PAGE = "/simulated-webpay/payments"
TRANSACTION_TTL = timedelta(hours=1)
UNKNOWN_TOKEN = "La pasarela no reconoce el token"  # noqa: S105 (es un mensaje)
NOT_CHARGED = (
    "La transacción terminó sin cobrarse (sin respuesta del cliente o vencida): inicie otra"
)


def _now(connection: Connection) -> datetime:
    now: datetime = connection.execute(select(func.clock_timestamp())).scalar_one()
    return now


class SimulatedWebpay:
    """Implementa ``PaymentGateway`` sobre PostgreSQL, para desarrollo y demostración.

    ``engine`` entrega el motor al usarlo, no al construir: la API arranca aunque la base no esté.
    """

    def __init__(self, engine: Callable[[], Engine]) -> None:
        self._engine = engine

    def create(self, order_id: str, amount: Money) -> GatewayTransaction:
        token = secrets.token_hex(32)
        with self._transaction() as connection:
            expires_at = _now(connection) + TRANSACTION_TTL
            connection.execute(
                insert(TRANSACTIONS).values(
                    token=token,
                    buy_order=order_id,
                    amount=amount.amount,
                    currency=amount.currency,
                    expires_at=expires_at,
                )
            )
        return GatewayTransaction(token=token, url=PAYMENT_PAGE, expires_at=expires_at)

    def answer(self, token: str, *, approve: bool) -> None:
        """El cliente aprueba o rechaza el pago. Repetir la misma respuesta no cambia nada."""
        with self._transaction() as connection:
            row = self._locked(connection, token)
            if row["approved"] == approve:
                return
            if row["approved"] is not None:
                raise PaymentConflictError("La transacción ya fue aprobada o rechazada")
            if _now(connection) >= row["expires_at"]:
                raise PaymentNotCompletedError(NOT_CHARGED)
            self._update(connection, token, approved=approve)

    def commit(self, token: str) -> GatewayPayment:
        with self._transaction() as connection:
            row = self._locked(connection, token)
            if row["committed_at"] is not None:
                return self._payment(row)
            now = _now(connection)
            completed = row["approved"] is not None and now < row["expires_at"]
            if completed:
                self._update(connection, token, committed_at=now)
            else:
                self._update(connection, token, expires_at=min(now, row["expires_at"]))
        if not completed:
            raise PaymentNotCompletedError(NOT_CHARGED)
        return self._payment(row)

    @contextmanager
    def _transaction(self) -> Iterator[Connection]:
        """Sin PostgreSQL la pasarela simulada no responde, como una pasarela real caída."""
        try:
            with self._engine().begin() as connection:
                yield connection
        except DATABASE_UNAVAILABLE as error:
            raise PaymentGatewayUnavailableError("La pasarela no responde; reintentar") from error

    def _locked(self, connection: Connection, token: str) -> dict[str, Any]:
        if has_control_characters(token):  # PostgreSQL no admite NUL ni Unicode inválido
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        statement = select(TRANSACTIONS).where(TRANSACTIONS.c.token == token).with_for_update()
        row = connection.execute(statement).mappings().first()
        if row is None:
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        return dict(row)

    @staticmethod
    def _update(connection: Connection, token: str, **values: object) -> None:
        connection.execute(
            update(TRANSACTIONS).where(TRANSACTIONS.c.token == token).values(**values)
        )

    @staticmethod
    def _payment(row: dict[str, Any]) -> GatewayPayment:
        digest = hashlib.sha256(row["token"].encode()).hexdigest()[:20]
        return GatewayPayment(
            payment_ref=f"WP-{digest}",
            approved=row["approved"],
            order_id=row["buy_order"],
            charged=Money.of(row["amount"] if row["approved"] else 0, row["currency"]),
        )
