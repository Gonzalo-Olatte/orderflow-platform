"""Conexiones a la infraestructura real para las pruebas de integración.

Los valores salen de las mismas variables que usa docker-compose.yml (.env);
los valores por defecto coinciden con .env.example.
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Engine, create_engine, text

from orders_inventory.application.use_cases.tenants import create_tenant
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@pytest.fixture(scope="session")
def postgres_conninfo() -> str:
    return psycopg.conninfo.make_conninfo(
        host=_env("POSTGRES_HOST", "127.0.0.1"),
        port=_env("POSTGRES_PORT", "5432"),
        user=_env("POSTGRES_USER", "orderflow"),
        password=_env("POSTGRES_PASSWORD", "orderflow"),
        dbname=_env("POSTGRES_DB", "orders_inventory"),
        connect_timeout=5,
    )


@pytest.fixture
def pg_connection(postgres_conninfo: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(postgres_conninfo) as connection:
        yield connection


@pytest.fixture(scope="session")
def rabbitmq_url() -> str:
    user = _env("RABBITMQ_DEFAULT_USER", "orderflow")
    password = _env("RABBITMQ_DEFAULT_PASS", "orderflow")
    host = _env("RABBITMQ_HOST", "127.0.0.1")
    port = _env("RABBITMQ_PORT", "5672")
    return f"amqp://{user}:{password}@{host}:{port}/"


@pytest.fixture(scope="session")
def migrated_engine(postgres_conninfo: str) -> Iterator[Engine]:
    """Base temporal con todas las migraciones, compartida por la sesión de pruebas.

    Nunca se usa la base de ``make migrate``: las pruebas la vacían entre casos.
    ``lock_timeout`` convierte un bloqueo olvidado en un error en vez de colgar la suite.
    """
    name = f"orderflow_tests_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_conninfo, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    params = psycopg.conninfo.conninfo_to_dict(postgres_conninfo)
    url = URL.create(
        "postgresql+psycopg",
        username=str(params["user"]),
        password=str(params["password"]),
        host=str(params["host"]),
        port=int(str(params["port"])),
        database=name,
    )
    engine = create_engine(
        url, hide_parameters=True, connect_args={"options": "-c lock_timeout=5000"}
    )
    try:
        config = Config(str(SERVICE_ROOT / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with psycopg.connect(postgres_conninfo, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def clean_engine(migrated_engine: Engine) -> Engine:
    """La base temporal al empezar cada prueba: solo el tenant por defecto, que vende en CLP,
    como la deja ``make migrate``."""
    tables = ", ".join(table.name for table in metadata.sorted_tables)
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    create_tenant(SqlAlchemyUnitOfWork(migrated_engine), Tenant("CLP"))
    return migrated_engine
