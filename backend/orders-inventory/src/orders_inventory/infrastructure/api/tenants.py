"""Rutas del tenant: su moneda (solo lectura) y sus políticas.

Sin autenticación hasta la 4.11, como el resto de la API: entonces solo el administrador del
tenant podrá cambiarlas. Un tenant se crea con ``orders-inventory-tenant``, no por la API.
"""

from fastapi import APIRouter

from orders_inventory.application.use_cases import tenants
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.infrastructure.api.dependencies import Uow
from orders_inventory.infrastructure.api.errors import error_responses
from orders_inventory.infrastructure.api.schemas import PoliciesBody, TenantOut

router = APIRouter(prefix="/tenants", tags=["tenants"])


def _out(tenant: Tenant) -> TenantOut:
    return TenantOut(
        id=tenant.id,
        currency=tenant.currency,
        policies=PoliciesBody.model_validate(tenant.policies, strict=False),
        effective_max_order_lines=tenant.policies.effective_max_lines,
    )


@router.get("/{tenant_id}", response_model=TenantOut, responses=error_responses(404, 422))
def get_tenant(tenant_id: str, uow: Uow) -> TenantOut:
    """Moneda y políticas del tenant; hasta la 4.11 la tienda es el tenant ``default``."""
    return _out(tenants.get_tenant(uow, tenant_id))


@router.put("/{tenant_id}/policies", response_model=TenantOut, responses=error_responses(404, 422))
def change_policies(tenant_id: str, body: PoliciesBody, uow: Uow) -> TenantOut:
    """Reemplaza todas las políticas; rigen desde la petición siguiente.

    Las órdenes y los carritos que ya existen conservan sus plazos. La moneda no es una política:
    enviarla responde 422, porque se fija al crear el tenant.
    """
    return _out(tenants.change_policies(uow, tenant_id, TenantPolicies(**body.model_dump())))
