"""Las marcas de ejemplo de ``docs/ui`` y la API usan los mismos tokens.

El frontend se construye con ese archivo: si un token cambia de nombre en un solo lado, falla aquí.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from audit_catalog.domain.brand import DEFAULT_TOKENS, RULES, grouped
from audit_catalog.infrastructure.api.app import create_app
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

EXAMPLES_FILE = Path(__file__).resolve().parents[5] / "docs" / "ui" / "brand-tokens.example.json"
EXAMPLES: dict[str, dict[str, Any]] = {
    example["tenant_id"]: example
    for example in json.loads(EXAMPLES_FILE.read_text(encoding="utf-8"))["tenants"]
}


@pytest.fixture
def client() -> TestClient:
    return TestClient(
        create_app({}, InMemoryEventStore(), InMemoryCatalog(), idle_feed, brands=InMemoryBrands())
    )


def tokens_of(example: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in example.items() if name != "tenant_id"}


def test_the_default_brand_is_the_documented_one(client):
    assert grouped(DEFAULT_TOKENS) == tokens_of(EXAMPLES["default"])
    assert client.get("/tenants/default/brand").json() == EXAMPLES["default"]


def test_every_rule_has_a_default():
    paths = {
        path
        for name, rule in RULES.items()
        for path in ([name] if callable(rule) else [f"{name}.{token}" for token in rule])
    }
    assert paths == set(DEFAULT_TOKENS)


@pytest.mark.parametrize("tenant", sorted(EXAMPLES))
def test_every_example_brand_is_accepted_and_read_back(client, tenant):
    example = EXAMPLES[tenant]
    default_images = EXAMPLES["default"]["images"]

    saved = client.put(f"/tenants/{tenant}/brand", json=tokens_of(example))

    assert saved.status_code == 200
    assert saved.json() == {**example, "images": default_images | example["images"]}
    assert client.get(f"/tenants/{tenant}/brand").json() == saved.json()
