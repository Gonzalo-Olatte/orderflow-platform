"""Puertos de la aplicación: lo que los casos de uso necesitan de la infraestructura."""

from datetime import datetime
from typing import Protocol

from audit_catalog.domain.brand import Brand
from audit_catalog.domain.catalog import CatalogProduct, Sku
from audit_catalog.domain.events import AuditEvent, RecordedEvent
from audit_catalog.domain.tenant import TenantId


class StoreUnavailableError(Exception):
    """El almacén no respondió o no confirmó la operación: hay que reintentar más tarde.

    Cualquier otra excepción de ``EventStore.add`` significa que ese evento en particular no se
    puede guardar, y reintentarlo daría lo mismo.
    """


class EventStore(Protocol):
    """Registro de eventos de auditoría, único por ``event_id``."""

    def add(self, event: AuditEvent, recorded_at: datetime) -> bool:
        """Guarda el evento de forma durable; ``False`` si ese ``event_id`` ya estaba."""
        ...


class OrderEventReader(Protocol):
    """Lectura de los eventos registrados de una orden."""

    def events_of_order(self, order_id: str) -> list[RecordedEvent]:
        """Todos los eventos de esa orden, en cualquier orden; vacío si no hay ninguno.

        Lanza ``StoreUnavailableError`` si el almacén no responde.
        """
        ...


class CatalogRepository(Protocol):
    """Productos del catálogo, únicos por tenant y SKU.

    Todos los métodos lanzan ``StoreUnavailableError`` si el almacén no responde.
    """

    def get(self, tenant: TenantId, sku: Sku) -> CatalogProduct | None:
        """El producto con su ``revision`` guardada, o ``None`` si no está."""
        ...

    def add(self, product: CatalogProduct) -> bool:
        """Lo guarda con una ``revision`` nueva; ``False`` si el tenant ya tiene ese SKU."""
        ...

    def update(self, product: CatalogProduct) -> bool:
        """Guarda sus atributos si la revisión guardada sigue siendo ``product.revision``.

        Cada escritura deja una revisión que nunca se repite, tampoco si el producto se borra y se
        crea de nuevo. ``False`` si otro cambio se guardó antes o el producto ya no es el que se
        leyó: nada cambia.
        """
        ...

    def remove(self, tenant: TenantId, sku: Sku) -> bool:
        """Lo quita del catálogo; ``False`` si no estaba."""
        ...

    def page(self, tenant: TenantId, after: Sku | None, limit: int) -> list[CatalogProduct]:
        """Hasta ``limit`` productos del tenant por orden de SKU, los siguientes a ``after``."""
        ...


class BrandRepository(Protocol):
    """La marca de cada tenant, una sola por tenant.

    Los dos métodos lanzan ``StoreUnavailableError`` si el almacén no responde.
    """

    def get(self, tenant: TenantId) -> Brand | None:
        """La marca guardada, o ``None`` si el tenant no tiene una propia."""
        ...

    def save(self, brand: Brand) -> None:
        """Reemplaza completa la marca del tenant, o la crea si no tenía."""
        ...
