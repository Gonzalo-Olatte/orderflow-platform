import pytest

from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InsufficientStockError,
    InvalidProductError,
    InvalidQuantityError,
    InvalidStockOperationError,
)
from orders_inventory.domain.events import ProductPriceChanged
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.domain.helpers import raises_exactly


def q(value: int) -> Quantity:
    return Quantity(value)


def make_product(on_hand: int = 10, reserved: int = 0) -> Product:
    return Product(
        sku=Sku("TSH-001"),
        name="Camiseta básica",
        price=Money.of("19.99", "USD"),
        stock=Stock(on_hand=q(on_hand), reserved=q(reserved)),
    )


class TestStock:
    def test_empty(self):
        stock = Stock.empty()
        assert stock.on_hand == q(0)
        assert stock.reserved == q(0)
        assert stock.available == q(0)

    def test_available_is_on_hand_minus_reserved(self):
        assert Stock(on_hand=q(10), reserved=q(4)).available == q(6)

    def test_reserved_cannot_exceed_on_hand(self):
        with raises_exactly(
            InvalidStockOperationError, "Lo reservado (2) supera las existencias (1)"
        ):
            Stock(on_hand=q(1), reserved=q(2))

    def test_operations_return_new_instances(self):
        stock = Stock(on_hand=q(5), reserved=q(0))
        stock.reserve(q(2))
        assert stock.reserved == q(0)

    def test_increase(self):
        assert Stock.empty().increase(q(3)).on_hand == q(3)

    def test_decrease(self):
        assert Stock(on_hand=q(5), reserved=q(0)).decrease(q(5)).on_hand == q(0)

    def test_decrease_cannot_touch_reserved_units(self):
        with raises_exactly(
            InsufficientStockError, "No se pueden retirar 3 unidades: disponibles 2"
        ):
            Stock(on_hand=q(5), reserved=q(3)).decrease(q(3))

    def test_reserve_up_to_available(self):
        stock = Stock(on_hand=q(5), reserved=q(2)).reserve(q(3))
        assert stock.reserved == q(5)
        assert stock.available == q(0)

    def test_reserve_more_than_available_fails(self):
        with raises_exactly(
            InsufficientStockError, "No se pueden reservar 4 unidades: disponibles 3"
        ):
            Stock(on_hand=q(5), reserved=q(2)).reserve(q(4))

    def test_release(self):
        assert Stock(on_hand=q(5), reserved=q(3)).release(q(3)).reserved == q(0)

    def test_release_more_than_reserved_fails(self):
        with raises_exactly(
            InvalidStockOperationError, "No se pueden liberar 2 unidades: reservadas 1"
        ):
            Stock(on_hand=q(5), reserved=q(1)).release(q(2))

    def test_consume_takes_reserved_units_out_of_the_warehouse(self):
        assert Stock(on_hand=q(10), reserved=q(4)).consume(q(4)) == Stock(
            on_hand=q(6), reserved=q(0)
        )

    def test_consume_keeps_the_available_units(self):
        stock = Stock(on_hand=q(10), reserved=q(4)).consume(q(1))
        assert (stock.on_hand, stock.reserved, stock.available) == (q(9), q(3), q(6))

    def test_consume_more_than_reserved_fails(self):
        with raises_exactly(
            InvalidStockOperationError, "No se pueden despachar 3 unidades: reservadas 2"
        ):
            Stock(on_hand=q(10), reserved=q(2)).consume(q(3))

    @pytest.mark.parametrize(
        ("operation", "verb"),
        [
            ("increase", "ingresar"),
            ("decrease", "retirar"),
            ("reserve", "reservar"),
            ("release", "liberar"),
            ("consume", "despachar"),
        ],
    )
    def test_zero_quantity_is_rejected(self, operation, verb):
        stock = Stock(on_hand=q(5), reserved=q(1))
        with raises_exactly(InvalidQuantityError, f"La cantidad a {verb} debe ser mayor que cero"):
            getattr(stock, operation)(q(0))


