"""Conexión a RabbitMQ desde variables de entorno.

Son las mismas variables de orders-inventory, más ``AUDIT_EVENTS_QUEUE``: la cola de este
servicio. Los mensajes que no se pueden registrar van a esa cola con el sufijo ``.dead``.
``AUDIT_MAX_RETRIES``, ``AUDIT_RETRY_FIRST_DELAY_SECONDS`` y ``AUDIT_RETRY_MAX_DELAY_SECONDS``
definen los reintentos cuando MongoDB no responde.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from audit_catalog.application.retry import (
    DEFAULT_FIRST_DELAY_SECONDS,
    DEFAULT_MAX_DELAY_SECONDS,
    DEFAULT_MAX_RETRIES,
    RetryPolicy,
)

DEFAULT_EXCHANGE = "orderflow.events"
DEFAULT_QUEUE = "audit-catalog.events"
MAX_RETRIES_LIMIT = 50
MAX_DELAY_LIMIT_SECONDS = 86_400
_REQUIRED = ("RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS")


class MessagingConfigError(RuntimeError):
    """La configuración de RabbitMQ está incompleta o es inválida."""


@dataclass(frozen=True, slots=True)
class RabbitMqSettings:
    host: str
    port: int
    login: str
    password: str = field(repr=False)
    virtualhost: str
    exchange: str
    queue: str
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    @property
    def dead_letter_queue(self) -> str:
        return f"{self.queue}.dead"

    @property
    def recorded_exchange(self) -> str:
        """Exchange por el que el consumidor anuncia cada evento ya guardado (fanout)."""
        return f"{self.queue}.recorded"


def _integer(name: str, raw: str, low: int, high: int) -> int:
    try:
        number = int(raw)
    except ValueError as exc:
        raise MessagingConfigError(f"{name} debe ser un número entero: {raw!r}") from exc
    if not low <= number <= high:
        raise MessagingConfigError(f"{name} fuera de rango ({low} a {high}): {number}")
    return number


def rabbitmq_settings(environ: Mapping[str, str] | None = None) -> RabbitMqSettings:
    env = os.environ if environ is None else environ

    def value(name: str, default: str) -> str:
        return env.get(name, "").strip() or default

    def integer(name: str, default: float, low: int, high: int) -> int:
        return _integer(name, value(name, str(int(default))), low, high)

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise MessagingConfigError(
            f"Faltan variables de RabbitMQ: {', '.join(missing)} (ver .env.example)"
        )
    return RabbitMqSettings(
        host=value("RABBITMQ_HOST", "127.0.0.1"),
        port=integer("RABBITMQ_PORT", 5672, 1, 65535),
        login=env["RABBITMQ_DEFAULT_USER"].strip(),
        password=env["RABBITMQ_DEFAULT_PASS"],
        virtualhost=value("RABBITMQ_VHOST", "/"),
        exchange=value("RABBITMQ_EXCHANGE", DEFAULT_EXCHANGE),
        queue=value("AUDIT_EVENTS_QUEUE", DEFAULT_QUEUE),
        retry=RetryPolicy(
            max_retries=integer("AUDIT_MAX_RETRIES", DEFAULT_MAX_RETRIES, 0, MAX_RETRIES_LIMIT),
            first_delay=integer(
                "AUDIT_RETRY_FIRST_DELAY_SECONDS",
                DEFAULT_FIRST_DELAY_SECONDS,
                1,
                MAX_DELAY_LIMIT_SECONDS,
            ),
            max_delay=integer(
                "AUDIT_RETRY_MAX_DELAY_SECONDS",
                DEFAULT_MAX_DELAY_SECONDS,
                1,
                MAX_DELAY_LIMIT_SECONDS,
            ),
        ),
    )
