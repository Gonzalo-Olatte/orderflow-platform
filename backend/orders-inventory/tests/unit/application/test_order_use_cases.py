"""Caso de uso create_order sobre la unidad de trabajo en memoria."""

import copy
import json
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from orders_inventory.application.idempotency import (
    IdempotencyKeyReusedError,
    InvalidIdempotencyKeyError,
    request_hash,
)
from orders_inventory.application.ports import DuplicateAggregateError, IdempotencyRecord
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    CreateOrder,
    OrderItem,
    OrderLineView,
    OrderView,
    cancel_order,
    create_order,
    get_order,
    utc_now,
)
from orders_inventory.domain.errors import (
    InsufficientStockError,
    InvalidOrderError,
    InvalidOrderTransitionError,
    InvalidQuantityError,
    OrderNotFoundError,
    ProductNotFoundError,
)
from orders_inventory.domain.order import OrderId, OrderPolicy, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.services import dispatch_order
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.mappers import product_values
from tests.unit.application import fakes
from tests.unit.application.fakes import (
    InMemoryIdempotencyKeyRepository,
    InMemoryProductRepository,
    InMemoryStore,
    InMemoryUnitOfWork,
)
from tests.unit.domain.helpers import SHIPMENT, pay

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy(payment_window=timedelta(minutes=30))
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")


def new_key() -> str:
    return uuid.uuid4().hex


def clock() -> datetime:
    return NOW


def item(sku: str, quantity: int) -> OrderItem:
    return OrderItem(sku=sku, quantity=quantity)


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore(
        products={
            TSHIRT: Product(
                TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(5), Quantity(1))
            ),
            MUG: Product(MUG, "Taza", Money.of("4990", "CLP"), Stock(Quantity(2), Quantity(0))),
        }
    )


@pytest.fixture
def uow(store: InMemoryStore) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


def stock(store: InMemoryStore) -> dict[str, tuple[int, int]]:
    return {
        sku.value: (product.stock.on_hand.value, product.stock.reserved.value)
        for sku, product in store.products.items()
    }


def order_for(uow: InMemoryUnitOfWork, *items: OrderItem) -> OrderView:
    return create_order(uow, CreateOrder(idempotency_key=new_key(), items=items), POLICY, clock)


def test_creates_a_pending_order_that_reserves_its_stock(uow, store):
    view = create_order(
        uow,
        CreateOrder(idempotency_key=new_key(), items=[item("TSH-001", 2), item("MUG-002", 2)]),
        POLICY,
        clock,
    )

    assert view.status == "PENDING_PAYMENT"
    assert view.pay_until == NOW + timedelta(minutes=30)
    assert view.lines == (
        OrderLineView(sku="TSH-001", quantity=2, unit_price="9990", subtotal="19980"),
        OrderLineView(sku="MUG-002", quantity=2, unit_price="4990", subtotal="9980"),
    )
    assert (view.total, view.currency) == ("29960", "CLP")
    assert stock(store) == {"TSH-001": (5, 3), "MUG-002": (2, 2)}
    saved = store.orders[OrderId.parse(view.order_id)]
    assert saved.status is OrderStatus.PENDING_PAYMENT
    assert saved.pay_until == view.pay_until
    assert [(row["event_type"], row["aggregate_id"]) for row in store.outbox] == [
        ("StockReserved", "MUG-002"),
        ("StockReserved", "TSH-001"),
        ("OrderCreated", view.order_id),
    ]
    assert [row["payload"] for row in store.outbox[:2]] == [
        {
            "sku": "MUG-002",
            "quantity": 2,
            "on_hand": 2,
            "reserved": 2,
            "available": 0,
            "source_order_id": view.order_id,
        },
        {
            "sku": "TSH-001",
            "quantity": 2,
            "on_hand": 5,
            "reserved": 3,
            "available": 2,
            "source_order_id": view.order_id,
        },
    ]


def test_the_price_is_the_current_one_not_the_one_the_client_saw(uow, store):
    store.products[TSHIRT].change_price(Money.of("8990", "CLP"))
    store.products[TSHIRT].pull_events()

    view = order_for(uow, item("TSH-001", 1))

    assert view.lines[0].unit_price == "8990"


