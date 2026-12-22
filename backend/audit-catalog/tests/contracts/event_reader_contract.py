"""Contrato de lectura de la línea de tiempo, compartido por el doble en memoria y MongoDB.

Cada clase que lo hereda entrega en ``store`` un almacén vacío que implementa ``EventStore`` y
``OrderEventReader``.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from audit_catalog.application.use_cases.timeline import get_order_timeline
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import AuditEvent

ORDER = "9b2f7c1e-0000-4000-8000-000000000042"
OTHER_ORDER = "9b2f7c1e-0000-4000-8000-000000000043"
# Milisegundos exactos: MongoDB no guarda más precisión.
AT = datetime(2026, 12, 16, 12, 0, 0, 123000, tzinfo=UTC)


def event(
    event_type: str,
    position: int | None,
    occurred_at: datetime = AT,
    aggregate_id: str = ORDER,
    **payload: Any,
) -> AuditEvent:
    return AuditEvent(
        event_id=uuid.uuid4(),
        event_type=event_type,
        event_version=1,
        aggregate_id=aggregate_id,
        occurred_at=occurred_at,
        position=position,
        payload=payload,
        correlation_id="req-3-4",
    )


def record(store: Any, *events: AuditEvent) -> None:
    """Registra los eventos en el orden dado, un segundo después el uno del otro."""
    for index, recorded in enumerate(events):
        assert store.add(recorded, AT + timedelta(seconds=10 + index)) is True


def types(store: Any, order_id: str = ORDER) -> list[str]:
    return [recorded.event.event_type for recorded in get_order_timeline(store, order_id)]


class EventReaderContract:
    @pytest.fixture
    def store(self) -> Any:
        raise NotImplementedError

    def test_the_events_of_the_order_are_read_as_recorded(self, store):
        created = event("OrderCreated", 3, AT - timedelta(minutes=5), total="9990")
        legacy = event("OrderPaid", None)
        record(store, created, legacy)

        read = sorted(store.events_of_order(ORDER), key=lambda r: r.recorded_at)

        assert [r.event for r in read] == [created, legacy]
        assert [r.recorded_at for r in read] == [
            AT + timedelta(seconds=10),
            AT + timedelta(seconds=11),
        ]

    def test_events_of_other_orders_and_of_products_are_left_out(self, store):
        record(
            store,
            event("OrderCreated", 1),
            event("OrderCreated", 2, aggregate_id=OTHER_ORDER),
            event("StockAdjusted", 3, aggregate_id="TSH-001"),
            event("ProductPriceChanged", 4, aggregate_id="TSH-001"),
        )
        assert types(store) == ["OrderCreated"]
        assert store.events_of_order("TSH-001") == []

    def test_an_order_without_events_has_no_timeline(self, store):
        assert store.events_of_order(ORDER) == []
        with pytest.raises(OrderTimelineNotFoundError, match=ORDER):
            get_order_timeline(store, ORDER)

    def test_a_cancelled_paid_order_follows_the_position(self, store):
        """Cancelación y reembolso empatan en ``occurred_at``; se registran al revés."""
        record(
            store,
            event("RefundRequested", 13, AT),
            event("OrderCancelled", 12, AT),
            event("OrderCreated", 10, AT - timedelta(minutes=9)),
            event("OrderPaid", 11, AT - timedelta(minutes=2)),
        )
        assert types(store) == ["OrderCreated", "OrderPaid", "OrderCancelled", "RefundRequested"]

    def test_a_returned_order_shows_its_whole_lifecycle(self, store):
        """Recibir la devolución y pedir el reembolso también empatan en ``occurred_at``."""
        returned_at = AT + timedelta(days=3)
        record(
            store,
            event("OrderDelivered", 13, AT + timedelta(days=1)),
            event("RefundRequested", 16, returned_at),
            event("OrderCreated", 10, AT - timedelta(minutes=9)),
            event("OrderReturned", 15, returned_at),
            event("OrderRetracted", 14, returned_at - timedelta(days=1)),
            event("OrderDispatched", 12, AT + timedelta(hours=1)),
            event("OrderPaid", 11, AT - timedelta(minutes=2)),
        )
        assert types(store) == [
            "OrderCreated",
            "OrderPaid",
            "OrderDispatched",
            "OrderDelivered",
            "OrderRetracted",
            "OrderReturned",
            "RefundRequested",
        ]

    def test_a_failed_delivery_shows_the_refund_and_the_return(self, store):
        record(
            store,
            event("RefundRequested", 15, AT + timedelta(days=4)),
            event("OrderReturned", 14, AT + timedelta(days=4)),
            event("OrderDeliveryFailed", 13, AT),
            event("OrderDispatched", 12, AT - timedelta(days=2)),
        )
        assert types(store) == [
            "OrderDispatched",
            "OrderDeliveryFailed",
            "OrderReturned",
            "RefundRequested",
        ]

    def test_events_without_position_come_first_by_their_instant(self, store):
        """Se publicaron antes de que el mensaje trajera ``position``."""
        record(
            store,
            event("OrderCancelled", 2),
            event("OrderPaid", None, AT - timedelta(minutes=1)),
            event("OrderCreated", None, AT - timedelta(minutes=3)),
        )
        assert types(store) == ["OrderCreated", "OrderPaid", "OrderCancelled"]
