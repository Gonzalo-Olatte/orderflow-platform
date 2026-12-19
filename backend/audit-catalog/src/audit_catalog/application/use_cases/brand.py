"""Casos de uso de la marca de cada tenant.

audit-catalog no sabe qué tenants existen (los crea orders-inventory), así que leer la marca de uno
que nunca guardó la suya devuelve la marca por defecto y no un error.
"""

from audit_catalog.application.ports import BrandRepository
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.brand import Brand
from audit_catalog.domain.tenant import TenantId


@logged_use_case("get_brand")
def get_brand(brands: BrandRepository, tenant: str) -> Brand:
    tenant_id = TenantId(tenant)
    return brands.get(tenant_id) or Brand(tenant_id, {})


@logged_use_case("save_brand")
def save_brand(brands: BrandRepository, tenant: str, tokens: object) -> Brand:
    """Reemplaza la marca completa; la última escritura gana.

    Un token que no viene vuelve al valor por defecto, así que guardar una marca vacía quita la
    del tenant.
    """
    brand = Brand.create(TenantId(tenant), tokens)
    brands.save(brand)
    return brand
