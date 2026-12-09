"""Entorno de Alembic: aplica las migraciones contra la base de datos configurada.

La conexión sale de ``POSTGRES_*`` (ver ``database.py``), no de ``alembic.ini``, para que un
``%`` en la contraseña no rompa la interpolación del archivo y para usar la misma
configuración que el resto del servicio. Quien invoca Alembic desde código (las pruebas)
puede entregar una conexión propia en ``config.attributes["connection"]``.

Solo se admite el modo en línea: las migraciones se aplican con ``make migrate``.
"""

from alembic import context
from sqlalchemy import Connection, create_engine

from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import database_url
from orders_inventory.infrastructure.persistence.models import metadata


def _migrate(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        compare_server_default=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations() -> None:
    configure_logging()
    connection: Connection | None = context.config.attributes.get("connection")
    if connection is not None:
        _migrate(connection)
        return
    engine = create_engine(database_url(), hide_parameters=True)
    try:
        with engine.connect() as own_connection:
            _migrate(own_connection)
            own_connection.commit()
    finally:
        engine.dispose()


run_migrations()
