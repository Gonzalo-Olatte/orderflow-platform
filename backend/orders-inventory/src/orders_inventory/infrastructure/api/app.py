"""Aplicación FastAPI de orders-inventory.

Se levanta con ``uv run uvicorn orders_inventory.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

from fastapi import FastAPI

from orders_inventory import __version__
from orders_inventory.application.ports import PaymentGateway
from orders_inventory.domain.cart import CartPolicy
from orders_inventory.domain.order import OrderPolicy
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.api import carts, orders, products
from orders_inventory.infrastructure.api.dependencies import (
    UnitOfWorkFactory,
    postgres_unit_of_work,
)
from orders_inventory.infrastructure.api.errors import register_error_handlers
from orders_inventory.infrastructure.config import cart_policy, order_policy
from orders_inventory.infrastructure.config import tenant as configured_tenant
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.observability.request_logging import (
    RequestLoggingMiddleware,
)
from orders_inventory.infrastructure.payments import SimulatedWebpay

DESCRIPTION = """
Núcleo transaccional de OrderFlow: catálogo, stock, carrito y órdenes sin sobreventa.

Toda petición que no se puede cumplir responde `{"error": tipo, "detail": mensaje}` con 400,
404, 409, 410 o 422; si el cuerpo no tiene la forma del esquema, 422 con `InvalidRequestError`.
Comprar un carrito con precios desactualizados responde 409 con la lista de cambios en `changes`.

El pago usa una pasarela simulada con la forma del *commit* de Webpay, solo para desarrollo
y demostración. Un pago que no se puede aplicar (tardío, sobre una orden
cancelada o duplicado) responde 202 y se pide devolverlo (`RefundRequested`); si llegó tarde a una
orden que esperaba el pago, además la vence y libera su reserva.
"""


def create_app(
    unit_of_work: UnitOfWorkFactory | None = None,
    policy: OrderPolicy | None = None,
    cart: CartPolicy | None = None,
    gateway: PaymentGateway | None = None,
    tenant: Tenant | None = None,
) -> FastAPI:
    """Arma la aplicación.

    Por defecto usa PostgreSQL (``POSTGRES_*``), la ``OrderPolicy`` de ``ORDER_*``, la
    ``CartPolicy`` de ``CART_TTL_MINUTES``, el tenant de ``TENANT_CURRENCY`` y la pasarela
    simulada (``SimulatedWebpay``); la configuración se lee al arrancar, así un valor inválido
    detiene el servicio de inmediato.
    """
    configure_logging()
    app = FastAPI(
        title="OrderFlow · orders-inventory", version=__version__, description=DESCRIPTION
    )
    app.state.unit_of_work = unit_of_work or postgres_unit_of_work()
    app.state.order_policy = policy or order_policy()
    app.state.cart_policy = cart or cart_policy()
    app.state.tenant = tenant or configured_tenant()
    app.state.payment_gateway = gateway or SimulatedWebpay()
    app.add_middleware(RequestLoggingMiddleware)
    register_error_handlers(app)
    app.include_router(products.router)
    app.include_router(orders.router)
    app.include_router(carts.router)

    @app.get("/health", tags=["operación"])
    def health() -> dict[str, str]:
        """Indica que el servicio está arriba."""
        return {"status": "ok"}

    return app
