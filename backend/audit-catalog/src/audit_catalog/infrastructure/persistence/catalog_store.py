"""Productos del catálogo en la colección ``catalog`` de MongoDB.

Cada documento es un producto de un tenant. Sus atributos van en un subdocumento, sin esquema, y su
imagen en otro; ``image`` es ``null`` si no tiene y falta en los documentos anteriores a la v0.4.0:

``{"_id": "default/TSH-001", "tenant_id": "default", "sku": "TSH-001",
"revision": "5f0c…", "attributes": {"color": "azul", "talla": ["S", "M"], "garantia_meses": 12},
"image": {"url": "/assets/products/jacket.webp", "alt": "Chaqueta azul y naranja"}}``

- **Unicidad sin preparar nada:** la clave ``<tenant>/<SKU>`` es el ``_id``, cuyo índice único
  MongoDB crea siempre. Agregar un producto repetido falla con ``DuplicateKeyError`` aunque la
  colección se acabe de crear, así que la API no necesita crear índices al arrancar.
- **Páginas por tenant:** el tenant no admite ``/`` y el carácter siguiente es ``0``, así que los
  productos de un tenant son exactamente los ``_id`` entre ``<tenant>/`` y ``<tenant>0``; el índice
  de ``_id`` los recorre ya ordenados por SKU.
- **Cambios sin pisarse:** cada escritura reemplaza el documento solo si ``revision`` sigue siendo
  la que se leyó, y la renueva con un valor al azar. No es un contador: un contador volvería a 1
  al borrar y crear de nuevo el producto, y un cambio que leyó el producto anterior coincidiría
  con el nuevo y lo pisaría.
"""

import uuid
from typing import Any

from pymongo import MongoClient, WriteConcern
from pymongo.errors import DuplicateKeyError, PyMongoError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.catalog import CatalogProduct, ProductImage, Sku
from audit_catalog.domain.tenant import TenantId

CATALOG = "catalog"
DURABLE = WriteConcern(w="majority", j=True)

type Document = dict[str, Any]


def document_id(tenant: TenantId, sku: Sku) -> str:
    return f"{tenant}/{sku}"


def new_revision() -> str:
    return uuid.uuid4().hex


def to_document(product: CatalogProduct, revision: str) -> Document:
    image = product.image
    return {
        "_id": document_id(product.tenant, product.sku),
        "tenant_id": str(product.tenant),
        "sku": str(product.sku),
        "revision": revision,
        "attributes": {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in product.attributes.items()
        },
        "image": None if image is None else {"url": image.url, "alt": image.alt},
    }


def from_document(document: Document) -> CatalogProduct:
    image = document.get("image")
    return CatalogProduct(
        TenantId(document["tenant_id"]),
        Sku(document["sku"]),
        document["attributes"],
        revision=document["revision"],
        image=None if image is None else ProductImage(image["url"], image["alt"]),
    )


class MongoCatalogRepository:
    """Implementa el puerto ``CatalogRepository``."""

    def __init__(self, client: MongoClient[Document], database: str) -> None:
        self._products = client[database].get_collection(CATALOG, write_concern=DURABLE)

    def get(self, tenant: TenantId, sku: Sku) -> CatalogProduct | None:
        try:
            document = self._products.find_one({"_id": document_id(tenant, sku)})
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no respondió: {error}") from error
        return None if document is None else from_document(document)

    def add(self, product: CatalogProduct) -> bool:
        try:
            self._products.insert_one(to_document(product, new_revision()))
        except DuplicateKeyError:
            return False
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no confirmó el producto: {error}") from error
        return True

    def update(self, product: CatalogProduct) -> bool:
        key = document_id(product.tenant, product.sku)
        try:
            result = self._products.replace_one(
                {"_id": key, "revision": product.revision},
                to_document(product, new_revision()),
            )
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no confirmó el cambio: {error}") from error
        return result.matched_count == 1

    def remove(self, tenant: TenantId, sku: Sku) -> bool:
        try:
            result = self._products.delete_one({"_id": document_id(tenant, sku)})
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no confirmó el borrado: {error}") from error
        return result.deleted_count == 1

    def page(self, tenant: TenantId, after: Sku | None, limit: int) -> list[CatalogProduct]:
        start = f"{tenant}/" if after is None else document_id(tenant, after)
        query = {"_id": {"$gt": start, "$lt": f"{tenant}0"}}
        try:
            documents = list(self._products.find(query).sort("_id", 1).limit(limit))
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no respondió: {error}") from error
        return [from_document(document) for document in documents]
