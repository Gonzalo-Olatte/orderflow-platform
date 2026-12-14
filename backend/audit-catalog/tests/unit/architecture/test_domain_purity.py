"""Test de arquitectura: la capa de dominio es Python puro.

Falla si cualquier módulo de audit_catalog/domain importa frameworks o librerías de
infraestructura, o si importa las capas de aplicación o infraestructura.

El dominio tampoco registra logs: ``logging`` es de la librería estándar, pero registrar es
responsabilidad de las capas de aplicación e infraestructura (tarea 2.0), así que se prohíbe
de forma explícita.

Hay dos defensas: una lista negra con nombres conocidos (para que el mensaje de error sea
claro) y una lista blanca que solo admite la librería estándar y el propio dominio, de modo
que cualquier dependencia nueva de terceros también rompe la prueba.

Los imports relativos (``from ..application import ...``) se prohíben en el dominio: así cada
import se puede comparar por su nombre completo con ambas listas.
"""

import ast
import sys
from pathlib import Path

import pytest

DOMAIN = Path(__file__).resolve().parents[3] / "src" / "audit_catalog" / "domain"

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
    "logging",
    "structlog",
    "audit_catalog.application",
    "audit_catalog.infrastructure",
}


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def relative_imports(source: str) -> list[str]:
    return [
        f"{'.' * node.level}{node.module or ''}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.level > 0
    ]


def forbidden_in(modules: set[str]) -> set[str]:
    return {
        module
        for module in modules
        for banned in FORBIDDEN
        if module == banned or module.startswith(f"{banned}.")
    }


ALLOWED_PACKAGE = "audit_catalog.domain"


def outside_whitelist(modules: set[str]) -> set[str]:
    return {
        module
        for module in modules
        if module.split(".")[0] not in sys.stdlib_module_names
        and module != ALLOWED_PACKAGE
        and not module.startswith(f"{ALLOWED_PACKAGE}.")
    }


def domain_files() -> list[Path]:
    return sorted(DOMAIN.rglob("*.py"))


def test_domain_folder_is_found():
    assert len(domain_files()) >= 2


@pytest.mark.parametrize("path", domain_files(), ids=lambda path: path.name)
def test_domain_module_only_uses_pure_python(path):
    violations = forbidden_in(imported_modules(path.read_text(encoding="utf-8")))
    assert not violations, f"{path.name} importa {sorted(violations)}"


@pytest.mark.parametrize("path", domain_files(), ids=lambda path: path.name)
def test_domain_module_uses_only_absolute_imports(path):
    relative = relative_imports(path.read_text(encoding="utf-8"))
    assert not relative, f"{path.name} usa imports relativos: {relative}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from . import errors", ["."]),
        ("from ..application.ports import UnitOfWork", ["..application.ports"]),
        ("import uuid\nfrom audit_catalog.domain import errors", []),
    ],
)
def test_detector_finds_relative_imports(source, expected):
    assert relative_imports(source) == expected


@pytest.mark.parametrize("path", domain_files(), ids=lambda path: path.name)
def test_domain_module_only_imports_stdlib_or_domain(path):
    extra = outside_whitelist(imported_modules(path.read_text(encoding="utf-8")))
    assert not extra, f"{path.name} importa fuera de la lista blanca: {sorted(extra)}"


@pytest.mark.parametrize(
    "source",
    [
        "import attrs",
        "from audit_catalog.application.ports import UnitOfWork",
        "from audit_catalog import __version__",
        "import audit_catalog.domainx",
    ],
)
def test_whitelist_rejects_anything_else(source):
    assert outside_whitelist(imported_modules(source))


@pytest.mark.parametrize(
    "source",
    [
        "import re",
        "from collections.abc import Mapping",
        "import audit_catalog.domain",
        "from audit_catalog.domain.events import DomainEvent",
    ],
)
def test_whitelist_allows_stdlib_and_domain(source):
    assert not outside_whitelist(imported_modules(source))


@pytest.mark.parametrize(
    "source",
    [
        "import fastapi",
        "from sqlalchemy.orm import Session",
        "from pydantic import BaseModel",
        "import pika",
        "import aio_pika.abc",
        "from audit_catalog.infrastructure.db import engine",
        "import logging",
        "from logging import getLogger",
        "import structlog",
    ],
)
def test_detector_catches_forbidden_imports(source):
    assert forbidden_in(imported_modules(source))


@pytest.mark.parametrize(
    "source",
    [
        "import uuid",
        "from decimal import Decimal",
        "from audit_catalog.domain.errors import DomainError",
    ],
)
def test_detector_allows_standard_library_and_domain(source):
    assert not forbidden_in(imported_modules(source))
