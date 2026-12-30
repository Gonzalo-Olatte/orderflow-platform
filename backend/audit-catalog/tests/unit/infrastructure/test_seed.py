"""Seed del catálogo con el repositorio en memoria, y sus imágenes en el panel."""

import contextlib
import re
from pathlib import Path

import pytest

from audit_catalog.application.use_cases.catalog import (
    get_catalog_product,
    update_catalog_attributes,
)
from audit_catalog.infrastructure import seed as module
from audit_catalog.infrastructure.persistence.settings import MongoSettings
from audit_catalog.infrastructure.seed import CATALOG, SeedReport, seed
from tests.unit.fakes import InMemoryCatalog

REPOSITORY = Path(__file__).resolve().parents[5]
PUBLIC = REPOSITORY / "frontend" / "apps" / "shell" / "public"
PHOTOS = PUBLIC / "assets" / "products"
ORDERS_SEED = (
    REPOSITORY / "backend/orders-inventory/src/orders_inventory/infrastructure/seed.py"
).read_text(encoding="utf-8")
SKUS = tuple(product.sku for product in CATALOG)


def test_every_example_has_its_own_image_category_and_brand():
    catalog = InMemoryCatalog()

    assert seed(catalog) == SeedReport(created=SKUS, existing=())

    assert len({product.image.url for product in CATALOG}) == len(set(SKUS)) == 8
    for product in CATALOG:
        stored = get_catalog_product(catalog, "default", product.sku)
        assert stored.image is not None
        assert (stored.image.url, stored.image.alt) == (product.image.url, product.image.alt)
        assert dict(stored.attributes) == product.attributes
        assert {"categoria", "marca", "descripcion"} <= set(stored.attributes)


def test_running_it_again_keeps_the_changes_and_leaves_no_warnings(json_logs):
    catalog = InMemoryCatalog()
    seed(catalog, CATALOG[:1])
    update_catalog_attributes(catalog, "default", SKUS[0], {"talla": "XL"})
    json_logs()

    assert seed(catalog) == SeedReport(created=SKUS[1:], existing=SKUS[:1])

    assert get_catalog_product(catalog, "default", SKUS[0]).attributes["talla"] == "XL"
    assert [line for line in json_logs() if line["level"] != "INFO"] == []


def test_a_product_added_meanwhile_by_another_process_counts_as_existing(monkeypatch):
    catalog = InMemoryCatalog()
    seed(catalog, CATALOG[:1])
    monkeypatch.setattr(catalog, "get", lambda tenant, sku: None)

    assert seed(catalog, CATALOG[:1]) == SeedReport(created=(), existing=SKUS[:1])


def test_main_seeds_the_configured_database_and_prints_a_summary(monkeypatch, capsys):
    catalog = InMemoryCatalog()
    seed(catalog, CATALOG[1:])
    settings = MongoSettings("127.0.0.1", 27017, "x", "x", "tienda")
    monkeypatch.setattr(module, "configure_logging", lambda: None)
    monkeypatch.setattr(module, "mongo_settings", lambda: settings)
    monkeypatch.setattr(module, "create_client", contextlib.nullcontext)
    opened = {(settings, "tienda"): catalog}
    monkeypatch.setattr(module, "MongoCatalogRepository", lambda *args: opened[args])

    module.main()

    assert capsys.readouterr().out.splitlines() == [
        "Seed del catálogo: 1 productos creados, 7 ya existían (sin cambios).",
        "  + AND-CHA-001",
        *(f"  = {sku}" for sku in SKUS[1:]),
    ]


# --- Lo que el seed da por hecho de los otros proyectos -------------------------------------


@pytest.mark.parametrize("sku", SKUS)
def test_every_example_is_a_product_of_orders_inventory(sku):
    assert f'sku="{sku}"' in ORDERS_SEED


def test_the_panel_has_only_the_photos_of_the_examples_and_the_generic_one():
    expected = {PUBLIC / product.image.url.removeprefix("/") for product in CATALOG}
    assert set(PHOTOS.glob("*.webp")) == expected | {PHOTOS / "generic.webp"}


@pytest.mark.parametrize("photo", sorted(PHOTOS.glob("*.webp")), ids=lambda photo: photo.stem)
def test_every_photo_is_a_real_webp_with_its_licence(photo):
    header = photo.read_bytes()[:12]
    assert (header[:4], header[8:]) == (b"RIFF", b"WEBP")
    licences = (PHOTOS / "LICENCIAS.md").read_text(encoding="utf-8")
    assert re.search(rf"^\| `{photo.name}` +\|", licences, re.MULTILINE)
