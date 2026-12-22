"""Conexión a MongoDB desde variables de entorno.

Usuario, contraseña y base son los mismos de docker-compose.yml; host y puerto tienen valores
por defecto para el entorno local.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

_REQUIRED = ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD", "MONGO_DB")


class MongoConfigError(RuntimeError):
    """La configuración de MongoDB está incompleta o es inválida."""


@dataclass(frozen=True, slots=True)
class MongoSettings:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    database: str


def _port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as exc:
        raise MongoConfigError(f"MONGO_PORT debe ser un número: {raw!r}") from exc
    if not 0 < port < 65536:
        raise MongoConfigError(f"MONGO_PORT fuera de rango: {port}")
    return port


def mongo_settings(environ: Mapping[str, str] | None = None) -> MongoSettings:
    env = os.environ if environ is None else environ
    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise MongoConfigError(
            f"Faltan variables de MongoDB: {', '.join(missing)} (ver .env.example)"
        )
    return MongoSettings(
        host=env.get("MONGO_HOST", "").strip() or "127.0.0.1",
        port=_port(env.get("MONGO_PORT", "").strip() or "27017"),
        username=env["MONGO_INITDB_ROOT_USERNAME"].strip(),
        password=env["MONGO_INITDB_ROOT_PASSWORD"],
        database=env["MONGO_DB"].strip(),
    )
