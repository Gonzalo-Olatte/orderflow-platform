"""Dobles de prueba en memoria."""

import asyncio
import json
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from audit_catalog.application.live import LiveHub
from audit_catalog.domain.brand import Brand
from audit_catalog.domain.catalog import CatalogProduct, ProductImage, Sku
from audit_catalog.domain.events import AuditEvent, RecordedEvent
from audit_catalog.domain.tenant import TenantId

EVENT_ID = "12345678-1234-5678-1234-567812345678"


async def idle_feed(_: LiveHub, stop: asyncio.Event, ready: Callable[[], None]) -> None:
    """Fuente de eventos en vivo que no entrega ninguno: está lista y espera a que la paren."""
    ready()
    await stop.wait()


class InMemoryEventStore:
    """Implementa ``EventStore``; ``failures`` son las excepciones de los próximos ``add``."""

    def __init__(self, *failures: Exception) -> None:
        self.events: dict[uuid.UUID, tuple[AuditEvent, datetime]] = {}
        self._failures = list(failures)

    def add(self, event: AuditEvent, recorded_at: datetime) -> bool:
        if self._failures:
            raise self._failures.pop(0)
        if event.event_id in self.events:
            return False
        self.events[event.event_id] = (event, recorded_at)
        return True

    def events_of_order(self, order_id: str) -> list[RecordedEvent]:
        if self._failures:
            raise self._failures.pop(0)
        return [
            RecordedEvent(event=event, recorded_at=recorded_at)
            for event, recorded_at in self.events.values()
            if event.order_id == order_id
        ]


class InMemoryCatalog:
    """Implementa ``CatalogRepository``.

    ``failures`` son las excepciones de las próximas operaciones. ``concurrent_writes`` simula
    que otro proceso guarda el mismo producto justo antes de cada uno de los próximos ``update``.
    Las revisiones salen de un contador que nunca se reinicia, ni al borrar.
    """

    def __init__(self, *failures: Exception) -> None:
        self.products: dict[tuple[str, str], tuple[dict[str, Any], ProductImage | None, str]] = {}
        self.concurrent_writes = 0
        self.writes = 0
        self._failures = list(failures)

    def _fail(self) -> None:
        if self._failures:
            raise self._failures.pop(0)

    def _revision(self) -> str:
        self.writes += 1
        return f"r{self.writes}"

    def _save(self, key: tuple[str, str], product: CatalogProduct) -> None:
        self.products[key] = (dict(product.attributes), product.image, self._revision())

    def get(self, tenant: TenantId, sku: Sku) -> CatalogProduct | None:
        self._fail()
        stored = self.products.get((str(tenant), str(sku)))
        if stored is None:
            return None
        attributes, image, revision = stored
        return CatalogProduct(tenant, sku, attributes, revision=revision, image=image)

    def add(self, product: CatalogProduct) -> bool:
        self._fail()
        key = (str(product.tenant), str(product.sku))
        if key in self.products:
            return False
        self._save(key, product)
        return True

    def update(self, product: CatalogProduct) -> bool:
        self._fail()
        key = (str(product.tenant), str(product.sku))
        if self.concurrent_writes and key in self.products:
            self.concurrent_writes -= 1
            self.products[key] = (*self.products[key][:2], self._revision())
        stored = self.products.get(key)
        if stored is None or stored[2] != product.revision:
            return False
        self._save(key, product)
        return True

    def remove(self, tenant: TenantId, sku: Sku) -> bool:
        self._fail()
        return self.products.pop((str(tenant), str(sku)), None) is not None

    def page(self, tenant: TenantId, after: Sku | None, limit: int) -> list[CatalogProduct]:
        self._fail()
        skus = sorted(
            sku
            for owner, sku in self.products
            if owner == str(tenant) and (after is None or sku > str(after))
        )
        return [p for sku in skus[:limit] if (p := self.get(tenant, Sku(sku))) is not None]


class InMemoryBrands:
    """Implementa ``BrandRepository``; ``failures`` son las excepciones de lo que se pida."""

    def __init__(self, *failures: Exception) -> None:
        self.brands: dict[str, dict[str, str]] = {}
        self._failures = list(failures)

    def _fail(self) -> None:
        if self._failures:
            raise self._failures.pop(0)

    def get(self, tenant: TenantId) -> Brand | None:
        self._fail()
        own = self.brands.get(str(tenant))
        return None if own is None else Brand(tenant, own)

    def save(self, brand: Brand) -> None:
        self._fail()
        self.brands[str(brand.tenant)] = dict(brand.own)


def envelope(**changes: Any) -> dict[str, Any]:
    """Sobre tal como lo publica orders-inventory."""
    return {
        "event_id": EVENT_ID,
        "event_type": "OrderCreated",
        "event_version": 1,
        "aggregate_id": "order-1",
        "occurred_at": "2026-12-14T15:00:00.123456+00:00",
        "position": 41,
        "payload": {"order_id": "order-1", "total": "9990", "currency": "CLP"},
        **changes,
    }


def body(**changes: Any) -> bytes:
    return json.dumps(envelope(**changes)).encode()
