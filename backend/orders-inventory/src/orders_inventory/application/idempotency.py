"""Claves de idempotencia: la misma petición repetida hace su efecto una sola vez.

El cliente manda una ``Idempotency-Key`` propia en cada orden, compra de carrito o ajuste de stock.
Si repite la petición (por ejemplo, porque se cortó la red antes de recibir la respuesta), con la
misma clave y los mismos datos recibe la misma orden o el mismo producto, con su estado actual, y
nada se crea ni se suma otra vez. La misma clave con otros datos, o en otra operación, es un error
del cliente. Un intento que falló (por ejemplo, sin stock) no guarda nada, así que repetirlo con la
misma clave lo vuelve a intentar.

Si la primera petición sigue en curso (un doble clic), la repetida se rechaza de inmediato con
``IdempotencyKeyInProgressError``: no espera ocupando una conexión y el cliente repite después.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from orders_inventory.application.ports import (
    DuplicateAggregateError,
    IdempotencyRecord,
    UnitOfWork,
)
from orders_inventory.domain.errors import DomainError

MAX_KEY_LENGTH = 255


class InvalidIdempotencyKeyError(DomainError):
    """Falta la clave de idempotencia o no tiene un formato válido."""


class IdempotencyKeyReusedError(DomainError):
    """La clave ya se usó con otros datos o en otra operación; la API responde 422."""


class IdempotencyKeyInProgressError(DomainError):
    """Otra petición con la misma clave sigue en curso: aún no se sabe si se aplicará.

    Nada cambió y repetir la petición es seguro. Los datos de la otra todavía no están guardados,
    así que no se comparan: si eran distintos y la otra se aplicó, lo dirá el reintento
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
    """SHA-256 de la forma canónica de los datos: el orden de los campos y los espacios no
    importan, el orden de las listas sí (otro orden de las líneas son otros datos)."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_once[View](
    uow: UnitOfWork,
    key: str,
    body_hash: str,
    perform: Callable[[], tuple[View, IdempotencyRecord]],
    replay: Callable[[IdempotencyRecord], View],
) -> View:
    """Ejecuta ``perform`` y guarda su clave en la misma transacción; si ya se usó, ``replay``.

    ``perform`` hace los cambios sin confirmarlos y devuelve la respuesta con el registro que se
    guarda. ``replay`` arma la respuesta de una petición repetida, sin cambiar nada. ``key`` y
    ``body_hash`` llegan ya validados.
    """
    with uow:
        stored = uow.idempotency_keys.claim(key)
        if stored is None:
            view, record = perform()
            uow.idempotency_keys.add(record)
            try:
                uow.commit()
            except DuplicateAggregateError:
                # Respaldo de la clave primaria: otra petición guardó la clave primero.
                stored = uow.idempotency_keys.claim(key)
                if stored is None:
                    raise
            else:
                return view
        if stored.request_hash != body_hash:
            raise IdempotencyKeyReusedError(
                f"La clave de idempotencia {key} ya se usó con otros datos"
            )
        return replay(stored)
