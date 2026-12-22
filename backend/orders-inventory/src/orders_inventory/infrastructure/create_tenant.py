"""Crea el tenant por defecto con su moneda y sus políticas iniciales (``make migrate``).

Es repetible: si el tenant ya existe no cambia nada, aunque las variables de entorno digan otra
cosa. Sin él la API no puede vender (503) ni el seed cargar productos.

Se levanta con ``uv run orders-inventory-tenant``, después de las migraciones.
"""

from collections.abc import Callable

from sqlalchemy.exc import ProgrammingError

from orders_inventory.application.ports import UnitOfWork
from orders_inventory.application.use_cases.tenants import create_tenant, find_tenant
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    TenantAlreadyExistsError,
    TenantNotFoundError,
)
from orders_inventory.domain.tenant import DEFAULT_TENANT_ID, Tenant
from orders_inventory.infrastructure.config import TenantConfigError, initial_tenant
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import (
    DATABASE_UNAVAILABLE,
    create_database_engine,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork


def ensure_tenant(
    new_uow: Callable[[], UnitOfWork], initial: Callable[[], Tenant]
) -> tuple[Tenant, bool]:
    """El tenant por defecto y si se creó ahora; si ya existía se devuelve sin cambios.

    ``initial`` da sus valores iniciales y solo se llama si hay que crearlo.
    """
    try:
        return find_tenant(new_uow(), DEFAULT_TENANT_ID), False
    except TenantNotFoundError:
        pass
    try:
        return create_tenant(new_uow(), initial()), True
    except TenantAlreadyExistsError:
        # Otro proceso lo creó entre la consulta y el alta.
        return find_tenant(new_uow(), DEFAULT_TENANT_ID), False


def main() -> None:
    configure_logging()
    engine = create_database_engine()
    try:
        tenant, created = ensure_tenant(lambda: SqlAlchemyUnitOfWork(engine), initial_tenant)
    except (TenantConfigError, CurrencyMismatchError) as error:
        raise SystemExit(f"Tenant: {error}") from error
    except ProgrammingError as error:
        raise SystemExit("Tenant: falta migrar la base (alembic upgrade head)") from error
    except DATABASE_UNAVAILABLE as error:
        raise SystemExit(f"Tenant: PostgreSQL no responde. {error.orig}") from error
    finally:
        engine.dispose()
    outcome = "creado" if created else "ya existía (sin cambios)"
    print(f"Tenant {tenant.id}: {outcome}. Vende en {tenant.currency}, y no se puede cambiar.")
