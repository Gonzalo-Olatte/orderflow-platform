"""Casos de uso del carrito sobre la unidad de trabajo en memoria."""

import copy
from datetime import UTC, datetime, timedelta

import pytest

from orders_inventory.application.idempotency import (
    IdempotencyKeyReusedError,
    InvalidIdempotencyKeyError,
)
from orders_inventory.application.ports import DuplicateAggregateError
from orders_inventory.application.use_cases import carts
from orders_inventory.application.use_cases.carts import (
    AcceptPrice,
    CartItemChange,
    CartView,
    CheckoutCart,
    price_change,
)
from orders_inventory.domain.cart import Cart, CartId, CartPolicy, CartStatus
from orders_inventory.domain.errors import (
    CartExpiredError,
    CartNotFoundError,
    CartPriceChangedError,
    InsufficientStockError,
    InvalidCartError,
    InvalidCartStateError,
    InvalidMoneyError,
    InvalidQuantityError,
    ProductNotFoundError,
)
from orders_inventory.domain.order import OrderId, OrderPolicy, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.application import fakes
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork
from tests.unit.application.test_order_use_cases import stored_meanwhile

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
CART_POLICY = CartPolicy(ttl=timedelta(minutes=30))
ORDER_POLICY = OrderPolicy()
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")


def at(moment: datetime = NOW):
    return lambda: moment


def clp(amount: str) -> Money:
    return Money.of(amount, "CLP")


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore(
        products={
            TSHIRT: Product(TSHIRT, "Polera", clp("9990"), Stock(Quantity(5), Quantity(0))),
            MUG: Product(MUG, "Taza", clp("4990"), Stock(Quantity(2), Quantity(0))),
        }
    )


def uow(store: InMemoryStore) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


def reprice(store: InMemoryStore, sku: Sku, amount: str) -> None:
    """El catálogo cambia el precio del producto, conservando su stock."""
    product = store.products[sku]
    store.products[sku] = Product(sku, product.name, clp(amount), product.stock)


def stock(store: InMemoryStore) -> dict[str, tuple[int, int]]:
    return {
        sku.value: (product.stock.on_hand.value, product.stock.reserved.value)
        for sku, product in store.products.items()
    }


def new_cart(store: InMemoryStore, moment: datetime = NOW) -> str:
    return carts.create_cart(uow(store), CART_POLICY, at(moment)).cart_id


def add(
    store: InMemoryStore, cart_id: str, sku: str, quantity: int, moment: datetime = NOW
) -> CartView:
    change = CartItemChange(cart_id=cart_id, sku=sku, quantity=quantity)
    return carts.add_item(uow(store), change, CART_POLICY, at(moment))


def accept(
    store: InMemoryStore, cart_id: str, price: str, moment: datetime = NOW, sku: str = "TSH-001"
) -> CartView:
    command = AcceptPrice(cart_id=cart_id, sku=sku, price=price)
    return carts.accept_price(uow(store), command, CART_POLICY, at(moment))


def filled(store: InMemoryStore) -> str:
    cart_id = new_cart(store)
    add(store, cart_id, "TSH-001", 2)
    add(store, cart_id, "MUG-002", 1)
    return cart_id


def buy(store: InMemoryStore, cart_id: str, key: str = "compra-1", moment: datetime = NOW):
    command = CheckoutCart(cart_id=cart_id, idempotency_key=key)
    return carts.checkout_cart(uow(store), command, ORDER_POLICY, at(moment))


def saved(store: InMemoryStore, cart_id: str) -> Cart:
    return store.carts[CartId.parse(cart_id)]


# Vista y avisos de precio


@pytest.mark.parametrize(
    ("seen", "current", "expected"),
    [
        (clp("100"), clp("120"), "UP"),
        (clp("100"), clp("80"), "DOWN"),
        (clp("100"), clp("100"), None),
    ],
)
def test_price_change_says_whether_it_went_up_or_down(seen, current, expected):
    assert price_change(seen, current) == expected


