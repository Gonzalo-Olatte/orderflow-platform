"""Transacciones de pago, el pago en curso de cada orden y el estado de la pasarela simulada.

``simulated_webpay_transactions`` no pertenece a la tienda: hace de base de la pasarela, por eso
no tiene clave foránea a ``orders``.

Bajar a 0002 borra las transacciones y los pagos en curso: un cobro sin registrar se pierde. Antes
hay que detener la API y correr ``orders-inventory-reconciler`` hasta que ``in_progress_count`` sea
0.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("payment_token", sa.String(length=128), nullable=True))
    op.create_check_constraint(
        op.f("ck_orders_payment_in_progress_only_when_pending"),
        "orders",
        "payment_token IS NULL OR status = 'PENDING_PAYMENT'",
    )
    op.create_index(
        "ix_orders_payment_in_progress",
        "orders",
        ["payment_token"],
        postgresql_where=sa.text("payment_token IS NOT NULL"),
    )
    op.create_table(
        "payment_transactions",
        sa.Column("token", sa.String(length=128), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=19, scale=4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("payment_ref", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_payment_transactions_amount_not_negative")),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_payment_transactions_order_id_orders")
        ),
        sa.PrimaryKeyConstraint("token", name=op.f("pk_payment_transactions")),
    )
    op.create_index(op.f("ix_payment_transactions_order_id"), "payment_transactions", ["order_id"])
    op.create_table(
        "simulated_webpay_transactions",
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("buy_order", sa.String(length=64), nullable=False),
        sa.Column("amount", sa.Numeric(precision=19, scale=4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount >= 0", name=op.f("ck_simulated_webpay_transactions_amount_not_negative")
        ),
        sa.CheckConstraint(
            "committed_at IS NULL OR approved IS NOT NULL",
            name=op.f("ck_simulated_webpay_transactions_committed_has_answer"),
        ),
        sa.PrimaryKeyConstraint("token", name=op.f("pk_simulated_webpay_transactions")),
    )


def downgrade() -> None:
    op.drop_table("simulated_webpay_transactions")
    op.drop_table("payment_transactions")
    op.drop_index("ix_orders_payment_in_progress", table_name="orders")
    op.drop_constraint(
        op.f("ck_orders_payment_in_progress_only_when_pending"), "orders", type_="check"
    )
    op.drop_column("orders", "payment_token")
