"""Ciclo de vida de la orden (pago, despacho, entrega y retracto) sobre la unidad en memoria."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from orders_inventory.application.ports import (
    DuplicateAggregateError,
    InvalidPaymentTokenError,
    PaymentNotCompletedError,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
    PaymentTransactionStatus,
)
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    ConfirmPayment,
    CreateOrder,
    DispatchOrder,
    OrderItem,
    OrderView,
    cancel_order,
    confirm_payment,
    create_order,
    deliver_order,
    dispatch_order,
    get_order,
    open_payment_transactions,
    reconcile_payment,
    retract_order,
    start_payment,
)
from orders_inventory.domain.errors import (
    InvalidOrderError,
    InvalidOrderTransitionError,
    OrderNotFoundError,
    PaymentConflictError,
    RetractPeriodExpiredError,
)
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.application import fakes
from tests.unit.application.fakes import FakePaymentGateway, InMemoryStore, InMemoryUnitOfWork

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy(payment_window=timedelta(minutes=20))
SANTIAGO = OrderPolicy(legal_timezone=ZoneInfo("America/Santiago"))
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")
MISSING = "00000000-0000-0000-0000-000000000000"


def at(moment: datetime):
    return lambda: moment


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore(
        products={
            TSHIRT: Product(
                TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(5), Quantity(0))
            ),
            MUG: Product(MUG, "Taza", Money.of("4990", "CLP"), Stock(Quantity(3), Quantity(0))),
        }
    )


@pytest.fixture
def gateway(store: InMemoryStore) -> FakePaymentGateway:
    return FakePaymentGateway(store)


@pytest.fixture
def uow(store: InMemoryStore) -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork(store)


@pytest.fixture
def order_id(uow: InMemoryUnitOfWork) -> str:
    """Orden pendiente: 2 poleras y 1 taza (24970 CLP), con su stock reservado."""
    command = CreateOrder(
        idempotency_key="pedido-1",
        items=[OrderItem(sku="TSH-001", quantity=2), OrderItem(sku="MUG-002", quantity=1)],
    )
    return create_order(uow, command, POLICY, at(NOW)).order_id


def pay(uow, gateway, order_id: str, token: str, moment: datetime = NOW):
    return confirm_payment(uow, gateway, ConfirmPayment(order_id=order_id, token=token), at(moment))


def events(store: InMemoryStore) -> list[str]:
    return [row["event_type"] for row in store.outbox]


def refunds(store: InMemoryStore) -> list[str]:
    return [
        row["payload"]["reason"] for row in store.outbox if row["event_type"] == "RefundRequested"
    ]


def stock(store: InMemoryStore, sku: Sku) -> tuple[int, int]:
    product_stock = store.products[sku].stock
    return product_stock.on_hand.value, product_stock.reserved.value


def paid_order(uow, gateway, order_id: str) -> str:
    pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))
    return order_id


def in_dispatch(uow, gateway, order_id: str) -> str:
    paid_order(uow, gateway, order_id)
    dispatch_order(
        uow, DispatchOrder(order_id=order_id, courier="Starken", tracking_number="ST-1"), POLICY
    )
    return order_id


def delivered(uow, gateway, order_id: str, moment: datetime = NOW) -> str:
    in_dispatch(uow, gateway, order_id)
    deliver_order(uow, order_id, SANTIAGO, at(moment))
    return order_id


def another_order(uow: InMemoryUnitOfWork) -> str:
    items = [OrderItem(sku="MUG-002", quantity=1)]
    command = CreateOrder(idempotency_key="pedido-2", items=items)
    return create_order(uow, command, POLICY, at(NOW)).order_id


def status_of(store: InMemoryStore, token: str) -> PaymentTransactionStatus:
    return store.payment_transactions[token].status


# Inicio del pago


def test_starting_a_payment_creates_a_transaction_for_the_total(uow, store, gateway, order_id):
    view = start_payment(uow, gateway, order_id, at(NOW))

    assert gateway.created == [(order_id, Money.of("24970", "CLP"))]
    assert (view.token, view.url, view.amount, view.currency, view.expires_at) == (
        "tbk-1",
        "/pagar",
        "24970",
        "CLP",
        fakes.GATEWAY_EXPIRES_AT,
    )
    assert store.payment_transactions == {
        "tbk-1": PaymentTransaction("tbk-1", order_id, Decimal("24970"), "CLP", NOW)
    }
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert events(store) == ["OrderCreated"]


def test_each_attempt_creates_another_transaction(uow, store, gateway, order_id):
    tokens = [start_payment(uow, gateway, order_id, at(NOW)).token for _ in range(2)]

    assert tokens == ["tbk-1", "tbk-2"] == list(open_payment_transactions(uow))


def test_an_order_that_cannot_be_paid_starts_no_transaction(uow, store, gateway, order_id):
    with pytest.raises(InvalidOrderTransitionError, match="El plazo de pago de la orden"):
        start_payment(uow, gateway, order_id, at(NOW + POLICY.payment_window))
    cancel_order(uow, CancelOrder(order_id=order_id, reason="CUSTOMER"))
    with pytest.raises(InvalidOrderTransitionError, match="no se puede iniciar su pago"):
        start_payment(uow, gateway, order_id, at(NOW))
    with pytest.raises(OrderNotFoundError):
        start_payment(uow, gateway, MISSING, at(NOW))
    with pytest.raises(InvalidOrderError):
        start_payment(uow, gateway, "no-es-uuid", at(NOW))

    assert gateway.created == []
    assert store.payment_transactions == {}


# Pago


def test_an_approved_payment_on_time_pays_the_order(uow, store, gateway, order_id):
    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id, "WP-1"))

    assert (view.result, view.payment_ref) == ("ACCEPTED", "WP-1")
    assert (view.order.status, view.order.payment_ref) == ("AWAITING_DISPATCH", "WP-1")
    assert store.payments["WP-1"] == PaymentRecord(
        "WP-1", order_id, Decimal("24970"), "CLP", PaymentResult.ACCEPTED, NOW
    )
    assert events(store) == ["OrderCreated", "OrderPaid"]
    assert stock(store, TSHIRT) == (5, 2)
    assert gateway.committed == ["tbk-ok"]
    assert status_of(store, "tbk-ok") is PaymentTransactionStatus.REGISTERED


def test_another_amount_is_refunded_and_the_order_can_be_paid_again(uow, store, gateway, order_id):
    wrong = gateway.approve("tbk-mal", order_id, charged=Money.of("24969", "CLP"))

    view = pay(uow, gateway, order_id, wrong)

    assert (view.result, view.order.status) == ("REFUND_REQUESTED", "PENDING_PAYMENT")
    assert store.payments["ref-tbk-mal"] == PaymentRecord(
        "ref-tbk-mal", order_id, Decimal("24969"), "CLP", PaymentResult.REFUND_REQUESTED, NOW
    )
    refund = store.outbox[-1]["payload"]
    assert (refund["reason"], refund["amount"]) == ("AMOUNT_MISMATCH", "24969")
    assert stock(store, TSHIRT) == (5, 2)

    retry = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))

    assert (retry.result, retry.order.status) == ("ACCEPTED", "AWAITING_DISPATCH")


def test_the_same_confirmation_again_changes_nothing(uow, store, gateway, order_id):
    first = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))
    commits = uow.commits

    again = pay(uow, gateway, order_id, "tbk-ok", NOW + timedelta(hours=1))

    assert again == first
    assert uow.commits == commits
    assert events(store) == ["OrderCreated", "OrderPaid"]
    assert list(store.payments) == ["ref-tbk-ok"]


def test_a_late_payment_expires_the_order_and_asks_for_a_refund_once(uow, store, gateway, order_id):
    """Simétrico al rechazo tardío: sin esperar al job, la orden se vence y libera su reserva."""
    late = NOW + POLICY.payment_window
    token = gateway.approve("tbk-tarde", order_id)

    first = pay(uow, gateway, order_id, token, late)
    again = pay(uow, gateway, order_id, token, late)

    assert first.result == again.result == "REFUND_REQUESTED"
    assert (first.order.status, first.order.cancel_reason) == ("CANCELLED", "PAYMENT_EXPIRED")
    assert events(store) == ["OrderCreated", "OrderCancelled", "RefundRequested"]
    assert refunds(store) == ["LATE_PAYMENT"]
    assert store.payments["ref-tbk-tarde"].result is PaymentResult.REFUND_REQUESTED
    assert stock(store, TSHIRT) == (5, 0)
    assert stock(store, MUG) == (3, 0)


def test_a_payment_one_second_before_the_deadline_is_accepted(uow, store, gateway, order_id):
    """Un segundo antes del plazo se acepta: el vencimiento empieza justo en ``pay_until``."""
    just_in_time = NOW + POLICY.payment_window - timedelta(seconds=1)

    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id), just_in_time)

    assert (view.result, view.order.status) == ("ACCEPTED", "AWAITING_DISPATCH")
    assert stock(store, TSHIRT) == (5, 2)


def test_a_second_payment_of_a_paid_order_is_refunded(uow, store, gateway, order_id):
    paid_order(uow, gateway, order_id)

    view = pay(uow, gateway, order_id, gateway.approve("tbk-otro", order_id))

    assert view.result == "REFUND_REQUESTED"
    assert (view.order.status, view.order.payment_ref) == ("AWAITING_DISPATCH", "ref-tbk-ok")
    assert refunds(store) == ["DUPLICATE_PAYMENT"]


def test_a_payment_in_time_for_a_cancelled_order_is_refunded_as_cancelled(
    uow, store, gateway, order_id
):
    """No fue tardío: la orden ya estaba cancelada."""
    cancel_order(uow, CancelOrder(order_id=order_id, reason="CUSTOMER"))

    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))

    assert (view.result, view.order.status, view.order.cancel_reason) == (
        "REFUND_REQUESTED",
        "CANCELLED",
        "CUSTOMER",
    )
    assert refunds(store) == ["ORDER_CANCELLED"]


def test_an_approval_after_a_rejection_is_refunded_as_cancelled(uow, store, gateway, order_id):
    pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id))

    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))

    assert (view.result, view.order.cancel_reason) == ("REFUND_REQUESTED", "PAYMENT_REJECTED")
    assert refunds(store) == ["ORDER_CANCELLED"]


def test_a_late_payment_for_an_order_the_store_cancelled_keeps_its_reason(
    uow, store, gateway, order_id
):
    cancel_order(uow, CancelOrder(order_id=order_id, reason="STORE"))

    view = pay(
        uow, gateway, order_id, gateway.approve("tbk-ok", order_id), NOW + POLICY.payment_window
    )

    assert (view.order.status, view.order.cancel_reason) == ("CANCELLED", "STORE")
    assert refunds(store) == ["ORDER_CANCELLED"]


def test_a_rejected_payment_cancels_the_order_and_releases_stock(uow, store, gateway, order_id):
    view = pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id))

    assert view.result == "REJECTED"
    assert (view.order.status, view.order.cancel_reason) == ("CANCELLED", "PAYMENT_REJECTED")
    assert stock(store, TSHIRT) == (5, 0)
    assert stock(store, MUG) == (3, 0)
    assert store.payments["ref-tbk-no"].result is PaymentResult.REJECTED
    assert store.payments["ref-tbk-no"].amount == Decimal(0)


def test_a_rejection_after_the_deadline_cancels_as_expired(uow, store, gateway, order_id):
    late = NOW + POLICY.payment_window

    view = pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id), late)

    assert (view.result, view.order.cancel_reason) == ("REJECTED", "PAYMENT_EXPIRED")
    assert stock(store, TSHIRT) == (5, 0)


def test_a_rejection_of_a_paid_order_is_only_recorded(uow, store, gateway, order_id):
    paid_order(uow, gateway, order_id)
    before = events(store)

    view = pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id))

    assert (view.result, view.order.status) == ("REJECTED", "AWAITING_DISPATCH")
    assert events(store) == before
    assert store.payments["ref-tbk-no"].result is PaymentResult.REJECTED


def test_a_payment_applied_without_its_record_is_recorded_as_accepted(
    uow, store, gateway, order_id
):
    paid_order(uow, gateway, order_id)
    del store.payments["ref-tbk-ok"]
    before = events(store)

    view = pay(uow, gateway, order_id, "tbk-ok")

    assert view.result == "ACCEPTED"
    assert events(store) == before
    assert store.payments["ref-tbk-ok"].result is PaymentResult.ACCEPTED


def test_a_reference_recorded_for_another_order_is_a_conflict(uow, store, gateway, order_id):
    other = another_order(uow)
    pay(uow, gateway, other, gateway.approve("tbk-ok", other))

    with pytest.raises(PaymentConflictError, match="ya está registrado para otra orden"):
        pay(uow, gateway, order_id, gateway.approve("tbk-2", order_id, "ref-tbk-ok"))
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"


def test_a_transaction_of_another_order_is_refused_before_charging(uow, store, gateway, order_id):
    other = another_order(uow)
    token = gateway.approve("tbk-ajeno", other)

    with pytest.raises(PaymentConflictError, match="se creó para otra orden"):
        pay(uow, gateway, order_id, token)

    assert gateway.committed == []
    assert store.payments == {}


def test_a_gateway_that_answers_for_another_order_is_a_conflict(uow, store, gateway, order_id):
    """La tienda creó la transacción para esta orden, pero la pasarela dice que es de otra."""
    gateway.approve("tbk-ajeno", MISSING)
    token = gateway.register("tbk-ajeno", order_id)

    with pytest.raises(PaymentConflictError, match=f"corresponde a la orden {MISSING}"):
        pay(uow, gateway, order_id, token)

    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert store.payments == {}
    assert events(store) == ["OrderCreated"]


def test_payment_errors(uow, store, gateway, order_id):
    for unknown in ("desconocido", "a\x00b", "\ud800"):
        with pytest.raises(InvalidPaymentTokenError, match="ninguna transacción de pago"):
            pay(uow, gateway, order_id, unknown)
    with pytest.raises(OrderNotFoundError):
        pay(uow, gateway, MISSING, gateway.approve("tbk-ok", MISSING))
    with pytest.raises(InvalidOrderError):
        pay(uow, gateway, "no-es-uuid", "tbk-ok")
    assert gateway.committed == []  # nunca se le pidió cobrar a la pasarela
    assert store.payments == {}


def test_without_an_answer_of_the_customer_nothing_is_recorded(uow, store, gateway, order_id):
    token = gateway.register("tbk-1", order_id)

    with pytest.raises(PaymentNotCompletedError):
        pay(uow, gateway, order_id, token)

    assert store.payments == {}
    assert status_of(store, token) is PaymentTransactionStatus.OPEN


def test_the_payment_time_is_read_with_the_order_locked(uow, store, gateway, order_id):
    calls: list[str] = []

    def clock() -> datetime:
        calls.append(f"lock:{len(uow.orders.tracker.aggregates())}")
        return NOW

    token = gateway.approve("tbk-ok", order_id)
    confirm_payment(uow, gateway, ConfirmPayment(order_id=order_id, token=token), clock)

    assert calls == ["lock:1"]


# Conciliación


def charge_without_recording(gateway: FakePaymentGateway, token: str) -> str:
    """La pasarela cobró, pero la tienda falló antes de registrarlo."""
    gateway.commit(token)
    return token


def reconcile(uow, gateway, token: str, moment: datetime = NOW):
    return reconcile_payment(uow, gateway, token, at(moment))


def test_an_unrecorded_charge_is_applied_once(uow, store, gateway, order_id):
    token = charge_without_recording(gateway, gateway.approve("tbk-ok", order_id))
    assert list(open_payment_transactions(uow)) == [token]

    view = reconcile(uow, gateway, token)

    assert view is not None
    assert (view.result, view.payment_ref, view.order.status) == (
        "ACCEPTED",
        "ref-tbk-ok",
        "AWAITING_DISPATCH",
    )
    assert list(open_payment_transactions(uow)) == []
    assert status_of(store, token) is PaymentTransactionStatus.REGISTERED
    # El cliente vuelve después: recibe lo registrado, sin otro pago.
    assert pay(uow, gateway, order_id, token) == view
    assert reconcile(uow, gateway, token) == view
    assert events(store) == ["OrderCreated", "OrderPaid"]


def test_an_unrecorded_charge_found_after_the_deadline_is_refunded(uow, store, gateway, order_id):
    token = charge_without_recording(gateway, gateway.approve("tbk-ok", order_id))

    view = reconcile(uow, gateway, token, NOW + POLICY.payment_window)

    assert view is not None
    assert (view.result, view.order.cancel_reason) == ("REFUND_REQUESTED", "PAYMENT_EXPIRED")
    assert refunds(store) == ["LATE_PAYMENT"]


def test_an_unrecorded_rejection_cancels_the_order(uow, store, gateway, order_id):
    token = charge_without_recording(gateway, gateway.reject("tbk-no", order_id))

    view = reconcile(uow, gateway, token)

    assert view is not None
    assert (view.result, view.order.cancel_reason) == ("REJECTED", "PAYMENT_REJECTED")


def test_a_transaction_that_can_still_be_confirmed_is_left_alone(uow, store, gateway, order_id):
    """La conciliación nunca cobra: un pago aprobado sin confirmar sigue en manos del cliente."""
    token = gateway.approve("tbk-ok", order_id)

    assert reconcile(uow, gateway, token) is None

    assert gateway.committed == []
    assert status_of(store, token) is PaymentTransactionStatus.OPEN
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"


def test_an_expired_transaction_is_closed_without_touching_the_order(uow, store, gateway, order_id):
    token = gateway.register("tbk-1", order_id)
    gateway.expired.add(token)

    assert reconcile(uow, gateway, token) is None

    assert status_of(store, token) is PaymentTransactionStatus.ABANDONED
    assert list(open_payment_transactions(uow)) == []
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert store.payments == {}


def test_an_unknown_transaction_cannot_be_reconciled(uow, gateway):
    with pytest.raises(InvalidPaymentTokenError):
        reconcile(uow, gateway, "desconocido")


# Despacho, entrega y retracto


def test_dispatch_consumes_the_reservation(uow, store, gateway, order_id):
    paid_order(uow, gateway, order_id)

    view = dispatch_order(
        uow, DispatchOrder(order_id=order_id, courier="Starken", tracking_number="ST-1"), POLICY
    )

    assert (view.status, view.courier, view.tracking_number) == ("IN_DISPATCH", "Starken", "ST-1")
    assert stock(store, TSHIRT) == (3, 0)
    assert stock(store, MUG) == (2, 0)
    assert events(store)[-1] == "OrderDispatched"


def test_an_unpaid_order_cannot_be_dispatched(uow, store, order_id):
    with pytest.raises(InvalidOrderTransitionError):
        dispatch_order(
            uow, DispatchOrder(order_id=order_id, courier="Starken", tracking_number="1"), POLICY
        )
    with pytest.raises(InvalidOrderError, match="courier"):
        dispatch_order(
            uow, DispatchOrder(order_id=order_id, courier=" ", tracking_number="1"), POLICY
        )
    assert stock(store, TSHIRT) == (5, 2)


def test_delivery_sets_the_retract_deadline_in_the_legal_timezone(uow, store, gateway, order_id):
    # 23:30 del 11 en Santiago (UTC-3 en verano) ya es el 12 en UTC: el plazo se cuenta
    # desde la fecha chilena.
    delivered_at = datetime(2026, 12, 12, 2, 30, tzinfo=UTC)

    delivered(uow, gateway, order_id, delivered_at)

    view = get_order(uow, order_id)
    assert view.status == "DELIVERED"
    assert view.retract_until == datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    assert view.retract_until == SANTIAGO.retract_deadline(delivered_at)
    assert events(store)[-1] == "OrderDelivered"


def test_an_order_not_dispatched_cannot_be_delivered(uow, gateway, order_id):
    paid_order(uow, gateway, order_id)

    with pytest.raises(InvalidOrderTransitionError):
        deliver_order(uow, order_id, SANTIAGO, at(NOW))


def test_a_retract_on_time_returns_the_units_and_refunds(uow, store, gateway, order_id):
    delivered(uow, gateway, order_id)
    deadline = get_order(uow, order_id).retract_until
    assert deadline is not None

    view = retract_order(uow, order_id, at(deadline - timedelta(microseconds=1)))

    assert view.status == "RETURNED"
    assert stock(store, TSHIRT) == (5, 0)
    assert stock(store, MUG) == (3, 0)
    assert events(store)[-2:] == ["OrderReturned", "RefundRequested"]
    assert refunds(store) == ["RETRACT"]


def test_a_late_retract_changes_nothing(uow, store, gateway, order_id):
    delivered(uow, gateway, order_id)
    deadline = get_order(uow, order_id).retract_until
    assert deadline is not None

    with pytest.raises(RetractPeriodExpiredError):
        retract_order(uow, order_id, at(deadline))
    assert get_order(uow, order_id).status == "DELIVERED"
    assert stock(store, TSHIRT) == (3, 0)


@pytest.mark.parametrize(
    "run",
    [
        lambda uow: dispatch_order(
            uow, DispatchOrder(order_id=MISSING, courier="Starken", tracking_number="1"), POLICY
        ),
        lambda uow: deliver_order(uow, MISSING, SANTIAGO),
        lambda uow: retract_order(uow, MISSING),
    ],
    ids=["dispatch", "deliver", "retract"],
)
def test_a_missing_order_is_not_found(uow, run):
    with pytest.raises(OrderNotFoundError):
        run(uow)


# La vista de la orden


def test_the_view_carries_the_lifecycle_data_through_json(uow, gateway, order_id):
    delivered(uow, gateway, order_id)
    view = get_order(uow, order_id)

    assert OrderView.from_json(json.loads(json.dumps(view.to_json()))) == view
    assert (view.payment_ref, view.courier, view.cancel_reason) == ("ref-tbk-ok", "Starken", None)


def test_a_view_stored_before_the_lifecycle_fields_still_loads(uow, order_id):
    stored = get_order(uow, order_id).to_json()
    for name in ("payment_ref", "courier", "tracking_number", "retract_until", "cancel_reason"):
        del stored[name]

    view = OrderView.from_json(stored)

    assert view == get_order(uow, order_id)
    assert OrderId.parse(view.order_id)


# Respaldo de la restricción única de la referencia


def recorded_meanwhile(store: InMemoryStore, record: PaymentRecord | None) -> type:
    """Repositorio que, como una confirmación simultánea, registra la referencia tras claim."""

    class Racing(fakes.InMemoryPaymentRepository):
        def claim(self, payment_ref: str) -> PaymentRecord | None:
            found = super().claim(payment_ref)
            if record is not None and len(self.claimed) == 1:
                store.payments[payment_ref] = record
            return found

    return Racing


def test_if_another_confirmation_recorded_it_first_its_result_is_returned(
    store, gateway, order_id, monkeypatch
):
    winner = PaymentRecord(
        "ref-tbk-ok", order_id, Decimal("24970"), "CLP", PaymentResult.REFUND_REQUESTED, NOW
    )
    monkeypatch.setattr(fakes, "InMemoryPaymentRepository", recorded_meanwhile(store, winner))
    uow = InMemoryUnitOfWork(store)

    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))

    assert (view.result, view.order.status) == ("REFUND_REQUESTED", "PENDING_PAYMENT")
    assert events(store) == ["OrderCreated"]
    assert store.payments == {"ref-tbk-ok": winner}


def test_another_duplicate_on_payment_is_not_hidden(store, gateway, order_id, monkeypatch):
    def failing_commit() -> None:
        raise DuplicateAggregateError("La orden ya existe")

    uow = InMemoryUnitOfWork(store)
    monkeypatch.setattr(uow, "commit", failing_commit)

    with pytest.raises(DuplicateAggregateError, match="La orden ya existe"):
        pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))
