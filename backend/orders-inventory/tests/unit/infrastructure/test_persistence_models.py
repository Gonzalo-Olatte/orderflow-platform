"""El modelo relacional declara lo que piden la 2.1 y las tareas que lo usan."""

import pytest
from sqlalchemy import CheckConstraint, Index, UniqueConstraint

from orders_inventory.application.ports import PaymentTransactionStatus
from orders_inventory.domain.cart import CartStatus
from orders_inventory.domain.order import CancelReason, OrderStatus
from orders_inventory.infrastructure.persistence.models import metadata, sql_in


def checks(table: str) -> dict[str, str]:
    return {
        str(constraint.name): str(constraint.sqltext)
        for constraint in metadata.tables[table].constraints
        if isinstance(constraint, CheckConstraint)
    }


def unique_column_sets(table: str) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in metadata.tables[table].constraints
        if isinstance(constraint, UniqueConstraint)
    }


def test_declares_the_tables_of_the_service():
    assert set(metadata.tables) == {
        "tenants",
        "products",
        "orders",
        "order_lines",
        "carts",
        "cart_items",
        "payments",
        "payment_transactions",
        "simulated_webpay_transactions",
        "idempotency_keys",
        "outbox",
    }


def test_sql_in_quotes_each_value():
    assert sql_in("status", ("A", "B")) == "status IN ('A', 'B')"


@pytest.mark.parametrize(
    ("table", "check", "values"),
    [
        ("orders", "ck_orders_valid_status", [s.value for s in OrderStatus]),
        ("orders", "ck_orders_valid_cancel_reason", [r.value for r in CancelReason]),
        ("carts", "ck_carts_valid_status", [s.value for s in CartStatus]),
        (
            "payment_transactions",
            "ck_payment_transactions_valid_status",
            [s.value for s in PaymentTransactionStatus],
        ),
    ],
)
def test_status_checks_follow_the_domain_enums(table, check, values):
    for value in values:
        assert f"'{value}'" in checks(table)[check]


def test_orders_store_lifecycle_data():
    columns = set(metadata.tables["orders"].columns.keys())
    assert {
        "status",
        "pay_until",
        "cancel_reason",
        "courier",
        "tracking_number",
        "retract_until",
        "payment_ref",
    } <= columns


def test_every_timestamp_keeps_its_time_zone():
    for table in metadata.tables.values():
        for column in table.columns:
            if column.name.endswith(("_at", "_until")):
                assert column.type.timezone is True, f"{table.name}.{column.name}"  # type: ignore[attr-defined]


def test_money_columns_hold_four_decimals():
    money = {
        ("products", "price_amount"),
        ("order_lines", "unit_price_amount"),
        ("cart_items", "unit_price_amount"),
        ("payments", "amount"),
        ("payment_transactions", "amount"),
        ("simulated_webpay_transactions", "amount"),
        ("simulated_webpay_transactions", "charged_amount"),
    }
    for table, column in money:
        numeric = metadata.tables[table].columns[column].type
        assert (numeric.precision, numeric.scale) == (19, 4)  # type: ignore[attr-defined]


def test_payment_reference_is_unique():
    assert ("payment_ref",) in unique_column_sets("payments")


def test_idempotency_keys_store_key_hash_and_response():
    table = metadata.tables["idempotency_keys"]
    assert [column.name for column in table.primary_key.columns] == ["key"]
    assert {"request_hash", "response_status", "response_body"} <= set(table.columns.keys())


def test_lines_and_items_keep_one_row_per_sku_in_order():
    assert ("order_id", "sku") in unique_column_sets("order_lines")
    assert ("cart_id", "sku") in unique_column_sets("cart_items")
    assert "position" in metadata.tables["order_lines"].primary_key.columns
    assert "position" in metadata.tables["cart_items"].primary_key.columns


def test_products_repeat_the_stock_invariants():
    assert set(checks("products")) >= {
        "ck_products_on_hand_not_negative",
        "ck_products_reserved_not_negative",
        "ck_products_reserved_within_on_hand",
    }


@pytest.mark.parametrize(
    ("table", "index", "where"),
    [
        ("orders", "ix_orders_pending_payment_pay_until", "status = 'PENDING_PAYMENT'"),
        ("carts", "ix_carts_active_expires_at", "status = 'ACTIVE'"),
        ("payment_transactions", "ix_payment_transactions_open_created_at", "status = 'OPEN'"),
        ("outbox", "ix_outbox_unpublished_position", "published_at IS NULL"),
    ],
)
def test_partial_indexes_for_background_jobs(table, index, where):
    indexes = {i.name: i for i in metadata.tables[table].indexes if isinstance(i, Index)}
    assert str(indexes[index].dialect_options["postgresql"]["where"]) == where


def test_constraint_names_follow_the_naming_convention():
    names = {
        str(constraint.name)
        for table in metadata.tables.values()
        for constraint in table.constraints
    }
    assert {
        "pk_orders",
        "fk_order_lines_order_id_orders",
        "uq_payments_payment_ref",
        "ck_orders_paid_has_payment_ref",
    } <= names
