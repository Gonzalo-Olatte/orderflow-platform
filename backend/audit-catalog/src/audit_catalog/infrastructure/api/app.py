"""Aplicación FastAPI de audit-catalog.

Se levanta con ``uv run uvicorn audit_catalog.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from audit_catalog import __version__
from audit_catalog.infrastructure.api.health import (
    CHECK_TIMEOUT_SECONDS,
    Check,
    Health,
    check_health,
    mongodb_check,
    rabbitmq_check,
)
from audit_catalog.infrastructure.messaging.settings import rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.observability.request_logging import RequestLoggingMiddleware
from audit_catalog.infrastructure.persistence.event_store import create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings

DESCRIPTION = """
Lectura y trazabilidad de OrderFlow: línea de tiempo de auditoría de cada orden y catálogo con
atributos dinámicos por SKU. Los datos llegan como eventos de dominio desde RabbitMQ.
"""


def create_app(checks: Mapping[str, Check] | None = None) -> FastAPI:
    """Arma la aplicación con logs JSON y el registro de cada petición HTTP.

    Arrancar no abre conexiones a MongoDB ni a RabbitMQ: la API arranca aunque estén caídos. Las
    variables de conexión sí son obligatorias, salvo que se entreguen otras ``checks``.
    """
    configure_logging()
    client = None
    if checks is None:
        client = create_client(mongo_settings(), timeout=CHECK_TIMEOUT_SECONDS)
        checks = {
            "mongodb": mongodb_check(client),
            "rabbitmq": rabbitmq_check(rabbitmq_settings()),
        }
    dependencies = checks

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if client is not None:
            client.close()

    app = FastAPI(
        title="OrderFlow · audit-catalog",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/health", tags=["operación"])
    async def health() -> Health:
        """Indica que el servicio está arriba y si alcanza MongoDB y RabbitMQ.

        Responde 200 también con una dependencia caída (``degraded``): reiniciar el servicio no
        la repararía.
        """
        return await check_health(dependencies)

    return app
