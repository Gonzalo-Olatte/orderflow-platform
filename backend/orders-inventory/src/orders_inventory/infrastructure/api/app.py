"""Aplicación FastAPI de orders-inventory.

Se levanta con ``uv run uvicorn orders_inventory.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

from fastapi import FastAPI

from orders_inventory import __version__
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api import orders, products
from orders_inventory.infrastructure.api.dependencies import (
    UnitOfWorkFactory,
    postgres_unit_of_work,
)
from orders_inventory.infrastructure.api.errors import register_error_handlers
from orders_inventory.infrastructure.config import order_policy
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.observability.request_logging import (
    RequestLoggingMiddleware,
)

DESCRIPTION = """
Núcleo transaccional de OrderFlow: catálogo, stock y órdenes sin sobreventa.

Los errores de dominio responden `{"error": tipo, "detail": mensaje}` con 400, 404, 409 o
422; los de validación del esquema, 422 con el formato estándar de FastAPI.
"""


def create_app(
    unit_of_work: UnitOfWorkFactory | None = None, policy: OrderPolicy | None = None
) -> FastAPI:
    """Arma la aplicación.

    Por defecto usa PostgreSQL (``POSTGRES_*``) y la ``OrderPolicy`` de ``ORDER_*``; la
    política se lee al arrancar, así un valor inválido detiene el servicio de inmediato.
    """
    configure_logging()
    app = FastAPI(
        title="OrderFlow · orders-inventory", version=__version__, description=DESCRIPTION
    )
    app.state.unit_of_work = unit_of_work or postgres_unit_of_work()
    app.state.order_policy = policy or order_policy()
    app.add_middleware(RequestLoggingMiddleware)
    register_error_handlers(app)
    app.include_router(products.router)
    app.include_router(orders.router)

    @app.get("/health", tags=["operación"])
    def health() -> dict[str, str]:
        """Indica que el servicio está arriba."""
        return {"status": "ok"}

    return app
