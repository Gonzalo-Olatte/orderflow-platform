"""Lectura del sobre JSON que publica orders-inventory.

El cuerpo trae ``event_id``, ``event_type``, ``event_version``, ``aggregate_id``,
``occurred_at`` (ISO 8601), ``position`` y ``payload``; ``correlation_id`` viaja solo en las
propiedades del mensaje. ``position`` puede faltar: los mensajes publicados antes de que se
agregara (en la cola, en espera de reintento o en ``.dead``) no la traen.
Aquí se comprueba la forma del sobre; las reglas del evento son del dominio.
"""

import json
import uuid
from datetime import datetime

from audit_catalog.application.use_cases.events import RecordEvent


class MalformedMessageError(Exception):
    """El cuerpo del mensaje no es un sobre de evento legible."""


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} no es JSON válido")


def _load(body: bytes) -> dict[str, object]:
    try:
        envelope = json.loads(body, parse_constant=_reject_constant)
        # json admite medio par sustituto ("\\ud800"), que después no se puede guardar ni enviar.
        json.dumps(envelope, ensure_ascii=False).encode()
    except UnicodeEncodeError as error:
        raise MalformedMessageError("El cuerpo tiene Unicode inválido") from error
    except (ValueError, RecursionError) as error:
        raise MalformedMessageError(f"El cuerpo no es JSON: {error}") from error
    if not isinstance(envelope, dict):
        raise MalformedMessageError("El cuerpo no es un objeto JSON")
    return envelope


def _field[T](envelope: dict[str, object], name: str, kind: type[T]) -> T:
    value = envelope.get(name)
    # bool es subclase de int: sin esta exclusión, true pasaría como versión 1.
    if not isinstance(value, kind) or isinstance(value, bool):
        raise MalformedMessageError(f"Falta {name} o no es de tipo {kind.__name__}")
    return value


def _position(envelope: dict[str, object]) -> int | None:
    if envelope.get("position") is None:
        return None
    return _field(envelope, "position", int)


def decode_event(body: bytes, correlation_id: str | None) -> RecordEvent:
    envelope = _load(body)
    event_id = _field(envelope, "event_id", str)
    occurred_at = _field(envelope, "occurred_at", str)
    try:
        parsed_id, parsed_at = uuid.UUID(event_id), datetime.fromisoformat(occurred_at)
    except ValueError as error:
        raise MalformedMessageError(f"event_id u occurred_at ilegible: {error}") from error
    return RecordEvent(
        event_id=parsed_id,
        event_type=_field(envelope, "event_type", str),
        event_version=_field(envelope, "event_version", int),
        aggregate_id=_field(envelope, "aggregate_id", str),
        occurred_at=parsed_at,
        position=_position(envelope),
        payload=_field(envelope, "payload", dict),
        correlation_id=correlation_id,
    )
