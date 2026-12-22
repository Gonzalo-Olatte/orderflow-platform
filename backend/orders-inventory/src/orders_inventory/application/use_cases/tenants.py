"""Casos de uso de los tenants: crearlos con su moneda y cambiar sus políticas.

La moneda se fija al crear el tenant y ningún caso de uso la cambia. Las políticas se reemplazan
completas: la última escritura gana y vale para lo que ocurra después.
"""

from orders_inventory.application.ports import DuplicateAggregateError, UnitOfWork
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.errors import TenantAlreadyExistsError, TenantNotFoundError
from orders_inventory.domain.tenant import Tenant, TenantPolicies, parse_tenant_id


def _existing(uow: UnitOfWork, tenant_id: str) -> Tenant:
    tenant = uow.tenants.get(parse_tenant_id(tenant_id))
    if tenant is None:
        raise TenantNotFoundError(f"No existe el tenant {tenant_id}")
    return tenant


def find_tenant(uow: UnitOfWork, tenant_id: str) -> Tenant:
    """El tenant guardado. Sin registro propio: cada venta lo lee antes de su caso de uso."""
    with uow:
        return _existing(uow, tenant_id)


@logged_use_case("create_tenant")
def create_tenant(uow: UnitOfWork, tenant: Tenant) -> Tenant:
    """Crea el tenant; desde aquí su moneda es definitiva.

    Los productos todavía no guardan a qué tenant pertenecen (4.11), así que todos comparten
    catálogo: si ya hay productos en otra moneda, no se crea.
    """
    with uow:
        if uow.tenants.get(tenant.id) is not None:
            raise TenantAlreadyExistsError(f"Ya existe el tenant {tenant.id}")
        tenant.require_currency_of_catalog(uow.products.other_currency_in_use(tenant.currency))
        uow.tenants.add(tenant)
        try:
            uow.commit()
        except DuplicateAggregateError as error:
            raise TenantAlreadyExistsError(f"Ya existe el tenant {tenant.id}") from error
    return tenant


@logged_use_case("get_tenant")
def get_tenant(uow: UnitOfWork, tenant_id: str) -> Tenant:
    return find_tenant(uow, tenant_id)


@logged_use_case("change_tenant_policies")
def change_policies(uow: UnitOfWork, tenant_id: str, policies: TenantPolicies) -> Tenant:
    """Reemplaza las políticas. No toca los plazos ya fijados de órdenes ni de carritos."""
    with uow:
        changed = _existing(uow, tenant_id).with_policies(policies)
        uow.tenants.save_policies(changed)
        uow.commit()
    return changed
