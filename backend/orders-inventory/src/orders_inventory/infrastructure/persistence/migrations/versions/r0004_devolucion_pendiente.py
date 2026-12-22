"""Estado RETURN_PENDING: retracto aceptado, con el producto todavía en manos del cliente.

Las órdenes que ya estaban en RETURNED no cambian: sus unidades volvieron al stock al aceptar el
retracto. Bajar a 0003 falla sin cambiar nada si queda una orden en RETURN_PENDING, porque esa
versión daría su stock por devuelto: antes hay que recibir esas devoluciones.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = {
    "valid_status": "status IN ('PENDING_PAYMENT', 'AWAITING_DISPATCH', 'IN_DISPATCH', "
    "'DELIVERED', 'RETURNED', 'CANCELLED')",
    "paid_has_payment_ref": "NOT status IN ('AWAITING_DISPATCH', 'IN_DISPATCH', 'DELIVERED', "
    "'RETURNED') OR payment_ref IS NOT NULL",
    "shipped_has_shipment": "NOT status IN ('IN_DISPATCH', 'DELIVERED', 'RETURNED') "
    "OR courier IS NOT NULL",
    "delivered_has_retract_until": "NOT status IN ('DELIVERED', 'RETURNED') "
    "OR retract_until IS NOT NULL",
}
AFTER = {
    name: condition.replace("'DELIVERED', 'RETURNED'", "'DELIVERED', 'RETURN_PENDING', 'RETURNED'")
    for name, condition in BEFORE.items()
}


def _replace_checks(conditions: dict[str, str]) -> None:
    for name, condition in conditions.items():
        constraint = op.f(f"ck_orders_{name}")
        op.drop_constraint(constraint, "orders", type_="check")
        op.create_check_constraint(constraint, "orders", condition)


def upgrade() -> None:
    _replace_checks(AFTER)


def downgrade() -> None:
    _replace_checks(BEFORE)
