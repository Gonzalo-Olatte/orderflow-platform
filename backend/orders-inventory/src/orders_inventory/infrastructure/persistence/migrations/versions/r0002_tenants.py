"""Tenants: moneda definitiva y políticas configurables.

No crea ningún tenant: su moneda se elige al crearlo (``orders-inventory-tenant``) y no cambia
después, así que no se adivina aquí. El trigger lo garantiza también ante un UPDATE a mano.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("locale", sa.String(length=16), nullable=False),
        sa.Column("payment_window_minutes", sa.Integer(), nullable=False),
        sa.Column("retract_days", sa.Integer(), nullable=False),
        sa.Column("cart_ttl_minutes", sa.Integer(), nullable=False),
        sa.Column("max_order_lines", sa.Integer(), nullable=True),
        sa.Column("couriers", postgresql.ARRAY(sa.String(length=80)), nullable=False),
        sa.Column("low_stock_threshold", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "payment_window_minutes > 0", name=op.f("ck_tenants_payment_window_positive")
        ),
        sa.CheckConstraint("retract_days > 0", name=op.f("ck_tenants_retract_days_positive")),
        sa.CheckConstraint("cart_ttl_minutes > 0", name=op.f("ck_tenants_cart_ttl_positive")),
        sa.CheckConstraint(
            "max_order_lines BETWEEN 1 AND 150",
            name=op.f("ck_tenants_max_order_lines_within_platform"),
        ),
        sa.CheckConstraint(
            "low_stock_threshold >= 0", name=op.f("ck_tenants_low_stock_threshold_not_negative")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenants")),
    )
    op.execute(
        """
        CREATE FUNCTION reject_tenant_currency_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'La moneda del tenant % es % y no se puede cambiar',
                OLD.id, OLD.currency
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'tenants_currency_is_fixed';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER tenants_currency_is_fixed BEFORE UPDATE ON tenants
        FOR EACH ROW WHEN (OLD.currency IS DISTINCT FROM NEW.currency)
        EXECUTE FUNCTION reject_tenant_currency_change()
        """
    )


def downgrade() -> None:
    op.drop_table("tenants")
    op.execute("DROP FUNCTION reject_tenant_currency_change()")
