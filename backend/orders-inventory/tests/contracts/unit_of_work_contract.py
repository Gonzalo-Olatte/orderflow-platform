"""Contrato de la unidad de trabajo y sus repositorios.

``UnitOfWorkContract`` no se recolecta por sí sola (su nombre no empieza con ``Test``): cada
implementación la hereda y define dos fixtures.

- ``new_uow``: crea una unidad de trabajo nueva sobre el mismo almacenamiento.
- ``outbox``: devuelve las filas del outbox confirmadas, en orden de publicación.

Las comparaciones usan las funciones ``*_values`` campo a campo: los agregados se comparan por
identidad, así que ``cargado == guardado`` no probaría nada.
"""

import copy
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.application.idempotency import IdempotencyKeyInProgressError
from orders_inventory.application.ports import (
    DuplicateAggregateError,
    IdempotencyRecord,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
    UnitOfWork,
)
from orders_inventory.domain.cart import Cart, CartId, CartPolicy
from orders_inventory.domain.errors import InsufficientStockError
from orders_inventory.domain.order import (
    CancelReason,
    DeliveryFailureReason,
    Order,
    OrderId,
    OrderLine,
    OrderStatus,
)
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.persistence.mappers import (
    cart_values,
    order_values,
    product_values,
)
from orders_inventory.infrastructure.persistence.tracking import PersistenceUsageError
from tests.unit.domain.helpers import (
    DELIVERED_AT,
    MUG,
    NOW,
    PAYMENT_REF,
    POLICY,
    SHIPMENT,
    TSHIRT,
    pay,
)

NewUow = Callable[[], UnitOfWork]
Outbox = Callable[[], list[dict[str, Any]]]
CART_POLICY = CartPolicy()
MISSING = Sku("NOPE-404")


def clp(amount: str) -> Money:
    return Money.of(amount, "CLP")


def tshirt(on_hand: int = 5, reserved: int = 0) -> Product:
    return Product(TSHIRT, "Polera", clp("9990"), Stock(Quantity(on_hand), Quantity(reserved)))


def mug() -> Product:
    return Product(MUG, "Taza", clp("4990"), Stock(Quantity(10), Quantity(0)))


CAP = Sku("CAP-009")


def cap() -> Product:
    return Product(CAP, "Gorro", clp("7990"), Stock(Quantity(3), Quantity(0)))


def new_order() -> Order:
    """Orden con la taza antes que la polera: el orden de las líneas debe conservarse."""
    lines = [
        OrderLine(MUG, Quantity(2), clp("4990")),
        OrderLine(TSHIRT, Quantity(1), clp("9990")),
    ]
    return Order.create(OrderId.new(), lines, NOW, POLICY)


def order_created_at(moment: datetime) -> Order:
    """Orden pendiente creada en ``moment``: vence en ``moment + payment_window``."""
    lines = [OrderLine(MUG, Quantity(1), clp("4990"))]
    return Order.create(OrderId.new(), lines, moment, POLICY)


def paid() -> Order:
    order = new_order()
    pay(order)
    return order


def paying(token: str = "tbk-1") -> Order:
    order = new_order()
    order.begin_payment(token, NOW)
    return order


def dispatched() -> Order:
    order = paid()
    order.dispatch(SHIPMENT, POLICY)
    return order


def delivered() -> Order:
    order = dispatched()
    order.deliver(DELIVERED_AT, POLICY)
    return order


def failed() -> Order:
    order = dispatched()
    order.fail_delivery(DeliveryFailureReason.REFUSED)
    return order


def failed_and_returned() -> Order:
    order = failed()
    order.receive_return()
    return order


def retracted() -> Order:
    order = delivered()
    order.retract(DELIVERED_AT + timedelta(days=1))
    return order


def returned() -> Order:
    order = retracted()
    order.receive_return()
    return order


def cancelled() -> Order:
    order = paid()
    order.cancel(CancelReason.STORE)
    return order


def key_record(
    key: str, order_id: str | None = None, body: dict[str, Any] | None = None
) -> IdempotencyRecord:
    response = body if body is not None else {"order_id": order_id, "lines": [{"sku": "MUG-002"}]}
    return IdempotencyRecord(key, "a" * 64, 201, response, order_id)


def payment_record(
    order: Order, ref: str = "WP-1", result: PaymentResult = PaymentResult.ACCEPTED
) -> PaymentRecord:
    return PaymentRecord(ref, str(order.id.value), Decimal("19970"), "CLP", result, NOW)


