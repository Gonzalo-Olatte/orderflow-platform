"""Fábrica de unidades de trabajo que la aplicación usa por defecto."""

from sqlalchemy import Engine

from orders_inventory.infrastructure.api.dependencies import postgres_unit_of_work, shared_engine
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork


def test_the_engine_is_created_once_on_first_use():
    created: list[Engine] = []

    def create_engine() -> Engine:
        engine = object()
        created.append(engine)  # type: ignore[arg-type]
        return engine  # type: ignore[return-value]

    engine = shared_engine(create_engine)
    factory = postgres_unit_of_work(engine)
    assert created == []

    first, second = factory(), factory()

    assert isinstance(first, SqlAlchemyUnitOfWork)
    assert first is not second
    assert engine() is engine()
    assert len(created) == 1


def test_by_default_the_engine_comes_from_the_environment(monkeypatch):
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(name, value)
    assert isinstance(postgres_unit_of_work(shared_engine())(), SqlAlchemyUnitOfWork)
