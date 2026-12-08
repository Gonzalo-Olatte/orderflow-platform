from datetime import datetime, timedelta

import pytest

from orders_inventory.domain.cart import (
    Cart,
    CartId,
    CartItem,
    CartPolicy,
    CartStatus,
    PriceChange,
)
from orders_inventory.domain.errors import (
    CartExpiredError,
    CartPriceChangedError,
    InvalidCartError,
    InvalidCartStateError,
)
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import NOW, ORDER_ID, raises_exactly

CART_ID = CartId.parse("87654321-4321-8765-4321-876543218765")
POLICY = CartPolicy()
EXPIRES_AT = NOW + timedelta(hours=2)
LATER = NOW + timedelta(minutes=30)
TSHIRT = Sku("TSH-001")
MUG = Sku("MUG-002")
TICK = timedelta(microseconds=1)


def usd(amount: str) -> Money:
    return Money.of(amount, "USD")


def item(sku: Sku = TSHIRT, quantity: int = 1, price: str = "19.99") -> CartItem:
    return CartItem(sku, Quantity(quantity), usd(price))


def new_cart() -> Cart:
    return Cart.create(CART_ID, NOW, POLICY)


def cart_with(*items: CartItem) -> Cart:
    return Cart(CART_ID, items or (item(),), expires_at=EXPIRES_AT)


def checked_out_cart() -> Cart:
    cart = cart_with()
    cart.check_out(ORDER_ID, NOW)
    return cart


def expired_cart() -> Cart:
    cart = cart_with()
    cart.expire(EXPIRES_AT)
    return cart


class TestCartId:
    def test_new_generates_distinct_ids(self) -> None:
        assert CartId.new() != CartId.new()

    def test_parse_and_str_round_trip(self) -> None:
        assert str(CART_ID) == "87654321-4321-8765-4321-876543218765"

    def test_parse_rejects_text_that_is_not_a_uuid(self) -> None:
        with raises_exactly(InvalidCartError, "Identificador de carrito inválido: 'abc'"):
            CartId.parse("abc")


class TestCartPolicy:
    def test_defaults_to_two_hours(self) -> None:
        assert CartPolicy().ttl == timedelta(hours=2)

    def test_accepts_the_smallest_positive_duration(self) -> None:
        assert CartPolicy(TICK).ttl == TICK

    @pytest.mark.parametrize("ttl", [timedelta(0), -TICK])
    def test_rejects_durations_that_are_not_positive(self, ttl: timedelta) -> None:
        with raises_exactly(
            InvalidCartError, f"La duración del carrito debe ser positiva: {ttl!r}"
        ):
            CartPolicy(ttl)

    def test_rejects_values_that_are_not_timedelta(self) -> None:
        with raises_exactly(InvalidCartError, "La duración del carrito debe ser positiva: 7200"):
            CartPolicy(7200)  # type: ignore[arg-type]


class TestCartItem:
    def test_subtotal_is_price_times_quantity(self) -> None:
        assert item(quantity=3, price="2.50").subtotal == usd("7.50")

    def test_rejects_zero_units(self) -> None:
        with raises_exactly(InvalidCartError, "El ítem TSH-001 debe tener al menos una unidad"):
            item(quantity=0)


class TestPriceChange:
    def test_describes_the_seen_and_current_price(self) -> None:
        change = PriceChange(TSHIRT, seen=usd("19.99"), current=usd("21"))
        assert str(change) == "TSH-001 de 19.99 USD a 21.00 USD"


class TestCreate:
    def test_opens_an_empty_active_cart_that_lasts_the_policy_ttl(self) -> None:
        cart = Cart.create(CART_ID, NOW, CartPolicy(timedelta(minutes=45)))
        assert cart.id == CART_ID
        assert cart.status is CartStatus.ACTIVE
        assert cart.items == ()
        assert cart.expires_at == NOW + timedelta(minutes=45)
        assert cart.order_id is None
        assert cart.currency is None
        assert cart.total is None

    def test_records_no_events(self) -> None:
        assert new_cart().pull_events() == []

    def test_requires_an_aware_instant(self) -> None:
        naive = datetime(2026, 12, 8, 15, 0)
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T15:00:00"
        ):
            Cart.create(CART_ID, naive, POLICY)


