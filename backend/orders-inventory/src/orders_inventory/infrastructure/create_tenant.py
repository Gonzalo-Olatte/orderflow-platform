"""Crea el tenant por defecto con su moneda y sus políticas iniciales (``make migrate``).

Es repetible: si el tenant ya existe no cambia nada, aunque las variables de entorno digan otra
cosa. Sin él la API no puede vender (503) ni el seed cargar productos.

Se levanta con ``uv run orders-inventory-tenant``, después de las migraciones.
"""

from collections.abc import Callable

from orders_inventory.application.ports import UnitOfWork
from orders_inventory.application.use_cases.tenants import create_tenant, find_tenant
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    TenantAlreadyExistsError,
    TenantNotFoundError,
)
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.config import TenantConfigError, initial_tenant
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import (
    DATABASE_UNAVAILABLE,
    create_database_engine,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork


def ensure_tenant(new_uow: Callable[[], UnitOfWork], initial: Tenant) -> tuple[Tenant, bool]:
    """El tenant guardado y si se creó ahora; uno que ya existía se devuelve sin cambios."""
    try:
        return find_tenant(new_uow(), initial.id), False
    except TenantNotFoundError:
        pass
    try:
        return create_tenant(new_uow(), initial), True
    except TenantAlreadyExistsError:
        # Otro proceso lo creó entre la consulta y el alta.
        return find_tenant(new_uow(), initial.id), False


def main() -> None:
    configure_logging()
    engine = create_database_engine()
    try:
        tenant, created = ensure_tenant(lambda: SqlAlchemyUnitOfWork(engine), initial_tenant())
    except (TenantConfigError, CurrencyMismatchError) as error:
        raise SystemExit(f"Tenant: {error}") from error
    except DATABASE_UNAVAILABLE as error:
        raise SystemExit(f"Tenant: PostgreSQL no responde. {error.orig}") from error
    finally:
        engine.dispose()
    outcome = "creado" if created else "ya existía (sin cambios)"
    print(f"Tenant {tenant.id}: {outcome}. Vende en {tenant.currency}, y no se puede cambiar.")
