"""Línea de tiempo con el almacén en memoria (mismo contrato que MongoDB)."""

import pytest

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.timeline import get_order_timeline
from tests.contracts.event_reader_contract import ORDER, EventReaderContract
from tests.unit.fakes import InMemoryEventStore


class TestInMemoryEventReader(EventReaderContract):
    @pytest.fixture
    def store(self):
        return InMemoryEventStore()


def test_an_unavailable_store_is_reported_as_is():
    store = InMemoryEventStore(StoreUnavailableError("sin respuesta"))
    with pytest.raises(StoreUnavailableError, match="sin respuesta"):
        get_order_timeline(store, ORDER)
