"""Transacciones de pago ya respondidas por el cliente, listas para confirmar."""

from datetime import timedelta

from sqlalchemy import Engine, func, select, update

from orders_inventory.application.ports import PaymentTransaction
from orders_inventory.application.use_cases.orders import utc_now
from orders_inventory.domain.order import OrderId
from orders_inventory.infrastructure.payments import TRANSACTIONS, SimulatedWebpay
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork


def webpay(engine: Engine) -> SimulatedWebpay:
    return SimulatedWebpay(lambda: engine)


def open_transaction(engine: Engine, order_id: str) -> str:
    """Crea la transacción como ``start_payment``, también si el plazo de la orden ya pasó."""
    with SqlAlchemyUnitOfWork(engine) as uow:
        order = uow.orders.get(OrderId.parse(order_id))
    assert order is not None
    token = webpay(engine).create(order_id, order.total).token
    total = order.total
    with SqlAlchemyUnitOfWork(engine) as uow:
        uow.payment_transactions.add(
            PaymentTransaction(token, order_id, total.amount, total.currency, utc_now())
        )
        uow.commit()
    return token


def answered(
    engine: Engine, order_id: str, *, approve: bool = True, charged_amount: str | None = None
) -> str:
    """Token de una transacción que el cliente ya aprobó (o rechazó)."""
    token = open_transaction(engine, order_id)
    webpay(engine).answer(token, approve=approve, charged_amount=charged_amount)
    return token


def expire_transaction(engine: Engine, token: str, *, in_seconds: float = 0) -> None:
    """Mueve el vencimiento de la transacción en la pasarela: a ahora, o a ``in_seconds`` más."""
    expires_at = func.clock_timestamp() + timedelta(seconds=in_seconds)
    with engine.begin() as connection:
        connection.execute(
            update(TRANSACTIONS).where(TRANSACTIONS.c.token == token).values(expires_at=expires_at)
        )


def transaction_status(engine: Engine, token: str) -> str:
    table = metadata.tables["payment_transactions"]
    with engine.connect() as connection:
        status: str = connection.scalars(select(table.c.status).where(table.c.token == token)).one()
    return status


def charges(engine: Engine) -> int:
    """Cuántas transacciones se confirmaron en la pasarela."""
    statement = select(func.count()).where(TRANSACTIONS.c.committed_at.is_not(None))
    with engine.connect() as connection:
        return connection.execute(statement).scalar_one()
