"""Infraestructura de docker compose y recursos propios de cada prueba.

Los valores salen de las mismas variables que usa docker-compose.yml (.env); los valores por
defecto coinciden con .env.example. Cada prueba crea su base de PostgreSQL (migrada y con el
tenant por defecto, como ``make migrate``), su base de MongoDB, su exchange y su cola, y los borra
al terminar: nunca toca los datos de ``make up`` ni choca con otra ejecución en paralelo.
"""

import os
import subprocess
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from pymongo import MongoClient

from tests.stack import (
    AUDIT_ROOT,
    ORDERS_ROOT,
    PANEL_ORIGIN,
    Resources,
    Stack,
    service_python,
)

DEFAULTS = {
    "POSTGRES_USER": "orderflow",
    "POSTGRES_PASSWORD": "orderflow",
    "POSTGRES_DB": "orders_inventory",
    "POSTGRES_HOST": "127.0.0.1",
    "POSTGRES_PORT": "5432",
    "MONGO_INITDB_ROOT_USERNAME": "orderflow",
    "MONGO_INITDB_ROOT_PASSWORD": "orderflow",
    "MONGO_HOST": "127.0.0.1",
    "MONGO_PORT": "27017",
    "RABBITMQ_DEFAULT_USER": "orderflow",
    "RABBITMQ_DEFAULT_PASS": "orderflow",
    "RABBITMQ_HOST": "127.0.0.1",
    "RABBITMQ_PORT": "5672",
    "RABBITMQ_MANAGEMENT_PORT": "15672",
}

# Procesos de prueba: el origen del panel, y relay y reintentos rápidos para no esperar los valores
# de producción.
FAST = {
    "LOG_LEVEL": "INFO",
    "ALLOWED_ORIGINS": PANEL_ORIGIN,
    "OUTBOX_RELAY_INTERVAL_SECONDS": "1",
    "AUDIT_MAX_RETRIES": "40",
    "AUDIT_RETRY_FIRST_DELAY_SECONDS": "1",
    "AUDIT_RETRY_MAX_DELAY_SECONDS": "2",
}

# Lo mismo que el comando orders-inventory-tenant.
CREATE_TENANT = "from orders_inventory.infrastructure.create_tenant import main; main()"

type StackFactory = Callable[..., Stack]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        attack = "security" in item.path.parts
        item.add_marker(pytest.mark.security if attack else pytest.mark.e2e)


@pytest.fixture(scope="session")
def infra() -> dict[str, str]:
    """Variables de la infraestructura: .env si se cargó, si no los valores de .env.example."""
    env = dict(os.environ)
    for name, value in DEFAULTS.items():
        if not env.get(name, "").strip():
            env[name] = value
    env["TENANT_CURRENCY"] = "CLP"  # la de los productos de estas pruebas
    return env


@pytest.fixture(scope="session")
def pythons() -> tuple[str, str]:
    """Intérpretes de orders-inventory y audit-catalog, con sus dependencias del lockfile."""
    return service_python(ORDERS_ROOT), service_python(AUDIT_ROOT)


def own_resources() -> Resources:
    suffix = uuid.uuid4().hex[:10]
    return Resources(
        postgres_db=f"e2e_orders_{suffix}",
        mongo_db=f"e2e_audit_{suffix}",
        exchange=f"e2e.events.{suffix}",
        queue=f"e2e.audit.{suffix}",
    )


@pytest.fixture
def resources() -> Resources:
    return own_resources()


def postgres_conninfo(infra: dict[str, str], database: str) -> str:
    return psycopg.conninfo.make_conninfo(
        host=infra["POSTGRES_HOST"],
        port=infra["POSTGRES_PORT"],
        user=infra["POSTGRES_USER"],
        password=infra["POSTGRES_PASSWORD"],
        dbname=database,
        connect_timeout=5,
    )


@contextmanager
def orders_database(
    infra: dict[str, str], resources: Resources, pythons: tuple[str, str]
) -> Iterator[str]:
    """Base de PostgreSQL de la prueba, como la deja ``make migrate``: esquema y tenant."""
    admin = postgres_conninfo(infra, infra["POSTGRES_DB"])
    name = resources.postgres_db
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(f'CREATE DATABASE "{name}"')
    try:
        for arguments in (["-m", "alembic", "upgrade", "head"], ["-c", CREATE_TENANT]):
            step = subprocess.run(
                [pythons[0], *arguments],
                cwd=ORDERS_ROOT,
                env={**infra, "POSTGRES_DB": name},
                capture_output=True,
                text=True,
                check=False,
            )
            if step.returncode != 0:
                raise RuntimeError(f"No se pudo preparar {name}:\n{step.stderr}")
        yield postgres_conninfo(infra, name)
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def orders_db(
    infra: dict[str, str], resources: Resources, pythons: tuple[str, str]
) -> Iterator[str]:
    with orders_database(infra, resources, pythons) as conninfo:
        yield conninfo


