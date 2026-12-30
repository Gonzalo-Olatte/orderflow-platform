"""Los tipos que audit-catalog registra son exactamente los que orders-inventory publica.

Lee el archivo de eventos del otro servicio sin importarlo. Si alguien agrega un evento allá y
no decide aquí a qué línea de tiempo pertenece, falla esta prueba y no la auditoría.
"""

import ast
from pathlib import Path

from audit_catalog.domain.events import (
    ORDER_EVENTS,
    PRODUCT_EVENTS,
    STOCK_EVENTS,
    STOCK_SOURCE_ORDER,
)

PUBLISHED = (
    Path(__file__).resolve().parents[4] / "orders-inventory/src/orders_inventory/domain/events.py"
)


def published_events() -> dict[str, set[str]]:
    """Cada evento publicado con los nombres de sus campos."""
    tree = ast.parse(PUBLISHED.read_text(encoding="utf-8"))
    return {
        node.name: {
            field.target.id
            for field in node.body
            if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
        }
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "DomainEvent" for base in node.bases)
    }


def test_every_published_event_is_known():
    assert set(published_events()) == ORDER_EVENTS | PRODUCT_EVENTS


def test_order_events_are_the_ones_that_carry_an_order():
    carries_order = {name for name, fields in published_events().items() if "order_id" in fields}
    assert carries_order == ORDER_EVENTS


def test_stock_events_are_the_ones_that_carry_the_available_units():
    """El catálogo y el carrito en vivo dependen de ese campo."""
    carries_stock = {name for name, fields in published_events().items() if "available" in fields}
    assert carries_stock == STOCK_EVENTS


def test_price_changes_carry_the_old_and_the_new_price():
    """El catálogo y el carrito en vivo los muestran."""
    prices = {"old_price", "old_currency", "new_price", "new_currency"}
    assert {name for name, fields in published_events().items() if prices <= fields} == {
        "ProductPriceChanged"
    }


def test_stock_events_are_the_ones_that_name_their_source_order():
    """La conexión en vivo quita ese campo: con otro nombre, el id de la orden se filtraría."""
    names_source = {
        name for name, fields in published_events().items() if STOCK_SOURCE_ORDER in fields
    }
    assert names_source == STOCK_EVENTS
    for name in PRODUCT_EVENTS:
        orders = {field for field in published_events()[name] if "order" in field}
        assert orders <= {STOCK_SOURCE_ORDER}
