"""Test de arquitectura: MongoDB, RabbitMQ y HTTP viven solo en infrastructure/.

Ningún módulo de ``domain`` ni de ``application`` puede importar el driver de MongoDB, los
clientes de RabbitMQ ni el framework web: los casos de uso hablan con puertos y los
adaptadores traducen.
"""

from pathlib import Path

import pytest

from tests.unit.architecture.test_domain_purity import imported_modules

PACKAGE = Path(__file__).resolve().parents[3] / "src" / "audit_catalog"
PERSISTENCE_LIBRARIES = ("pymongo", "motor", "bson")
MESSAGING_LIBRARIES = ("aio_pika", "aiormq", "pamqp", "pika")
WEB_LIBRARIES = ("fastapi", "starlette", "pydantic", "uvicorn", "websockets")


def imports_from(source: str, libraries: tuple[str, ...]) -> set[str]:
    return {module for module in imported_modules(source) if module.split(".")[0] in libraries}


def modules_outside_infrastructure() -> list[Path]:
    infrastructure = PACKAGE / "infrastructure"
    return sorted(path for path in PACKAGE.rglob("*.py") if not path.is_relative_to(infrastructure))


def test_scans_domain_and_application():
    folders = {path.parent.name for path in modules_outside_infrastructure()}
    assert {"domain", "application"} <= folders


@pytest.mark.parametrize(
    "libraries",
    [PERSISTENCE_LIBRARIES, MESSAGING_LIBRARIES, WEB_LIBRARIES],
    ids=["mongodb", "rabbitmq", "web"],
)
@pytest.mark.parametrize(
    "path", modules_outside_infrastructure(), ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_infrastructure_libraries_stay_in_infrastructure(path, libraries):
    found = imports_from(path.read_text(encoding="utf-8"), libraries)
    assert not found, f"{path.relative_to(PACKAGE)} importa {sorted(found)}"


@pytest.mark.parametrize(
    ("source", "libraries"),
    [
        ("from pymongo import MongoClient", PERSISTENCE_LIBRARIES),
        ("from bson import ObjectId", PERSISTENCE_LIBRARIES),
        ("import aio_pika.abc", MESSAGING_LIBRARIES),
        ("from fastapi import APIRouter", WEB_LIBRARIES),
    ],
)
def test_detector_catches_infrastructure_imports(source, libraries):
    assert imports_from(source, libraries)


def test_detector_ignores_other_imports():
    source = "import uuid\nfrom audit_catalog.domain import errors"
    for libraries in (PERSISTENCE_LIBRARIES, MESSAGING_LIBRARIES, WEB_LIBRARIES):
        assert not imports_from(source, libraries)


def test_the_http_adapter_lives_in_infrastructure():
    app = PACKAGE / "infrastructure" / "api" / "app.py"
    assert "fastapi" in imports_from(app.read_text(encoding="utf-8"), WEB_LIBRARIES)