def test_locks_every_product_in_one_call(uow, monkeypatch):
    calls: list[list[Sku]] = []
    original = InMemoryProductRepository.get_many_for_update

    def spy(self: InMemoryProductRepository, skus: Iterable[Sku]) -> dict[Sku, Product]:
        wanted = list(skus)
        calls.append(wanted)
        return original(self, wanted)

    monkeypatch.setattr(InMemoryProductRepository, "get_many_for_update", spy)
    order_for(uow, item("TSH-001", 1), item("MUG-002", 1))
    assert calls == [[TSHIRT, MUG]]


def test_without_stock_for_one_line_nothing_is_reserved(uow, store):
    before = {sku: product_values(product) for sku, product in store.products.items()}

    with pytest.raises(InsufficientStockError, match="MUG-002: pedido 3, disponible 2"):
        order_for(uow, item("TSH-001", 1), item("MUG-002", 3))

    assert {sku: product_values(product) for sku, product in store.products.items()} == before
    assert store.orders == {}
    assert store.outbox == []
    assert uow.commits == 0


def test_reserved_units_are_not_available(uow, store):
    with pytest.raises(InsufficientStockError, match="disponible 4"):
        order_for(uow, item("TSH-001", 5))
    assert stock(store) == {"TSH-001": (5, 1), "MUG-002": (2, 0)}


@pytest.mark.parametrize(
    ("items", "error", "message"),
    [
        ((item("NOPE-404", 1),), ProductNotFoundError, "No existe el producto NOPE-404"),
        ((), InvalidOrderError, "al menos una línea"),
        ((item("TSH-001", 1), item("TSH-001", 2)), InvalidOrderError, "una sola línea"),
        ((item("TSH-001", 0),), InvalidOrderError, "al menos una unidad"),
        ((item("TSH-001", -1),), InvalidQuantityError, "no puede ser negativa"),
    ],
    ids=["unknown_sku", "no_lines", "repeated_sku", "zero_units", "negative_units"],
)
def test_invalid_orders_change_nothing(uow, store, items, error, message):
    with pytest.raises(error, match=message):
        order_for(uow, *items)
    assert stock(store) == {"TSH-001": (5, 1), "MUG-002": (2, 0)}
    assert (store.orders, store.outbox) == ({}, [])


def test_the_default_clock_is_utc_now(uow):
    before = utc_now()
    view = create_order(
        uow, CreateOrder(idempotency_key=new_key(), items=[item("MUG-002", 1)]), OrderPolicy()
    )
    after = utc_now()
    assert before.tzinfo is UTC
    assert before + timedelta(minutes=20) <= view.pay_until <= after + timedelta(minutes=20)


def test_is_logged_as_create_order(uow, json_logs):
    order_for(uow, item("MUG-002", 1))
    with pytest.raises(InsufficientStockError):
        order_for(uow, item("MUG-002", 9))
    finished = [
        (line["use_case"], line["outcome"])
        for line in json_logs()
        if line["message"] in {"use_case.succeeded", "use_case.failed"}
    ]
    assert finished == [("create_order", "success"), ("create_order", "domain_error")]


# Idempotency-Key


def keyed(key: str, *items: OrderItem) -> CreateOrder:
    return CreateOrder(idempotency_key=key, items=items)


def test_the_same_key_and_body_return_the_same_response(uow, store):
    first = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)
    second = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)

    assert second == first
    assert len(store.orders) == 1
    assert stock(store)["MUG-002"] == (2, 1)
    assert [row["event_type"] for row in store.outbox] == ["StockReserved", "OrderCreated"]


def test_a_repeated_request_answers_with_the_order_as_it_is_now(uow, store):
    first = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)
    cancel(uow, first.order_id)

    again = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)

    assert (again.order_id, again.status, again.replayed) == (first.order_id, "CANCELLED", True)
    assert first.replayed is False
    assert len(store.orders) == 1


def test_a_repeated_request_does_not_lock_products(uow, store):
    create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)
    store.products.clear()  # si volviera a bloquear productos, no los encontraría

    replayed = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)

    assert replayed.lines[0].sku == "MUG-002"


def test_the_key_is_saved_with_the_order(uow, store):
    view = create_order(uow, keyed("pedido-1", item("MUG-002", 2)), POLICY, clock)

    record = store.idempotency_keys["pedido-1"]
    assert record.order_id == view.order_id
    assert record.response_status == 201
    assert len(record.request_hash) == 64
    assert record.response_body == view.to_json()


