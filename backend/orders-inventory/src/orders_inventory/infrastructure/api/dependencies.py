"""Dependencias que la aplicación inyecta en las rutas.

Cada petición usa su propia unidad de trabajo (una transacción); el motor de PostgreSQL es
uno solo por aplicación y se crea en la primera petición que lo necesita, así la aplicación
puede arrancar (por ejemplo, para servir /health u OpenAPI) aunque la base aún no responda.
"""

import threading
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import Engine

from orders_inventory.application.ports import PaymentGateway, UnitOfWork
from orders_inventory.application.use_cases.tenants import find_tenant
from orders_inventory.domain.errors import TenantNotFoundError
from orders_inventory.domain.tenant import DEFAULT_TENANT_ID, Tenant
from orders_inventory.infrastructure.persistence.database import create_database_engine
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

UnitOfWorkFactory = Callable[[], UnitOfWork]


def shared_engine(
    create_engine: Callable[[], Engine] = create_database_engine,
) -> Callable[[], Engine]:
    """Entrega siempre el mismo motor, creado al primer uso."""
    engine: Engine | None = None
    lock = threading.Lock()

    def get() -> Engine:
        nonlocal engine
        with lock:
            if engine is None:
                engine = create_engine()
            return engine

    return get


def postgres_unit_of_work(engine: Callable[[], Engine]) -> UnitOfWorkFactory:
    """Fábrica de unidades de trabajo sobre el motor que entrega ``engine``."""
    return lambda: SqlAlchemyUnitOfWork(engine())


def unit_of_work(request: Request) -> UnitOfWork:
    factory: UnitOfWorkFactory = request.app.state.unit_of_work
    return factory()


Uow = Annotated[UnitOfWork, Depends(unit_of_work)]


def current_tenant(uow: Uow) -> Tenant:
    """El tenant que vende en esta petición, con sus políticas vigentes.

    Único lugar que lo decide: por ahora siempre el por defecto; con la autenticación (4.11)
    saldrá de la sesión. Se lee en cada petición, así un cambio de políticas rige de inmediato en
    todas las instancias de la API.
    """
    try:
        return find_tenant(uow, DEFAULT_TENANT_ID)
    except TenantNotFoundError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"{error}: créelo con orders-inventory-tenant para poder vender",
        ) from error


CurrentTenant = Annotated[Tenant, Depends(current_tenant)]


def payment_gateway(request: Request) -> PaymentGateway:
    gateway: PaymentGateway = request.app.state.payment_gateway
    return gateway


Gateway = Annotated[PaymentGateway, Depends(payment_gateway)]
