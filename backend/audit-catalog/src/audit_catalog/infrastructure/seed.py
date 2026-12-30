"""Datos de ejemplo: la imagen y los atributos de los productos de ejemplo (``make seed``).

Los productos, con su nombre, precio y stock, los carga el seed de orders-inventory con los mismos
SKU. Los que no están aquí quedan sin imagen a propósito: el panel los muestra con la genérica.

Es repetible: cada producto se agrega solo si no está en el catálogo. Los que ya están no se tocan,
así correrlo otra vez no pisa los cambios hechos desde la API.

Las imágenes son rutas del panel (``frontend/apps/shell/public``); de dónde sale cada foto y su
licencia está en ``LICENCIAS.md``, junto a ellas.

Se levanta con ``uv run audit-catalog-seed`` (``make seed`` desde la raíz).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from audit_catalog.application.ports import CatalogRepository, StoreUnavailableError
from audit_catalog.application.use_cases.catalog import NewImage, create_catalog_product
from audit_catalog.domain.catalog import Sku
from audit_catalog.domain.errors import CatalogProductAlreadyExistsError
from audit_catalog.domain.tenant import TenantId
from audit_catalog.infrastructure.api.catalog import DEFAULT_TENANT
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.persistence.catalog_store import MongoCatalogRepository
from audit_catalog.infrastructure.persistence.event_store import create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings


@dataclass(frozen=True, slots=True)
class SeedProduct:
    sku: str
    image: NewImage
    attributes: Mapping[str, object]


CATALOG: tuple[SeedProduct, ...] = (
    SeedProduct(
        sku="AND-CHA-001",
        image=NewImage(
            "/assets/products/jacket.webp",
            "Persona de espaldas con una chaqueta azul y naranja con capucha",
        ),
        attributes={
            "categoria": "Ropa",
            "marca": "Ruta Sur",
            "descripcion": "Corta el viento y la lluvia ligera sin pesar en la mochila. "
            "Capucha ajustable y puños con elástico.",
            "talla": "M",
            "material": "Impermeable",
        },
    ),
    SeedProduct(
        sku="AND-BOT-014",
        image=NewImage(
            "/assets/products/boots.webp",
            "Par de botas de cuero café con cordones oscuros sobre una roca",
        ),
        attributes={
            "categoria": "Calzado",
            "marca": "Nevado",
            "descripcion": "Caña alta para proteger el tobillo y suela con agarre en roca y "
            "barro. Se ablandan con el uso.",
            "talla": 42,
            "material": "Cuero",
        },
    ),
    SeedProduct(
        sku="AND-MOC-207",
        image=NewImage(
            "/assets/products/backpack.webp",
            "Mochila verde con correas amarillas apoyada en una roca junto a un lago",
        ),
        attributes={
            "categoria": "Equipo",
            "marca": "Ruta Sur",
            "descripcion": "Para un día completo de cerro: compartimento principal, bolsillo "
            "superior y correas para el saco.",
            "capacidad": "30 L",
            "color": "Verde",
        },
    ),
    SeedProduct(
        sku="AND-SUE-033",
        image=NewImage(
            "/assets/products/sweater.webp",
            "Pila de suéteres de lana doblados en tonos grises y crudos",
        ),
        attributes={
            "categoria": "Ropa",
            "marca": "Nevado",
            "descripcion": "Tejido grueso y cálido para usar solo o como segunda capa. "
            "Lavar a mano con agua fría.",
            "talla": "L",
            "material": "Lana",
        },
    ),
    SeedProduct(
        sku="AND-CAR-120",
        image=NewImage(
            "/assets/products/tent.webp",
            "Carpa naranja armada sobre el pasto, con montañas al fondo",
        ),
        attributes={
            "categoria": "Equipo",
            "marca": "Ruta Sur",
            "descripcion": "Se arma en pocos minutos y resiste viento de montaña. "
            "Incluye sobretecho, estacas y bolsa de transporte.",
            "capacidad": "2 personas",
            "color": "Naranja",
        },
    ),
    SeedProduct(
        sku="AND-GOR-009",
        image=NewImage(
            "/assets/products/beanie.webp",
            "Gorro de lana acanalado color mostaza con doblez",
        ),
        attributes={
            "categoria": "Ropa",
            "marca": "Nevado",
            "descripcion": "Punto acanalado con doblez que cubre las orejas. Talla única.",
            "color": "Mostaza",
            "material": "Lana",
        },
    ),
    SeedProduct(
        sku="AND-TER-051",
        image=NewImage(
            "/assets/products/flask.webp",
            "Termo de acero con tapa y asa negras entre pasto seco",
        ),
        attributes={
            "categoria": "Cocina",
            "marca": "Fogata",
            "descripcion": "Doble pared de acero que conserva la temperatura del agua durante "
            "la jornada. Tapa que sirve de vaso.",
            "capacidad": "750 ml",
            "material": "Acero",
        },
    ),
    SeedProduct(
        sku="AND-TAZ-018",
        image=NewImage(
            "/assets/products/mug.webp",
            "Tazón enlozado negro con tres pinos dibujados, sobre piedras junto al agua",
        ),
        attributes={
            "categoria": "Cocina",
            "marca": "Fogata",
            "descripcion": "Acero enlozado que aguanta golpes y fogata. Liviano y fácil de lavar.",
            "capacidad": "350 ml",
            "material": "Enlozado",
        },
    ),
)


@dataclass(frozen=True, slots=True)
class SeedReport:
    created: tuple[str, ...]
    existing: tuple[str, ...]


def seed(catalog: CatalogRepository, products: Sequence[SeedProduct] = CATALOG) -> SeedReport:
    """Agrega los productos que falten."""
    created: list[str] = []
    existing: list[str] = []
    for product in products:
        # Consulta previa: un producto ya cargado no es un error y no debe dejar advertencias.
        if catalog.get(TenantId(DEFAULT_TENANT), Sku(product.sku)) is not None:
            existing.append(product.sku)
            continue
        try:
            create_catalog_product(
                catalog, DEFAULT_TENANT, product.sku, product.attributes, product.image
            )
        except CatalogProductAlreadyExistsError:
            # Otro proceso lo agregó entre la consulta y el alta: también cuenta como existente.
            existing.append(product.sku)
        else:
            created.append(product.sku)
    return SeedReport(tuple(created), tuple(existing))


def main() -> None:
    configure_logging()
    settings = mongo_settings()
    try:
        with create_client(settings) as client:
            report = seed(MongoCatalogRepository(client, settings.database))
    except StoreUnavailableError as error:
        raise SystemExit(f"Seed del catálogo: {error}") from error
    print(
        f"Seed del catálogo: {len(report.created)} productos creados, "
        f"{len(report.existing)} ya existían (sin cambios)."
    )
    for sku in report.created:
        print(f"  + {sku}")
    for sku in report.existing:
        print(f"  = {sku}")