def test_the_same_key_with_another_body_is_refused(uow, store):
    create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)
    before = stock(store)

    with pytest.raises(IdempotencyKeyReusedError, match="pedido-1 ya se usó con otros datos"):
        create_order(uow, keyed("pedido-1", item("MUG-002", 2)), POLICY, clock)

    assert stock(store) == before
    assert len(store.orders) == 1
    assert events(store) == ["StockReserved", "OrderCreated"]


def test_a_failed_attempt_keeps_the_key_free(uow, store):
    with pytest.raises(InsufficientStockError):
        create_order(uow, keyed("pedido-1", item("MUG-002", 3)), POLICY, clock)
    assert store.idempotency_keys == {}

    view = create_order(uow, keyed("pedido-1", item("MUG-002", 2)), POLICY, clock)
    assert view.status == "PENDING_PAYMENT"


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("", "es obligatoria"),
        ("x" * 256, "supera 255 caracteres"),
        ("con espacio", "ASCII visibles"),
    ],
    ids=["empty", "too_long", "space"],
)
def test_an_invalid_key_is_refused_before_anything_else(uow, store, key, message):
    with pytest.raises(InvalidIdempotencyKeyError, match=message):
        create_order(uow, keyed(key, item("NOPE-404", 0)), POLICY, clock)
    assert (store.orders, store.idempotency_keys) == ({}, {})


def stored_meanwhile(store: InMemoryStore, record: IdempotencyRecord | None) -> type:
    """Repositorio que, como una petición simultánea, guarda la clave entre claim y commit."""

    class Racing(InMemoryIdempotencyKeyRepository):
        def claim(self, key: str) -> IdempotencyRecord | None:
            found = super().claim(key)
            if record is not None and len(self.claimed) == 1:
                store.idempotency_keys[key] = record
            return found

    return Racing


def test_if_another_request_saved_the_key_first_its_response_is_returned(store, monkeypatch):
    other_uow = InMemoryUnitOfWork(InMemoryStore(products=copy.deepcopy(store.products)))
    winner = create_order(other_uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)
    record = other_uow.store.idempotency_keys["pedido-1"]
    racing = stored_meanwhile(store, record)
    monkeypatch.setattr(fakes, "InMemoryIdempotencyKeyRepository", racing)
    uow = InMemoryUnitOfWork(store)

    # La orden del ganador, ya confirmada y después cancelada, como la vería esta petición.
    cancel(other_uow, winner.order_id)
    store.orders.update(copy.deepcopy(other_uow.store.orders))

    view = create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)

    assert (view.order_id, view.status, view.replayed) == (winner.order_id, "CANCELLED", True)
    assert len(store.orders) == 1
    assert stock(store)["MUG-002"] == (2, 0)


def test_a_key_without_its_order_is_not_answered_with_stale_data(uow, store):
    store.idempotency_keys["pedido-1"] = IdempotencyRecord(
        "pedido-1", request_hash(keyed("pedido-1", item("MUG-002", 1)).body()), 201, {}, None
    )

    with pytest.raises(OrderNotFoundError, match="no tiene una orden"):
        create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)


def test_another_duplicate_is_not_hidden(store, monkeypatch):
    def failing_commit() -> None:
        raise DuplicateAggregateError("La orden ya existe")

    uow = InMemoryUnitOfWork(store)
    monkeypatch.setattr(uow, "commit", failing_commit)
    with pytest.raises(DuplicateAggregateError, match="La orden ya existe"):
        create_order(uow, keyed("pedido-1", item("MUG-002", 1)), POLICY, clock)


def test_order_view_survives_a_json_round_trip(uow):
    view = order_for(uow, item("TSH-001", 1), item("MUG-002", 2))
    assert OrderView.from_json(json.loads(json.dumps(view.to_json()))) == view


# Cancelar


def cancel(uow: InMemoryUnitOfWork, order_id: str, reason: str = "CUSTOMER") -> OrderView:
    return cancel_order(uow, CancelOrder(order_id=order_id, reason=reason))


def advance(uow: InMemoryUnitOfWork, order_id: str, *steps: str) -> None:
    with uow:
        order = uow.orders.get_for_update(OrderId.parse(order_id))
        assert order is not None
        for step in steps:
            if step == "pay":
                pay(order)
            else:
                products = uow.products.get_many_for_update(line.sku for line in order.lines)
                dispatch_order(order, products, SHIPMENT, POLICY)
        uow.commit()


