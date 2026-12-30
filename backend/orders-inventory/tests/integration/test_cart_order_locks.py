"""El carrito y las órdenes tocan los mismos productos sin esperarse ni interbloquearse (2.12).

Guardar un carrito inserta sus ítems en el orden en que los eligió el cliente, y la clave
foránea de cada ítem bloquea su producto (``FOR KEY SHARE``). Las órdenes bloquean sus
productos ordenados por SKU. Si los dos bloqueos fueran incompatibles, un carrito con
[MUG, TSH] y una orden con los mismos productos podrían quedar esperándose mutuamente y
PostgreSQL abortaría una de las dos transacciones.
"""

import threading
import time
from collections import Counter
from collections.abc import Callable

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from orders_inventory.application.use_cases.carts import (
    CartItemChange,
    CheckoutCart,
    add_item,
    change_quantity,
    checkout_cart,
    create_cart,
)
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    cancel_order,
    create_order,
    expire_unpaid_orders,
)
from orders_inventory.domain.cart import CartId, CartPolicy
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.test_create_order import clock, new_key, order, stock

POLICY = OrderPolicy()
CART_POLICY = CartPolicy()
MUG, TSHIRT = Sku("MUG-002"), Sku("TSH-001")
ON_HAND = 100_000
LOAD_SECONDS = 4


@pytest.fixture
def shop(clean_engine: Engine) -> Engine:
    """Dos productos con stock de sobra. ``lock_timeout`` convierte una espera en un error."""
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        for sku, name in ((MUG, "Taza"), (TSHIRT, "Polera")):
            uow.products.add(
                Product(sku, name, Money.of("4990", "CLP"), Stock(Quantity(ON_HAND), Quantity(0)))
            )
        uow.commit()
    return clean_engine


def cart_with_both(engine: Engine) -> str:
    """Un carrito con los productos en el orden inverso al del bloqueo de las órdenes."""
    cart_id = create_cart(SqlAlchemyUnitOfWork(engine), CART_POLICY, clock).cart_id
    for sku in ("TSH-001", "MUG-002"):
        item = CartItemChange(cart_id=cart_id, sku=sku, quantity=1)
        add_item(SqlAlchemyUnitOfWork(engine), item, CART_POLICY, clock)
    return cart_id


def test_a_cart_is_edited_while_an_order_holds_its_products(shop):
    cart_id = cart_with_both(shop)
    with SqlAlchemyUnitOfWork(shop) as uow:
        products = uow.products.get_many_for_update([MUG, TSHIRT])
        products[MUG].reserve(Quantity(1), OrderId.new())
        uow.products.flush()  # la reserva ya está escrita, sin confirmar

        edited = change_quantity(
            SqlAlchemyUnitOfWork(shop),
            CartItemChange(cart_id=cart_id, sku="MUG-002", quantity=5),
            CART_POLICY,
            clock,
        )

        uow.commit()
    assert [(item.sku, item.quantity) for item in edited.items] == [("TSH-001", 1), ("MUG-002", 5)]
    assert stock(shop)["MUG-002"] == (ON_HAND, 1)


@pytest.mark.parametrize("many", [True, False], ids=["orden", "ajuste de un producto"])
def test_a_product_is_locked_while_a_cart_is_being_saved(shop, many):
    cart_id = cart_with_both(shop)
    with SqlAlchemyUnitOfWork(shop) as saving:
        cart = saving.carts.get_for_update(CartId.parse(cart_id))
        assert cart is not None
        cart.change_quantity(MUG, Quantity(5), clock(), CART_POLICY)
        saving.carts.flush()  # los ítems ya están insertados, sin confirmar

        with SqlAlchemyUnitOfWork(shop) as uow:
            if many:
                product = uow.products.get_many_for_update([MUG, TSHIRT])[MUG]
            else:
                locked = uow.products.get_for_update(MUG)
                assert locked is not None
                product = locked
            product.reserve(Quantity(2), OrderId.new())
            uow.commit()

        saving.commit()
    assert stock(shop)["MUG-002"] == (ON_HAND, 2)


def test_two_transactions_never_move_the_same_stock_at_once(shop):
    """El bloqueo sigue siendo exclusivo entre quienes mueven stock: la segunda espera."""
    with SqlAlchemyUnitOfWork(shop) as uow:
        uow.products.get_many_for_update([MUG])
        with SqlAlchemyUnitOfWork(shop) as other:
            other.connection.execute(text("SET LOCAL lock_timeout = 200"))
            with pytest.raises(OperationalError, match="lock timeout"):
                other.products.get_for_update(MUG)


def test_carts_orders_cancellations_and_expirations_under_load(shop):
    """Todo a la vez sobre los mismos dos productos: nadie falla y el stock cuadra."""
    carts = [cart_with_both(shop) for _ in range(3)]
    errors: list[str] = []
    done: Counter[str] = Counter()
    expired: list[str] = []
    deadline = time.monotonic() + LOAD_SECONDS

    def new_uow() -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(shop)

    def repeat(name: str, action: Callable[[int], object]) -> None:
        turn = 0
        while time.monotonic() < deadline:
            turn += 1
            try:
                action(turn)
            except Exception as error:
                errors.append(f"{name}: {error!r}")
                return
            done[name] += 1

    def edit(cart_id: str) -> Callable[[int], object]:
        def action(turn: int) -> object:
            change = CartItemChange(cart_id=cart_id, sku="MUG-002", quantity=1 + turn % 5)
            return change_quantity(new_uow(), change, CART_POLICY, clock)

        return action

    def order_and_cancel(_turn: int) -> None:
        # Con el reloj real la orden sigue vigente: el job no se la quita a la cancelación.
        view = create_order(new_uow(), order(("TSH-001", 1), ("MUG-002", 1)), POLICY)
        cancel_order(new_uow(), CancelOrder(order_id=view.order_id, reason="CUSTOMER"))

    def buy_cart(_turn: int) -> None:
        command = CheckoutCart(cart_id=cart_with_both(shop), idempotency_key=new_key())
        # Con el reloj fijo (9-dic) la orden nace vencida: la toma el job.
        checkout_cart(new_uow(), command, POLICY, clock)

    def expire(_turn: int) -> None:
        expired.extend(expire_unpaid_orders(new_uow(), 5))

    workers: list[tuple[str, Callable[[int], object]]] = [
        *(("editar", edit(cart_id)) for cart_id in carts),
        ("orden", order_and_cancel),
        ("compra", buy_cart),
        ("vencer", expire),
    ]
    threads = [threading.Thread(target=repeat, args=worker) for worker in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=LOAD_SECONDS + 30)

    assert errors == []
    assert set(done) == {"editar", "orden", "compra", "vencer"}
    while batch := expire_unpaid_orders(new_uow(), 100):
        expired.extend(batch)
    assert len(expired) == len(set(expired)) == done["compra"]
    assert stock(shop) == {"MUG-002": (ON_HAND, 0), "TSH-001": (ON_HAND, 0)}