def transaction(order: Order, token: str = "tbk-1", minutes: int = 0) -> PaymentTransaction:
    created_at = NOW + timedelta(minutes=minutes)
    return PaymentTransaction(token, str(order.id.value), Decimal("19970"), "CLP", created_at)


class UnitOfWorkContract:
    @pytest.fixture
    def seeded(self, new_uow: NewUow) -> None:
        with new_uow() as uow:
            uow.products.add(tshirt())
            uow.products.add(mug())
            uow.commit()

    # Productos

    def test_an_added_product_is_readable_after_commit(self, new_uow: NewUow):
        product = tshirt(on_hand=7, reserved=2)
        with new_uow() as uow:
            uow.products.add(product)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.products.get(TSHIRT)
            assert loaded is not None
            assert product_values(loaded) == product_values(product)

    def test_leaving_without_commit_discards_changes(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.products.add(tshirt())
        with new_uow() as uow:
            assert uow.products.get(TSHIRT) is None

    def test_an_exception_discards_changes(self, new_uow: NewUow):
        def failing_use_case() -> None:
            with new_uow() as uow:
                uow.products.add(tshirt())
                raise RuntimeError("falla el caso de uso")

        with pytest.raises(RuntimeError):
            failing_use_case()
        with new_uow() as uow:
            assert uow.products.get(TSHIRT) is None

    def test_rollback_discards_and_the_unit_of_work_keeps_working(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.products.add(tshirt())
            uow.rollback()
            uow.products.add(mug())
            uow.commit()
        with new_uow() as uow:
            assert [p.sku for p in uow.products.list()] == [MUG]

    def test_missing_aggregates_are_none(self, new_uow: NewUow):
        with new_uow() as uow:
            assert uow.products.get(MISSING) is None
            assert uow.products.get_for_update(MISSING) is None
            assert uow.orders.get(OrderId.new()) is None
            assert uow.orders.get_for_update(OrderId.new()) is None
            assert uow.carts.get(CartId.new()) is None
            assert uow.carts.get_for_update(CartId.new()) is None

    @pytest.mark.usefixtures("seeded")
    def test_the_same_product_is_the_same_instance_within_a_unit_of_work(self, new_uow: NewUow):
        with new_uow() as uow:
            locked = uow.products.get_for_update(TSHIRT)
            assert uow.products.get(TSHIRT) is locked
            assert uow.products.get_for_update(TSHIRT) is locked
            assert uow.products.get_many_for_update([TSHIRT])[TSHIRT] is locked
            assert uow.products.list()[1] is locked

    @pytest.mark.usefixtures("seeded")
    def test_each_unit_of_work_gets_its_own_copy(self, new_uow: NewUow):
        with new_uow() as first, new_uow() as second:
            assert first.products.get(TSHIRT) is not second.products.get(TSHIRT)

    @pytest.mark.usefixtures("seeded")
    def test_changes_to_a_locked_product_are_saved(self, new_uow: NewUow):
        with new_uow() as uow:
            product = uow.products.get_for_update(TSHIRT)
            assert product is not None
            product.reserve(Quantity(2), OrderId.new())
            product.change_price(clp("8990"))
            uow.commit()
        with new_uow() as uow:
            loaded = uow.products.get(TSHIRT)
            assert loaded is not None
            assert product_values(loaded) == product_values(product)

    @pytest.mark.usefixtures("seeded")
    def test_a_product_read_without_lock_cannot_be_written(self, new_uow: NewUow):
        with new_uow() as uow:
            product = uow.products.get(TSHIRT)
            assert product is not None
            product.reserve(Quantity(1), OrderId.new())
            with pytest.raises(PersistenceUsageError, match="se leyó sin bloqueo"):
                uow.commit()
        with new_uow() as uow:
            loaded = uow.products.get(TSHIRT)
            assert loaded is not None
            assert loaded.stock.reserved == Quantity(0)

    @pytest.mark.usefixtures("seeded")
    def test_locking_after_an_unlocked_read_is_refused(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.products.get(TSHIRT)
            with pytest.raises(PersistenceUsageError, match="bloquéalo antes de leerlo"):
                uow.products.get_for_update(TSHIRT)
            with pytest.raises(PersistenceUsageError, match="bloquéalo antes de leerlo"):
                uow.products.get_many_for_update([TSHIRT])

    @pytest.mark.usefixtures("seeded")
    def test_get_many_for_update_returns_existing_products_by_sku(self, new_uow: NewUow):
        with new_uow() as uow:
            found = uow.products.get_many_for_update([TSHIRT, MISSING, MUG, TSHIRT])
            assert list(found) == [MUG, TSHIRT]
            assert product_values(found[TSHIRT]) == product_values(tshirt())
            assert uow.products.get_many_for_update([]) == {}

    @pytest.mark.usefixtures("seeded")
    def test_list_returns_every_product_by_sku(self, new_uow: NewUow):
        with new_uow() as uow:
            listed = uow.products.list()
        assert [product_values(p) for p in listed] == [
            product_values(mug()),
            product_values(tshirt()),
        ]

    def test_a_tenant_is_saved_on_commit_with_all_its_policies(self, new_uow: NewUow):
        policies = TenantPolicies(
            timezone="America/Santiago",
            locale="en-US",
            payment_window_minutes=1,
            retract_days=2,
            cart_ttl_minutes=3,
            max_order_lines=4,
            couriers=("Starken", "Chilexpress"),
            low_stock_threshold=6,
        )
        tenant = Tenant("USD", "tienda-b", policies)
        with new_uow() as uow:
            uow.tenants.add(tenant)
        with new_uow() as uow:
            assert uow.tenants.get("tienda-b") is None
            uow.tenants.add(tenant)
            uow.commit()
        with new_uow() as uow:
            assert uow.tenants.get("tienda-b") == tenant

    def test_only_the_policies_of_a_stored_tenant_change(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.tenants.add(Tenant("USD", "tienda-b"))
            uow.commit()
            uow.tenants.save_policies(Tenant("CLP", "tienda-b", TenantPolicies(retract_days=15)))
            uow.commit()
            stored = uow.tenants.get("tienda-b")
        assert stored == Tenant("USD", "tienda-b", TenantPolicies(retract_days=15))

    def test_a_tenant_already_stored_is_refused_on_commit(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.tenants.add(Tenant("USD", "tienda-b"))
            uow.commit()
            uow.tenants.add(Tenant("CLP", "tienda-b"))
            with pytest.raises(DuplicateAggregateError, match="El tenant ya existe"):
                uow.commit()
            assert uow.tenants.get("tienda-b") == Tenant("USD", "tienda-b")

    def test_an_empty_store_has_no_currency_in_use(self, new_uow: NewUow):
        with new_uow() as uow:
            assert uow.products.other_currency_in_use("CLP") is None

    @pytest.mark.usefixtures("seeded")
    def test_the_currency_in_use_is_found_only_if_it_is_another(self, new_uow: NewUow):
        with new_uow() as uow:
            assert uow.products.other_currency_in_use("CLP") is None
            assert uow.products.other_currency_in_use("USD") == "CLP"

    def test_adding_twice_in_one_unit_of_work_is_refused(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.products.add(tshirt())
            with pytest.raises(PersistenceUsageError, match="ya existe"):
                uow.products.add(tshirt())

    @pytest.mark.usefixtures("seeded")
    def test_adding_a_stored_key_fails_on_commit_and_saves_nothing(
        self, new_uow: NewUow, outbox: Outbox
    ):
        new_product = Product(Sku("CUP-003"), "Tazón", clp("3990"))
        duplicate = Product(TSHIRT, "Otra polera", clp("1"))
        duplicate.increase_stock(Quantity(7))
        with new_uow() as uow:
            uow.products.add(new_product)
            uow.products.add(duplicate)
            with pytest.raises(DuplicateAggregateError, match="El producto ya existe"):
                uow.commit()
            after = uow.products.get_for_update(TSHIRT)
            assert after is not None
            assert product_values(after) == product_values(tshirt())
        with new_uow() as uow:
            stored = uow.products.get(TSHIRT)
            assert stored is not None
            assert product_values(stored) == product_values(tshirt())
            assert uow.products.get(new_product.sku) is None
        assert outbox() == []

    @pytest.mark.usefixtures("seeded")
    @pytest.mark.parametrize(
        "build", [new_order, lambda: Cart.create(CartId.new(), NOW, CART_POLICY)]
    )
    def test_adding_a_stored_order_or_cart_fails_on_commit(self, new_uow: NewUow, build):
        aggregate = build()

        def add(uow: UnitOfWork, attempt: Order | Cart) -> None:
            if isinstance(attempt, Order):
                uow.orders.add(attempt)
            else:
                uow.carts.add(attempt)

        with new_uow() as uow:
            add(uow, aggregate)
            uow.commit()
        with new_uow() as uow:
            add(uow, copy.deepcopy(aggregate))
            with pytest.raises(DuplicateAggregateError, match="ya existe"):
                uow.commit()

    # Claves de idempotencia

    @pytest.mark.usefixtures("seeded")
    def test_an_idempotency_key_is_saved_with_its_order(self, new_uow: NewUow):
        order = new_order()
        record = key_record("pedido-1", str(order.id.value))
        with new_uow() as uow:
            assert uow.idempotency_keys.claim("pedido-1") is None
            uow.orders.add(order)
            uow.idempotency_keys.add(record)
            uow.commit()
        with new_uow() as uow:
            assert uow.idempotency_keys.claim("pedido-1") == record

    def test_a_key_without_order_and_a_discarded_key(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.idempotency_keys.add(key_record("sin-orden"))
            uow.idempotency_keys.add(key_record("otra"))
        with new_uow() as uow:
            assert uow.idempotency_keys.claim("otra") is None
            uow.idempotency_keys.add(key_record("sin-orden"))
            uow.commit()
        with new_uow() as uow:
            assert uow.idempotency_keys.claim("sin-orden") == key_record("sin-orden")

    def test_adding_a_key_twice_in_one_unit_of_work_is_refused(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.idempotency_keys.add(key_record("pedido-1"))
            with pytest.raises(PersistenceUsageError, match="ya existe"):
                uow.idempotency_keys.add(key_record("pedido-1"))

    def test_a_stored_key_cannot_be_saved_again(self, new_uow: NewUow):
        """La restricción UNIQUE: la segunda escritura de la misma clave falla y no guarda nada."""
        with new_uow() as uow:
            uow.idempotency_keys.add(key_record("pedido-1"))
            uow.commit()
        with new_uow() as uow:
            uow.products.add(mug())
            uow.idempotency_keys.add(key_record("pedido-1", body={"otra": "respuesta"}))
            with pytest.raises(DuplicateAggregateError, match="La clave de idempotencia ya existe"):
                uow.commit()
            assert uow.idempotency_keys.claim("pedido-1") == key_record("pedido-1")
        with new_uow() as uow:
            assert uow.products.get(MUG) is None

    def test_a_key_in_progress_is_refused_until_the_other_ends(self, new_uow: NewUow):
        with new_uow() as first:
            assert first.idempotency_keys.claim("pedido-1") is None
            assert first.idempotency_keys.claim("pedido-1") is None  # la propia no estorba
            with new_uow() as second:
                with pytest.raises(IdempotencyKeyInProgressError, match="pedido-1 sigue en curso"):
                    second.idempotency_keys.claim("pedido-1")
                assert second.idempotency_keys.claim("pedido-2") is None
        with new_uow() as again:  # la primera terminó sin guardar nada
            assert again.idempotency_keys.claim("pedido-1") is None

    def test_a_stored_key_is_read_by_several_at_once(self, new_uow: NewUow):
        with new_uow() as uow:
            uow.idempotency_keys.claim("pedido-1")
            uow.idempotency_keys.add(key_record("pedido-1"))
            uow.commit()
            with new_uow() as first, new_uow() as second:
                assert first.idempotency_keys.claim("pedido-1") == key_record("pedido-1")
                assert second.idempotency_keys.claim("pedido-1") == key_record("pedido-1")

    # Pagos

    @pytest.mark.usefixtures("seeded")
    def test_a_payment_is_saved_with_its_order(self, new_uow: NewUow):
        order = new_order()
        accepted = payment_record(order)
        rejected = payment_record(order, "WP-2", PaymentResult.REJECTED)
        with new_uow() as uow:
            assert uow.payments.claim("WP-1") is None
            uow.orders.add(order)
            uow.payments.add(accepted)
            uow.payments.add(rejected)
            uow.commit()
        with new_uow() as uow:
            assert uow.payments.claim("WP-1") == accepted
            assert uow.payments.claim("WP-2") == rejected
            assert uow.payments.claim("WP-3") is None

    @pytest.mark.usefixtures("seeded")
    def test_a_discarded_payment_is_not_saved(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.commit()
        with new_uow() as uow:
            uow.payments.add(payment_record(order))
        with new_uow() as uow:
            assert uow.payments.claim("WP-1") is None

    def test_adding_a_payment_twice_in_one_unit_of_work_is_refused(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.payments.add(payment_record(order))
            with pytest.raises(PersistenceUsageError, match="ya existe"):
                uow.payments.add(payment_record(order))

    @pytest.mark.usefixtures("seeded")
    def test_a_stored_payment_cannot_be_saved_again(self, new_uow: NewUow):
        """La restricción UNIQUE de la referencia: la segunda escritura falla sin guardar nada."""
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.payments.add(payment_record(order))
            uow.commit()
        with new_uow() as uow:
            uow.products.add(cap())
            uow.payments.add(payment_record(order, result=PaymentResult.REJECTED))
            with pytest.raises(DuplicateAggregateError, match="El pago ya existe"):
                uow.commit()
            assert uow.payments.claim("WP-1") == payment_record(order)
        with new_uow() as uow:
            assert uow.products.get(CAP) is None

    # Transacciones de pago

    @pytest.mark.usefixtures("seeded")
    def test_payment_transactions_are_saved_with_the_reference_of_their_payment(
        self, new_uow: NewUow
    ):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.payment_transactions.add(transaction(order, "tbk-1"))
            uow.payment_transactions.add(transaction(order, "tbk-2"))
            assert uow.payment_transactions.get("tbk-1") is None  # se guardan al confirmar
            uow.commit()
        with new_uow() as uow:
            assert uow.payment_transactions.get("tbk-1") == transaction(order, "tbk-1")
            assert uow.payment_transactions.get("tbk-x") is None
            uow.payment_transactions.register("tbk-1", "WP-1")
        with new_uow() as uow:  # sin commit no cambia nada
            assert uow.payment_transactions.get("tbk-1") == transaction(order, "tbk-1")
            uow.payment_transactions.register("tbk-1", "WP-1")
            uow.commit()
        with new_uow() as uow:
            registered = replace(transaction(order, "tbk-1"), payment_ref="WP-1")
            assert uow.payment_transactions.get("tbk-1") == registered
            assert uow.payment_transactions.get("tbk-2") == transaction(order, "tbk-2")

    @pytest.mark.usefixtures("seeded")
    def test_only_the_payments_in_progress_are_listed_oldest_first(self, new_uow: NewUow):
        newer, older, same_time = paying("tbk-a"), paying("tbk-z"), paying("tbk-b")
        waiting = new_order()
        with new_uow() as uow:
            for order in (newer, older, same_time, waiting):
                uow.orders.add(order)
            uow.payment_transactions.add(transaction(newer, "tbk-a", minutes=1))
            uow.payment_transactions.add(transaction(older, "tbk-z"))
            uow.payment_transactions.add(transaction(same_time, "tbk-b", minutes=1))
            uow.payment_transactions.add(transaction(same_time, "tbk-otra"))
            uow.payment_transactions.add(transaction(waiting, "tbk-sin-cobrar"))
            uow.commit()
        with new_uow() as uow:
            assert list(uow.payment_transactions.list_in_progress()) == [
                transaction(older, "tbk-z"),
                transaction(newer, "tbk-a", minutes=1),
                transaction(same_time, "tbk-b", minutes=1),
            ]
            locked = uow.orders.get_for_update(older.id)
            assert locked is not None
            locked.release_payment("tbk-z")
            uow.commit()
        with new_uow() as uow:
            in_progress = uow.payment_transactions.list_in_progress()
            assert [saved.token for saved in in_progress] == ["tbk-a", "tbk-b"]

    @pytest.mark.usefixtures("seeded")
    def test_a_token_is_saved_only_once(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.payment_transactions.add(transaction(order))
            uow.commit()
        with new_uow() as uow:
            uow.payment_transactions.add(transaction(order, minutes=5))
            with pytest.raises(DuplicateAggregateError, match="La transacción de pago ya existe"):
                uow.commit()
        with new_uow() as uow:
            assert uow.payment_transactions.get("tbk-1") == transaction(order)

    # Listado de órdenes

    @pytest.fixture
    def listed(self, seeded: None, new_uow: NewUow) -> list[Order]:
        """Seis órdenes guardadas en desorden, devueltas como deben listarse. Cuatro se crearon
        en el mismo instante: entre ellas decide el id."""
        same_time = sorted(
            [new_order(), paid(), dispatched(), cancelled()], key=lambda o: o.id.value, reverse=True
        )
        newest = order_created_at(NOW + timedelta(microseconds=1))
        oldest = order_created_at(NOW - timedelta(microseconds=1))
        with new_uow() as uow:
            for order in (same_time[2], oldest, same_time[0], newest, same_time[3], same_time[1]):
                uow.orders.add(order)
            uow.commit()
        return [newest, *same_time, oldest]

    def test_orders_are_listed_newest_first_with_all_their_data(
        self, new_uow: NewUow, listed: list[Order]
    ):
        with new_uow() as uow:
            found = uow.orders.newest_first((), None, 10)
            assert [order_values(order) for order in found] == [order_values(o) for o in listed]
            assert uow.orders.get(listed[0].id) is found[0]

    @pytest.mark.parametrize("size", [1, 2, 3, 4, 6])
    def test_each_page_follows_the_last_order_of_the_previous_one(
        self, new_uow: NewUow, listed: list[Order], size: int
    ):
        """También cuando el corte cae entre órdenes creadas en el mismo instante."""
        seen: list[OrderId] = []
        after: Order | None = None
        while True:
            with new_uow() as uow:
                page = uow.orders.newest_first((), after, size)
            if not page:
                break
            assert len(page) <= size
            seen += [order.id for order in page]
            after = page[-1]
        assert seen == [order.id for order in listed]

    def test_a_new_order_does_not_move_the_next_page(self, new_uow: NewUow, listed: list[Order]):
        newer = order_created_at(NOW + timedelta(seconds=1))
        with new_uow() as uow:
            first = uow.orders.newest_first((), None, 3)
            uow.orders.add(newer)
            uow.commit()
        with new_uow() as uow:
            second = uow.orders.newest_first((), first[-1], 3)
            assert [o.id for o in [*first, *second]] == [order.id for order in listed]
        with new_uow() as uow:
            assert uow.orders.newest_first((), None, 1)[0].id == newer.id

    def test_orders_are_listed_by_one_or_several_statuses(
        self, new_uow: NewUow, listed: list[Order]
    ):
        for wanted in (
            [OrderStatus.PENDING_PAYMENT],
            [OrderStatus.CANCELLED, OrderStatus.IN_DISPATCH, OrderStatus.CANCELLED],
            [OrderStatus.RETURNED],
        ):
            with new_uow() as uow:
                found = uow.orders.newest_first(wanted, None, 10)
            assert [o.id for o in found] == [o.id for o in listed if o.status in wanted]

    def test_the_position_holds_when_its_order_leaves_the_status(
        self, new_uow: NewUow, listed: list[Order]
    ):
        pending = [order for order in listed if order.status is OrderStatus.PENDING_PAYMENT]
        with new_uow() as uow:
            last = uow.orders.get_for_update(pending[0].id)
            assert last is not None
            last.cancel(CancelReason.CUSTOMER)
            uow.commit()
        with new_uow() as uow:
            after = uow.orders.get(pending[0].id)
            found = uow.orders.newest_first([OrderStatus.PENDING_PAYMENT], after, 10)
            assert [order.id for order in found] == [order.id for order in pending[1:]]

    # Órdenes

    @pytest.mark.usefixtures("seeded")
    @pytest.mark.parametrize(
        "build",
        [
            new_order,
            paying,
            paid,
            dispatched,
            failed,
            failed_and_returned,
            delivered,
            retracted,
            returned,
            cancelled,
        ],
    )
    def test_an_order_keeps_its_lines_and_lifecycle_data(self, new_uow: NewUow, build):
        order = build()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.orders.get(order.id)
            assert loaded is not None
            assert order_values(loaded) == order_values(order)
            assert [line.sku for line in loaded.lines] == [MUG, TSHIRT]
            assert loaded.pull_events() == []

    @pytest.mark.usefixtures("seeded")
    def test_order_transitions_are_saved(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.commit()
        with new_uow() as uow:
            locked = uow.orders.get_for_update(order.id)
            assert locked is not None
            assert uow.orders.get(order.id) is locked
            pay(locked)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.orders.get(order.id)
            assert loaded is not None
            assert order_values(loaded) == order_values(locked)

    @pytest.mark.usefixtures("seeded")
    def test_lock_expired_unpaid_returns_only_overdue_pending_orders_oldest_first(
        self, new_uow: NewUow
    ):
        # new_order vence en NOW + payment_window; los otros estados no están pendientes.
        overdue = [order_created_at(NOW - timedelta(minutes=m)) for m in (1, 3, 2)]
        in_time = order_created_at(NOW + timedelta(minutes=1))
        # Con un pago en curso no vence, aunque su plazo haya terminado.
        others = [paying(), paid(), cancelled()]
        with new_uow() as uow:
            for order in [*overdue, in_time, *others]:
                uow.orders.add(order)
            uow.commit()
        deadline = NOW + POLICY.payment_window
        with new_uow() as uow:
            locked = uow.orders.lock_expired_unpaid(deadline, 10)
            assert [order.id for order in locked] == [overdue[1].id, overdue[2].id, overdue[0].id]
            assert [order_values(order) for order in locked] == [
                order_values(overdue[1]),
                order_values(overdue[2]),
                order_values(overdue[0]),
            ]
            assert uow.orders.get(overdue[1].id) is locked[0]
        with new_uow() as uow:
            assert [o.id for o in uow.orders.lock_expired_unpaid(deadline, 2)] == [
                overdue[1].id,
                overdue[2].id,
            ]
        with new_uow() as uow:
            assert uow.orders.lock_expired_unpaid(NOW, 10) == []

    @pytest.mark.usefixtures("seeded")
    def test_orders_from_lock_expired_unpaid_can_be_changed(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.commit()
        after = NOW + POLICY.payment_window
        with new_uow() as uow:
            (locked,) = uow.orders.lock_expired_unpaid(after, 10)
            locked.expire(after)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.orders.get(order.id)
            assert loaded is not None
            assert loaded.cancel_reason is CancelReason.PAYMENT_EXPIRED
            assert uow.orders.lock_expired_unpaid(after, 10) == []

    @pytest.mark.usefixtures("seeded")
    def test_lock_expired_unpaid_after_an_unlocked_read_is_refused(self, new_uow: NewUow):
        order = new_order()
        with new_uow() as uow:
            uow.orders.add(order)
            uow.commit()
        with new_uow() as uow:
            uow.orders.get(order.id)
            with pytest.raises(PersistenceUsageError, match="bloquéalo antes de leerlo"):
                uow.orders.lock_expired_unpaid(NOW + POLICY.payment_window, 10)

    # Carritos

    @pytest.mark.usefixtures("seeded")
    def test_a_cart_keeps_its_items_in_order(self, new_uow: NewUow):
        cart = Cart.create(CartId.new(), NOW, CART_POLICY)
        cart.add_item(MUG, Quantity(1), clp("4990"), NOW, CART_POLICY)
        cart.add_item(TSHIRT, Quantity(2), clp("9990"), NOW, CART_POLICY)
        with new_uow() as uow:
            uow.carts.add(cart)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.carts.get(cart.id)
            assert loaded is not None
            assert cart_values(loaded) == cart_values(cart)

    @pytest.mark.usefixtures("seeded")
    def test_cart_changes_and_checkout_are_saved(self, new_uow: NewUow):
        cart = Cart.create(CartId.new(), NOW, CART_POLICY)
        cart.add_item(TSHIRT, Quantity(1), clp("9990"), NOW, CART_POLICY)
        cart.add_item(MUG, Quantity(1), clp("4990"), NOW, CART_POLICY)
        with new_uow() as uow:
            uow.carts.add(cart)
            uow.commit()

        later = NOW + timedelta(minutes=5)
        with new_uow() as uow:
            locked = uow.carts.get_for_update(cart.id)
            assert locked is not None
            assert uow.carts.get(cart.id) is locked
            locked.remove_item(TSHIRT, later, CART_POLICY)
            locked.add_item(TSHIRT, Quantity(3), clp("9990"), later, CART_POLICY)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.carts.get_for_update(cart.id)
            assert loaded is not None
            assert cart_values(loaded) == cart_values(locked)
            assert [item.sku for item in loaded.items] == [MUG, TSHIRT]

            order = Order.create(
                OrderId.new(),
                [OrderLine(i.sku, i.quantity, i.unit_price) for i in loaded.items],
                later,
                POLICY,
            )
            loaded.check_out(order, later)
            uow.orders.add(order)
            uow.commit()
        with new_uow() as uow:
            bought = uow.carts.get(cart.id)
            assert bought is not None
            assert cart_values(bought) == cart_values(loaded)
            assert bought.order_id == order.id

    def test_an_empty_cart_is_saved(self, new_uow: NewUow):
        cart = Cart.create(CartId.new(), NOW, CART_POLICY)
        with new_uow() as uow:
            uow.carts.add(cart)
            uow.commit()
        with new_uow() as uow:
            loaded = uow.carts.get(cart.id)
            assert loaded is not None
            assert loaded.items == ()

    @pytest.mark.usefixtures("seeded")
    def test_after_a_commit_aggregates_are_read_and_locked_again(self, new_uow: NewUow):
        with new_uow() as uow:
            first = uow.products.get_for_update(TSHIRT)
            assert first is not None
            first.reserve(Quantity(1), OrderId.new())
            uow.commit()

            second = uow.products.get_for_update(TSHIRT)
            assert second is not None
            assert second is not first
            assert second.stock.reserved == Quantity(1)
            second.reserve(Quantity(1), OrderId.new())
            uow.commit()
        with new_uow() as uow:
            loaded = uow.products.get(TSHIRT)
            assert loaded is not None
            assert loaded.stock.reserved == Quantity(2)

    # Outbox

    @pytest.mark.usefixtures("seeded")
    def test_commit_writes_the_events_to_the_outbox(self, new_uow: NewUow, outbox: Outbox):
        token = bind_request_id("req-2.2")
        try:
            with new_uow() as uow:
                products = uow.products.get_many_for_update([TSHIRT, MUG])
                order = new_order()
                for line in order.lines:
                    products[line.sku].reserve(line.quantity, order.id)
                pay(order)
                products[TSHIRT].increase_stock(Quantity(4))
                uow.orders.add(order)
                uow.commit()
                assert order.pull_events() == []
        finally:
            unbind_request_id(token)

        rows = outbox()
        assert len({row["event_id"] for row in rows}) == len(rows) == 5
        by_aggregate = [(row["aggregate_id"], row["event_type"]) for row in rows]
        order_events = [event for aggregate, event in by_aggregate if aggregate == str(order.id)]
        assert order_events == ["OrderCreated", "OrderPaid"]
        assert [event for aggregate, event in by_aggregate if aggregate == "TSH-001"] == [
            "StockReserved",
            "StockAdjusted",
        ]
        assert ("MUG-002", "StockReserved") in by_aggregate
        sources = {
            (row["event_type"], row["payload"]["source_order_id"])
            for row in rows
            if row["event_type"].startswith("Stock")
        }
        assert sources == {("StockReserved", str(order.id)), ("StockAdjusted", None)}
        assert {row["correlation_id"] for row in rows} == {"req-2.2"}
        paid_row = next(row for row in rows if row["event_type"] == "OrderPaid")
        assert paid_row["payload"] == {
            "order_id": str(order.id),
            "payment_ref": PAYMENT_REF,
            "total": "19970",
            "currency": "CLP",
        }
        assert all(row["event_version"] == 1 for row in rows)

    @pytest.mark.usefixtures("seeded")
    def test_discarded_changes_leave_no_events(self, new_uow: NewUow, outbox: Outbox):
        with new_uow() as uow:
            product = uow.products.get_for_update(TSHIRT)
            assert product is not None
            product.increase_stock(Quantity(1))
        assert outbox() == []

    @pytest.mark.usefixtures("seeded")
    def test_a_second_commit_writes_nothing_new(self, new_uow: NewUow, outbox: Outbox):
        with new_uow() as uow:
            product = uow.products.get_for_update(TSHIRT)
            assert product is not None
            product.increase_stock(Quantity(1))
            uow.commit()
            uow.commit()
        assert len(outbox()) == 1

    @pytest.mark.usefixtures("seeded")
    def test_reserving_more_than_available_changes_nothing(self, new_uow: NewUow):
        with new_uow() as uow:
            product = uow.products.get_for_update(TSHIRT)
            assert product is not None
            with pytest.raises(InsufficientStockError):
                product.reserve(Quantity(6), OrderId.new())
            uow.commit()
        with new_uow() as uow:
            loaded = uow.products.get(TSHIRT)
            assert loaded is not None
            assert product_values(loaded) == product_values(tshirt())