def events(store: InMemoryStore) -> list[str]:
    return [row["event_type"] for row in store.outbox]


@pytest.mark.parametrize("reason", ["CUSTOMER", "STORE"])
def test_cancelling_a_pending_order_releases_its_stock(uow, store, reason):
    view = order_for(uow, item("TSH-001", 2), item("MUG-002", 1))
    placed = len(store.outbox)

    cancelled = cancel(uow, view.order_id, reason)

    assert cancelled.status == "CANCELLED"
    assert stock(store) == {"TSH-001": (5, 1), "MUG-002": (2, 0)}
    assert events(store)[placed:] == ["StockReleased", "StockReleased", "OrderCancelled"]
    assert store.outbox[-1]["payload"]["reason"] == reason


def test_cancelling_a_paid_order_also_requests_the_refund(uow, store):
    view = order_for(uow, item("MUG-002", 2))
    advance(uow, view.order_id, "pay")

    cancel(uow, view.order_id, "STORE")

    assert stock(store)["MUG-002"] == (2, 0)
    assert events(store)[-2:] == ["OrderCancelled", "RefundRequested"]
    assert store.outbox[-1]["payload"]["reason"] == "CANCELLED_STORE"


def test_cancelling_twice_releases_the_stock_once(uow, store):
    view = order_for(uow, item("MUG-002", 2))
    cancel(uow, view.order_id)
    before = (stock(store), len(store.outbox))

    with pytest.raises(InvalidOrderTransitionError, match="CANCELLED"):
        cancel(uow, view.order_id)

    assert (stock(store), len(store.outbox)) == before


def test_a_dispatched_order_cannot_be_cancelled(uow, store):
    view = order_for(uow, item("MUG-002", 1))
    advance(uow, view.order_id, "pay", "dispatch")
    before = (stock(store), len(store.outbox))

    with pytest.raises(InvalidOrderTransitionError, match="IN_DISPATCH"):
        cancel(uow, view.order_id)

    assert (stock(store), len(store.outbox)) == before


@pytest.mark.parametrize("reason", ["PAYMENT_EXPIRED", "PAYMENT_REJECTED", "customer", ""])
def test_only_customer_or_store_can_cancel(uow, store, reason):
    view = order_for(uow, item("MUG-002", 1))

    with pytest.raises(InvalidOrderError, match="Motivo de cancelación no permitido"):
        cancel(uow, view.order_id, reason)

    assert stock(store)["MUG-002"] == (2, 1)


def test_cancelling_a_missing_order_fails(uow):
    missing = str(OrderId.new())
    with pytest.raises(OrderNotFoundError, match=f"No existe la orden {missing}"):
        cancel(uow, missing)


def test_an_invalid_order_id_is_refused(uow):
    with pytest.raises(InvalidOrderError, match="Identificador de orden inválido"):
        cancel(uow, "no-es-un-uuid")


def test_the_order_is_locked_before_its_products(store, monkeypatch):
    view = order_for(InMemoryUnitOfWork(store), item("TSH-001", 1), item("MUG-002", 1))
    calls: list[str] = []

    def recording(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            calls.append(name)
            return original(*args)

        return call

    monkeypatch.setattr(
        fakes.InMemoryOrderRepository,
        "get_for_update",
        recording("orden", fakes.InMemoryOrderRepository.get_for_update),
    )
    monkeypatch.setattr(
        fakes.InMemoryProductRepository,
        "get_many_for_update",
        recording("productos", fakes.InMemoryProductRepository.get_many_for_update),
    )

    cancel(InMemoryUnitOfWork(store), view.order_id)

    assert calls == ["orden", "productos"]


def test_an_order_is_read_with_its_current_status(uow):
    view = order_for(uow, item("TSH-001", 2))
    cancel(uow, view.order_id)

    read = get_order(uow, view.order_id)

    assert (read.order_id, read.status, read.lines) == (view.order_id, "CANCELLED", view.lines)
    assert not uow.orders.locked


def test_reading_a_missing_order_fails(uow):
    missing = str(uuid.uuid4())
    with pytest.raises(OrderNotFoundError, match=f"No existe la orden {missing}"):
        get_order(uow, missing)


def test_reading_an_invalid_order_id_fails(uow):
    with pytest.raises(InvalidOrderError, match="Identificador de orden inválido"):
        get_order(uow, "no-es-un-uuid")
