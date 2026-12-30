"""Claves de idempotencia: la misma petición repetida devuelve la misma orden.

El cliente manda una ``Idempotency-Key`` propia en cada creación. Si repite la petición (por
ejemplo, porque se cortó la red antes de recibir la respuesta), con la misma clave y el mismo
cuerpo recibe la misma orden, con su estado actual, y no se crea otra. La misma clave con otro
cuerpo es un error del cliente. Un intento que falló (por ejemplo, sin stock) no guarda nada, así
que repetirlo con la misma clave lo vuelve a intentar.

Si la primera petición sigue en curso (un doble clic), la repetida se rechaza de inmediato con
``IdempotencyKeyInProgressError``: no espera ocupando una conexión y el cliente repite después.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from orders_inventory.domain.errors import DomainError

MAX_KEY_LENGTH = 255


class InvalidIdempotencyKeyError(DomainError):
    """Falta la clave de idempotencia o no tiene un formato válido."""


class IdempotencyKeyReusedError(DomainError):
    """La clave ya se usó con otro cuerpo; la API lo responde como 422 (2.7)."""


class IdempotencyKeyInProgressError(DomainError):
    """Otra petición con la misma clave sigue en curso: aún no se sabe si creará algo.

    Nada cambió y repetir la petición es seguro. Los datos de la otra todavía no están guardados,
    así que no se comparan: si eran distintos y la otra creó la orden, lo dirá el reintento
    (``IdempotencyKeyReusedError``).
    """


def validated_key(key: str) -> str:
    """De 1 a 255 caracteres ASCII visibles, sin espacios (como un valor de cabecera HTTP)."""
    if not isinstance(key, str) or not key:
        raise InvalidIdempotencyKeyError("La clave de idempotencia es obligatoria")
    if len(key) > MAX_KEY_LENGTH:
        raise InvalidIdempotencyKeyError(
            f"La clave de idempotencia supera {MAX_KEY_LENGTH} caracteres"
        )
    if not all("!" <= char <= "~" for char in key):
        raise InvalidIdempotencyKeyError(
            "La clave de idempotencia solo admite caracteres ASCII visibles, sin espacios"
        )
    return key


def request_hash(body: Mapping[str, Any]) -> str:
    """SHA-256 de la forma canónica del cuerpo: el orden de los campos y los espacios no
    importan, el orden de las listas sí (otro orden de las líneas es otro cuerpo)."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
