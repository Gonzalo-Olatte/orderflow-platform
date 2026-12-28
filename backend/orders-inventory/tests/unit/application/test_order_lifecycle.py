"""Ciclo de vida de la orden (pago, despacho, entrega y retracto) sobre la unidad en memoria."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Self
from zoneinfo import ZoneInfo

import pytest

from orders_inventory.application.ports import (
    GatewayPayment,
    InvalidPaymentTokenError,
    PaymentGatewayUnavailableError,
    PaymentNotCompletedError,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
)
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    ConfirmPayment,
    CreateOrder,
    DispatchOrder,
    FailDelivery,
    OrderItem,
    OrderView,
    cancel_order,
    confirm_payment,
    create_order,
    deliver_order,
    dispatch_order,
    expire_unpaid_orders,
    fail_delivery,
    get_order,
    payments_in_progress,
    receive_return,
    reconcile_payment,
    retract_order,
    start_payment,
)
from orders_inventory.domain.errors import (
    InvalidOrderError,
    InvalidOrderTransitionError,
    OrderNotFoundError,
    PaymentConflictError,
    PaymentInProgressError,
    PaymentMismatchError,
    RetractPeriodExpiredError,
)
from orders_inventory.domain.order import OrderId, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from tests.unit.application.fakes import FakePaymentGateway, InMemoryStore, InMemoryUnitOfWork

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
POLICY = OrderPolicy(payment_window=timedelta(minutes=20))
SANTIAGO = OrderPolicy(retract_days=10, legal_timezone=ZoneInfo("America/Santiago"))
TSHIRT, MUG = Sku("TSH-001"), Sku("MUG-002")
MISSING = "00000000-0000-0000-0000-000000000000"
PLACED = ["StockReserved", "StockReserved", "OrderCreated"]
"""Lo que publica crear la orden de ``order_id``: sus dos productos reservados y la orden."""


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


def in_progress(uow: InMemoryUnitOfWork) -> list[str]:
    return [transaction.token for transaction in payments_in_progress(uow)]


def registered_ref(store: InMemoryStore, token: str) -> str | None:
    return store.payment_transactions[token].payment_ref


# Inicio del pago


def test_starting_a_payment_creates_a_transaction_for_the_total(uow, store, gateway, order_id):
    view = start_payment(uow, gateway, order_id, at(NOW))

    assert gateway.created == [(order_id, Money.of("24970", "CLP"))]
    assert (view.token, view.url, view.amount, view.currency, view.expires_at) == (
        "tbk-1",
        "/pagar",
        "24970",
        "CLP",
        NOW + POLICY.payment_window,  # antes de que venza en la pasarela
    )
    assert store.payment_transactions == {
        "tbk-1": PaymentTransaction("tbk-1", order_id, Decimal("24970"), "CLP", NOW)
    }
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert events(store) == PLACED


def test_the_transaction_can_end_before_the_term_of_the_order(uow, gateway, order_id):
    gateway.expires_at = NOW + timedelta(minutes=5)

    assert start_payment(uow, gateway, order_id, at(NOW)).expires_at == NOW + timedelta(minutes=5)


def test_each_attempt_creates_another_transaction(uow, store, gateway, order_id):
    tokens = [start_payment(uow, gateway, order_id, at(NOW)).token for _ in range(2)]

    assert tokens == ["tbk-1", "tbk-2"] == list(store.payment_transactions)
    assert in_progress(uow) == []  # crear una transacción no toma el pago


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
    assert events(store) == [*PLACED, "OrderPaid"]
    assert stock(store, TSHIRT) == (5, 2)
    assert gateway.committed == ["tbk-ok"]
    assert registered_ref(store, "tbk-ok") == "WP-1"
    assert in_progress(uow) == []


def test_the_same_confirmation_again_changes_nothing(uow, store, gateway, order_id):
    first = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id))
    commits = uow.commits

    again = pay(uow, gateway, order_id, "tbk-ok", NOW + timedelta(hours=1))

    assert again == first
    assert uow.commits == commits
    assert gateway.committed == ["tbk-ok"]  # ni siquiera se le pregunta a la pasarela
    assert events(store) == [*PLACED, "OrderPaid"]
    assert list(store.payments) == ["ref-tbk-ok"]


def test_a_payment_one_second_before_the_deadline_is_accepted(uow, store, gateway, order_id):
    """Un segundo antes del plazo se acepta: el vencimiento empieza justo en ``pay_until``."""
    just_in_time = NOW + POLICY.payment_window - timedelta(seconds=1)

    view = pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id), just_in_time)

    assert (view.result, view.order.status) == ("ACCEPTED", "AWAITING_DISPATCH")
    assert stock(store, TSHIRT) == (5, 2)


def assert_never_charged(gateway, store, token: str) -> None:
    assert token not in gateway.committed
    assert registered_ref(store, token) is None
    assert refunds(store) == []


def test_from_the_deadline_on_nothing_is_charged(uow, store, gateway, order_id):
    token = gateway.approve("tbk-tarde", order_id)

    with pytest.raises(InvalidOrderTransitionError, match="El plazo de pago de la orden"):
        pay(uow, gateway, order_id, token, NOW + POLICY.payment_window)

    assert_never_charged(gateway, store, token)
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"  # la vence el job


def test_a_paid_order_is_not_charged_again(uow, store, gateway, order_id):
    paid_order(uow, gateway, order_id)
    token = gateway.approve("tbk-otro", order_id)

    with pytest.raises(InvalidOrderTransitionError, match="está AWAITING_DISPATCH"):
        pay(uow, gateway, order_id, token)

    assert_never_charged(gateway, store, token)
    assert get_order(uow, order_id).payment_ref == "ref-tbk-ok"


@pytest.mark.parametrize("close", ["cliente", "rechazo", "vencimiento"])
def test_a_cancelled_order_is_not_charged(uow, store, gateway, order_id, close):
    if close == "cliente":
        cancel_order(uow, CancelOrder(order_id=order_id, reason="CUSTOMER"))
    elif close == "rechazo":
        pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id))
    else:
        expire_unpaid_orders(uow, clock=at(NOW + POLICY.payment_window))
    token = gateway.approve("tbk-ok", order_id)

    with pytest.raises(InvalidOrderTransitionError, match="está CANCELLED"):
        pay(uow, gateway, order_id, token)

    assert_never_charged(gateway, store, token)


def test_a_rejected_payment_cancels_the_order_and_releases_stock(uow, store, gateway, order_id):
    before = len(events(store))
    view = pay(uow, gateway, order_id, gateway.reject("tbk-no", order_id))

    assert events(store)[before:] == ["StockReleased", "StockReleased", "OrderCancelled"]
    assert view.result == "REJECTED"
    assert (view.order.status, view.order.cancel_reason) == ("CANCELLED", "PAYMENT_REJECTED")
    assert stock(store, TSHIRT) == (5, 0)
    assert stock(store, MUG) == (3, 0)
    assert store.payments["ref-tbk-no"].result is PaymentResult.REJECTED
    assert store.payments["ref-tbk-no"].amount == Decimal(0)
    assert pay(uow, gateway, order_id, "tbk-no") == view


def test_a_reference_recorded_for_another_order_is_a_conflict(uow, store, gateway, order_id):
    other = another_order(uow)
    pay(uow, gateway, other, gateway.approve("tbk-ok", other))

    with pytest.raises(PaymentMismatchError, match="ya está registrado para otra orden"):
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

    with pytest.raises(PaymentMismatchError, match=f"corresponde a la orden {MISSING}"):
        pay(uow, gateway, order_id, token)

    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert store.payments == {}
    assert events(store) == PLACED


def test_a_gateway_that_charges_another_amount_is_a_conflict(uow, store, gateway, order_id):
    """La transacción se creó por el total: es una falla de la pasarela, no un pago válido.

    El pago sigue en curso para que se vea en cada conciliación y nadie cobre otra vez.
    """
    token = gateway.approve("tbk-mal", order_id, charged=Money.of("24969", "CLP"))

    with pytest.raises(PaymentMismatchError, match=r"cobró 24969 CLP .* que vale 24970 CLP"):
        pay(uow, gateway, order_id, token)

    assert in_progress(uow) == [token]
    assert store.payments == {}
    assert events(store) == PLACED


def test_a_rejection_that_charged_is_a_failure_of_the_gateway(
    uow, store, gateway, order_id, monkeypatch
):
    token = gateway.register("tbk-no", order_id)
    payment = GatewayPayment("WP-1", False, order_id, Money.of(1, "CLP"))
    monkeypatch.setattr(gateway, "commit", lambda _: payment)

    with pytest.raises(PaymentMismatchError, match=r"rechazó el pago WP-1 .* pero cobró 1 CLP"):
        pay(uow, gateway, order_id, token)

    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert in_progress(uow) == [token]


def test_the_gateway_is_called_outside_the_unit_of_work(uow, store, gateway, order_id, monkeypatch):
    """Con una transacción abierta, una pasarela lenta mantendría ocupada la conexión."""
    entered: list[str] = []
    for name in ("create", "commit"):
        real = getattr(gateway, name)

        def outside(*args: object, real=real) -> object:
            assert entered.count("entra") == entered.count("sale")
            return real(*args)

        monkeypatch.setattr(gateway, name, outside)

    class Watched(InMemoryUnitOfWork):
        def __enter__(self) -> Self:
            entered.append("entra")
            return super().__enter__()

        def __exit__(self, *error: Any) -> None:
            entered.append("sale")
            super().__exit__(*error)

    uow = Watched(store)

    token = start_payment(uow, gateway, order_id, at(NOW)).token
    pay(uow, gateway, order_id, gateway.approve(token, order_id))

    assert entered.count("entra") == 4  # dos al crear, dos al cobrar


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


@pytest.mark.parametrize("error", [PaymentNotCompletedError, InvalidPaymentTokenError])
def test_a_payment_that_ended_without_charge_leaves_the_order_free(
    uow, store, gateway, order_id, monkeypatch, error
):
    """El cliente no respondió, la transacción venció o la pasarela no la reconoce."""

    def refuse(token: str) -> None:
        raise error("no se cobró")

    token = gateway.register("tbk-1", order_id)
    with monkeypatch.context() as patch:
        patch.setattr(gateway, "commit", refuse)
        with pytest.raises(error):
            pay(uow, gateway, order_id, token)

    assert store.payments == {}
    assert in_progress(uow) == []
    # Se puede pagar con otra transacción.
    assert pay(uow, gateway, order_id, gateway.approve("tbk-ok", order_id)).result == "ACCEPTED"


def test_the_payment_time_is_read_with_the_order_locked(uow, store, gateway, order_id):
    calls: list[str] = []

    def clock() -> datetime:
        calls.append(f"lock:{len(uow.orders.tracker.aggregates())}")
        return NOW

    token = gateway.approve("tbk-ok", order_id)
    confirm_payment(uow, gateway, ConfirmPayment(order_id=order_id, token=token), clock)

    assert calls == ["lock:1", "lock:1"]  # al tomar el pago y al registrarlo


# Pago en curso


@pytest.fixture
def halfway(uow, gateway, order_id, monkeypatch) -> str:
    """Un pago a medias: la orden lo tomó y la pasarela no respondió. Devuelve su token."""

    def down(token: str) -> None:
        raise PaymentGatewayUnavailableError("La pasarela no responde")

    token: str = gateway.approve("tbk-ok", order_id)
    with monkeypatch.context() as patch:
        patch.setattr(gateway, "commit", down)
        with pytest.raises(PaymentGatewayUnavailableError):
            pay(uow, gateway, order_id, token)
    return token


def test_while_a_payment_is_in_progress_the_order_cannot_change(
    uow, store, gateway, order_id, halfway
):
    other = gateway.approve("tbk-otro", order_id)

    with pytest.raises(PaymentInProgressError):
        cancel_order(uow, CancelOrder(order_id=order_id, reason="CUSTOMER"))
    with pytest.raises(PaymentInProgressError):
        start_payment(uow, gateway, order_id, at(NOW))
    with pytest.raises(PaymentInProgressError):
        pay(uow, gateway, order_id, other)
    assert expire_unpaid_orders(uow, clock=at(NOW + timedelta(hours=1))) == ()

    assert_never_charged(gateway, store, other)
    assert in_progress(uow) == [halfway]
    assert get_order(uow, order_id).payment_in_progress
    assert stock(store, TSHIRT) == (5, 2)


def test_the_customer_can_finish_the_payment_after_the_deadline(
    uow, store, gateway, order_id, halfway
):
    """Se tomó a tiempo: el plazo ya no importa."""
    view = pay(uow, gateway, order_id, halfway, NOW + timedelta(hours=1))

    assert (view.result, view.order.status) == ("ACCEPTED", "AWAITING_DISPATCH")


# Conciliación


def reconcile(uow, gateway, token: str, moment: datetime = NOW):
    transaction = uow.store.payment_transactions[token]
    return reconcile_payment(uow, gateway, transaction, at(moment))


def test_a_payment_halfway_is_finished_once_even_after_the_deadline(
    uow, store, gateway, order_id, halfway
):
    late = NOW + timedelta(hours=1)

    view = reconcile(uow, gateway, halfway, late)

    assert view is not None
    assert (view.result, view.payment_ref, view.order.status) == (
        "ACCEPTED",
        "ref-tbk-ok",
        "AWAITING_DISPATCH",
    )
    assert in_progress(uow) == []
    assert store.payments["ref-tbk-ok"].received_at == late
    # El cliente vuelve después: recibe lo registrado, sin otro pago.
    assert pay(uow, gateway, order_id, halfway) == view
    assert reconcile(uow, gateway, halfway) == view
    assert events(store) == [*PLACED, "OrderPaid"]


def test_a_payment_that_was_not_charged_releases_the_order(uow, store, gateway, order_id, halfway):
    del gateway.payments[halfway]  # la transacción venció en la pasarela

    assert reconcile(uow, gateway, halfway) is None

    assert in_progress(uow) == []
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"
    assert store.payments == {}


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


def test_a_failed_delivery_refunds_and_restocks_when_the_package_comes_back(
    uow, store, gateway, order_id
):
    paid_order(uow, gateway, order_id)
    dispatch_order(
        uow, DispatchOrder(order_id=order_id, courier="Starken", tracking_number="ST-1"), POLICY
    )

    failed = fail_delivery(uow, FailDelivery(order_id=order_id, reason="REFUSED"))

    assert (failed.status, failed.delivery_failure_reason) == ("DELIVERY_FAILED", "REFUSED")
    assert OrderView.from_json(json.loads(json.dumps(failed.to_json()))) == failed
    assert (stock(store, TSHIRT), stock(store, MUG)) == ((3, 0), (2, 0))
    assert events(store)[-1] == "OrderDeliveryFailed"
    assert refunds(store) == []

    returned = receive_return(uow, order_id)

    assert (returned.status, returned.delivery_failure_reason) == ("RETURNED", "REFUSED")
    assert (stock(store, TSHIRT), stock(store, MUG)) == ((5, 0), (3, 0))
    assert refunds(store) == ["DELIVERY_FAILED"]


def test_a_package_lost_on_the_way_back_refunds_once_and_restocks_if_it_appears(
    uow, store, gateway, order_id
):
    paid_order(uow, gateway, order_id)
    dispatch_order(
        uow, DispatchOrder(order_id=order_id, courier="Starken", tracking_number="ST-1"), POLICY
    )
    fail_delivery(uow, FailDelivery(order_id=order_id, reason="REFUSED"))

    lost = fail_delivery(uow, FailDelivery(order_id=order_id, reason="LOST"))

    assert (lost.status, lost.delivery_failure_reason) == ("DELIVERY_FAILED", "LOST")
    assert (stock(store, TSHIRT), refunds(store)) == ((3, 0), ["DELIVERY_FAILED"])
    receive_return(uow, order_id)
    assert (stock(store, TSHIRT), refunds(store)) == ((5, 0), ["DELIVERY_FAILED"])


def test_an_unknown_failure_reason_changes_nothing(uow, store, gateway, order_id):
    message = "no permitido: 'OTRO' .use LOST, REFUSED, UNREACHABLE.$"
    with pytest.raises(InvalidOrderError, match=message):
        fail_delivery(uow, FailDelivery(order_id=order_id, reason="OTRO"))
    assert get_order(uow, order_id).status == "PENDING_PAYMENT"


def test_a_retract_on_time_waits_for_the_product(uow, store, gateway, order_id):
    delivered(uow, gateway, order_id)
    deadline = get_order(uow, order_id).retract_until
    assert deadline is not None

    view = retract_order(uow, order_id, at(deadline - timedelta(microseconds=1)))

    assert view.status == "RETURN_PENDING"
    assert stock(store, TSHIRT) == (3, 0)
    assert stock(store, MUG) == (2, 0)
    assert events(store)[-1] == "OrderRetracted"
    assert refunds(store) == []


def test_receiving_the_return_restocks_and_refunds_only_once(uow, store, gateway, order_id):
    delivered(uow, gateway, order_id)
    retract_order(uow, order_id, at(NOW))

    view = receive_return(uow, order_id)

    assert view.status == "RETURNED"
    assert view == get_order(uow, order_id)
    with pytest.raises(InvalidOrderTransitionError):
        receive_return(uow, order_id)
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
        lambda uow: fail_delivery(uow, FailDelivery(order_id=MISSING, reason="LOST")),
        lambda uow: retract_order(uow, MISSING),
        lambda uow: receive_return(uow, MISSING),
    ],
    ids=["dispatch", "deliver", "fail-delivery", "retract", "receive-return"],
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
    for name in (
        "payment_ref",
        "courier",
        "tracking_number",
        "retract_until",
        "cancel_reason",
        "delivery_failure_reason",
    ):
        del stored[name]

    view = OrderView.from_json(stored)

    assert view == get_order(uow, order_id)
    assert OrderId.parse(view.order_id)
