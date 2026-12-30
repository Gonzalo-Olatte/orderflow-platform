"""Traducción de eventos al outbox y del motor de base de datos."""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from orders_inventory.domain.events import (
    DomainEvent,
    OrderCancelled,
    OrderCreated,
    OrderDelivered,
    OrderDeliveryFailed,
    OrderDispatched,
    OrderLineSnapshot,
    OrderPaid,
    OrderRetracted,
    OrderReturned,
    ProductPriceChanged,
    RefundRequested,
    StockAdjusted,
    StockReleased,
    StockReserved,
)
from orders_inventory.infrastructure.persistence.database import create_database_engine
from orders_inventory.infrastructure.persistence.mappers import (
    aggregate_id_of,
    event_payload,
    outbox_values,
)

AT = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
LINE = (OrderLineSnapshot(sku="TSH-001", quantity=1, unit_price="9990"),)
EXAMPLES: list[DomainEvent] = [
    OrderCreated(order_id="o-1", lines=LINE, total="9990", currency="CLP", pay_until=AT),
    OrderPaid(order_id="o-1", payment_ref="WP-1", total="9990", currency="CLP"),
    OrderCancelled(order_id="o-1", reason="STORE", released=LINE, currency="CLP"),
    OrderDispatched(order_id="o-1", courier="Starken", tracking_number="ST-1"),
    OrderDelivered(order_id="o-1", delivered_at=AT, retract_until=AT),
    OrderDeliveryFailed(order_id="o-1", reason="LOST"),
    OrderRetracted(order_id="o-1"),
    OrderReturned(order_id="o-1", returned=LINE, currency="CLP"),
    RefundRequested(
        order_id="o-1", payment_ref="WP-1", amount="9990", currency="CLP", reason="RETRACT"
    ),
    StockAdjusted(
        sku="TSH-001", change=1, on_hand=1, reserved=0, available=1, source_order_id=None
    ),
    StockReserved(
        sku="TSH-001", quantity=1, on_hand=1, reserved=1, available=0, source_order_id="o-1"
    ),
    StockReleased(
        sku="TSH-001", quantity=1, on_hand=1, reserved=0, available=1, source_order_id="o-1"
    ),
    ProductPriceChanged(
        sku="TSH-001", old_price="9990", old_currency="CLP", new_price="8990", new_currency="CLP"
    ),
]


def all_event_types(base: type[DomainEvent] = DomainEvent) -> set[type[DomainEvent]]:
    found: set[type[DomainEvent]] = set()
    for subclass in base.__subclasses__():
        found |= {subclass, *all_event_types(subclass)}
    return found


def test_there_is_an_example_of_every_domain_event():
    """Un evento nuevo (por ejemplo ProductPriceChanged) debe sumarse aquí y al outbox."""
    domain_events = {
        event_type.__name__
        for event_type in all_event_types()
        if event_type.__module__ == DomainEvent.__module__
    }
    assert {event.event_type for event in EXAMPLES} == domain_events


@pytest.mark.parametrize("event", EXAMPLES, ids=lambda event: event.event_type)
def test_every_event_fits_in_the_outbox(event):
    values = outbox_values(event, "req-1")
    assert json.loads(json.dumps(values["payload"])) == values["payload"]
    assert values["aggregate_id"] in {"o-1", "TSH-001"}
    assert values["event_type"] == type(event).__name__
    assert values["event_version"] == 1
    assert values["correlation_id"] == "req-1"
    assert "event_id" not in values["payload"]


def test_payload_flattens_snapshots_instants_and_ids():
    created = EXAMPLES[0]
    assert event_payload(created) == {
        "order_id": "o-1",
        "lines": [{"sku": "TSH-001", "quantity": 1, "unit_price": "9990"}],
        "total": "9990",
        "currency": "CLP",
        "pay_until": "2026-12-09T12:00:00+00:00",
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class _Anonymous(DomainEvent):
    reference: uuid.UUID


def test_uuids_are_written_as_text():
    reference = uuid.uuid4()
    assert event_payload(_Anonymous(reference=reference)) == {"reference": str(reference)}


def test_an_event_without_order_or_product_cannot_go_to_the_outbox():
    with pytest.raises(TypeError, match="_Anonymous no tiene order_id ni sku"):
        aggregate_id_of(_Anonymous(reference=uuid.uuid4()))


def test_the_engine_hides_query_parameters():
    engine = create_database_engine(
        {"POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p", "POSTGRES_DB": "d"}
    )
    try:
        assert engine.hide_parameters is True
        assert engine.pool._pre_ping is True
    finally:
        engine.dispose()