class TestRehydrate:
    def test_keeps_items_in_insertion_order(self) -> None:
        cart = cart_with(item(MUG, price="7.50"), item(TSHIRT))
        assert [i.sku for i in cart.items] == [MUG, TSHIRT]

    def test_rejects_a_repeated_sku(self) -> None:
        with raises_exactly(
            InvalidCartError, "Cada SKU puede aparecer en un solo ítem del carrito"
        ):
            cart_with(item(TSHIRT), item(TSHIRT, quantity=2))

    def test_rejects_mixed_currencies(self) -> None:
        clp = CartItem(MUG, Quantity(1), Money.of("5000", "CLP"))
        with raises_exactly(
            InvalidCartError, "Todos los ítems deben usar la misma moneda: ['CLP', 'USD']"
        ):
            cart_with(item(TSHIRT), clp)

    def test_requires_an_aware_expiry(self) -> None:
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T17:00:00"
        ):
            Cart(CART_ID, expires_at=datetime(2026, 12, 8, 17, 0))

    def test_a_checked_out_cart_keeps_its_order(self) -> None:
        cart = Cart(
            CART_ID,
            (item(),),
            expires_at=EXPIRES_AT,
            status=CartStatus.CHECKED_OUT,
            order_id=ORDER_ID,
        )
        assert cart.status is CartStatus.CHECKED_OUT
        assert cart.order_id == ORDER_ID

    def test_a_checked_out_cart_requires_its_order(self) -> None:
        with raises_exactly(
            InvalidCartError,
            f"El carrito {CART_ID} en estado CHECKED_OUT: solo un carrito comprado "
            "tiene order_id, y siempre lo tiene",
        ):
            Cart(CART_ID, (item(),), expires_at=EXPIRES_AT, status=CartStatus.CHECKED_OUT)

    @pytest.mark.parametrize("status", [CartStatus.ACTIVE, CartStatus.EXPIRED])
    def test_only_a_checked_out_cart_has_an_order(self, status: CartStatus) -> None:
        with raises_exactly(
            InvalidCartError,
            f"El carrito {CART_ID} en estado {status}: solo un carrito comprado "
            "tiene order_id, y siempre lo tiene",
        ):
            Cart(CART_ID, (item(),), expires_at=EXPIRES_AT, status=status, order_id=ORDER_ID)

    def test_does_not_record_events(self) -> None:
        assert cart_with().pull_events() == []


class TestTotals:
    def test_total_adds_subtotals_with_the_seen_prices(self) -> None:
        cart = cart_with(item(TSHIRT, quantity=2, price="19.99"), item(MUG, price="7.50"))
        assert cart.currency == "USD"
        assert cart.total == usd("47.48")


class TestExpiry:
    def test_is_not_expired_one_microsecond_before_expires_at(self) -> None:
        assert not cart_with().is_expired(EXPIRES_AT - TICK)

    def test_is_expired_at_expires_at(self) -> None:
        assert cart_with().is_expired(EXPIRES_AT)

    def test_is_expired_requires_an_aware_instant(self) -> None:
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T15:00:00"
        ):
            cart_with().is_expired(datetime(2026, 12, 8, 15, 0))


class TestAddItem:
    def test_adds_a_new_product_with_the_price_the_customer_saw(self) -> None:
        cart = new_cart()
        cart.add_item(TSHIRT, Quantity(2), usd("19.99"), LATER, POLICY)
        assert cart.items == (item(quantity=2),)

    def test_adding_a_product_already_in_the_cart_adds_units_and_takes_the_new_price(
        self,
    ) -> None:
        cart = cart_with(item(quantity=2, price="19.99"))
        cart.add_item(TSHIRT, Quantity(3), usd("18"), LATER, POLICY)
        assert cart.items == (item(quantity=5, price="18"),)

    def test_renews_the_expiry_from_now(self) -> None:
        cart = new_cart()
        cart.add_item(TSHIRT, Quantity(1), usd("19.99"), LATER, CartPolicy(timedelta(hours=1)))
        assert cart.expires_at == LATER + timedelta(hours=1)

    def test_rejects_zero_units(self) -> None:
        cart = new_cart()
        with raises_exactly(InvalidCartError, "El ítem TSH-001 debe tener al menos una unidad"):
            cart.add_item(TSHIRT, Quantity(0), usd("19.99"), LATER, POLICY)
        assert cart.items == ()
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_a_second_currency(self) -> None:
        cart = cart_with(item(TSHIRT))
        with raises_exactly(
            InvalidCartError, f"El carrito {CART_ID} usa USD: no se puede agregar MUG-002 en CLP"
        ):
            cart.add_item(MUG, Quantity(1), Money.of("5000", "CLP"), LATER, POLICY)
        assert cart.items == (item(TSHIRT),)
        assert cart.expires_at == EXPIRES_AT

    def test_accepts_one_microsecond_before_expiry(self) -> None:
        cart = cart_with()
        cart.add_item(MUG, Quantity(1), usd("7.50"), EXPIRES_AT - TICK, POLICY)
        assert len(cart.items) == 2

    def test_rejects_an_expired_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.add_item(MUG, Quantity(1), usd("7.50"), EXPIRES_AT, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT

    def test_requires_an_aware_instant(self) -> None:
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T15:00:00"
        ):
            new_cart().add_item(TSHIRT, Quantity(1), usd("1"), datetime(2026, 12, 8, 15, 0), POLICY)


