"""Casos de uso de productos y stock, sobre la unidad de trabajo en memoria."""

import copy

import pytest

from orders_inventory.application.idempotency import (
    IdempotencyKeyReusedError,
    InvalidIdempotencyKeyError,
)
from orders_inventory.application.ports import IdempotencyRecord
from orders_inventory.application.use_cases.products import (
    AdjustStock,
    ChangePrice,
    CreateProduct,
    ProductView,
    adjust_stock,
    change_price,
    create_product,
    get_product,
    list_products,
)
from orders_inventory.domain.errors import (
    CurrencyMismatchError,
    InsufficientStockError,
    InvalidMoneyError,
    InvalidQuantityError,
    InvalidSkuError,
    ProductAlreadyExistsError,
    ProductNotFoundError,
)
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.mappers import product_values
from tests.unit.application import fakes
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork
from tests.unit.application.test_order_use_cases import stored_meanwhile

TENANT = Tenant("CLP")
TSHIRT = Sku("TSH-001")
POLERA = ProductView(
    sku="TSH-001",
    name="Polera",
    price="9990",
    currency="CLP",
    on_hand=5,
    reserved=1,
    available=4,
)


@pytest.fixture
def store() -> InMemoryStore:
    tshirt = Product(TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(5), Quantity(1)))
    return InMemoryStore(products={TSHIRT: tshirt})


@pytest.fixture
def uow(store: InMemoryStore) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


def events(store: InMemoryStore) -> list[tuple[str, dict[str, object]]]:
    return [(row["event_type"], row["payload"]) for row in store.outbox]


def stored(store: InMemoryStore, sku: str = "TSH-001") -> ProductView:
    return ProductView.of(store.products[Sku(sku)])


def adjustment(change: int, *, sku: str = "TSH-001", key: str = "ajuste-1") -> AdjustStock:
    return AdjustStock(idempotency_key=key, sku=sku, change=change)


class TestCreateProduct:
    def test_creates_the_product_with_its_initial_stock(self, uow, store):
        command = CreateProduct(
            sku="MUG-002", name=" Taza ", price="4990.4", currency="clp", initial_stock=10
        )

        view = create_product(uow, command, TENANT)

        assert view == ProductView(
            sku="MUG-002",
            name="Taza",
            price="4990",
            currency="CLP",
            on_hand=10,
            reserved=0,
            available=10,
        )
        assert stored(store, "MUG-002") == view
        assert events(store) == [
            (
                "StockAdjusted",
                {
                    "sku": "MUG-002",
                    "change": 10,
                    "on_hand": 10,
                    "reserved": 0,
                    "available": 10,
                    "source_order_id": None,
                },
            )
        ]

    def test_without_initial_stock_there_is_no_adjustment(self, uow, store):
        command = CreateProduct(sku="MUG-002", name="Taza", price="4990", currency="CLP")

        view = create_product(uow, command, TENANT)

        assert (view.on_hand, view.available) == (0, 0)
        assert Sku("MUG-002") in store.products
        assert store.outbox == []

    def test_an_existing_sku_is_refused_and_nothing_changes(self, uow, store):
        command = CreateProduct(
            sku="TSH-001", name="Otra polera", price="1", currency="CLP", initial_stock=3
        )

        with pytest.raises(ProductAlreadyExistsError, match="Ya existe el producto TSH-001"):
            create_product(uow, command, TENANT)

        assert stored(store) == POLERA
        assert store.outbox == []

    @pytest.mark.parametrize(
        ("command", "error"),
        [
            (CreateProduct(sku="mal sku", name="Taza", price="1", currency="CLP"), InvalidSkuError),
            (
                CreateProduct(sku="MUG-002", name="Taza", price="-1", currency="CLP"),
                InvalidMoneyError,
            ),
            (
                CreateProduct(sku="MUG-002", name="Taza", price="1", currency="USD"),
                CurrencyMismatchError,
            ),
            (
                CreateProduct(
                    sku="MUG-002", name="Taza", price="1", currency="CLP", initial_stock=-1
                ),
                InvalidQuantityError,
            ),
        ],
        ids=["sku", "price", "currency", "initial_stock"],
    )
    def test_invalid_data_saves_nothing(self, uow, store, command, error):
        with pytest.raises(error):
            create_product(uow, command, TENANT)
        assert list(store.products) == [TSHIRT]
        assert uow.commits == 0


