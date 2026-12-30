"""Servicios de dominio que coordinan los agregados Cart, Order y Product.

Efecto de cada paso del ciclo de vida en el stock:

- comprar el carrito crea la orden con los precios que vio el cliente (si alguno cambió, no
  se compra) y reserva las unidades de todas sus líneas (todo o nada);
- crear la orden reserva las unidades de todas sus líneas (todo o nada);
- cancelarla (cliente, tienda, pago rechazado o plazo de pago vencido) libera la reserva;
- despacharla consume la reserva: las unidades salen de la bodega;
- aceptar un retracto o registrar una entrega fallida no lo cambia: el producto está fuera de
  la bodega;
- recibir la devolución reingresa las unidades.

Todos siguen el mismo orden: resuelven los productos de cada línea, comprueban que la
operación sobre la reserva sea posible, aplican la transición de la orden (donde están las
reglas que pueden fallar) y recién entonces modifican el stock. Si algo falla, nada cambia.
Los casos de uso cargan los productos bloqueados y persisten el resultado; aquí solo viven
las reglas.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from orders_inventory.domain.cart import Cart
from orders_inventory.domain.errors import (
    CartPriceChangedError,
    InsufficientStockError,
    ProductNotFoundError,
)
from orders_inventory.domain.order import (
    CancelReason,
    Order,
    OrderId,
    OrderLine,
    OrderPolicy,
    Shipment,
)
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Quantity, Sku


def _product_for(sku: Sku, products: Mapping[Sku, Product]) -> Product:
    product = products.get(sku)
    if product is None:
        raise ProductNotFoundError(f"No existe el producto {sku}")
    return product


StockMoves = list[tuple[Product, Quantity]]


def _stock_moves(order: Order, products: Mapping[Sku, Product]) -> StockMoves:
    return [(_product_for(line.sku, products), line.quantity) for line in order.lines]


def _check_reservation(
    order: Order, moves: StockMoves, operation: Callable[[Stock, Quantity], Stock]
) -> None:
    """Prueba la operación sobre una copia del stock, sin modificar los productos.

    Solo aplica a órdenes que mantienen reserva: en cualquier otro estado es la transición de
    la orden la que rechaza la operación, con su propio mensaje.
    """
    if order.holds_stock:
        for product, quantity in moves:
            operation(product.stock, quantity)


def place_order(
    order_id: OrderId,
    items: Sequence[tuple[Sku, Quantity]],
    products: Mapping[Sku, Product],
    now: datetime,
    policy: OrderPolicy,
) -> Order:
    """Crea una orden pendiente de pago con los precios actuales y reserva su stock."""
    lines = [
        OrderLine(sku=sku, quantity=quantity, unit_price=_product_for(sku, products).price)
        for sku, quantity in items
    ]
    order = Order.create(order_id, lines, now, policy)
    for line in order.lines:
        product = products[line.sku]
        if line.quantity > product.available:
            raise InsufficientStockError(
                f"Stock insuficiente para {line.sku}: pedido {line.quantity}, "
                f"disponible {product.available}"
            )
    for line in order.lines:
        products[line.sku].reserve(line.quantity, order.id)
    return order


def checkout_cart(
    cart: Cart,
    order_id: OrderId,
    products: Mapping[Sku, Product],
    now: datetime,
    policy: OrderPolicy,
) -> Order:
    """Convierte el carrito en una orden pendiente de pago: todo o nada.

    Primero comprueba el carrito (activo, vigente y con ítems) y que cada precio siga siendo
    el que vio el cliente; si alguno cambió, no se toca nada y el cliente debe aceptar los
    precios nuevos. Luego ``place_order`` valida el stock de todas las líneas y lo reserva, y
    al final el carrito queda comprado con la orden, que no puede fallar a esa altura.
    """
    cart.require_checkout_ready(now)
    current_prices = {item.sku: _product_for(item.sku, products).price for item in cart.items}
    changes = cart.price_changes(current_prices)
    if changes:
        raise CartPriceChangedError(str(cart.id), changes)
    items = [(item.sku, item.quantity) for item in cart.items]
    order = place_order(order_id, items, products, now, policy)
    cart.check_out(order, now)
    return order


def _release_after(
    order: Order, products: Mapping[Sku, Product], transition: Callable[[], None]
) -> None:
    moves = _stock_moves(order, products)
    _check_reservation(order, moves, Stock.release)
    transition()
    for product, quantity in moves:
        product.release(quantity, order.id)


def cancel_order(order: Order, products: Mapping[Sku, Product], reason: CancelReason) -> None:
    """Cancelación del cliente o de la tienda: libera la reserva (y pide el reembolso si pagó)."""
    _release_after(order, products, lambda: order.cancel(reason))


def reject_payment(order: Order, products: Mapping[Sku, Product]) -> None:
    """La pasarela rechazó el pago: la orden se cancela y libera su reserva."""
    _release_after(order, products, order.reject_payment)


def expire_order(order: Order, products: Mapping[Sku, Product], now: datetime) -> None:
    """Venció el plazo de pago: la orden se cancela y libera su reserva."""
    _release_after(order, products, lambda: order.expire(now))


def dispatch_order(
    order: Order, products: Mapping[Sku, Product], shipment: Shipment, policy: OrderPolicy
) -> None:
    """Entrega la orden al courier: las unidades reservadas salen de la bodega."""
    moves = _stock_moves(order, products)
    _check_reservation(order, moves, Stock.consume)
    order.dispatch(shipment, policy)
    for product, quantity in moves:
        product.consume_reservation(quantity, order.id)


def receive_return(order: Order, products: Mapping[Sku, Product]) -> None:
    """El producto volvió a la bodega: sus unidades vuelven al stock."""
    moves = _stock_moves(order, products)
    order.receive_return()
    for product, quantity in moves:
        product.take_back(quantity, order.id)
