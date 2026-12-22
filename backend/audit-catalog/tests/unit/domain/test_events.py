import dataclasses
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from audit_catalog.domain.errors import DomainError, InvalidEventError
from audit_catalog.domain.events import ORDER_EVENTS, PRODUCT_EVENTS, AuditEvent

EVENT_ID = uuid.UUID("12345678-1234-5678-1234-567812345678")


def event(**changes: Any) -> AuditEvent:
    values: dict[str, Any] = {
        "event_id": EVENT_ID,
        "event_type": "OrderCreated",
        "event_version": 1,
        "aggregate_id": "order-1",
        "occurred_at": datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
        "position": 1,
        "payload": {"order_id": "order-1", "total": "9990"},
        "correlation_id": "req-1",
    }
    return AuditEvent(**{**values, **changes})


@pytest.mark.parametrize("event_type", sorted(ORDER_EVENTS))
def test_an_order_event_belongs_to_the_timeline_of_its_order(event_type):
    assert event(event_type=event_type).order_id == "order-1"


@pytest.mark.parametrize("event_type", sorted(PRODUCT_EVENTS))
def test_a_product_event_has_no_order(event_type):
    assert event(event_type=event_type, aggregate_id="TSH-001").order_id is None


def test_an_event_cannot_change():
    with pytest.raises(dataclasses.FrozenInstanceError):
        event().event_type = "OrderPaid"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"event_type": "OrderTeleported"}, "Tipo de evento desconocido: 'OrderTeleported'"),
        ({"event_version": 0}, "La versión del evento debe ser positiva: 0"),
        ({"aggregate_id": ""}, "El evento debe indicar su agregado"),
        ({"aggregate_id": "  "}, "El evento debe indicar su agregado"),
        (
            {"occurred_at": datetime(2026, 12, 14, 15, 0)},
            "El instante del evento debe tener zona horaria",
        ),
        ({"position": 0}, "La posición del evento debe ser positiva: 0"),
        ({"position": -3}, "La posición del evento debe ser positiva: -3"),
    ],
)
def test_an_invalid_event_is_rejected(changes, message):
    with pytest.raises(InvalidEventError, match=f"^{re.escape(message)}$") as raised:
        event(**changes)
    assert isinstance(raised.value, DomainError)


def test_later_versions_are_accepted():
    assert event(event_version=2).event_version == 2


def test_the_position_is_optional_and_starts_at_one():
    assert event(position=None).position is None
    assert event(position=1).position == 1