def test_a_new_cart_is_empty_and_lasts_the_policy_ttl(store):
    view = carts.create_cart(uow(store), CART_POLICY, at())

    assert view.status == "ACTIVE"
    assert (view.items, view.total, view.currency, view.order_id) == ((), None, None, None)
    assert view.expires_at == NOW + CART_POLICY.ttl
    assert view.price_changes is False
    assert saved(store, view.cart_id).status is CartStatus.ACTIVE


def test_items_are_added_at_the_current_price(store):
    cart_id = new_cart(store)

    view = add(store, cart_id, "TSH-001", 2)

    (item,) = view.items
    assert item == carts.CartItemView(
        sku="TSH-001",
        name="Polera",
        quantity=2,
        unit_price="9990",
        currency="CLP",
        current_price="9990",
        current_currency="CLP",
        price_change=None,
        subtotal="19980",
    )
    assert (view.total, view.currency) == ("19980", "CLP")
    assert carts.get_cart(uow(store), cart_id, at()) == view


def test_adding_again_sums_the_quantity_and_keeps_the_price_warning(store):
    cart_id = new_cart(store)
    add(store, cart_id, "TSH-001", 1)
    reprice(store, TSHIRT, "8990")

    view = add(store, cart_id, "TSH-001", 2)

    (item,) = view.items
    assert (item.quantity, item.unit_price, item.price_change) == (3, "9990", "DOWN")
    assert view.price_changes is True
    with pytest.raises(CartPriceChangedError):
        buy(store, cart_id)

    accept(store, cart_id, "8990")
    (line,) = buy(store, cart_id).lines
    assert (line.quantity, line.unit_price) == (3, "8990")


def test_every_change_renews_the_expiry_and_locks_the_cart(store, monkeypatch):
    cart_id = new_cart(store)
    locked: list[CartId] = []
    original = fakes.InMemoryCartRepository.get_for_update

    def recording(self, key):
        locked.append(key)
        return original(self, key)

    monkeypatch.setattr(fakes.InMemoryCartRepository, "get_for_update", recording)
    later = NOW + timedelta(minutes=20)

    view = add(store, cart_id, "TSH-001", 1, later)

    assert view.expires_at == later + CART_POLICY.ttl
    assert locked == [CartId.parse(cart_id)]


@pytest.mark.parametrize(
    ("amount", "change"),
    [("10990", "UP"), ("8990", "DOWN")],
)
def test_get_shows_the_seen_and_the_current_price(store, amount, change):
    cart_id = filled(store)
    reprice(store, TSHIRT, amount)

    view = carts.get_cart(uow(store), cart_id, at())

    shirt, mug = view.items
    assert (shirt.unit_price, shirt.currency) == ("9990", "CLP")
    assert (shirt.current_price, shirt.current_currency) == (amount, "CLP")
    assert shirt.price_change == change
    assert mug.price_change is None
    assert view.price_changes is True
    assert view.total == "24970"


def test_accepting_the_price_clears_the_warning(store):
    cart_id = filled(store)
    reprice(store, TSHIRT, "10990")

    view = accept(store, cart_id, "10990")

    assert view.items[0].unit_price == "10990"
    assert view.items[0].price_change is None
    assert view.price_changes is False


def test_a_price_the_customer_did_not_see_is_not_accepted(store):
    """Vio 12.000 y, antes del clic, el precio pasó a 50.000: el carrito no cambia."""
    cart_id = filled(store)
    reprice(store, TSHIRT, "12000")
    reprice(store, TSHIRT, "50000")
    before = carts.get_cart(uow(store), cart_id, at())

    with pytest.raises(CartPriceChangedError) as raised:
        accept(store, cart_id, "12000", NOW + timedelta(minutes=5))

    (change,) = raised.value.changes
    assert (change.sku, change.seen, change.current) == (TSHIRT, clp("12000"), clp("50000"))
    assert carts.get_cart(uow(store), cart_id, at()) == before
    with pytest.raises(CartPriceChangedError):
        buy(store, cart_id)

    accept(store, cart_id, "50000")
    assert buy(store, cart_id).total == "104990"


