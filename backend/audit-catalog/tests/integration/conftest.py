"""Conexiones a la infraestructura real para las pruebas de integración.

Los valores salen de las mismas variables que usa docker-compose.yml (.env);
los valores por defecto coinciden con .env.example.
"""

import os
from collections.abc import Iterator
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.database import Database


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@pytest.fixture(scope="session")
def mongo_client() -> Iterator[MongoClient[dict[str, Any]]]:
    client: MongoClient[dict[str, Any]] = MongoClient(
        host=_env("MONGO_HOST", "127.0.0.1"),
        port=int(_env("MONGO_PORT", "27017")),
        username=_env("MONGO_INITDB_ROOT_USERNAME", "orderflow"),
        password=_env("MONGO_INITDB_ROOT_PASSWORD", "orderflow"),
        serverSelectionTimeoutMS=5000,
    )
    yield client
    client.close()


@pytest.fixture
def test_db(mongo_client: MongoClient[dict[str, Any]]) -> Iterator[Database[dict[str, Any]]]:
    name = "audit_catalog_gate_test"
    mongo_client.drop_database(name)
    yield mongo_client[name]
    mongo_client.drop_database(name)


@pytest.fixture(scope="session")
def rabbitmq_url() -> str:
    user = _env("RABBITMQ_DEFAULT_USER", "orderflow")
    password = _env("RABBITMQ_DEFAULT_PASS", "orderflow")
    host = _env("RABBITMQ_HOST", "127.0.0.1")
    port = _env("RABBITMQ_PORT", "5672")
    return f"amqp://{user}:{password}@{host}:{port}/"