class TestAdjustStock:
    def test_an_entry_increases_stock_and_is_recorded(self, uow, store):
        view = adjust_stock(uow, adjustment(3))

        assert (view.on_hand, view.reserved, view.available) == (8, 1, 7)
        assert stored(store) == view
        assert events(store) == [
            (
                "StockAdjusted",
                {
                    "sku": "TSH-001",
                    "change": 3,
                    "on_hand": 8,
                    "reserved": 1,
                    "available": 7,
                    "source_order_id": None,
                },
            )
        ]

    def test_a_withdrawal_decreases_stock_and_is_recorded(self, uow, store):
        view = adjust_stock(uow, adjustment(-4))

        assert (view.on_hand, view.reserved, view.available) == (1, 1, 0)
        assert stored(store) == view
        assert events(store) == [
            (
                "StockAdjusted",
                {
                    "sku": "TSH-001",
                    "change": -4,
                    "on_hand": 1,
                    "reserved": 1,
                    "available": 0,
                    "source_order_id": None,
                },
            )
        ]

    def test_reserved_units_cannot_be_withdrawn(self, uow, store):
        with pytest.raises(InsufficientStockError, match="disponibles 4"):
            adjust_stock(uow, adjustment(-5))
        assert stored(store) == POLERA
        assert store.outbox == []

    def test_a_zero_adjustment_is_refused_before_reading(self, uow, store):
        with pytest.raises(InvalidQuantityError, match="no puede ser cero"):
            adjust_stock(uow, adjustment(0))
        assert uow.commits == 0

    def test_an_unknown_sku_is_not_found(self, uow, store):
        with pytest.raises(ProductNotFoundError, match="No existe el producto NOPE-404"):
            adjust_stock(uow, adjustment(1, sku="NOPE-404"))
        assert store.outbox == []


class TestRepeatedAdjustment:
    def test_it_answers_the_current_stock_without_moving_units_again(self, uow, store):
        first = adjust_stock(uow, adjustment(10))
        adjust_stock(uow, adjustment(-3, key="despacho"))

        again = adjust_stock(uow, adjustment(10, sku=" tsh-001 "))

        assert (first.on_hand, first.replayed) == (15, False)
        assert (again.on_hand, again.available, again.replayed) == (12, 11, True)
        assert stored(store) == again
        assert [payload["change"] for _, payload in events(store)] == [10, -3]

    def test_two_keys_are_two_adjustments(self, uow, store):
        adjust_stock(uow, adjustment(10, key="uno"))
        view = adjust_stock(uow, adjustment(10, key="dos"))

        assert (view.on_hand, view.replayed) == (25, False)
        assert len(store.outbox) == 2

    def test_a_withdrawal_is_recognized_even_if_it_no_longer_fits(self, uow, store):
        adjust_stock(uow, adjustment(-4))

        again = adjust_stock(uow, adjustment(-4))

        assert (again.on_hand, again.available, again.replayed) == (1, 0, True)

    def test_the_key_is_saved_with_the_answer(self, uow, store):
        view = adjust_stock(uow, adjustment(3))

        record = store.idempotency_keys["ajuste-1"]
        assert (record.response_status, record.order_id) == (200, None)
        assert record.response_body == {
            "sku": "TSH-001",
            "name": "Polera",
            "price": "9990",
            "currency": "CLP",
            "on_hand": view.on_hand,
            "reserved": 1,
            "available": view.available,
        }

    @pytest.mark.parametrize("other", [adjustment(4), adjustment(-3), adjustment(3, sku="MUG-002")])
    def test_the_same_key_with_other_data_is_refused(self, uow, store, other):
        adjust_stock(uow, adjustment(3))
        before = stored(store)

        with pytest.raises(IdempotencyKeyReusedError, match="ajuste-1 ya se usó con otros datos"):
            adjust_stock(uow, other)

        assert stored(store) == before
        assert len(store.outbox) == 1

    def test_a_refused_adjustment_keeps_the_key_free(self, uow, store):
        with pytest.raises(InsufficientStockError):
            adjust_stock(uow, adjustment(-5))
        assert store.idempotency_keys == {}
        adjust_stock(uow, adjustment(2, key="ingreso"))

        view = adjust_stock(uow, adjustment(-5))

        assert (view.on_hand, view.replayed) == (2, False)

    @pytest.mark.parametrize(
        ("key", "message"),
        [
            ("", "es obligatoria"),
            ("x" * 256, "supera 255 caracteres"),
            ("con espacio", "ASCII visibles"),
        ],
        ids=["empty", "too_long", "space"],
    )
    def test_an_invalid_key_is_refused_before_anything_else(self, uow, key, message):
        with pytest.raises(InvalidIdempotencyKeyError, match=message):
            adjust_stock(uow, adjustment(0, key=key))
        assert uow.commits == 0

    def test_if_another_request_saved_the_key_first_nothing_is_added(self, store, monkeypatch):
        """Respaldo de la clave primaria: la otra petición confirmó entre ``claim`` y ``commit``."""
        other = InMemoryUnitOfWork(InMemoryStore(products=copy.deepcopy(store.products)))
        adjust_stock(other, adjustment(10))
        record: IdempotencyRecord = other.store.idempotency_keys["ajuste-1"]
        monkeypatch.setattr(
            fakes, "InMemoryIdempotencyKeyRepository", stored_meanwhile(store, record)
        )

        view = adjust_stock(InMemoryUnitOfWork(store), adjustment(10))

        assert (view.on_hand, view.replayed) == (5, True)  # lee la bodega, no lo que calculó
        assert stored(store) == POLERA
        assert store.outbox == []