class TestProduct:
    def test_defaults_to_empty_stock(self):
        product = Product(Sku("ABC-1"), "Taza", Money.of("5", "USD"))
        assert product.stock == Stock.empty()
        assert product.available == q(0)

    def test_exposes_its_data(self):
        product = make_product()
        assert product.sku == Sku("TSH-001")
        assert product.name == "Camiseta básica"
        assert product.price == Money.of("19.99", "USD")

    @pytest.mark.parametrize("name", ["", "   "])
    def test_rejects_empty_name(self, name):
        with raises_exactly(InvalidProductError, "El nombre del producto no puede estar vacío"):
            Product(Sku("ABC-1"), name, Money.of("1", "USD"))

    @pytest.mark.parametrize("name", [7, None])
    def test_rejects_non_text_name(self, name):
        with raises_exactly(
            InvalidProductError, f"El nombre del producto debe ser texto: {name!r}"
        ):
            Product(Sku("ABC-1"), name, Money.of("1", "USD"))

    def test_rejects_control_characters_in_the_name(self):
        with raises_exactly(
            InvalidProductError, "El nombre del producto tiene caracteres de control"
        ):
            Product(Sku("ABC-1"), "Taza\x00", Money.of("1", "USD"))

    def test_rejects_name_longer_than_120(self):
        with raises_exactly(InvalidProductError, "El nombre del producto supera 120 caracteres"):
            Product(Sku("ABC-1"), "x" * 121, Money.of("1", "USD"))

    def test_accepts_name_of_120_after_trimming(self):
        product = Product(Sku("ABC-1"), f"  {'x' * 120}  ", Money.of("1", "USD"))
        assert product.name == "x" * 120

    def test_rename_trims_and_validates(self):
        product = make_product()
        product.rename("  Camiseta premium ")
        assert product.name == "Camiseta premium"
        with pytest.raises(InvalidProductError):
            product.rename(" ")

    def test_change_price(self):
        product = make_product()
        product.change_price(Money.of("24.90", "USD"))
        assert product.price == Money.of("24.90", "USD")

    def test_a_new_price_is_recorded_with_the_previous_one(self):
        product = make_product()
        product.change_price(Money.of("24.9", "USD"))
        product.change_price(Money.of("21", "USD"))
        first, second = product.pull_events()
        assert isinstance(first, ProductPriceChanged)
        assert (first.sku, first.old_price, first.old_currency) == ("TSH-001", "19.99", "USD")
        assert (first.new_price, first.new_currency) == ("24.90", "USD")
        assert isinstance(second, ProductPriceChanged)
        assert (second.old_price, second.new_price) == ("24.90", "21.00")

    def test_repeating_the_current_price_records_nothing(self):
        product = make_product()
        product.change_price(Money.of("19.990", "USD"))
        assert product.price == Money.of("19.99", "USD")
        assert product.pull_events() == []

    @pytest.mark.parametrize("amount", ["19990", "19.99"])
    def test_rejects_a_price_in_another_currency(self, amount):
        product = make_product()
        with raises_exactly(
            CurrencyMismatchError, "El producto TSH-001 se vende en USD: no puede pasar a CLP"
        ):
            product.change_price(Money.of(amount, "CLP"))
        assert product.price == Money.of("19.99", "USD")
        assert product.pull_events() == []

    def test_a_new_product_sells_in_the_currency_of_its_tenant(self):
        price = Money.of("9990", "CLP")
        product = Product.create(Tenant("CLP"), Sku("ABC-1"), " Taza ", price)
        assert (product.sku, product.name, product.price) == (Sku("ABC-1"), "Taza", price)
        assert product.stock == Stock.empty()
        assert product.pull_events() == []

    def test_a_new_product_cannot_use_another_currency(self):
        with raises_exactly(
            CurrencyMismatchError, "La tienda vende solo en CLP: no admite precios en USD"
        ):
            Product.create(Tenant("CLP"), Sku("ABC-1"), "Taza", Money.of("1", "USD"))

    def test_stock_lifecycle(self):
        product = make_product(on_hand=10)
        product.reserve(q(4), OrderId.new())
        product.release(q(1), OrderId.new())
        product.decrease_stock(q(2))
        product.increase_stock(q(5))
        product.consume_reservation(q(2), OrderId.new())
        assert product.stock == Stock(on_hand=q(11), reserved=q(1))
        assert product.available == q(10)

    def test_never_oversells(self):
        product = make_product(on_hand=3)
        product.reserve(q(3), OrderId.new())
        with pytest.raises(InsufficientStockError):
            product.reserve(q(1), OrderId.new())
        assert product.available == q(0)

    def test_failed_operation_keeps_previous_state(self):
        product = make_product(on_hand=2, reserved=1)
        with pytest.raises(InsufficientStockError):
            product.decrease_stock(q(2))
        assert product.stock == Stock(on_hand=q(2), reserved=q(1))

    def test_identity_is_the_sku(self):
        a = make_product(on_hand=1)
        b = make_product(on_hand=99)
        assert a == b
        assert hash(a) == hash(b)
        assert hash(a) != hash(Product(Sku("OTHER-1"), "Otro", Money.of("1", "USD")))
        assert a != Product(Sku("OTHER-1"), "Otro", Money.of("1", "USD"))
        assert a != "TSH-001"

    def test_repr(self):
        assert repr(make_product(on_hand=4, reserved=1)) == "Product(sku='TSH-001', available=3)"