def test_accepting_the_same_price_again_changes_nothing_else(store):
    """Un doble clic, o repetir la petición porque no llegó la respuesta."""
    cart_id = filled(store)
    reprice(store, TSHIRT, "10990")

    assert accept(store, cart_id, "10990") == accept(store, cart_id, "10990")


def test_a_price_that_changes_after_accepting_it_is_asked_again(store):
    cart_id = filled(store)
    reprice(store, TSHIRT, "12000")
    accept(store, cart_id, "12000")
    reprice(store, TSHIRT, "50000")

    (shirt, _) = carts.get_cart(uow(store), cart_id, at()).items

    assert (shirt.unit_price, shirt.current_price, shirt.price_change) == ("12000", "50000", "UP")
    with pytest.raises(CartPriceChangedError):
        buy(store, cart_id)


@pytest.mark.parametrize("price", ["", "abc", "-1", "NaN", "9989.6", "9990.4"])
def test_an_invalid_accepted_price_changes_nothing(store, price):
    cart_id = filled(store)
    before = carts.get_cart(uow(store), cart_id, at())

    with pytest.raises(InvalidMoneyError):
        accept(store, cart_id, price)

    assert carts.get_cart(uow(store), cart_id, at()) == before


def test_accepting_the_price_of_an_unknown_product_is_not_found(store):
    with pytest.raises(ProductNotFoundError, match="NOP-404"):
        accept(store, filled(store), "9990", sku="NOP-404")


def test_change_quantity_and_remove_an_item(store):
    cart_id = filled(store)

    changed = carts.change_quantity(
        uow(store), CartItemChange(cart_id=cart_id, sku="MUG-002", quantity=3), CART_POLICY, at()
    )
    removed = carts.remove_item(uow(store), cart_id, "TSH-001", CART_POLICY, at())

    assert [(item.sku, item.quantity) for item in changed.items] == [("TSH-001", 2), ("MUG-002", 3)]
    assert [(item.sku, item.quantity) for item in removed.items] == [("MUG-002", 3)]
    assert [item.sku for item in saved(store, cart_id).items] == [MUG]


@pytest.mark.parametrize(("quantity", "error"), [(0, InvalidCartError), (-1, InvalidQuantityError)])
def test_a_quantity_below_one_is_refused(store, quantity, error):
    cart_id = filled(store)
    change = CartItemChange(cart_id=cart_id, sku="MUG-002", quantity=quantity)

    with pytest.raises(error):
        carts.change_quantity(uow(store), change, CART_POLICY, at())

    assert saved(store, cart_id).items[1].quantity == Quantity(1)


def test_unknown_products_and_items_are_refused(store):
    cart_id = filled(store)

    with pytest.raises(ProductNotFoundError, match="No existe el producto NOP-404"):
        add(store, cart_id, "NOP-404", 1)
    with pytest.raises(InvalidCartError, match="no tiene el producto CAP-004"):
        carts.remove_item(uow(store), cart_id, "CAP-004", CART_POLICY, at())


def test_a_product_missing_from_the_catalog_cannot_be_shown(store):
    cart_id = filled(store)
    del store.products[MUG]

    with pytest.raises(ProductNotFoundError, match="MUG-002"):
        carts.get_cart(uow(store), cart_id, at())


def test_a_missing_or_malformed_cart(store):
    missing = str(CartId.new())
    with pytest.raises(CartNotFoundError, match=f"No existe el carrito {missing}"):
        carts.get_cart(uow(store), missing, at())
    with pytest.raises(CartNotFoundError, match=f"No existe el carrito {missing}"):
        add(store, missing, "TSH-001", 1)
    with pytest.raises(InvalidCartError, match="Identificador de carrito inválido"):
        carts.get_cart(uow(store), "no-es-un-uuid", at())