class TestChangePrice:
    def test_a_new_price_is_saved_and_recorded(self, uow, store):
        view = change_price(uow, ChangePrice(sku="TSH-001", price="8990"))

        assert (view.price, view.currency) == ("8990", "CLP")
        assert stored(store) == view
        assert events(store) == [
            (
                "ProductPriceChanged",
                {
                    "sku": "TSH-001",
                    "old_price": "9990",
                    "old_currency": "CLP",
                    "new_price": "8990",
                    "new_currency": "CLP",
                },
            )
        ]

    def test_the_price_keeps_the_currency_of_the_product(self, uow, store):
        view = change_price(uow, ChangePrice(sku="TSH-001", price="8990.6"))
        assert (view.price, view.currency) == ("8991", "CLP")

    def test_the_same_price_records_nothing(self, uow, store):
        view = change_price(uow, ChangePrice(sku="TSH-001", price="9990"))
        assert view == POLERA
        assert store.outbox == []

    def test_an_invalid_price_changes_nothing(self, uow, store):
        with pytest.raises(InvalidMoneyError):
            change_price(uow, ChangePrice(sku="TSH-001", price="gratis"))
        assert stored(store) == POLERA

    def test_an_unknown_sku_is_not_found(self, uow):
        with pytest.raises(ProductNotFoundError):
            change_price(uow, ChangePrice(sku="NOPE-404", price="1"))


class TestQueries:
    def test_get_product_returns_its_view(self, uow):
        assert get_product(uow, "TSH-001") == POLERA

    def test_get_product_of_an_unknown_sku(self, uow):
        with pytest.raises(ProductNotFoundError, match="No existe el producto NOPE-404"):
            get_product(uow, "NOPE-404")

    def test_list_products_by_sku(self, uow, store):
        create_product(
            uow, CreateProduct(sku="ABC-001", name="Abanico", price="1", currency="CLP"), TENANT
        )
        assert [view.sku for view in list_products(uow)] == ["ABC-001", "TSH-001"]

    def test_queries_write_nothing(self, uow, store):
        before = product_values(store.products[TSHIRT])
        get_product(uow, "TSH-001")
        list_products(uow)
        assert product_values(store.products[TSHIRT]) == before
        assert (uow.commits, store.outbox) == (0, [])


def test_each_use_case_logs_its_name(uow, json_logs):
    create_product(
        uow, CreateProduct(sku="MUG-002", name="Taza", price="1", currency="CLP"), TENANT
    )
    adjust_stock(uow, adjustment(1, sku="MUG-002"))
    change_price(uow, ChangePrice(sku="MUG-002", price="2"))
    get_product(uow, "MUG-002")
    list_products(uow)
    with pytest.raises(ProductNotFoundError):
        get_product(uow, "NOPE-404")

    finished = [
        (line["use_case"], line["outcome"])
        for line in json_logs()
        if line["message"] in {"use_case.succeeded", "use_case.failed"}
    ]
    assert finished == [
        ("create_product", "success"),
        ("adjust_stock", "success"),
        ("change_price", "success"),
        ("get_product", "success"),
        ("list_products", "success"),
        ("get_product", "domain_error"),
    ]
