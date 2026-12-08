"""Servicios de dominio que coordinan los agregados Order y Product.

Crear una orden reserva stock de todas sus líneas (todo o nada) y cancelarla lo libera.
Los casos de uso cargan los productos bloqueados y persisten el resultado; aquí solo
viven las reglas.
"""

from collections.abc import Mapping, Sequence

from orders_inventory.domain.errors import InsufficientStockError, ProductNotFoundError
from orders_inventory.domain.order import Order, OrderId, OrderLine
from orders_inventory.domain.product import Product
from orders_inventory.domain.value_objects import Quantity, Sku


def _product_for(sku: Sku, products: Mapping[Sku, Product]) -> Product:
    product = products.get(sku)
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return product


def place_order(
    order_id: OrderId,
    items: Sequence[tuple[Sku, Quantity]],
    products: Mapping[Sku, Product],
) -> Order:
    """Crea una orden PENDING con los precios actuales y reserva su stock.

    Valida todas las líneas antes de reservar: si una falla, ningún producto cambia.
    """
    lines = [
        OrderLine(sku=sku, quantity=quantity, unit_price=_product_for(sku, products).price)
        for sku, quantity in items
    ]
    order = Order.create(order_id, lines)
    for line in order.lines:
        product = products[line.sku]
        if line.quantity > product.available:
            raise InsufficientStockError(
                f"Stock insuficiente para {line.sku}: pedido {line.quantity}, "
                f"disponible {product.available}"
            )
    for line in order.lines:
        products[line.sku].reserve(line.quantity)
    return order


def cancel_order(order: Order, products: Mapping[Sku, Product]) -> None:
    """Cancela la orden y devuelve al stock disponible las unidades reservadas."""
    affected = [_product_for(line.sku, products) for line in order.lines]
    order.cancel()
    for product, line in zip(affected, order.lines, strict=True):
        product.release(line.quantity)
