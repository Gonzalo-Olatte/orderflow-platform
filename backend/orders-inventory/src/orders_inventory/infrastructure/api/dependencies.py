"""Dependencias que la aplicación inyecta en las rutas.

Cada petición usa su propia unidad de trabajo (una transacción); el motor de PostgreSQL es
uno solo por aplicación y se crea en la primera petición que lo necesita, así la aplicación
puede arrancar (por ejemplo, para servir /health u OpenAPI) aunque la base aún no responda.
"""

import threading
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine

from orders_inventory.application.ports import PaymentGateway, UnitOfWork
from orders_inventory.infrastructure.persistence.database import create_database_engine
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

UnitOfWorkFactory = Callable[[], UnitOfWork]


def postgres_unit_of_work(
    create_engine: Callable[[], Engine] = create_database_engine,
) -> UnitOfWorkFactory:
    """Fábrica de unidades de trabajo sobre un único motor, creado al primer uso."""
    engine: Engine | None = None
    lock = threading.Lock()

    def factory() -> UnitOfWork:
        nonlocal engine
        with lock:
            if engine is None:
                engine = create_engine()
        return SqlAlchemyUnitOfWork(engine)

    return factory


def unit_of_work(request: Request) -> UnitOfWork:
    factory: UnitOfWorkFactory = request.app.state.unit_of_work
    return factory()


Uow = Annotated[UnitOfWork, Depends(unit_of_work)]


def payment_gateway(request: Request) -> PaymentGateway:
    gateway: PaymentGateway = request.app.state.payment_gateway
    return gateway


Gateway = Annotated[PaymentGateway, Depends(payment_gateway)]
