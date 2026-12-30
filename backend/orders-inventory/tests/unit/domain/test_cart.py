from datetime import datetime, timedelta, timezone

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
    CurrencyMismatchError,
    InvalidCartError,
    InvalidCartStateError,
)
from orders_inventory.domain.order import Order, OrderId, OrderLine
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import (
    CART_ID,
    MUG,
    NOW,
    ORDER_ID,
    TICK,
    TSHIRT,
    new_order,
    raises_exactly,
    usd,
)

POLICY = CartPolicy()
EXPIRES_AT = NOW + timedelta(hours=2)
LATER = NOW + timedelta(minutes=30)
SANTIAGO = timezone(timedelta(hours=-3))


def item(sku: Sku = TSHIRT, quantity: int = 1, price: str = "19.99") -> CartItem:
    return CartItem(sku, Quantity(quantity), usd(price))


def new_cart() -> Cart:
    return Cart.create(CART_ID, NOW, POLICY)


def cart_with(*items: CartItem) -> Cart:
    return Cart(CART_ID, items or (item(),), expires_at=EXPIRES_AT)


def order_for(cart: Cart, order_id: OrderId = ORDER_ID) -> Order:
    """Orden con exactamente los ítems, cantidades y precios del carrito."""
    lines = [OrderLine(i.sku, i.quantity, i.unit_price) for i in cart.items]
    return new_order(*lines, order_id=order_id)


def checked_out_cart() -> Cart:
    cart = cart_with()
    cart.check_out(order_for(cart), NOW)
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

    def test_an_instant_in_another_time_zone_is_the_same_moment(self) -> None:
        cart = Cart.create(CART_ID, NOW.astimezone(SANTIAGO), POLICY)
        assert cart.expires_at == EXPIRES_AT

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
            InvalidCartError, f"El carrito {CART_ID} debe usar una sola moneda: ['CLP', 'USD']"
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

    def test_compares_instants_across_time_zones(self) -> None:
        cart = cart_with()
        assert cart.is_expired(EXPIRES_AT.astimezone(SANTIAGO))
        assert not cart.is_expired((EXPIRES_AT - TICK).astimezone(SANTIAGO))

    def test_is_expired_requires_an_aware_instant(self) -> None:
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T15:00:00"
        ):
            cart_with().is_expired(datetime(2026, 12, 8, 15, 0))