@contextmanager
def audit_database(
    infra: dict[str, str], resources: Resources
) -> Iterator[MongoClient[dict[str, Any]]]:
    """Cliente de MongoDB que al terminar borra la base de la prueba."""
    client: MongoClient[dict[str, Any]] = MongoClient(
        host=infra["MONGO_HOST"],
        port=int(infra["MONGO_PORT"]),
        username=infra["MONGO_INITDB_ROOT_USERNAME"],
        password=infra["MONGO_INITDB_ROOT_PASSWORD"],
        serverSelectionTimeoutMS=5000,
    )
    try:
        yield client
    finally:
        client.drop_database(resources.mongo_db)
        client.close()


@pytest.fixture
def mongo(infra: dict[str, str], resources: Resources) -> Iterator[MongoClient[dict[str, Any]]]:
    with audit_database(infra, resources) as client:
        yield client


@contextmanager
def stack_factory(
    infra: dict[str, str], resources: Resources, pythons: tuple[str, str], logs: Path
) -> Iterator[StackFactory]:
    """Arma el stack; los puertos permiten pasar por un proxy.

    ``rabbitmq_port`` y ``mongo_port`` valen para todos los procesos. ``api_postgres_port`` y
    ``relay_postgres_port`` separan la base de la API y la del relay, para cortar una sin la otra.
    """
    stacks: list[Stack] = []
    management = f"http://{infra['RABBITMQ_HOST']}:{infra['RABBITMQ_MANAGEMENT_PORT']}"

    def build(
        rabbitmq_port: int | None = None,
        mongo_port: int | None = None,
        api_postgres_port: int | None = None,
        relay_postgres_port: int | None = None,
        expirer: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> Stack:
        env = {
            **infra,
            **FAST,
            "POSTGRES_DB": resources.postgres_db,
            "MONGO_DB": resources.mongo_db,
            "RABBITMQ_EXCHANGE": resources.exchange,
            "AUDIT_EVENTS_QUEUE": resources.queue,
            **(extra_env or {}),
        }
        if rabbitmq_port is not None:
            env["RABBITMQ_HOST"], env["RABBITMQ_PORT"] = "127.0.0.1", str(rabbitmq_port)
        if mongo_port is not None:
            env["MONGO_HOST"], env["MONGO_PORT"] = "127.0.0.1", str(mongo_port)
        stack = Stack(
            env=env,
            resources=resources,
            orders_python=pythons[0],
            audit_python=pythons[1],
            logs=logs,
            rabbitmq_management=management,
            expirer=expirer,
            overrides={
                name: {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": str(port)}
                for name, port in (
                    ("orders-api", api_postgres_port),
                    ("relay", relay_postgres_port),
                )
                if port is not None
            },
        )
        stacks.append(stack)
        return stack

    try:
        yield build
    finally:
        for stack in stacks:
            stack.stop_all()
        if stacks:
            _delete_rabbitmq_resources(stacks[0])


@pytest.fixture
def make_stack(
    infra: dict[str, str],
    resources: Resources,
    pythons: tuple[str, str],
    orders_db: str,
    mongo: MongoClient[dict[str, Any]],
    tmp_path: Path,
) -> Iterator[StackFactory]:
    with stack_factory(infra, resources, pythons, tmp_path) as build:
        yield build


def _delete_rabbitmq_resources(stack: Stack) -> None:
    """Borra la cola de la prueba, su ``.dead``, sus ``.retry.<ms>`` y los dos exchanges."""
    prefix = stack.resources.queue
    vhost = stack.env.get("RABBITMQ_VHOST") or "/"
    reply = stack.rabbitmq("GET", "/queues")
    for queue in reply.body if reply.status == 200 else []:
        if queue["vhost"] == vhost and (
            queue["name"] == prefix or queue["name"].startswith(f"{prefix}.")
        ):
            stack.rabbitmq("DELETE", stack.queue_path(queue["name"]))
    stack.rabbitmq("DELETE", stack.resource_path("exchanges", stack.resources.exchange))
    stack.rabbitmq("DELETE", stack.resource_path("exchanges", f"{prefix}.recorded"))
