"""Conexiones a la infraestructura real para las pruebas de integración.

Los valores salen de las mismas variables que usa docker-compose.yml (.env);
los valores por defecto coinciden con .env.example.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest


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
