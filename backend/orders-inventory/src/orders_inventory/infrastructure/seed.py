"""Datos de ejemplo: un catálogo inicial con stock para probar el sistema (``make seed``).

Es repetible: cada producto se crea solo si su SKU no existe. Los que ya existen no se tocan
(ni precio ni stock), así correrlo otra vez no duplica nada ni pisa los cambios hechos desde
la API. El catálogo está en CLP: en una tienda con otra moneda no carga ninguno y lo avisa, igual
que si el tenant aún no existe (``make migrate`` lo crea). Pasa por los mismos casos de uso que la
API, así que cada alta deja su evento ``StockAdjusted`` en el outbox como cualquier otro cambio.

Se levanta con ``uv run orders-inventory-seed`` (``make seed`` desde la raíz).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from orders_inventory.application.ports import UnitOfWork
from orders_inventory.application.use_cases.products import CreateProduct, create_product
from orders_inventory.application.use_cases.tenants import find_tenant
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    ProductAlreadyExistsError,
    TenantNotFoundError,
)
from orders_inventory.domain.tenant import DEFAULT_TENANT_ID, Tenant
from orders_inventory.domain.value_objects import Sku
from orders_inventory.infrastructure.observability.json_logging import configure_logging
from orders_inventory.infrastructure.persistence.database import (
    DATABASE_UNAVAILABLE,
    create_database_engine,
)
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

CATALOG: tuple[CreateProduct, ...] = (
    CreateProduct(
        sku="TSH-001", name="Polera OrderFlow", price="9990", currency="CLP", initial_stock=50
    ),
    CreateProduct(
        sku="HOD-002", name="Polerón con capucha", price="24990", currency="CLP", initial_stock=20
    ),
    CreateProduct(
        sku="MUG-003", name="Taza de cerámica", price="5990", currency="CLP", initial_stock=100
    ),
    CreateProduct(
        sku="CAP-004", name="Jockey bordado", price="12990", currency="CLP", initial_stock=30
    ),
    CreateProduct(
        sku="BAG-005", name="Bolso de tela", price="7990", currency="CLP", initial_stock=40
    ),
    CreateProduct(
        sku="BTL-006", name="Botella térmica", price="15990", currency="CLP", initial_stock=25
    ),
    CreateProduct(
        sku="NTB-007", name="Libreta de notas", price="3990", currency="CLP", initial_stock=80
    ),
    CreateProduct(
        sku="STK-008", name="Pack de stickers", price="1990", currency="CLP", initial_stock=200
    ),
    CreateProduct(
        sku="LMT-009", name="Edición limitada", price="49990", currency="CLP", initial_stock=3
    ),
    CreateProduct(
        sku="OUT-010", name="Producto agotado", price="19990", currency="CLP", initial_stock=0
    ),
)
"""Productos en pesos chilenos (sin decimales). ``LMT-009`` tiene pocas unidades para probar
la sobreventa y ``OUT-010`` ninguna, para probar el 409 por falta de stock."""


@dataclass(frozen=True, slots=True)
class SeedReport:
    created: tuple[str, ...]
    existing: tuple[str, ...]


def seed(
    new_uow: Callable[[], UnitOfWork],
    tenant: Tenant,
    catalog: Sequence[CreateProduct] = CATALOG,
) -> SeedReport:
    """Crea los productos que falten; cada uno en su propia transacción."""
    created: list[str] = []
    existing: list[str] = []
    for product in catalog:
        if _exists(new_uow, product.sku):
            existing.append(product.sku)
            continue
        try:
            create_product(new_uow(), product, tenant)
        except ProductAlreadyExistsError:
            # Otro proceso lo creó entre la consulta y el alta: también cuenta como existente.
            existing.append(product.sku)
        else:
            created.append(product.sku)
    return SeedReport(tuple(created), tuple(existing))


def _exists(new_uow: Callable[[], UnitOfWork], sku: str) -> bool:
    """Consulta previa: un producto ya cargado no es un error y no debe dejar advertencias."""
    with new_uow() as uow:
        return uow.products.get(Sku(sku)) is not None


def main() -> None:
    configure_logging()
    engine = create_database_engine()

    def new_uow() -> UnitOfWork:
        return SqlAlchemyUnitOfWork(engine)

    try:
        report = seed(new_uow, find_tenant(new_uow(), DEFAULT_TENANT_ID))
    except TenantNotFoundError as error:
        raise SystemExit(f"Seed: {error}. Créelo con orders-inventory-tenant.") from error
    except DATABASE_UNAVAILABLE as error:
        raise SystemExit(f"Seed: PostgreSQL no responde. {error.orig}") from error
    except CurrencyMismatchError as error:
        raise SystemExit(f"Seed: los productos de ejemplo están en CLP. {error}.") from error
    finally:
        engine.dispose()
    print(
        f"Seed: {len(report.created)} productos creados, "
        f"{len(report.existing)} ya existían (sin cambios)."
    )
    for sku in report.created:
        print(f"  + {sku}")
    for sku in report.existing:
        print(f"  = {sku}")
