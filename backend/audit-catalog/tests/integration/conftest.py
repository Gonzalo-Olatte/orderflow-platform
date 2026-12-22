"""Conexiones a la infraestructura real para las pruebas de integración.

Los valores salen de las mismas variables que usa docker-compose.yml (.env);
los valores por defecto coinciden con .env.example.
"""

import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.database import Database

from audit_catalog.application.retry import RetryPolicy
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings, rabbitmq_settings
from audit_catalog.infrastructure.persistence.event_store import create_client
from audit_catalog.infrastructure.persistence.settings import MongoSettings, mongo_settings

# Una base por ejecución: con un nombre fijo, dos ejecuciones simultáneas se borran los datos.
TEST_DATABASE = f"audit_catalog_tests_{uuid.uuid4().hex[:12]}"


def mongo_test_settings(**changes: Any) -> MongoSettings:
    defaults = {
        "MONGO_INITDB_ROOT_USERNAME": "orderflow",
        "MONGO_INITDB_ROOT_PASSWORD": "orderflow",
    }
    # La base siempre es la de pruebas: nunca la de MONGO_DB.
    return replace(mongo_settings({**defaults, **os.environ, "MONGO_DB": TEST_DATABASE}), **changes)


def rabbitmq_test_settings(**changes: Any) -> RabbitMqSettings:
    defaults = {"RABBITMQ_DEFAULT_USER": "orderflow", "RABBITMQ_DEFAULT_PASS": "orderflow"}
    return replace(rabbitmq_settings({**defaults, **os.environ}), **changes)


@pytest.fixture(scope="session")
def mongo_client() -> Iterator[MongoClient[dict[str, Any]]]:
    with create_client(mongo_test_settings()) as client:
        yield client
        client.drop_database(TEST_DATABASE)


@pytest.fixture
def test_db(mongo_client: MongoClient[dict[str, Any]]) -> Iterator[Database[dict[str, Any]]]:
    mongo_client.drop_database(TEST_DATABASE)
    yield mongo_client[TEST_DATABASE]
    mongo_client.drop_database(TEST_DATABASE)


@pytest.fixture(scope="session")
def rabbitmq_url() -> str:
    s = rabbitmq_test_settings()
    return f"amqp://{s.login}:{s.password}@{s.host}:{s.port}/"


@pytest.fixture
def broker_settings() -> RabbitMqSettings:
    """Exchange y cola propios de cada prueba: nunca los que usa el servicio."""
    suffix = uuid.uuid4().hex[:8]
    return rabbitmq_test_settings(
        exchange=f"test.events.{suffix}",
        queue=f"test.audit.{suffix}",
        retry=RetryPolicy(max_retries=40, first_delay=0.2, max_delay=0.4),
    )


@pytest.fixture
def publisher(broker_settings: RabbitMqSettings) -> Iterator[Any]:
    """Publica como orders-inventory en el exchange de la prueba; al final borra lo que creó."""
    from tests.integration.live_support import Publisher

    publisher = Publisher(broker_settings)
    yield publisher
    publisher.delete()


@pytest.fixture
def store(mongo_client: MongoClient[dict[str, Any]], test_db) -> MongoClient[dict[str, Any]]:
    """MongoDB con el ``OrderCreated`` de ``ORDER`` ya registrado."""
    from audit_catalog.infrastructure.persistence.event_store import MongoEventStore
    from tests.contracts.event_reader_contract import AT, event

    events = MongoEventStore(mongo_client, TEST_DATABASE)
    events.prepare()
    events.add(event("OrderCreated", 1), AT)
    return mongo_client
