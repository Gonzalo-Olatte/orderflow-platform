"""Seed del catálogo contra MongoDB real."""

import pytest

from audit_catalog.infrastructure import seed as module
from audit_catalog.infrastructure.persistence.catalog_store import CATALOG as COLLECTION
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.seed import CATALOG, main, seed
from tests.integration.conftest import mongo_test_settings


def test_seeding_twice_leaves_the_same_catalog(mongo_client, test_db):
    catalog = MongoCatalogRepository(mongo_client, test_db.name)

    first = seed(catalog)
    after_first = list(test_db[COLLECTION].find())
    second = seed(catalog)

    assert len(first.created) == len(CATALOG) == len(after_first) == len(second.existing)
    assert second.created == ()
    assert list(test_db[COLLECTION].find()) == after_first


def test_the_command_reports_that_mongodb_is_down(monkeypatch):
    """Nadie escucha en el puerto: termina con un mensaje, no con un error sin explicar."""
    monkeypatch.setattr(module, "configure_logging", lambda: None)
    monkeypatch.setattr(module, "mongo_settings", lambda: mongo_test_settings(port=1))

    with pytest.raises(SystemExit, match=r"^Seed del catálogo: MongoDB no respondió: "):
        main()
