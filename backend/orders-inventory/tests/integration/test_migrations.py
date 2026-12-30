"""Migraciones de Alembic contra PostgreSQL real.

Cada prueba trabaja en una base temporal propia, creada y borrada aquí: el ``downgrade``
nunca toca la base que usa ``make migrate`` en el equipo de desarrollo.
"""

import uuid
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from orders_inventory.infrastructure.persistence.database import database_url
from orders_inventory.infrastructure.persistence.models import metadata

SERVICE_ROOT = Path(__file__).resolve().parents[2]
TABLES = {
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


def alembic_config() -> Config:
    return Config(str(SERVICE_ROOT / "alembic.ini"))


@pytest.fixture
def scratch_env(postgres_conninfo: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """Base vacía y temporal; las variables POSTGRES_* apuntan a ella durante la prueba."""
    name = f"orderflow_migrations_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_conninfo, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    params = psycopg.conninfo.conninfo_to_dict(postgres_conninfo)
    monkeypatch.setenv("POSTGRES_HOST", str(params["host"]))
    monkeypatch.setenv("POSTGRES_PORT", str(params["port"]))
    monkeypatch.setenv("POSTGRES_USER", str(params["user"]))
    monkeypatch.setenv("POSTGRES_PASSWORD", str(params["password"]))
    monkeypatch.setenv("POSTGRES_DB", name)
    monkeypatch.delenv("POSTGRES_SSLMODE", raising=False)
    try:
        yield database_url()
    finally:
        with psycopg.connect(postgres_conninfo, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def engine(scratch_env: URL) -> Iterator[Engine]:
    engine = create_engine(scratch_env)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def migrated(engine: Engine) -> Engine:
    """Base temporal con ``upgrade head`` aplicado como lo hace ``make migrate``."""
    command.upgrade(alembic_config(), "head")
    return engine


def table_names(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_upgrade_creates_every_table(migrated):
    assert table_names(migrated) == TABLES | {"alembic_version"}


def test_upgrade_leaves_the_database_at_head(migrated):
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with migrated.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    assert current == head == "0006"


def test_upgrade_twice_is_a_no_op(migrated):
    command.upgrade(alembic_config(), "head")
    assert table_names(migrated) == TABLES | {"alembic_version"}


def test_migrated_schema_matches_the_model(migrated):
    """Sin deriva: lo que crea la migración es exactamente lo que declara models.py."""
    with migrated.connect() as connection:
        diff = compare_metadata(
            MigrationContext.configure(connection, opts={"compare_server_default": True}),
            metadata,
        )
    assert diff == []


@pytest.mark.parametrize("table", sorted(TABLES))
def test_check_constraints_match_the_model(migrated, table):
    """``compare_metadata`` no compara CHECK: se comparan aquí, con la condición que entendió
    PostgreSQL al crear el modelo en otro esquema."""
    with migrated.begin() as connection:
        connection.execute(text("CREATE SCHEMA modelo"))
        metadata.create_all(connection.execution_options(schema_translate_map={None: "modelo"}))
    inspector = inspect(migrated)

    def checks(schema: str | None) -> dict[str | None, str]:
        found = inspector.get_check_constraints(table, schema=schema)
        return {check["name"]: check["sqltext"] for check in found}

    assert checks(None) == checks("modelo")


def test_downgrade_reverts_cleanly_and_upgrade_applies_again(migrated):
    config = alembic_config()
    command.downgrade(config, "base")
    assert table_names(migrated) == {"alembic_version"}
    with migrated.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() is None

    command.upgrade(config, "head")
    assert table_names(migrated) == TABLES | {"alembic_version"}


def test_an_external_connection_can_run_the_migrations(engine):
    """Quien llama desde código puede entregar su conexión (y su transacción)."""
    config = alembic_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    assert table_names(engine) == TABLES | {"alembic_version"}


def insert_product(
    connection: Connection, sku: str = "TSH-001", on_hand: int = 5, reserved: int = 0
) -> None:
    connection.execute(
        text(
            "INSERT INTO products (sku, name, price_amount, currency, on_hand, reserved) "
            "VALUES (:sku, 'Polera', :price, 'CLP', :on_hand, :reserved)"
        ),
        {"sku": sku, "price": Decimal("9990"), "on_hand": on_hand, "reserved": reserved},
    )


def insert_order(
    connection: Connection, status: str = "PENDING_PAYMENT", **extra: str
) -> uuid.UUID:
    order_id = uuid.uuid4()
    columns: dict[str, object] = {"id": order_id, "status": status, "currency": "CLP", **extra}
    names = ", ".join(columns)
    values = ", ".join(f":{name}" for name in columns)
    connection.execute(
        text(f"INSERT INTO orders ({names}, pay_until) VALUES ({values}, now())"), columns
    )
    return order_id


def violates(engine: Engine, statement: Callable[[Connection], object]) -> str:
    """Ejecuta ``statement(connection)`` y devuelve el nombre de la restricción violada."""
    with pytest.raises(IntegrityError) as raised, engine.begin() as connection:
        statement(connection)
    original = raised.value.orig
    assert isinstance(original, psycopg.errors.IntegrityError)
    return str(original.diag.constraint_name)


def test_products_never_reserve_more_than_on_hand(migrated):
    name = violates(migrated, lambda c: insert_product(c, on_hand=1, reserved=2))
    assert name == "ck_products_reserved_within_on_hand"


def test_products_never_have_negative_stock(migrated):
    name = violates(migrated, lambda c: insert_product(c, on_hand=-1))
    assert name == "ck_products_on_hand_not_negative"


def test_orders_require_a_reason_to_be_cancelled(migrated):
    name = violates(migrated, lambda c: insert_order(c, status="CANCELLED"))
    assert name == "ck_orders_cancel_reason_only_when_cancelled"


def test_orders_reject_unknown_statuses(migrated):
    name = violates(migrated, lambda c: insert_order(c, status="SHIPPED"))
    assert name == "ck_orders_valid_status"


def test_paid_orders_require_a_payment_reference(migrated):
    name = violates(migrated, lambda c: insert_order(c, status="AWAITING_DISPATCH"))
    assert name == "ck_orders_paid_has_payment_ref"


def test_dispatched_orders_require_courier_and_tracking(migrated):
    name = violates(
        migrated,
        lambda c: insert_order(c, status="IN_DISPATCH", payment_ref="WP-1", courier="Chilexpress"),
    )
    assert name == "ck_orders_shipment_complete"


def test_order_lines_keep_one_line_per_sku(migrated):
    def duplicate_line(connection):
        insert_product(connection)
        order_id = insert_order(connection)
        for position in (0, 1):
            connection.execute(
                text(
                    "INSERT INTO order_lines (order_id, position, sku, quantity, "
                    "unit_price_amount) VALUES (:order_id, :position, 'TSH-001', 1, 9990)"
                ),
                {"order_id": order_id, "position": position},
            )

    assert violates(migrated, duplicate_line) == "uq_order_lines_order_id_sku"


def test_a_payment_reference_is_recorded_only_once(migrated):
    def duplicate_payment(connection):
        order_id = insert_order(connection)
        for _ in range(2):
            connection.execute(
                text(
                    "INSERT INTO payments (payment_ref, order_id, amount, currency, outcome, "
                    "received_at) VALUES ('WP-42', :order_id, 9990, 'CLP', 'ACCEPTED', now())"
                ),
                {"order_id": order_id},
            )

    assert violates(migrated, duplicate_payment) == "uq_payments_payment_ref"


def test_only_an_order_waiting_for_payment_can_have_one_in_progress(migrated):
    name = violates(
        migrated,
        lambda c: insert_order(
            c, status="AWAITING_DISPATCH", payment_ref="WP-1", payment_token="tbk-1"
        ),
    )
    assert name == "ck_orders_payment_in_progress_only_when_pending"


def test_a_payment_transaction_belongs_to_an_order(migrated):
    name = violates(
        migrated,
        lambda c: c.execute(
            text(
                "INSERT INTO payment_transactions (token, order_id, amount, currency, "
                "created_at) VALUES ('tbk-1', :order_id, 9990, 'CLP', now())"
            ),
            {"order_id": uuid.uuid4()},
        ),
    )
    assert name == "fk_payment_transactions_order_id_orders"


def test_the_gateway_only_charges_an_answered_transaction(migrated):
    name = violates(
        migrated,
        lambda c: c.execute(
            text(
                "INSERT INTO simulated_webpay_transactions (token, buy_order, amount, currency, "
                "expires_at, committed_at) VALUES ('tbk-1', 'o-1', 9990, 'CLP', now(), now())"
            )
        ),
    )
    assert name == "ck_simulated_webpay_transactions_committed_has_answer"


def test_an_idempotency_key_is_stored_only_once(migrated):
    def duplicate_key(connection):
        for _ in range(2):
            connection.execute(
                text(
                    "INSERT INTO idempotency_keys (key, request_hash, response_status, "
                    "response_body) VALUES ('key-1', :hash, 201, '{}')"
                ),
                {"hash": "a" * 64},
            )

    assert violates(migrated, duplicate_key) == "pk_idempotency_keys"


def test_checked_out_carts_point_to_their_order(migrated):
    def checked_out_without_order(connection):
        connection.execute(
            text(
                "INSERT INTO carts (id, status, expires_at) "
                "VALUES (:id, 'CHECKED_OUT', now() + interval '2 hours')"
            ),
            {"id": uuid.uuid4()},
        )

    assert violates(migrated, checked_out_without_order) == "ck_carts_order_only_when_checked_out"


def test_outbox_numbers_events_in_insertion_order(migrated):
    with migrated.begin() as connection:
        for event_type in ("OrderCreated", "OrderPaid"):
            connection.execute(
                text(
                    "INSERT INTO outbox (event_id, event_type, event_version, aggregate_id, "
                    "payload, occurred_at) VALUES (:id, :type, 1, 'o-1', '{}', now())"
                ),
                {"id": uuid.uuid4(), "type": event_type},
            )
        rows = connection.execute(
            text("SELECT event_type FROM outbox WHERE published_at IS NULL ORDER BY position")
        ).scalars()
        assert list(rows) == ["OrderCreated", "OrderPaid"]


def test_a_return_saved_before_failed_deliveries_existed_stays_valid(migrated):
    command.downgrade(alembic_config(), "0004")
    with migrated.begin() as connection:
        insert_order(
            connection,
            status="RETURNED",
            payment_ref="WP-1",
            courier="Starken",
            tracking_number="ST-1",
            retract_until="2026-12-31T00:00:00+00:00",
        )

    command.upgrade(alembic_config(), "head")

    with migrated.connect() as connection:
        saved = connection.execute(text("SELECT status, delivery_failure_reason FROM orders"))
        assert saved.one() == ("RETURNED", None)


@pytest.mark.parametrize(
    ("status", "constraint"),
    [
        ("DELIVERY_FAILED", "ck_orders_valid_status"),
        ("RETURNED", "ck_orders_delivered_has_retract_until"),
    ],
)
def test_downgrading_after_a_failed_delivery_changes_nothing(migrated, status, constraint):
    """La versión anterior no conoce ese estado ni una devolución sin plazo de retracto."""
    command.downgrade(alembic_config(), "0005")
    with migrated.begin() as connection:
        insert_order(
            connection,
            status=status,
            payment_ref="WP-1",
            courier="Starken",
            tracking_number="ST-1",
            delivery_failure_reason="REFUSED",
        )

    with pytest.raises(IntegrityError, match=constraint):
        command.downgrade(alembic_config(), "0004")

    with migrated.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0005"
        reason = connection.scalar(text("SELECT delivery_failure_reason FROM orders"))
    assert reason == "REFUSED"


@pytest.mark.parametrize(
    ("extra", "constraint"),
    [
        ({"status": "DELIVERY_FAILED"}, "failed_delivery_has_reason"),
        (
            {"status": "IN_DISPATCH", "delivery_failure_reason": "LOST"},
            "delivery_failure_reason_only_when_failed",
        ),
        ({"status": "RETURNED"}, "returned_has_one_origin"),
        (
            {
                "status": "RETURNED",
                "delivery_failure_reason": "LOST",
                "retract_until": "2026-12-31T00:00:00+00:00",
            },
            "returned_has_one_origin",
        ),
    ],
)
def test_a_failed_delivery_and_its_return_keep_their_origin(migrated, extra, constraint):
    shipped = {"payment_ref": "WP-1", "courier": "Starken", "tracking_number": "ST-1"}
    name = violates(migrated, lambda c: insert_order(c, **shipped, **extra))
    assert name == f"ck_orders_{constraint}"


def test_downgrading_with_a_pending_return_changes_nothing(migrated):
    """La versión anterior daría su stock por devuelto: primero hay que recibirla."""
    command.downgrade(alembic_config(), "0004")
    with migrated.begin() as connection:
        insert_order(
            connection,
            status="RETURN_PENDING",
            payment_ref="WP-1",
            courier="Starken",
            tracking_number="ST-1",
            retract_until="2026-12-31T00:00:00+00:00",
        )

    with pytest.raises(IntegrityError, match="ck_orders_valid_status"):
        command.downgrade(alembic_config(), "0003")

    with migrated.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == "0004"
        assert connection.scalar(text("SELECT status FROM orders")) == "RETURN_PENDING"