# Vencido y comprado


def test_an_expired_cart_is_gone(store):
    cart_id = filled(store)
    expired_at = NOW + CART_POLICY.ttl

    with pytest.raises(CartExpiredError, match="venció"):
        carts.get_cart(uow(store), cart_id, at(expired_at))
    with pytest.raises(CartExpiredError):
        add(store, cart_id, "TSH-001", 1, expired_at)
    with pytest.raises(CartExpiredError):
        buy(store, cart_id, moment=expired_at)

    assert (
        carts.get_cart(uow(store), cart_id, at(expired_at - timedelta(seconds=1))).status
        == "ACTIVE"
    )


def test_a_cart_closed_as_expired_is_gone_too(store):
    cart_id = filled(store)
    saved(store, cart_id).expire(NOW + CART_POLICY.ttl)

    with pytest.raises(CartExpiredError):
        carts.get_cart(uow(store), cart_id, at())


# Compra


def test_checkout_creates_the_order_reserves_and_closes_the_cart(store):
    cart_id = filled(store)

    order = buy(store, cart_id)

    assert order.status == "PENDING_PAYMENT"
    assert [(line.sku, line.quantity, line.unit_price) for line in order.lines] == [
        ("TSH-001", 2, "9990"),
        ("MUG-002", 1, "4990"),
    ]
    assert stock(store) == {"TSH-001": (5, 2), "MUG-002": (2, 1)}
    cart = saved(store, cart_id)
    assert (cart.status, cart.order_id) == (CartStatus.CHECKED_OUT, OrderId.parse(order.order_id))
    assert [row["event_type"] for row in store.outbox] == [
        "StockReserved",
        "StockReserved",
        "OrderCreated",
    ]
    record = store.idempotency_keys["compra-1"]
    assert (record.order_id, record.response_body) == (order.order_id, order.to_json())


def test_a_checked_out_cart_shows_its_order_and_cannot_change(store):
    cart_id = filled(store)
    order = buy(store, cart_id)

    view = carts.get_cart(uow(store), cart_id, at(NOW + timedelta(days=1)))

    assert (view.status, view.order_id) == ("CHECKED_OUT", order.order_id)
    with pytest.raises(InvalidCartStateError, match="CHECKED_OUT"):
        add(store, cart_id, "TSH-001", 1)
    with pytest.raises(InvalidCartStateError, match="CHECKED_OUT"):
        buy(store, cart_id, key="compra-2")
    assert len(store.orders) == 1


def test_a_checked_out_cart_does_not_warn_about_later_price_changes(store):
    cart_id = filled(store)
    buy(store, cart_id)
    reprice(store, TSHIRT, "10990")

    view = carts.get_cart(uow(store), cart_id, at())

    assert view.price_changes is False
    assert [item.price_change for item in view.items] == [None, None]
    assert (view.items[0].unit_price, view.items[0].current_price) == ("9990", "10990")


def test_a_changed_price_blocks_the_checkout_without_side_effects(store):
    cart_id = filled(store)
    reprice(store, TSHIRT, "10990")

    with pytest.raises(CartPriceChangedError) as raised:
        buy(store, cart_id)

    (change,) = raised.value.changes
    assert (change.sku, change.seen, change.current) == (TSHIRT, clp("9990"), clp("10990"))
    assert (store.orders, store.idempotency_keys, store.outbox) == ({}, {}, [])
    assert stock(store) == {"TSH-001": (5, 0), "MUG-002": (2, 0)}
    assert saved(store, cart_id).status is CartStatus.ACTIVE

    accept(store, cart_id, "10990")
    order = buy(store, cart_id)
    assert order.total == "26970"


