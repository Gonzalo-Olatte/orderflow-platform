"""``/catalog/products``: la imagen y los atributos dinámicos de cada producto.

Los valores de los atributos llegan tal como vienen en el JSON, sin que FastAPI los convierta:
el dominio decide qué tipos admite. Los errores (``errors.py``) responden ``{"error", "detail"}``:
404 si el producto o el atributo no están, 409 si el SKU ya está en el catálogo o si otros cambios
simultáneos no dejaron guardar, 422 si algo no cumple las reglas y 503 si MongoDB no responde.

**Tenant:** todavía no hay tenants en la plataforma ni autenticación que diga quién llama, así que
toda petición usa ``DEFAULT_TENANT``. Lo resuelve una sola dependencia, ``current_tenant``: cuando
exista la identificación del tenant se cambia solo ella, sin tocar las rutas ni lo demás.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from audit_catalog.application.ports import CatalogRepository
from audit_catalog.application.use_cases.catalog import (
    NewImage,
    create_catalog_product,
    delete_catalog_product,
    get_catalog_product,
    list_catalog_products,
    remove_catalog_attribute,
    remove_catalog_image,
    replace_catalog_attributes,
    set_catalog_image,
    update_catalog_attributes,
)
from audit_catalog.domain.catalog import CatalogProduct
from audit_catalog.infrastructure.api.errors import CATALOG_TAG, error_responses

DEFAULT_TENANT = "default"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100

_ATTRIBUTES_EXAMPLE = {"color": "azul", "talla": ["S", "M", "L"], "garantia_meses": 12}
_IMAGE_EXAMPLE = {
    "url": "https://cdn.example.com/productos/polera-azul.webp",
    "alt": "Polera azul de manga corta, de frente",
}


def current_tenant() -> str:
    """El tenant de la petición; hoy siempre ``DEFAULT_TENANT``."""
    return DEFAULT_TENANT


Tenant = Annotated[str, Depends(current_tenant)]


class RequestBody(BaseModel):
    """Un campo que la ruta no admite responde 422 en vez de ignorarse."""

    model_config = ConfigDict(extra="forbid", strict=True)


class ImageIn(RequestBody):
    url: str = Field(
        description="URL https o ruta del panel, siempre WebP: termina en .webp",
        examples=[_IMAGE_EXAMPLE["url"]],
    )
    alt: str = Field(
        description="Qué muestra la foto, para quien no puede verla",
        examples=[_IMAGE_EXAMPLE["alt"]],
    )

    def to_command(self) -> NewImage:
        return NewImage(self.url, self.alt)


class NewCatalogProduct(RequestBody):
    sku: str = Field(examples=["TSH-001"])
    attributes: dict[str, Any] = Field(
        default_factory=dict,
        description="Texto, entero, decimal, booleano o lista de textos",
        examples=[_ATTRIBUTES_EXAMPLE],
    )
    image: ImageIn | None = None


class AttributesIn(RequestBody):
    attributes: dict[str, Any] = Field(examples=[_ATTRIBUTES_EXAMPLE])


class AttributeChanges(RequestBody):
    attributes: dict[str, Any] = Field(
        description="Los que traen un valor se agregan o cambian; los que traen null se quitan",
        examples=[{"color": "rojo", "garantia_meses": None}],
    )


class ProductImageOut(BaseModel):
    """Mostrarla con <img>."""

    url: str = Field(examples=[_IMAGE_EXAMPLE["url"]])
    alt: str = Field(examples=[_IMAGE_EXAMPLE["alt"]])


class CatalogProductOut(BaseModel):
    sku: str = Field(examples=["TSH-001"])
    attributes: dict[str, Any] = Field(
        description="Ordenados por nombre", examples=[_ATTRIBUTES_EXAMPLE]
    )
    image: ProductImageOut | None = Field(
        description="null si el producto no tiene: el panel muestra una imagen genérica"
    )


class CatalogPage(BaseModel):
    products: list[CatalogProductOut] = Field(description="Ordenados por SKU")
    next_after: str | None = Field(
        description="Valor de ``after`` para pedir la página siguiente; null si no hay más"
    )


def to_out(product: CatalogProduct) -> CatalogProductOut:
    attributes = {
        name: list(value) if isinstance(value, tuple) else value
        for name, value in product.attributes.items()
    }
    image = product.image
    return CatalogProductOut(
        sku=str(product.sku),
        attributes=attributes,
        image=None if image is None else ProductImageOut(url=image.url, alt=image.alt),
    )


def catalog_router(catalog: CatalogRepository) -> APIRouter:
    router = APIRouter(prefix="/catalog/products", tags=[CATALOG_TAG])

    @router.get("", responses=error_responses(422, 503))
    def list_products(
        tenant: Tenant,
        after: Annotated[str | None, Query(description="Último SKU de la página anterior")] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> CatalogPage:
        """Los productos del catálogo por orden de SKU, de a ``limit``."""
        products = list_catalog_products(catalog, tenant, after, limit)
        next_after = str(products[-1].sku) if len(products) == limit else None
        return CatalogPage(products=[to_out(p) for p in products], next_after=next_after)

    @router.post("", status_code=201, responses=error_responses(409, 422, 503))
    def create_product(tenant: Tenant, body: NewCatalogProduct) -> CatalogProductOut:
        """Agrega un SKU al catálogo con sus atributos iniciales y su imagen; 409 si ya está."""
        image = None if body.image is None else body.image.to_command()
        return to_out(create_catalog_product(catalog, tenant, body.sku, body.attributes, image))

    @router.get("/{sku}", responses=error_responses(404, 422, 503))
    def get_product(tenant: Tenant, sku: str) -> CatalogProductOut:
        return to_out(get_catalog_product(catalog, tenant, sku))

    @router.put("/{sku}/attributes", responses=error_responses(404, 409, 422, 503))
    def replace_attributes(tenant: Tenant, sku: str, body: AttributesIn) -> CatalogProductOut:
        """Deja exactamente estos atributos; la imagen no cambia."""
        return to_out(replace_catalog_attributes(catalog, tenant, sku, body.attributes))

    @router.patch("/{sku}/attributes", responses=error_responses(404, 409, 422, 503))
    def update_attributes(tenant: Tenant, sku: str, body: AttributeChanges) -> CatalogProductOut:
        """Agrega o cambia los atributos dados y quita los que vienen en null."""
        return to_out(update_catalog_attributes(catalog, tenant, sku, body.attributes))

    @router.delete(
        "/{sku}/attributes/{name}",
        status_code=204,
        responses=error_responses(404, 409, 422, 503),
    )
    def remove_attribute(tenant: Tenant, sku: str, name: str) -> Response:
        remove_catalog_attribute(catalog, tenant, sku, name)
        return Response(status_code=204)

    @router.put("/{sku}/image", responses=error_responses(404, 409, 422, 503))
    def set_image(tenant: Tenant, sku: str, body: ImageIn) -> CatalogProductOut:
        """Pone la imagen del producto o reemplaza la que tenía."""
        return to_out(set_catalog_image(catalog, tenant, sku, body.to_command()))

    @router.delete("/{sku}/image", status_code=204, responses=error_responses(404, 409, 422, 503))
    def remove_image(tenant: Tenant, sku: str) -> Response:
        """Deja el producto sin imagen; también responde 204 si no tenía."""
        remove_catalog_image(catalog, tenant, sku)
        return Response(status_code=204)

    @router.delete("/{sku}", status_code=204, responses=error_responses(404, 422, 503))
    def delete_product(tenant: Tenant, sku: str) -> Response:
        """Quita el SKU del catálogo con todos sus atributos y su imagen."""
        delete_catalog_product(catalog, tenant, sku)
        return Response(status_code=204)

    return router


def register_catalog(app: FastAPI, catalog: CatalogRepository) -> None:
    app.include_router(catalog_router(catalog))
