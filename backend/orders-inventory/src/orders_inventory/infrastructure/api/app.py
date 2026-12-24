"""Aplicación FastAPI de orders-inventory.

Se levanta con ``uv run uvicorn orders_inventory.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

from fastapi import FastAPI

from orders_inventory import __version__
from orders_inventory.application.ports import PaymentGateway
from orders_inventory.infrastructure.api import carts, orders, products, tenants
from orders_inventory.infrastructure.api.body_limit import BodyLimitMiddleware
from orders_inventory.infrastructure.api.dependencies import (
    UnitOfWorkFactory,
    postgres_unit_of_work,
    shared_engine,
)
from orders_inventory.infrastructure.api.errors import document_contract, register_error_handlers
from orders_inventory.infrastructure.api.origins import allow_browsers, allowed_origins
from orders_inventory.infrastructure.api.simulated_webpay import simulated_webpay_router
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.observability.request_logging import (
    RequestLoggingMiddleware,
)
from orders_inventory.infrastructure.payments import SimulatedWebpay

DESCRIPTION = """
Núcleo transaccional de OrderFlow: catálogo, stock, carrito y órdenes sin sobreventa.

Toda petición que no se puede cumplir responde `{"error": tipo, "detail": mensaje}` con 400,
404, 409, 410 o 422; si el cuerpo no tiene la forma del esquema, 422 con `InvalidRequestError`.
Las rutas que venden responden 503 si el tenant de la tienda aún no se creó, y las de pago, 502 o
503 si falla la pasarela.
Comprar un carrito con precios desactualizados responde 409 con la lista de cambios en `changes`.

El pago usa una pasarela simulada con la forma de Webpay, solo para desarrollo y demostración:
`POST /orders/{id}/payment-transactions` crea la transacción por el total de la orden, el cliente
la aprueba o rechaza en `POST /simulated-webpay/payments` y `POST /orders/{id}/payment` la confirma
y cobra. Una orden cancelada, vencida, ya pagada o con otro pago en curso responde 409 sin cobrar.
Mientras se cobra, la orden no vence ni se cancela (`payment_in_progress`). Si la pasarela no
responde, 503: repetir la petición es seguro. Si informa otro monto u otra orden, 502.
"""


def create_app(
    unit_of_work: UnitOfWorkFactory | None = None,
    gateway: PaymentGateway | None = None,
    origins: frozenset[str] | None = None,
) -> FastAPI:
    """Arma la aplicación.

    Por defecto usa PostgreSQL (``POSTGRES_*``) y la pasarela simulada (``SimulatedWebpay``). La
    moneda y las políticas no son configuración de la aplicación: son del tenant y se leen de la
    base en cada petición (``dependencies.current_tenant``). ``origins`` son los orígenes que un
    navegador puede usar; por defecto, los de ``ALLOWED_ORIGINS``.
    """
    configure_logging()
    app = FastAPI(
        title="OrderFlow · orders-inventory", version=__version__, description=DESCRIPTION
    )
    engine = shared_engine()
    app.state.unit_of_work = unit_of_work or postgres_unit_of_work(engine)
    gateway = gateway or SimulatedWebpay(engine)
    app.state.payment_gateway = gateway
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        RequestLoggingMiddleware
    )  # queda afuera del anterior: registra también los 413
    allow_browsers(app, allowed_origins() if origins is None else origins)
    register_error_handlers(app)
    app.include_router(products.router)
    app.include_router(orders.router)
    app.include_router(carts.router)
    app.include_router(tenants.router)
    if isinstance(gateway, SimulatedWebpay):
        app.include_router(simulated_webpay_router(gateway))

    @app.get("/health", tags=["operación"])
    def health() -> dict[str, str]:
        """Indica que el servicio está arriba."""
        return {"status": "ok"}

    document_contract(app)
    return app
