"""Pasarela de pago simulada con la forma de Webpay Plus: *create*, pago del cliente y *commit*.

1. La tienda crea la transacción por un monto (``create``) y recibe un token y una URL.
2. El cliente aprueba o rechaza el pago en el sitio de la pasarela. Aquí ese sitio es una ruta de
   esta misma API (``POST /simulated-webpay/payments``), que llama a ``answer``.
3. La tienda confirma el token (``commit``): recién ahí se cobra, y la pasarela dice cuánto.

La simulación guarda su estado en su propia tabla, ``simulated_webpay_transactions``, con
transacciones de base de datos propias. Así se comporta como un sistema externo: varios procesos
de la API la comparten y un cobro queda hecho aunque la tienda falle justo después, al registrarlo.

Una transacción sin confirmar vence a los ``TRANSACTION_TTL`` y desde entonces no se puede
cobrar. Es un plazo de la simulación, no de Webpay.

Solo para desarrollo y demostración: quien tenga el token puede aprobar el pago sin pagar. Una
pasarela real reemplaza este adaptador detrás del mismo puerto.
"""

import hashlib
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, Table, insert, select, update

from orders_inventory.application.ports import (
    GatewayPayment,
    GatewayTransaction,
    InvalidPaymentTokenError,
    PaymentNotCompletedError,
    UnconfirmedTransaction,
)
from orders_inventory.domain.errors import PaymentConflictError
from orders_inventory.domain.value_objects import Money, has_control_characters
from orders_inventory.infrastructure.persistence.models import metadata

TRANSACTIONS: Table = metadata.tables["simulated_webpay_transactions"]
PAYMENT_PAGE = "/simulated-webpay/payments"
TRANSACTION_TTL = timedelta(hours=1)
UNKNOWN_TOKEN = "La pasarela no reconoce el token"


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SimulatedWebpay:
    """Implementa ``PaymentGateway`` sobre PostgreSQL, para desarrollo y demostración.

    ``engine`` entrega el motor al usarlo, no al construir: la API arranca aunque la base no esté.
    """

    def __init__(
        self, engine: Callable[[], Engine], clock: Callable[[], datetime] = _utc_now
    ) -> None:
        self._engine = engine
        self._clock = clock

    def create(self, order_id: str, amount: Money) -> GatewayTransaction:
        token = secrets.token_hex(32)
        expires_at = self._clock() + TRANSACTION_TTL
        with self._engine().begin() as connection:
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
        mostrar que la tienda lo detecta.
        """
        with self._engine().begin() as connection:
            row = self._locked(connection, token)
            if row["approved"] is not None:
                raise PaymentConflictError("La transacción ya fue aprobada o rechazada")
            self._require_current(row)
            charged = Decimal(0)
            if approve:
                amount = row["amount"] if charged_amount is None else charged_amount
                charged = Money.of(amount, row["currency"]).amount
            connection.execute(
                update(TRANSACTIONS)
                .where(TRANSACTIONS.c.token == token)
                .values(approved=approve, charged_amount=charged)
            )

    def commit(self, token: str) -> GatewayPayment:
        with self._engine().begin() as connection:
            row = self._locked(connection, token)
            if row["committed_at"] is None:
                self._require_current(row)
                if row["approved"] is None:
                    raise PaymentNotCompletedError("El cliente todavía no responde en la pasarela")
                connection.execute(
                    update(TRANSACTIONS)
                    .where(TRANSACTIONS.c.token == token)
                    .values(committed_at=self._clock())
                )
        return self._payment(row)

    def status(self, token: str) -> GatewayPayment | UnconfirmedTransaction:
        """Espera a un ``commit`` en curso (bloquea la fila): «vencida» es siempre definitivo."""
        with self._engine().begin() as connection:
            row = self._locked(connection, token)
        if row["committed_at"] is not None:
            return self._payment(row)
        if self._expired(row):
            return UnconfirmedTransaction.EXPIRED
        return UnconfirmedTransaction.PENDING

    def _locked(self, connection: Connection, token: str) -> dict[str, Any]:
        if has_control_characters(token):  # PostgreSQL no admite NUL ni Unicode inválido
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        statement = select(TRANSACTIONS).where(TRANSACTIONS.c.token == token).with_for_update()
        row = connection.execute(statement).mappings().first()
        if row is None:
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        return dict(row)

    def _expired(self, row: dict[str, Any]) -> bool:
        return bool(self._clock() >= row["expires_at"])

    def _require_current(self, row: dict[str, Any]) -> None:
        if self._expired(row):
            raise PaymentNotCompletedError("La transacción venció sin cobrarse: inicie otra")

    @staticmethod
    def _payment(row: dict[str, Any]) -> GatewayPayment:
        digest = hashlib.sha256(row["token"].encode()).hexdigest()[:20]
        return GatewayPayment(
            payment_ref=f"WP-{digest}",
            approved=row["approved"],
            order_id=row["buy_order"],
            charged=Money.of(row["charged_amount"], row["currency"]),
        )
