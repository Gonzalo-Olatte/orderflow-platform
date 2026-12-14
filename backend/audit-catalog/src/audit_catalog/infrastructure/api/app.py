"""Aplicación FastAPI de audit-catalog.

Se levanta con ``uv run uvicorn audit_catalog.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

from fastapi import FastAPI

from audit_catalog import __version__
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.observability.request_logging import RequestLoggingMiddleware

DESCRIPTION = """
Lectura y trazabilidad de OrderFlow: línea de tiempo de auditoría de cada orden y catálogo con
atributos dinámicos por SKU. Los datos llegan como eventos de dominio desde RabbitMQ.
"""


def create_app() -> FastAPI:
    """Arma la aplicación con logs JSON y el registro de cada petición HTTP.

    Arrancar no abre conexiones a MongoDB ni a RabbitMQ: ``/health`` responde aunque estén
    caídos.
    """
    configure_logging()
    app = FastAPI(title="OrderFlow · audit-catalog", version=__version__, description=DESCRIPTION)
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/health", tags=["operación"])
    def health() -> dict[str, str]:
        """Indica que el servicio está arriba."""
        return {"status": "ok"}

    return app
