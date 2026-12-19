"""Marcas de los tenants en la colección ``brands`` de MongoDB.

Cada documento es la marca de un tenant, con solo los tokens que él definió:

``{"_id": "tienda-andes", "tokens": {"display_name": "Tienda Andes",
"colors": {"primary": "#7A1F3D"}, "icons": {"logo": "https://..."}}}``

El tenant es el ``_id``, cuyo índice único MongoDB crea siempre: hay una sola marca por tenant sin
preparar nada al arrancar. Los valores por defecto no se guardan, así que mejorar la marca de
OrderFlow llega también a los tenants que no definieron esos tokens.
"""

from typing import Any

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.brand import Brand, grouped
from audit_catalog.domain.tenant import TenantId
from audit_catalog.infrastructure.persistence.catalog_store import DURABLE

BRANDS = "brands"

type Document = dict[str, Any]


def to_document(brand: Brand) -> Document:
    return {"_id": str(brand.tenant), "tokens": grouped(brand.own)}


def from_document(document: Document) -> Brand:
    own: dict[str, str] = {}
    for name, value in document["tokens"].items():
        if isinstance(value, dict):
            own |= {f"{name}.{token}": stored for token, stored in value.items()}
        else:
            own[name] = value
    return Brand(TenantId(document["_id"]), own)


class MongoBrandRepository:
    """Implementa el puerto ``BrandRepository``."""

    def __init__(self, client: MongoClient[Document], database: str) -> None:
        self._brands = client[database].get_collection(BRANDS, write_concern=DURABLE)

    def get(self, tenant: TenantId) -> Brand | None:
        try:
            document = self._brands.find_one({"_id": str(tenant)})
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no respondió: {error}") from error
        return None if document is None else from_document(document)

    def save(self, brand: Brand) -> None:
        document = to_document(brand)
        try:
            self._brands.replace_one({"_id": document["_id"]}, document, upsert=True)
        except PyMongoError as error:
            raise StoreUnavailableError(f"MongoDB no confirmó la marca: {error}") from error
