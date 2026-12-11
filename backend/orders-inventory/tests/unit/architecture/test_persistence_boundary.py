"""Test de arquitectura: base de datos y mensajería viven solo en infrastructure/.

Ningún módulo de ``domain`` ni de ``application`` puede importar SQLAlchemy, Alembic, el
driver de PostgreSQL ni los clientes de RabbitMQ: los casos de uso hablan con puertos y los
adaptadores traducen.
"""

from pathlib import Path

import pytest

from tests.unit.architecture.test_domain_purity import imported_modules

PACKAGE = Path(__file__).resolve().parents[3] / "src" / "orders_inventory"
PERSISTENCE_LIBRARIES = ("sqlalchemy", "alembic", "psycopg")


def persistence_imports(source: str) -> set[str]:
    return {
        module
        for module in imported_modules(source)
        if module.split(".")[0] in PERSISTENCE_LIBRARIES
    }


def modules_outside_infrastructure() -> list[Path]:
    infrastructure = PACKAGE / "infrastructure"
    return sorted(path for path in PACKAGE.rglob("*.py") if not path.is_relative_to(infrastructure))


def test_scans_domain_and_application():
    folders = {path.parent.name for path in modules_outside_infrastructure()}
    assert {"domain", "application"} <= folders


@pytest.mark.parametrize(
    "path", modules_outside_infrastructure(), ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_persistence_libraries_stay_in_infrastructure(path):
    found = persistence_imports(path.read_text(encoding="utf-8"))
    assert not found, f"{path.relative_to(PACKAGE)} importa {sorted(found)}"


@pytest.mark.parametrize(
    "source",
    ["from sqlalchemy.orm import Session", "import alembic.command", "import psycopg"],
)
def test_detector_catches_persistence_imports(source):
    assert persistence_imports(source)


def test_detector_ignores_other_imports():
    assert not persistence_imports("import uuid\nfrom orders_inventory.domain import errors")


def test_the_mapping_lives_in_infrastructure():
    models = PACKAGE / "infrastructure" / "persistence" / "models.py"
    assert "sqlalchemy" in persistence_imports(models.read_text(encoding="utf-8"))


MESSAGING_LIBRARIES = ("aio_pika", "aiormq", "pamqp", "pika")


@pytest.mark.parametrize(
    "path", modules_outside_infrastructure(), ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_messaging_libraries_stay_in_infrastructure(path):
    found = {
        module
        for module in imported_modules(path.read_text(encoding="utf-8"))
        if module.split(".")[0] in MESSAGING_LIBRARIES
    }
    assert not found, f"{path.relative_to(PACKAGE)} importa {sorted(found)}"
