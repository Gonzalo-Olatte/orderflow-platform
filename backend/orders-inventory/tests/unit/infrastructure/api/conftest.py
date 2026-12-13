import pytest
from fastapi.testclient import TestClient

from orders_inventory.domain.order import OrderPolicy
from orders_inventory.infrastructure.api.app import create_app
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


@pytest.fixture
def client(store: InMemoryStore) -> TestClient:
    """La API sobre la unidad de trabajo en memoria: prueba rutas, esquemas y errores."""
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store), policy=OrderPolicy())
    return TestClient(app)
