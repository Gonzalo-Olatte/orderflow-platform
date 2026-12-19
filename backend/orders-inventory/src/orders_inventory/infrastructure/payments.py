"""Pasarela de pago simulada con la forma de Webpay Plus: *create*, pago del cliente y *commit*.

1. La tienda crea la transacción por un monto (``create``) y recibe un token y una URL.
2. El cliente aprueba o rechaza el pago en el sitio de la pasarela. Aquí ese sitio es una ruta de
   esta misma API (``POST /simulated-webpay/payments``), que llama a ``answer``.
3. La tienda confirma el token (``commit``): recién ahí se cobra, y la pasarela dice cuánto.

La simulación guarda su estado en su propia tabla, ``simulated_webpay_transactions``, con
transacciones de base de datos propias. Así se comporta como un sistema externo: varios procesos
de la API la comparten y un cobro queda hecho aunque la tienda falle justo después, al registrarlo.

Una transacción sin confirmar vence a los ``TRANSACTION_TTL`` y desde entonces no se puede
cobrar. Es un plazo de la simulación, no de Webpay. La hora es la de PostgreSQL, leída con la
transacción ya bloqueada: todos los procesos la comparan con el mismo reloj, así que una que se
informó como vencida no se cobra después.

Solo para desarrollo y demostración: quien tenga el token puede aprobar el pago sin pagar. Una
pasarela real reemplaza este adaptador detrás del mismo puerto.
"""

import hashlib
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, Table, func, insert, select, update

from orders_inventory.application.ports import (
    GatewayPayment,
    GatewayTransaction,
    InvalidPaymentTokenError,
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
    UnconfirmedTransaction,
)
from orders_inventory.domain.errors import InvalidMoneyError, PaymentConflictError
from orders_inventory.domain.value_objects import Money, has_control_characters
from orders_inventory.infrastructure.persistence.database import DATABASE_UNAVAILABLE
from orders_inventory.infrastructure.persistence.models import metadata

TRANSACTIONS: Table = metadata.tables["simulated_webpay_transactions"]
PAYMENT_PAGE = "/simulated-webpay/payments"
TRANSACTION_TTL = timedelta(hours=1)
UNKNOWN_TOKEN = "La pasarela no reconoce el token"


def _now(connection: Connection) -> datetime:
    now: datetime = connection.execute(select(func.clock_timestamp())).scalar_one()
    return now


def _expired(connection: Connection, row: dict[str, Any]) -> bool:
    """Se llama con la fila bloqueada: leer la hora antes dejaría cobrar una ya vencida."""
    return bool(_now(connection) >= row["expires_at"])


def _require_current(connection: Connection, row: dict[str, Any]) -> None:
    if _expired(connection, row):
        raise PaymentNotCompletedError("La transacción venció sin cobrarse: inicie otra")


def _exact_amount(raw: str, currency: str) -> Decimal:
    amount = Money.of(raw, currency).amount
    if amount != Decimal(raw) or amount == 0:
        raise InvalidMoneyError("El monto a cobrar debe ser mayor que cero y sin redondeo")
    return amount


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

    def answer(self, token: str, *, approve: bool, charged_amount: str | None = None) -> None:
        """El cliente aprueba o rechaza el pago; se responde una sola vez.

        ``charged_amount`` simula una pasarela que cobra otro monto que el de la transacción, para
        mostrar que la tienda lo detecta. Debe ser mayor que cero y caber en los decimales de la
        moneda, sin redondeo.
        """
        with self._transaction() as connection:
            row = self._locked(connection, token)
            if row["approved"] is not None:
                raise PaymentConflictError("La transacción ya fue aprobada o rechazada")
            _require_current(connection, row)
            charged = Decimal(0)
            if approve:
                charged = row["amount"]
                if charged_amount is not None:
                    charged = _exact_amount(charged_amount, row["currency"])
            connection.execute(
                update(TRANSACTIONS)
                .where(TRANSACTIONS.c.token == token)
                .values(approved=approve, charged_amount=charged)
            )

    def commit(self, token: str) -> GatewayPayment:
        with self._transaction() as connection:
            row = self._locked(connection, token)
            if row["committed_at"] is None:
                _require_current(connection, row)
                if row["approved"] is None:
                    raise PaymentNotCompletedError("El cliente todavía no responde en la pasarela")
                connection.execute(
                    update(TRANSACTIONS)
                    .where(TRANSACTIONS.c.token == token)
                    .values(committed_at=_now(connection))
                )
        return self._payment(row)

    def status(self, token: str) -> GatewayPayment | UnconfirmedTransaction:
        """Espera a un ``commit`` en curso (bloquea la fila): «vencida» es siempre definitivo."""
        with self._transaction() as connection:
            row = self._locked(connection, token)
            if row["committed_at"] is not None:
                return self._payment(row)
            if _expired(connection, row):
                return UnconfirmedTransaction.EXPIRED
            return UnconfirmedTransaction.PENDING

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
    def _payment(row: dict[str, Any]) -> GatewayPayment:
        digest = hashlib.sha256(row["token"].encode()).hexdigest()[:20]
        return GatewayPayment(
            payment_ref=f"WP-{digest}",
            approved=row["approved"],
            order_id=row["buy_order"],
            charged=Money.of(row["charged_amount"], row["currency"]),
        )
