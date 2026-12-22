"""Estado DELIVERY_FAILED y su motivo: el courier dio la entrega por fallida.

Una orden RETURNED puede venir ahora de un retracto (tiene ``retract_until``) o de una entrega
fallida (tiene ``delivery_failure_reason``). Bajar a 0004 falla sin cambiar nada si alguna orden
tuvo una entrega fallida, porque esa versión no la puede representar.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = {
    "valid_status": "status IN ('PENDING_PAYMENT', 'AWAITING_DISPATCH', 'IN_DISPATCH', "
    "'DELIVERED', 'RETURN_PENDING', 'RETURNED', 'CANCELLED')",
    "paid_has_payment_ref": "NOT status IN ('AWAITING_DISPATCH', 'IN_DISPATCH', 'DELIVERED', "
    "'RETURN_PENDING', 'RETURNED') OR payment_ref IS NOT NULL",
    "shipped_has_shipment": "NOT status IN ('IN_DISPATCH', 'DELIVERED', 'RETURN_PENDING', "
    "'RETURNED') OR courier IS NOT NULL",
    "delivered_has_retract_until": "NOT status IN ('DELIVERED', 'RETURN_PENDING', 'RETURNED') "
    "OR retract_until IS NOT NULL",
}
AFTER = {
    "valid_status": "status IN ('PENDING_PAYMENT', 'AWAITING_DISPATCH', 'IN_DISPATCH', "
    "'DELIVERY_FAILED', 'DELIVERED', 'RETURN_PENDING', 'RETURNED', 'CANCELLED')",
    "paid_has_payment_ref": "NOT status IN ('AWAITING_DISPATCH', 'IN_DISPATCH', "
    "'DELIVERY_FAILED', 'DELIVERED', 'RETURN_PENDING', 'RETURNED') OR payment_ref IS NOT NULL",
    "shipped_has_shipment": "NOT status IN ('IN_DISPATCH', 'DELIVERY_FAILED', 'DELIVERED', "
    "'RETURN_PENDING', 'RETURNED') OR courier IS NOT NULL",
    "delivered_has_retract_until": "NOT status IN ('DELIVERED', 'RETURN_PENDING') "
    "OR retract_until IS NOT NULL",
}
ADDED = {
    "valid_delivery_failure_reason": "delivery_failure_reason IN "
    "('LOST', 'REFUSED', 'UNREACHABLE')",
    "failed_delivery_has_reason": "status <> 'DELIVERY_FAILED' "
    "OR delivery_failure_reason IS NOT NULL",
    "delivery_failure_reason_only_when_failed": "delivery_failure_reason IS NULL "
    "OR status IN ('DELIVERY_FAILED', 'RETURNED')",
    "returned_has_one_origin": "status <> 'RETURNED' "
    "OR (retract_until IS NULL) <> (delivery_failure_reason IS NULL)",
}


def _drop_checks(names: Sequence[str]) -> None:
    for name in names:
        op.drop_constraint(op.f(f"ck_orders_{name}"), "orders", type_="check")


def _create_checks(conditions: dict[str, str]) -> None:
    for name, condition in conditions.items():
        op.create_check_constraint(op.f(f"ck_orders_{name}"), "orders", condition)


def upgrade() -> None:
    op.add_column("orders", sa.Column("delivery_failure_reason", sa.String(32), nullable=True))
    _drop_checks(list(BEFORE))
    _create_checks(AFTER | ADDED)


def downgrade() -> None:
    _drop_checks([*AFTER, *ADDED])
    _create_checks(BEFORE)
    op.drop_column("orders", "delivery_failure_reason")