class TestAddItem:
    def test_a_cart_takes_as_many_products_as_an_order(self) -> None:
        cart = cart_with(*(item(Sku(f"SKU-{n}")) for n in range(149)))
        cart.add_item(Sku("SKU-149"), Quantity(1), usd("19.99"), LATER, POLICY)
        assert len(cart.items) == 150
        with raises_exactly(InvalidCartError, "El carrito admite hasta 150 productos distintos"):
            cart.add_item(Sku("SKU-150"), Quantity(1), usd("19.99"), LATER, POLICY)
        assert len(cart.items) == 150

    def test_a_full_cart_still_takes_more_units_of_its_products(self) -> None:
        cart = cart_with(*(item(Sku(f"SKU-{n}")) for n in range(150)))
        cart.add_item(Sku("SKU-0"), Quantity(2), usd("19.99"), LATER, POLICY)
        assert (len(cart.items), cart.items[0].quantity) == (150, Quantity(3))

    def test_adds_a_new_product_with_the_price_the_customer_saw(self) -> None:
        cart = new_cart()
        cart.add_item(TSHIRT, Quantity(2), usd("19.99"), LATER, POLICY)
        assert cart.items == (item(quantity=2),)

    def test_adding_a_product_already_in_the_cart_adds_units_and_keeps_the_seen_price(
        self,
    ) -> None:
        cart = cart_with(item(quantity=2, price="19.99"))
        cart.add_item(TSHIRT, Quantity(3), usd("18"), LATER, POLICY)
        assert cart.items == (item(quantity=5, price="19.99"),)
        assert cart.price_changes({TSHIRT: usd("18")}) == (
            PriceChange(TSHIRT, seen=usd("19.99"), current=usd("18")),
        )

    def test_renews_the_expiry_from_now(self) -> None:
        cart = new_cart()
        cart.add_item(TSHIRT, Quantity(1), usd("19.99"), LATER, CartPolicy(timedelta(hours=1)))
        assert cart.expires_at == LATER + timedelta(hours=1)

    def test_rejects_zero_units(self) -> None:
        cart = new_cart()
        with raises_exactly(InvalidCartError, "Se debe agregar al menos una unidad de TSH-001"):
            cart.add_item(TSHIRT, Quantity(0), usd("19.99"), LATER, POLICY)
        assert cart.items == ()
        assert cart.expires_at == EXPIRES_AT

    def test_zero_units_of_a_product_in_the_cart_do_not_change_its_price(self) -> None:
        cart = cart_with(item(quantity=2, price="19.99"))
        with raises_exactly(InvalidCartError, "Se debe agregar al menos una unidad de TSH-001"):
            cart.add_item(TSHIRT, Quantity(0), usd("10"), LATER, POLICY)
        assert cart.items == (item(quantity=2, price="19.99"),)
        assert cart.expires_at == EXPIRES_AT

    def test_adding_more_units_cannot_change_the_currency(self) -> None:
        cart = cart_with(item(TSHIRT))
        with raises_exactly(
            CurrencyMismatchError,
            "El producto TSH-001 está en el carrito en USD: no puede pasar a CLP",
        ):
            cart.add_item(TSHIRT, Quantity(1), Money.of("20000", "CLP"), LATER, POLICY)
        assert cart.items == (item(TSHIRT),)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_a_second_currency(self) -> None:
        cart = cart_with(item(TSHIRT))
        with raises_exactly(
            InvalidCartError, f"El carrito {CART_ID} debe usar una sola moneda: ['CLP', 'USD']"
        ):
            cart.add_item(MUG, Quantity(1), Money.of("5000", "CLP"), LATER, POLICY)
        assert cart.items == (item(TSHIRT),)
        assert cart.expires_at == EXPIRES_AT

    def test_accepts_one_microsecond_before_expiry(self) -> None:
        cart = cart_with()
        cart.add_item(MUG, Quantity(1), usd("7.50"), EXPIRES_AT - TICK, POLICY)
        assert cart.items == (item(), item(MUG, price="7.50"))
        assert cart.expires_at == EXPIRES_AT - TICK + POLICY.ttl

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
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.change_quantity(TSHIRT, Quantity(2), EXPIRES_AT, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT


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
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.remove_item(TSHIRT, EXPIRES_AT, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT


class TestAcceptPrice:
    def test_takes_the_new_price_and_keeps_the_quantity(self) -> None:
        cart = cart_with(item(quantity=3, price="19.99"))
        cart.accept_price(TSHIRT, usd("21"), usd("21"), LATER, POLICY)
        assert cart.items == (item(quantity=3, price="21"),)
        assert cart.expires_at == LATER + POLICY.ttl

    @pytest.mark.parametrize("others", [(), (item(MUG, price="7.50"),)], ids=["solo", "con_otros"])
    def test_rejects_another_currency(self, others: tuple[CartItem, ...]) -> None:
        cart = cart_with(item(TSHIRT), *others)
        clp = Money.of("20000", "CLP")
        with raises_exactly(
            CurrencyMismatchError,
            "El producto TSH-001 está en el carrito en USD: no puede pasar a CLP",
        ):
            cart.accept_price(TSHIRT, clp, clp, LATER, POLICY)
        assert cart.items == (item(TSHIRT), *others)
        assert cart.expires_at == EXPIRES_AT

    def test_rejects_a_product_not_in_the_cart(self) -> None:
        with raises_exactly(InvalidCartError, f"El carrito {CART_ID} no tiene el producto MUG-002"):
            cart_with().accept_price(MUG, usd("1"), usd("1"), LATER, POLICY)

    def test_rejects_an_expired_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.accept_price(TSHIRT, usd("1"), usd("1"), EXPIRES_AT, POLICY)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT

    @pytest.mark.parametrize("current", ["50", "11", "10"], ids=["arriba", "abajo", "anterior"])
    def test_rejects_a_price_that_is_no_longer_the_current_one(self, current: str) -> None:
        """También si el catálogo volvió al precio que ya tenía el carrito (10)."""
        cart = cart_with(item(quantity=3, price="10"))
        with raises_exactly(
            CartPriceChangedError,
            f"Cambió el precio en el carrito {CART_ID}: TSH-001 de 12.00 USD a {current}.00 USD",
        ) as raised:
            cart.accept_price(TSHIRT, usd("12"), usd(current), LATER, POLICY)
        assert raised.value.changes == (PriceChange(TSHIRT, usd("12"), usd(current)),)
        assert cart.items == (item(quantity=3, price="10"),)
        assert cart.expires_at == EXPIRES_AT


class TestPriceChanges:
    def test_lists_only_the_items_whose_price_changed_in_cart_order(self) -> None:
        cart = cart_with(item(TSHIRT, price="19.99"), item(MUG, price="7.50"))
        changes = cart.price_changes({MUG: usd("6"), TSHIRT: usd("21")})
        assert changes == (
            PriceChange(TSHIRT, seen=usd("19.99"), current=usd("21")),
            PriceChange(MUG, seen=usd("7.50"), current=usd("6")),
        )

    def test_no_changes_when_every_price_matches(self) -> None:
        assert cart_with().price_changes({TSHIRT: usd("19.99")}) == ()


class TestCheckOut:
    def test_marks_the_cart_as_bought_by_the_order(self) -> None:
        cart = cart_with()
        cart.check_out(order_for(cart), LATER)
        assert cart.status is CartStatus.CHECKED_OUT
        assert cart.order_id == ORDER_ID

    def test_does_not_renew_the_expiry(self) -> None:
        cart = cart_with()
        cart.check_out(order_for(cart), LATER)
        assert cart.expires_at == EXPIRES_AT

    def test_accepts_one_microsecond_before_expiry(self) -> None:
        cart = cart_with()
        cart.check_out(order_for(cart), EXPIRES_AT - TICK)
        assert cart.status is CartStatus.CHECKED_OUT

    def test_rejects_an_expired_cart(self) -> None:
        cart = cart_with()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            cart.check_out(order_for(cart), EXPIRES_AT)
        assert cart.status is CartStatus.ACTIVE
        assert cart.order_id is None

    def test_rejects_an_empty_cart(self) -> None:
        cart = new_cart()
        with raises_exactly(
            InvalidCartError, f"El carrito {CART_ID} está vacío: no se puede comprar"
        ):
            cart.check_out(new_order(), LATER)
        assert cart.status is CartStatus.ACTIVE

    @pytest.mark.parametrize(
        "lines",
        [
            pytest.param([OrderLine(TSHIRT, Quantity(1), usd("21"))], id="otro precio"),
            pytest.param([OrderLine(TSHIRT, Quantity(2), usd("19.99"))], id="otra cantidad"),
            pytest.param([OrderLine(MUG, Quantity(1), usd("19.99"))], id="otro producto"),
            pytest.param(
                [
                    OrderLine(TSHIRT, Quantity(1), usd("19.99")),
                    OrderLine(MUG, Quantity(1), usd("1")),
                ],
                id="un producto de más",
            ),
        ],
    )
    def test_rejects_an_order_that_does_not_match_the_cart(self, lines: list[OrderLine]) -> None:
        cart = cart_with()
        with raises_exactly(
            InvalidCartError,
            f"La orden {ORDER_ID} no coincide con los ítems y precios del carrito {CART_ID}",
        ):
            cart.check_out(new_order(*lines), LATER)
        assert cart.status is CartStatus.ACTIVE
        assert cart.order_id is None

    def test_a_cart_cannot_be_bought_twice(self) -> None:
        cart = checked_out_cart()
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está CHECKED_OUT: no se puede comprar"
        ):
            cart.check_out(order_for(cart, OrderId.new()), LATER)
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


ACTIONS = [
    (lambda c, t: c.add_item(MUG, Quantity(1), usd("1"), t, POLICY), "agregar productos"),
    (lambda c, t: c.change_quantity(TSHIRT, Quantity(2), t, POLICY), "cambiar cantidades"),
    (lambda c, t: c.remove_item(TSHIRT, t, POLICY), "quitar productos"),
    (lambda c, t: c.accept_price(TSHIRT, usd("1"), usd("1"), t, POLICY), "aceptar precios"),
    (lambda c, t: c.check_out(order_for(c, OrderId.new()), t), "comprar"),
]


class TestClosedCarts:
    """Un carrito comprado o vencido no acepta cambios, aunque su plazo siga vigente."""

    @pytest.mark.parametrize(("action", "label"), ACTIONS)
    def test_a_bought_cart_rejects_every_change(self, action, label):
        cart = checked_out_cart()
        with raises_exactly(
            InvalidCartStateError, f"El carrito {CART_ID} está CHECKED_OUT: no se puede {label}"
        ):
            action(cart, LATER)
        assert cart.items == (item(),)
        assert cart.expires_at == EXPIRES_AT
        assert cart.order_id == ORDER_ID

    @pytest.mark.parametrize(("action", "label"), ACTIONS)
    def test_an_expired_cart_answers_expired_even_before_its_deadline(self, action, label):
        cart = expired_cart()
        with raises_exactly(
            CartExpiredError, f"El carrito {CART_ID} venció el {EXPIRES_AT.isoformat()}"
        ):
            action(cart, LATER)
        assert cart.status is CartStatus.EXPIRED
        assert cart.items == (item(),)

    @pytest.mark.parametrize("make", [checked_out_cart, expired_cart])
    @pytest.mark.parametrize(("action", "label"), ACTIONS)
    def test_requires_an_aware_instant_before_checking_the_state(self, make, action, label):
        with raises_exactly(
            InvalidCartError, "El instante debe tener zona horaria: 2026-12-08T15:30:00"
        ):
            action(make(), datetime(2026, 12, 8, 15, 30))


class TestPriceChangedError:
    def test_lists_every_change_and_keeps_them(self) -> None:
        changes = (
            PriceChange(TSHIRT, seen=usd("19.99"), current=usd("21")),
            PriceChange(MUG, seen=usd("7.50"), current=usd("6")),
        )
        error = CartPriceChangedError(str(CART_ID), changes)
        assert error.cart_id == str(CART_ID)
        assert error.changes == changes
        assert str(error) == (
            f"Cambió el precio en el carrito {CART_ID}: "
            "TSH-001 de 19.99 USD a 21.00 USD; MUG-002 de 7.50 USD a 6.00 USD"
        )


class TestIdentity:
    def test_carts_with_the_same_id_are_equal_and_hash_by_the_id(self) -> None:
        assert cart_with() == new_cart()
        assert hash(cart_with()) == hash(new_cart()) == hash(CART_ID)

    def test_carts_with_different_ids_are_not_equal(self) -> None:
        assert cart_with() != Cart.create(CartId.new(), NOW, POLICY)

    def test_is_not_equal_to_other_types(self) -> None:
        assert cart_with() != str(CART_ID)

    def test_repr_shows_id_status_and_item_count(self) -> None:
        assert repr(cart_with()) == f"Cart(id={CART_ID}, status=ACTIVE, items=1)"


class TestMaximumItems:
    def test_the_platform_limit_is_the_default_maximum(self):
        assert CartPolicy().max_items == 150

    @pytest.mark.parametrize("maximum", [1, 150])
    def test_the_maximum_may_be_any_number_up_to_the_platform_limit(self, maximum):
        assert CartPolicy(max_items=maximum).max_items == maximum

    @pytest.mark.parametrize("maximum", [0, 151])
    def test_the_maximum_cannot_exceed_the_platform_limit(self, maximum):
        with raises_exactly(
            InvalidCartError, f"El máximo de productos debe estar entre 1 y 150: {maximum}"
        ):
            CartPolicy(max_items=maximum)

    def test_a_cart_respects_the_maximum_of_its_store(self):
        policy = CartPolicy(max_items=2)
        cart = cart_with(item(Sku("SKU-0")))
        cart.add_item(Sku("SKU-1"), Quantity(1), usd("19.99"), LATER, policy)
        with raises_exactly(InvalidCartError, "El carrito admite hasta 2 productos distintos"):
            cart.add_item(Sku("SKU-2"), Quantity(1), usd("19.99"), LATER, policy)
        assert len(cart.items) == 2

    def test_a_cart_over_a_lowered_maximum_can_be_reduced_but_not_extended(self):
        policy = CartPolicy(max_items=1)
        cart = cart_with(*(item(Sku(f"SKU-{n}")) for n in range(3)))
        cart.change_quantity(Sku("SKU-0"), Quantity(5), LATER, policy)
        cart.remove_item(Sku("SKU-2"), LATER, policy)
        with raises_exactly(InvalidCartError, "El carrito admite hasta 1 productos distintos"):
            cart.add_item(Sku("SKU-3"), Quantity(1), usd("19.99"), LATER, policy)
        assert len(cart.items) == 2
