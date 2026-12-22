"""Línea de tiempo de auditoría de una orden."""

from audit_catalog.application.ports import OrderEventReader
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.errors import OrderTimelineNotFoundError
from audit_catalog.domain.events import RecordedEvent, canonical_order_id, chronological


@logged_use_case("get_order_timeline")
def get_order_timeline(reader: OrderEventReader, order_id: str) -> list[RecordedEvent]:
    """Los eventos registrados de la orden en el orden en que ocurrieron.

    Sin eventos lanza ``OrderTimelineNotFoundError``: la auditoría no distingue una orden que no
    existe de una cuyos eventos todavía no llegan. Un UUID se acepta en mayúsculas o sin guiones.
    """
    order_id = canonical_order_id(order_id)
    events = reader.events_of_order(order_id)
    if not events:
        raise OrderTimelineNotFoundError(f"No hay eventos registrados de la orden {order_id!r}")
    return chronological(events)
