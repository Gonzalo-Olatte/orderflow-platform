"""Conexión a RabbitMQ desde variables de entorno.

Usuario y contraseña son los mismos de docker-compose.yml (``RABBITMQ_DEFAULT_USER`` y
``RABBITMQ_DEFAULT_PASS``); host, puerto, vhost y exchange tienen valores por defecto para el
entorno local.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_EXCHANGE = "orderflow.events"
_REQUIRED = ("RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS")


class MessagingConfigError(RuntimeError):
    """La configuración de RabbitMQ está incompleta o es inválida."""


@dataclass(frozen=True, slots=True)
class RabbitMqSettings:
    host: str
    port: int
    login: str
    password: str
    virtualhost: str
    exchange: str


def _port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as exc:
        raise MessagingConfigError(f"RABBITMQ_PORT debe ser un número: {raw!r}") from exc
    if not 0 < port < 65536:
        raise MessagingConfigError(f"RABBITMQ_PORT fuera de rango: {port}")
    return port


def rabbitmq_settings(environ: Mapping[str, str] | None = None) -> RabbitMqSettings:
    env = os.environ if environ is None else environ

    def value(name: str, default: str) -> str:
        return env.get(name, "").strip() or default

    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise MessagingConfigError(
            f"Faltan variables de RabbitMQ: {', '.join(missing)} (ver .env.example)"
        )
    return RabbitMqSettings(
        host=value("RABBITMQ_HOST", "127.0.0.1"),
        port=_port(value("RABBITMQ_PORT", "5672")),
        login=env["RABBITMQ_DEFAULT_USER"].strip(),
        password=env["RABBITMQ_DEFAULT_PASS"],
        virtualhost=value("RABBITMQ_VHOST", "/"),
        exchange=value("RABBITMQ_EXCHANGE", DEFAULT_EXCHANGE),
    )