class TestChangeQuantity:
    def test_sets_the_quantity_and_keeps_the_seen_price(self) -> None:
        cart = cart_with(item(quantity=2, price="19.99"))
        cart.change_quantity(TSHIRT, Quantity(5), LATER, POLICY)
        assert cart.items == (item(quantity=5, price="19.99"),)
        assert cart.expires_at == LATER + POLICY.ttl

    def test_rejects_zero_units(self) -> None:
        cart = cart_with(item(quantity=2))
        with raises_exactly(InvalidCartError, "El ítem TSH-001 debe tener al menos una unidad"):
            cart.change_quantity(TSHIRT, Quantity(0), LATER, POLICY)
        assert cart.items == (item(quantity=2),)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_a_product_not_in_the_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(InvalidCartError, f"El carrito {CART_ID} no tiene el producto MUG-002"):
            cart.change_quantity(MUG, Quantity(1), LATER, POLICY)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_an_expired_cart(self) -> None:
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart_with().change_quantity(TSHIRT, Quantity(2), EXPIRES_AT, POLICY)


class TestRemoveItem:
    def test_removes_the_product_and_renews_the_expiry(self) -> None:
        cart = cart_with(item(TSHIRT), item(MUG, price="7.50"))
        cart.remove_item(TSHIRT, LATER, POLICY)
        assert cart.items == (item(MUG, price="7.50"),)
        assert cart.expires_at == LATER + POLICY.ttl

    def test_removing_the_last_product_leaves_an_empty_cart(self) -> None:
        cart = cart_with()
        cart.remove_item(TSHIRT, LATER, POLICY)
        assert cart.items == ()
        assert cart.total is None

    def test_rejects_a_product_not_in_the_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(InvalidCartError, f"El carrito {CART_ID} no tiene el producto MUG-002"):
            cart.remove_item(MUG, LATER, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_an_expired_cart(self) -> None:
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart_with().remove_item(TSHIRT, EXPIRES_AT, POLICY)


class TestAcceptPrice:
    def test_takes_the_new_price_and_keeps_the_quantity(self) -> None:
        cart = cart_with(item(quantity=3, price="19.99"))
        cart.accept_price(TSHIRT, usd("21"), LATER, POLICY)
        assert cart.items == (item(quantity=3, price="21"),)
        assert cart.expires_at == LATER + POLICY.ttl

    def test_rejects_a_price_in_another_currency(self) -> None:
        cart = cart_with()
        with raises_exactly(
            InvalidCartError, "El precio de TSH-001 debe seguir en USD: se recibió CLP"
        ):
            cart.accept_price(TSHIRT, Money.of("20000", "CLP"), LATER, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_a_product_not_in_the_cart(self) -> None:
        with raises_exactly(InvalidCartError, f"El carrito {CART_ID} no tiene el producto MUG-002"):
            cart_with().accept_price(MUG, usd("1"), LATER, POLICY)

    def test_rejects_an_expired_cart(self) -> None:
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart_with().accept_price(TSHIRT, usd("1"), EXPIRES_AT, POLICY)


class TestCheckOut:
    def test_marks_the_cart_as_bought_by_the_order(self) -> None:
        cart = cart_with()
        cart.check_out(ORDER_ID, LATER)
        assert cart.status is CartStatus.CHECKED_OUT
        assert cart.order_id == ORDER_ID

    def test_does_not_renew_the_expiry(self) -> None:
        cart = cart_with()
        cart.check_out(ORDER_ID, LATER)
        assert cart.expires_at == EXPIRES_AT

    def test_accepts_one_microsecond_before_expiry(self) -> None:
        cart = cart_with()
        cart.check_out(ORDER_ID, EXPIRES_AT - TICK)
        assert cart.status is CartStatus.CHECKED_OUT

    def test_rejects_an_expired_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.check_out(ORDER_ID, EXPIRES_AT)
        assert cart.status is CartStatus.ACTIVE
        assert cart.order_id is None

    def test_rejects_an_empty_cart(self) -> None:
        cart = new_cart()
        with raises_exactly(
            InvalidCartError, f"El carrito {CART_ID} está vacío: no se puede comprar"
        ):
            cart.check_out(ORDER_ID, LATER)
        assert cart.status is CartStatus.ACTIVE

    def test_a_cart_cannot_be_bought_twice(self) -> None:
        cart = checked_out_cart()
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está CHECKED_OUT: no se puede comprar"
        ):
            cart.check_out(OrderId.new(), LATER)
        assert cart.order_id == ORDER_ID

    def test_require_checkout_ready_does_not_change_the_cart(self) -> None:
        cart = cart_with()
        cart.require_checkout_ready(LATER)
        assert cart.status is CartStatus.ACTIVE
        assert cart.expires_at == EXPIRES_AT


class TestExpire:
    def test_closes_an_active_cart_at_expires_at(self) -> None:
        cart = cart_with()
        cart.expire(EXPIRES_AT)
        assert cart.status is CartStatus.EXPIRED

    def test_rejects_a_cart_still_valid_one_microsecond_before(self) -> None:
        cart = cart_with()
        with raises_exactly(
            InvalidCartStateError,
            f"El carrito {CART_ID} sigue vigente hasta {EXPIRES_AT.isoformat()}",
        ):
            cart.expire(EXPIRES_AT - TICK)
        assert cart.status is CartStatus.ACTIVE

    def test_rejects_a_bought_cart(self) -> None:
        cart = checked_out_cart()
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está CHECKED_OUT: no se puede vencer"
        ):
            cart.expire(EXPIRES_AT)
        assert cart.status is CartStatus.CHECKED_OUT

    def test_rejects_an_already_expired_cart(self) -> None:
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está EXPIRED: no se puede vencer"
        ):
            expired_cart().expire(EXPIRES_AT)

    def test_requires_an_aware_instant(self) -> None:
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T17:00:00"
        ):
            checked_out_cart().expire(datetime(2026, 12, 8, 17, 0))


