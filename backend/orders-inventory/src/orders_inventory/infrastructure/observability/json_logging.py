"""Logs en JSON, un objeto por línea, escritos a la salida estándar.

Cada línea trae ``timestamp`` (UTC), ``level``, ``logger``, ``message`` y ``request_id``
(``null`` fuera de una petición), más los campos que el código pase en ``extra``.
El nivel mínimo se lee de la variable de entorno ``LOG_LEVEL`` (``INFO`` por defecto).
Las líneas salen siempre en UTF-8, también en Windows con la salida redirigida a un archivo.
"""

import codecs
import io
import json
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from orders_inventory.application.correlation import current_request_id

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LOG_LEVEL = "INFO"

# Atributos propios de LogRecord: todo lo demás llegó por ``extra`` y se publica tal cual.
# ``color_message`` es la copia con colores ANSI que agrega uvicorn: se descarta.
_IGNORED = {"message", "asctime", "color_message"}
_RECORD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | _IGNORED


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": current_request_id(),
        }
        payload.update(
            (key, value) for key, value in vars(record).items() if key not in _RECORD_ATTRIBUTES
        )
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def ensure_utf8(stream: TextIO) -> TextIO:
    """Deja el flujo de texto escribiendo en UTF-8 y lo devuelve.

    En Windows, si la salida estándar se redirige a un archivo o a una tubería, Python la abre
    con la página de códigos del sistema (cp1252): las tildes quedan ilegibles para cualquier
    lector UTF-8 y un carácter fuera de esa página rompe la línea. Solo se reconfigura un
    ``TextIOWrapper`` con otra codificación; los flujos en memoria se dejan como están.
    """
    if isinstance(stream, io.TextIOWrapper) and codecs.lookup(stream.encoding).name != "utf-8":
        stream.reconfigure(encoding="utf-8")
    return stream


class JsonStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Handler con formato JSON; escribe a la salida estándar salvo que se indique otro flujo.

    La salida estándar se pasa a UTF-8 (ver ``ensure_utf8``). Su tipo propio permite
    reemplazarlo sin tocar los handlers de terceros.
    """

    def __init__(self, stream: TextIO | None = None) -> None:
        super().__init__(stream if stream is not None else ensure_utf8(sys.stdout))
        self.setFormatter(JsonFormatter())


def resolve_log_level(value: str | None) -> str:
    """Normaliza ``LOG_LEVEL``; un valor desconocido detiene el arranque con un error claro."""
    level = (value or DEFAULT_LOG_LEVEL).strip().upper()
    if level not in LOG_LEVELS:
        raise ValueError(
            f"LOG_LEVEL inválido: {value!r}. Valores permitidos: {', '.join(LOG_LEVELS)}"
        )
    return level


def configure_logging(level: str | None = None, stream: TextIO | None = None) -> None:
    """Deja un único handler JSON en el logger raíz con el nivel pedido.

    Sin argumento usa ``LOG_LEVEL``. Llamarla varias veces no duplica líneas. Los logs de
    uvicorn pasan por el mismo handler, con el mismo nivel, y su log de acceso se apaga: el
    middleware de la API ya registra cada petición con más datos.
    """
    resolved = resolve_log_level(level if level is not None else os.environ.get("LOG_LEVEL"))
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, JsonStreamHandler)]:
        root.removeHandler(handler)
    root.addHandler(JsonStreamHandler(stream))
    root.setLevel(resolved)

    for name in ("uvicorn", "uvicorn.error"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True
        # uvicorn les fija INFO al arrancar, y ese nivel propio ganaría a LOG_LEVEL.
        server_logger.setLevel(logging.NOTSET)
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    access_logger.propagate = False
    access_logger.disabled = True
