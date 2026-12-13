"""Configuración de la conexión a PostgreSQL a partir de variables de entorno.

Usa las mismas variables que docker-compose.yml (``POSTGRES_*`` en ``.env``), así que la
misma configuración sirve en un equipo local, en CI o contra una base administrada en la
nube: basta con apuntar ``POSTGRES_HOST`` y, si el proveedor exige TLS, ``POSTGRES_SSLMODE``.
"""

import os
from collections.abc import Mapping

from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.exc import InterfaceError, OperationalError

DRIVER = "postgresql+psycopg"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5432
DATABASE_UNAVAILABLE = (OperationalError, InterfaceError)
"""Errores pasajeros de PostgreSQL: no responde, cortó la conexión o abortó la transacción.

Un proceso de fondo los registra y reintenta en la pasada siguiente. Un error de SQL o de
integridad no está aquí: es un defecto y debe detenerlo a la vista."""
_REQUIRED = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")


class DatabaseConfigError(RuntimeError):
    """La configuración de la base de datos está incompleta o es inválida."""


def _port(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise DatabaseConfigError(f"POSTGRES_PORT debe ser un número: {raw!r}") from exc
    if not 0 < port < 65536:
        raise DatabaseConfigError(f"POSTGRES_PORT fuera de rango: {port}")
    return port


def database_url(environ: Mapping[str, str] | None = None) -> URL:
    """URL de SQLAlchemy para PostgreSQL con el driver psycopg 3.

    Usuario, contraseña y base son obligatorios: sin ellos se detiene con un error claro en
    vez de conectarse con credenciales supuestas. ``URL.create`` escapa los caracteres
    especiales de la contraseña.
    """
    env = os.environ if environ is None else environ
    missing = [name for name in _REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise DatabaseConfigError(
            f"Faltan variables de la base de datos: {', '.join(missing)} (ver .env.example)"
        )
    sslmode = env.get("POSTGRES_SSLMODE", "").strip()
    return URL.create(
        DRIVER,
        username=env["POSTGRES_USER"].strip(),
        password=env["POSTGRES_PASSWORD"],
        host=env.get("POSTGRES_HOST", "").strip() or DEFAULT_HOST,
        port=_port(env.get("POSTGRES_PORT")),
        database=env["POSTGRES_DB"].strip(),
        query={"sslmode": sslmode} if sslmode else {},
    )


def create_database_engine(environ: Mapping[str, str] | None = None) -> Engine:
    """Engine de SQLAlchemy para el servicio.

    ``hide_parameters`` evita que los valores de una consulta (datos de clientes) aparezcan
    en los mensajes de error y, por lo tanto, en los logs. ``pool_pre_ping`` descarta
    conexiones cortadas por la red o por la base administrada antes de usarlas.
    """
    return create_engine(database_url(environ), hide_parameters=True, pool_pre_ping=True)
