"""Casos de uso de productos y stock, sobre la unidad de trabajo en memoria."""

import pytest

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
from tests.unit.application.fakes import InMemoryStore, InMemoryUnitOfWork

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
        view = adjust_stock(uow, AdjustStock(sku="TSH-001", change=3))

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
        view = adjust_stock(uow, AdjustStock(sku="TSH-001", change=-4))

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
            adjust_stock(uow, AdjustStock(sku="TSH-001", change=-5))
        assert stored(store) == POLERA
        assert store.outbox == []

    def test_a_zero_adjustment_is_refused_before_reading(self, uow, store):
        with pytest.raises(InvalidQuantityError, match="no puede ser cero"):
            adjust_stock(uow, AdjustStock(sku="TSH-001", change=0))
        assert uow.commits == 0

    def test_an_unknown_sku_is_not_found(self, uow, store):
        with pytest.raises(ProductNotFoundError, match="No existe el producto NOPE-404"):
            adjust_stock(uow, AdjustStock(sku="NOPE-404", change=1))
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
    adjust_stock(uow, AdjustStock(sku="MUG-002", change=1))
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
