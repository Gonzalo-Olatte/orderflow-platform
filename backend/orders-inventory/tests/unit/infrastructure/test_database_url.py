import pytest

from orders_inventory.infrastructure.persistence.database import (
    DatabaseConfigError,
    database_url,
)

BASE = {
    "POSTGRES_USER": "orderflow",
    "POSTGRES_PASSWORD": "orderflow",
    "POSTGRES_DB": "orders_inventory",
}


def test_builds_a_psycopg_url_from_the_compose_variables():
    url = database_url({**BASE, "POSTGRES_HOST": "db.internal", "POSTGRES_PORT": "5433"})
    assert url.drivername == "postgresql+psycopg"
    assert (url.username, url.password) == ("orderflow", "orderflow")
    assert (url.host, url.port, url.database) == ("db.internal", 5433, "orders_inventory")
    assert dict(url.query) == {}


@pytest.mark.parametrize("blank", ["", "   "])
def test_host_and_port_default_to_local_postgres(blank):
    url = database_url({**BASE, "POSTGRES_HOST": blank, "POSTGRES_PORT": blank})
    assert (url.host, url.port) == ("127.0.0.1", 5432)


def test_host_and_port_may_be_omitted():
    url = database_url(BASE)
    assert (url.host, url.port) == ("127.0.0.1", 5432)


def test_reads_the_process_environment_by_default(monkeypatch):
    for name, value in BASE.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("POSTGRES_DB", "from_env")
    assert database_url().database == "from_env"


def test_special_characters_in_the_password_survive():
    url = database_url({**BASE, "POSTGRES_PASSWORD": "p@ss%w:rd/1"})
    assert url.password == "p@ss%w:rd/1"
    assert "p%40ss%25w%3Ard%2F1" in url.render_as_string(hide_password=False)


def test_sslmode_is_passed_for_managed_databases():
    url = database_url({**BASE, "POSTGRES_SSLMODE": " require "})
    assert dict(url.query) == {"sslmode": "require"}


@pytest.mark.parametrize("missing", ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"])
def test_credentials_and_database_are_required(missing):
    env = {**BASE, missing: " "}
    with pytest.raises(DatabaseConfigError) as raised:
        database_url(env)
    assert str(raised.value) == (
        f"Faltan variables de la base de datos: {missing} (ver .env.example)"
    )


def test_reports_every_missing_variable_at_once():
    with pytest.raises(DatabaseConfigError) as raised:
        database_url({})
    assert "POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB" in str(raised.value)


def test_rejects_a_port_that_is_not_a_number():
    with pytest.raises(DatabaseConfigError) as raised:
        database_url({**BASE, "POSTGRES_PORT": "abc"})
    assert str(raised.value) == "POSTGRES_PORT debe ser un número: 'abc'"


@pytest.mark.parametrize("port", ["0", "65536", "-1"])
def test_rejects_a_port_out_of_range(port):
    with pytest.raises(DatabaseConfigError) as raised:
        database_url({**BASE, "POSTGRES_PORT": port})
    assert str(raised.value) == f"POSTGRES_PORT fuera de rango: {int(port)}"


@pytest.mark.parametrize("port", ["1", "65535"])
def test_accepts_the_edges_of_the_port_range(port):
    assert database_url({**BASE, "POSTGRES_PORT": port}).port == int(port)
