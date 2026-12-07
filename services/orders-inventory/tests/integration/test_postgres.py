import psycopg
import pytest
from psycopg import errors


def test_server_is_postgres_17(pg_connection):
    row = pg_connection.execute("SHOW server_version_num").fetchone()
    assert row is not None
    assert int(row[0]) >= 170000


def test_select_for_update_blocks_a_concurrent_writer(postgres_conninfo, pg_connection):
    """El bloqueo pesimista en el que se apoya la prevención de sobreventa."""
    with psycopg.connect(postgres_conninfo, autocommit=True) as setup:
        setup.execute("DROP TABLE IF EXISTS gate_stock_probe")
        setup.execute("CREATE TABLE gate_stock_probe (sku text PRIMARY KEY, available int)")
        setup.execute("INSERT INTO gate_stock_probe VALUES ('TSH-001', 1)")
    try:
        with pg_connection.transaction():
            pg_connection.execute(
                "SELECT available FROM gate_stock_probe WHERE sku = 'TSH-001' FOR UPDATE"
            )
            with (
                psycopg.connect(postgres_conninfo) as competitor,
                pytest.raises(errors.LockNotAvailable),
            ):
                competitor.execute(
                    "SELECT available FROM gate_stock_probe WHERE sku = 'TSH-001' FOR UPDATE NOWAIT"
                )
    finally:
        with psycopg.connect(postgres_conninfo, autocommit=True) as cleanup:
            cleanup.execute("DROP TABLE gate_stock_probe")
