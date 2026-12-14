"""Estado de las dependencias que informa ``GET /health``.

Cada comprobación abre lo que necesita y tiene un tope de tiempo, así que ``/health`` siempre
responde, aunque MongoDB o RabbitMQ estén caídos o no contesten.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel
from pymongo import MongoClient

from audit_catalog.infrastructure.messaging.consumer import connect
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings

logger = logging.getLogger("audit_catalog.health")

CHECK_TIMEOUT_SECONDS = 2.0

type Check = Callable[[], Awaitable[None]]


class Health(BaseModel):
    """``degraded``: el servicio responde, pero le falta alguna dependencia."""

    status: Literal["ok", "degraded"]
    dependencies: dict[str, Literal["up", "down"]]


def mongodb_check(client: MongoClient[dict[str, Any]]) -> Check:
    async def check() -> None:
        await asyncio.to_thread(client.admin.command, "ping")

    return check


def rabbitmq_check(settings: RabbitMqSettings) -> Check:
    async def check() -> None:
        async with await connect(settings, timeout=CHECK_TIMEOUT_SECONDS):
            pass

    return check


async def _is_up(name: str, check: Check, timeout: float) -> bool:
    try:
        await asyncio.wait_for(check(), timeout)
    except Exception as error:
        logger.warning(
            "health.dependency.down",
            extra={"dependency": name, "error": str(error) or type(error).__name__},
        )
        return False
    return True


async def check_health(
    checks: Mapping[str, Check], timeout: float = CHECK_TIMEOUT_SECONDS
) -> Health:
    """Comprueba todas las dependencias a la vez."""
    results = await asyncio.gather(
        *(_is_up(name, check, timeout) for name, check in checks.items())
    )
    return Health(
        status="ok" if all(results) else "degraded",
        dependencies={
            name: "up" if up else "down" for name, up in zip(checks, results, strict=True)
        },
    )
