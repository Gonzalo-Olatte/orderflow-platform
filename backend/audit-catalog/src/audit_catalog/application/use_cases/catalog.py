"""Casos de uso del catálogo: atributos dinámicos e imagen de cada producto.

Reciben valores primitivos (tal como llegan por HTTP) y los convierten en objetos de dominio, así
que un SKU, un atributo o una imagen inválidos terminan en ``InvalidCatalogProductError``.

Los cambios siguen un ciclo leer-cambiar-guardar con control de revisión: si otro cambio al mismo
producto se guardó entre la lectura y la escritura, se vuelve a leer y se aplica otra vez sobre
lo nuevo, hasta ``MAX_ATTEMPTS`` veces. Ningún cambio pisa a otro y el tope de atributos se
cumple siempre sobre lo que realmente quedó guardado. Entre un intento y el siguiente se espera
un tiempo al azar que crece con cada intento (``jittered_pause``): sin esa espera, dos escritores
que cambian el mismo producto en bucle pueden chocar una y otra vez al mismo ritmo.
"""

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from audit_catalog.application.ports import CatalogRepository
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.catalog import CatalogProduct, ProductImage, Sku
from audit_catalog.domain.errors import (
    CatalogProductAlreadyExistsError,
    CatalogProductNotFoundError,
    CatalogUpdateConflictError,
)
from audit_catalog.domain.tenant import TenantId

MAX_ATTEMPTS = 10
PAUSE_STEP_SECONDS = 0.01


@dataclass(frozen=True, slots=True)
class NewImage:
    """Imagen pedida para un producto, todavía sin validar."""

    url: str
    alt: str


type Pause = Callable[[int], None]


def jittered_pause(attempt: int) -> None:
    """Espera al azar entre 0 y ``attempt`` veces ``PAUSE_STEP_SECONDS``."""
    time.sleep(random.uniform(0, attempt * PAUSE_STEP_SECONDS))  # noqa: S311 (no es un secreto)


def _existing(catalog: CatalogRepository, tenant: TenantId, sku: Sku) -> CatalogProduct:
    product = catalog.get(tenant, sku)
    if product is None:
        raise CatalogProductNotFoundError(f"El producto {sku} no está en el catálogo")
    return product


def _modify(
    catalog: CatalogRepository,
    tenant: str,
    sku: str,
    change: Callable[[CatalogProduct], None],
    pause: Pause,
) -> CatalogProduct:
    tenant_id, product_sku = TenantId(tenant), Sku(sku)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        product = _existing(catalog, tenant_id, product_sku)
        change(product)
        if catalog.update(product):
            return product
        if attempt < MAX_ATTEMPTS:
            pause(attempt)
    raise CatalogUpdateConflictError(
        f"El producto {product_sku} cambió {MAX_ATTEMPTS} veces mientras se guardaba; reintentar"
    )


@logged_use_case("create_catalog_product")
def create_catalog_product(
    catalog: CatalogRepository,
    tenant: str,
    sku: str,
    attributes: Mapping[str, object],
    image: NewImage | None = None,
) -> CatalogProduct:
    """Agrega el producto con sus atributos iniciales (pueden ser ninguno) y, si trae, su imagen."""
    product = CatalogProduct(
        TenantId(tenant),
        Sku(sku),
        attributes,
        image=None if image is None else ProductImage(image.url, image.alt),
    )
    if not catalog.add(product):
        raise CatalogProductAlreadyExistsError(f"El producto {product.sku} ya está en el catálogo")
    return product


@logged_use_case("get_catalog_product")
def get_catalog_product(catalog: CatalogRepository, tenant: str, sku: str) -> CatalogProduct:
    return _existing(catalog, TenantId(tenant), Sku(sku))


@logged_use_case("list_catalog_products")
def list_catalog_products(
    catalog: CatalogRepository, tenant: str, after: str | None, limit: int
) -> list[CatalogProduct]:
    """Una página del catálogo ordenada por SKU; ``after`` es el último SKU de la anterior."""
    return catalog.page(TenantId(tenant), None if after is None else Sku(after), limit)


@logged_use_case("replace_catalog_attributes")
def replace_catalog_attributes(
    catalog: CatalogRepository,
    tenant: str,
    sku: str,
    attributes: Mapping[str, object],
    pause: Pause = jittered_pause,
) -> CatalogProduct:
    """Deja exactamente estos atributos."""
    return _modify(
        catalog, tenant, sku, lambda product: product.replace_attributes(attributes), pause
    )


@logged_use_case("update_catalog_attributes")
def update_catalog_attributes(
    catalog: CatalogRepository,
    tenant: str,
    sku: str,
    changes: Mapping[str, object | None],
    pause: Pause = jittered_pause,
) -> CatalogProduct:
    """Agrega o cambia los atributos dados; los que vienen en ``None`` se quitan."""
    return _modify(catalog, tenant, sku, lambda product: product.update_attributes(changes), pause)


@logged_use_case("remove_catalog_attribute")
def remove_catalog_attribute(
    catalog: CatalogRepository, tenant: str, sku: str, name: str, pause: Pause = jittered_pause
) -> CatalogProduct:
    return _modify(catalog, tenant, sku, lambda product: product.remove_attribute(name), pause)


@logged_use_case("set_catalog_image")
def set_catalog_image(
    catalog: CatalogRepository,
    tenant: str,
    sku: str,
    image: NewImage,
    pause: Pause = jittered_pause,
) -> CatalogProduct:
    """Pone la imagen del producto o reemplaza la que tenía."""
    valid = ProductImage(image.url, image.alt)
    return _modify(catalog, tenant, sku, lambda product: product.change_image(valid), pause)


@logged_use_case("remove_catalog_image")
def remove_catalog_image(
    catalog: CatalogRepository, tenant: str, sku: str, pause: Pause = jittered_pause
) -> CatalogProduct:
    """Deja el producto sin imagen; si no tenía, no es un error."""
    return _modify(catalog, tenant, sku, lambda product: product.change_image(None), pause)


@logged_use_case("delete_catalog_product")
def delete_catalog_product(catalog: CatalogRepository, tenant: str, sku: str) -> None:
    """Quita el producto del catálogo con todos sus atributos y su imagen."""
    product_sku = Sku(sku)
    if not catalog.remove(TenantId(tenant), product_sku):
        raise CatalogProductNotFoundError(f"El producto {product_sku} no está en el catálogo")