def test_without_stock_nothing_is_reserved(store):
    cart_id = new_cart(store)
    add(store, cart_id, "MUG-002", 3)

    with pytest.raises(InsufficientStockError):
        buy(store, cart_id)

    assert (store.orders, stock(store)["MUG-002"]) == ({}, (2, 0))
    assert saved(store, cart_id).status is CartStatus.ACTIVE


def test_an_empty_cart_cannot_be_bought(store):
    with pytest.raises(InvalidCartError, match="está vacío"):
        buy(store, new_cart(store))


def test_repeating_the_checkout_with_the_same_key_returns_the_same_order(store):
    cart_id = filled(store)
    first = buy(store, cart_id)
    store.products.clear()  # si volviera a bloquear productos, no los encontraría

    assert buy(store, cart_id) == first
    assert len(store.orders) == 1


def test_the_same_key_for_another_cart_is_refused(store):
    buy(store, filled(store))

    with pytest.raises(IdempotencyKeyReusedError, match="compra-1 ya se usó con otros datos"):
        buy(store, filled(store))


def test_checkout_requires_a_valid_key(store):
    with pytest.raises(InvalidIdempotencyKeyError, match="es obligatoria"):
        buy(store, filled(store), key="")


def test_if_another_checkout_saved_the_key_first_its_order_is_returned(store, monkeypatch):
    other = InMemoryStore(products=copy.deepcopy(store.products))
    cart_id = filled(other)
    store.carts.update(copy.deepcopy(other.carts))
    winner = buy(other, cart_id)
    store.orders.update(copy.deepcopy(other.orders))  # la orden que confirmó la otra petición
    racing = stored_meanwhile(store, other.idempotency_keys["compra-1"])
    monkeypatch.setattr(fakes, "InMemoryIdempotencyKeyRepository", racing)

    again = buy(store, cart_id)
    assert (again, again.replayed) == (winner, True)
    assert list(store.orders) == list(other.orders)  # no creó otra
    assert stock(store)["TSH-001"] == (5, 0)


def test_another_duplicate_is_not_hidden(store, monkeypatch):
    cart_id = filled(store)
    unit = uow(store)

    def failing_commit() -> None:
        raise DuplicateAggregateError("La orden ya existe")

    monkeypatch.setattr(unit, "commit", failing_commit)
    command = CheckoutCart(cart_id=cart_id, idempotency_key="compra-1")
    with pytest.raises(DuplicateAggregateError, match="La orden ya existe"):
        carts.checkout_cart(unit, command, ORDER_POLICY, at())


def test_the_order_is_pending_payment(store):
    order = buy(store, filled(store))
    assert store.orders[OrderId.parse(order.order_id)].status is OrderStatus.PENDING_PAYMENT


def test_the_default_clock_is_used(store):
    cart_id = carts.create_cart(uow(store), CART_POLICY).cart_id
    change = CartItemChange(cart_id=cart_id, sku="TSH-001", quantity=1)
    carts.add_item(uow(store), change, CART_POLICY)
    carts.change_quantity(uow(store), change, CART_POLICY)
    accepted = AcceptPrice(cart_id=cart_id, sku="TSH-001", price="9990")
    carts.accept_price(uow(store), accepted, CART_POLICY)
    assert carts.get_cart(uow(store), cart_id).items[0].quantity == 1
    order = carts.checkout_cart(
        uow(store), CheckoutCart(cart_id=cart_id, idempotency_key="k"), ORDER_POLICY
    )
    assert order.status == "PENDING_PAYMENT"
    other = carts.create_cart(uow(store), CART_POLICY).cart_id
    carts.add_item(
        uow(store), CartItemChange(cart_id=other, sku="MUG-002", quantity=1), CART_POLICY
    )
    assert carts.remove_item(uow(store), other, "MUG-002", CART_POLICY).items == ()


def test_each_use_case_is_logged(store, json_logs):
    buy(store, filled(store))

    names = [line["use_case"] for line in json_logs() if line["message"] == "use_case.succeeded"]
    assert names == ["create_cart", "add_cart_item", "add_cart_item", "checkout_cart"]