class TestClosedCarts:
    """Un carrito comprado o vencido no acepta cambios, aunque su plazo siga vigente."""

    @pytest.mark.parametrize(
        ("make", "status"),
        [(checked_out_cart, "CHECKED_OUT"), (expired_cart, "EXPIRED")],
    )
    @pytest.mark.parametrize(
        ("action", "label"),
        [
            (lambda c: c.add_item(MUG, Quantity(1), usd("1"), LATER, POLICY), "agregar productos"),
            (lambda c: c.change_quantity(TSHIRT, Quantity(2), LATER, POLICY), "cambiar cantidades"),
            (lambda c: c.remove_item(TSHIRT, LATER, POLICY), "quitar productos"),
            (lambda c: c.accept_price(TSHIRT, usd("1"), LATER, POLICY), "aceptar precios"),
            (lambda c: c.check_out(OrderId.new(), LATER), "comprar"),
        ],
    )
    def test_rejects_every_change(self, make, status, action, label):
        cart = make()
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está {status}: no se puede {label}"
        ):
            action(cart)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT


class TestPriceChangedError:
    def test_lists_every_change_and_keeps_them(self) -> None:
        changes = (
            PriceChange(TSHIRT, seen=usd("19.99"), current=usd("21")),
            PriceChange(MUG, seen=usd("7.50"), current=usd("6")),
        )
        error = CartPriceChangedError(str(CART_ID), changes)
        assert error.changes == changes
        assert str(error) == (
            f"Cambió el precio en el carrito {CART_ID}: "
            "TSH-001 de 19.99 USD a 21.00 USD; MUG-002 de 7.50 USD a 6.00 USD"
        )


class TestIdentity:
    def test_carts_with_the_same_id_are_equal(self) -> None:
        assert cart_with() == new_cart()
        assert hash(cart_with()) == hash(new_cart())

    def test_hash_comes_from_the_id(self) -> None:
        assert hash(cart_with()) == hash(CART_ID)

    def test_carts_with_different_ids_are_not_equal(self) -> None:
        assert cart_with() != Cart.create(CartId.new(), NOW, POLICY)

    def test_is_not_equal_to_other_types(self) -> None:
        assert cart_with() != str(CART_ID)

    def test_repr_shows_id_status_and_item_count(self) -> None:
        assert repr(cart_with()) == f"Cart(id={CART_ID}, status=ACTIVE, items=1)"
