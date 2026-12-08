"""Test de arquitectura: la capa de dominio es Python puro.

Falla si cualquier módulo de orders_inventory/domain importa frameworks o librerías de
infraestructura, o si importa las capas de aplicación o infraestructura.
"""

import ast
from pathlib import Path

import pytest

DOMAIN = Path(__file__).resolve().parents[3] / "src" / "orders_inventory" / "domain"

FORBIDDEN = {
    "fastapi",
    "starlette",
    "pydantic",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "psycopg2",
    "asyncpg",
    "pika",
    "aio_pika",
    "aiormq",
    "pymongo",
    "motor",
    "orders_inventory.application",
    "orders_inventory.infrastructure",
}


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def forbidden_in(modules: set[str]) -> set[str]:
    return {
        module
        for module in modules
        for banned in FORBIDDEN
        if module == banned or module.startswith(f"{banned}.")
    }


def domain_files() -> list[Path]:
    return sorted(DOMAIN.rglob("*.py"))


def test_domain_folder_is_found():
    assert len(domain_files()) >= 5


@pytest.mark.parametrize("path", domain_files(), ids=lambda path: path.name)
def test_domain_module_only_uses_pure_python(path):
    violations = forbidden_in(imported_modules(path.read_text(encoding="utf-8")))
    assert not violations, f"{path.name} importa {sorted(violations)}"


@pytest.mark.parametrize(
    "source",
    [
        "import fastapi",
        "from sqlalchemy.orm import Session",
        "from pydantic import BaseModel",
        "import pika",
        "import aio_pika.abc",
        "from orders_inventory.infrastructure.db import engine",
    ],
)
def test_detector_catches_forbidden_imports(source):
    assert forbidden_in(imported_modules(source))


@pytest.mark.parametrize(
    "source",
    [
        "import uuid",
        "from decimal import Decimal",
        "from orders_inventory.domain.errors import DomainError",
    ],
)
def test_detector_allows_standard_library_and_domain(source):
    assert not forbidden_in(imported_modules(source))
