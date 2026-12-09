"""El fake en memoria cumple el contrato de la unidad de trabajo."""

import pytest

from tests.contracts.unit_of_work_contract import UnitOfWorkContract
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork


class TestInMemoryUnitOfWork(UnitOfWorkContract):
    @pytest.fixture
    def store(self):
        return InMemoryStore()

    @pytest.fixture
    def new_uow(self, store):
        return lambda: InMemoryUnitOfWork(store)

    @pytest.fixture
    def outbox(self, store):
        return lambda: list(store.outbox)
