"""Aplicación FastAPI de audit-catalog.

Se levanta con ``uv run uvicorn audit_catalog.infrastructure.api.app:create_app --factory``.
La documentación OpenAPI queda en ``/docs`` (Swagger UI) y ``/openapi.json``.
"""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from audit_catalog import __version__
from audit_catalog.application.live import LiveHub
from audit_catalog.application.ports import BrandRepository, CatalogRepository, OrderEventReader
from audit_catalog.infrastructure.api.body_limit import BodyLimitMiddleware
from audit_catalog.infrastructure.api.brand import register_brand
from audit_catalog.infrastructure.api.catalog import register_catalog
from audit_catalog.infrastructure.api.errors import document_body_errors, register_error_handlers
from audit_catalog.infrastructure.api.health import (
    CHECK_TIMEOUT_SECONDS,
    Check,
    Health,
    check_health,
    mongodb_check,
    rabbitmq_check,
)
from audit_catalog.infrastructure.api.origins import allow_browsers, allowed_origins
from audit_catalog.infrastructure.api.timeline import register_timeline
from audit_catalog.infrastructure.live.feed import LiveFeed, rabbitmq_feed
from audit_catalog.infrastructure.live.websocket import LiveSettings, register_live
from audit_catalog.infrastructure.live.websocket import logger as live_logger
from audit_catalog.infrastructure.messaging.process import run
from audit_catalog.infrastructure.messaging.settings import rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.observability.request_logging import RequestLoggingMiddleware
from audit_catalog.infrastructure.persistence.brand_store import MongoBrandRepository
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings

FEED_STOP_SECONDS = 5.0


def _report_feed_failure(reading: asyncio.Task[None]) -> None:
    """La lectura en vivo solo termina sola por un error que ``run`` no sabe reintentar."""
    if reading.cancelled() or reading.exception() is None:
        return
    live_logger.error("live.feed.failed", exc_info=reading.exception())


DESCRIPTION = """
Lectura y trazabilidad de OrderFlow: línea de tiempo de auditoría de cada orden, catálogo con
atributos dinámicos por SKU y marca de cada tenant. La auditoría llega como eventos de dominio
desde RabbitMQ.

`/ws` (WebSocket, fuera de este documento) envía esos eventos en vivo a quien se suscribe a una
orden, al stock o a los productos de su carrito, y reanuda tras una desconexión; el protocolo está
en `docs/live-protocol.md`.
"""


def create_app(
    checks: Mapping[str, Check] | None = None,
    events: OrderEventReader | None = None,
    catalog: CatalogRepository | None = None,
    feed: LiveFeed | None = None,
    live: LiveSettings | None = None,
    brands: BrandRepository | None = None,
    origins: frozenset[str] | None = None,
) -> FastAPI:
    """Arma la aplicación con logs JSON y el registro de cada petición HTTP.

    Arrancar no espera a MongoDB ni a RabbitMQ: la API arranca aunque estén caídos. Las variables
    de conexión sí son obligatorias, salvo que se entreguen otras ``checks``, otro lector de
    ``events``, otro ``catalog``, otras ``brands`` y otro ``feed``. Ninguna
    operación de MongoDB espera más de ``CHECK_TIMEOUT_SECONDS``.

    Mientras la aplicación está arriba, ``feed`` lee los eventos que reparte ``/ws``; si RabbitMQ
    no responde, vuelve a intentarlo con una espera creciente (logs ``live.feed.*``).

    ``origins`` son los orígenes desde los que un navegador puede usar la API y abrir ``/ws``; por
    defecto, los de ``ALLOWED_ORIGINS``.
    """
    configure_logging()
    client = None
    if checks is None or events is None or catalog is None or brands is None:
        settings = mongo_settings()
        client = create_client(settings, timeout=CHECK_TIMEOUT_SECONDS)
        if checks is None:
            checks = {
                "mongodb": mongodb_check(client),
                "rabbitmq": rabbitmq_check(rabbitmq_settings()),
            }
        if events is None:
            events = MongoEventStore(client, settings.database)
        if catalog is None:
            catalog = MongoCatalogRepository(client, settings.database)
        if brands is None:
            brands = MongoBrandRepository(client, settings.database)
    if feed is None:
        feed = rabbitmq_feed(rabbitmq_settings())
    dependencies, follow = checks, feed
    origins = allowed_origins() if origins is None else origins
    live = live or LiveSettings()
    hub = LiveHub(live.history)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        reading = asyncio.create_task(
            run(
                lambda halt, ready: follow(hub, halt, ready),
                stop,
                log=live_logger,
                prefix="live.feed",
            )
        )
        reading.add_done_callback(_report_feed_failure)
        try:
            yield
        finally:
            stop.set()
            # Una conexión a RabbitMQ en curso puede tardar en rendirse: no se la espera.
            _done, pending = await asyncio.wait({reading}, timeout=FEED_STOP_SECONDS)
            for task in pending:
                task.cancel()
            await asyncio.gather(reading, return_exceptions=True)
            if client is not None:
                client.close()

    app = FastAPI(
        title="OrderFlow · audit-catalog",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        RequestLoggingMiddleware
    )  # queda afuera del anterior: registra también los 413
    allow_browsers(app, origins)
    register_error_handlers(app)
    register_timeline(app, events)
    register_catalog(app, catalog)
    register_brand(app, brands)
    register_live(app, hub, events, live, origins)

    @app.get("/health", tags=["operación"])
    async def health() -> Health:
        """Indica que el servicio está arriba y si alcanza MongoDB y RabbitMQ.

        Responde 200 también con una dependencia caída (``degraded``): reiniciar el servicio no
        la repararía.
        """
        return await check_health(dependencies)

    document_body_errors(app)
    return app
