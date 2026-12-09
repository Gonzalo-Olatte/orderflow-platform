"""Aplicación FastAPI de orders-inventory.

Se levanta con ``uv run uvicorn orders_inventory.infrastructure.api.app:create_app --factory``.
"""

from fastapi import FastAPI

from orders_inventory import __version__
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.observability.request_logging import (
    RequestLoggingMiddleware,
)


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="OrderFlow · orders-inventory", version=__version__)
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/health", tags=["operación"])
    def health() -> dict[str, str]:
        """Indica que el servicio está arriba."""
        return {"status": "ok"}

    return app
