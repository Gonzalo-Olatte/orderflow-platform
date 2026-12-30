import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from orders_inventory.domain.errors import (
    InvalidOrderError,
    InvalidOrderTransitionError,
    PaymentInProgressError,
    PaymentMismatchError,
    RetractPeriodExpiredError,
)
from orders_inventory.domain.events import (
    OrderCancelled,
    OrderDelivered,
    OrderDeliveryFailed,
    OrderDispatched,
    OrderLineSnapshot,
    OrderPaid,
    OrderRetracted,
    OrderReturned,
    RefundRequested,
)
from orders_inventory.domain.order import (
    PLATFORM_MAX_ORDER_LINES,
    CancelReason,
    DeliveryFailureReason,
    Order,
    OrderId,
    OrderLine,
    OrderPolicy,
    OrderStatus,
    Shipment,
)
from orders_inventory.domain.value_objects import Money
from tests.unit.domain.helpers import (
    DELIVERED_AT,
    NOW,
    ORDER_ID,
    PAYMENT_REF,
    POLICY,
    SHIPMENT,
    new_order,
    order_in,
    order_line,
    raises_exactly,
)

PAY_UNTIL = NOW + timedelta(minutes=20)
# Entregada el 10-12 a las 15:00 (UTC): el día 10 de plazo es el 20-12 y vence a su medianoche.
RETRACT_UNTIL = datetime(2026, 12, 21, tzinfo=UTC)
SANTIAGO = ZoneInfo("America/Santiago")
CHILE = OrderPolicy(retract_days=10, legal_timezone=SANTIAGO)
NAIVE = datetime(2026, 12, 8, 15, 0)
NAIVE_MESSAGE = "El instante debe tener zona horaria: 2026-12-08T15:00:00"
ALL_STATUSES = list(OrderStatus)
PAID_STATUSES = [
    OrderStatus.AWAITING_DISPATCH,
    OrderStatus.IN_DISPATCH,
    OrderStatus.DELIVERY_FAILED,
    OrderStatus.DELIVERED,
    OrderStatus.RETURN_PENDING,
    OrderStatus.RETURNED,
]


IN_PROGRESS = f"La orden {ORDER_ID} tiene un pago en curso: hay que esperar su resultado"
TOKEN = "tbk-1"


def paying(*lines: OrderLine) -> Order:
    """Orden pendiente con un pago en curso."""
    order = new_order(*lines)
    order.begin_payment(TOKEN, NOW)
    order.pull_events()
    return order


def refund_fields(event: RefundRequested) -> tuple[str, str, str, str, str]:
    return (event.order_id, event.payment_ref, event.amount, event.currency, event.reason)


class TestOrderId:
    def test_new_ids_are_unique(self):
        assert OrderId.new() != OrderId.new()

    def test_parse_round_trip(self):
        raw = str(uuid.uuid4())
        assert str(OrderId.parse(raw)) == raw

    def test_parse_rejects_invalid(self):
        with raises_exactly(InvalidOrderError, "Identificador de orden inválido: 'no-es-un-uuid'"):
            OrderId.parse("no-es-un-uuid")


class TestOrderLine:
    def test_subtotal(self):
        assert order_line(quantity=3, price="19.99").subtotal == Money.of("59.97", "USD")

    def test_requires_at_least_one_unit(self):
        with raises_exactly(
            InvalidOrderError, "La línea de TSH-001 debe tener al menos una unidad"
        ):
            order_line(quantity=0)


class TestOrderPolicy:
    def test_defaults_are_20_minutes_to_pay_and_30_days_to_retract_in_utc(self):
        policy = OrderPolicy()
        assert policy.payment_window == timedelta(minutes=20)
        assert policy.retract_days == 30
        assert policy.legal_timezone is UTC

    def test_accepts_short_positive_periods(self):
        policy = OrderPolicy(
            payment_window=timedelta(seconds=1), retract_days=1, legal_timezone=SANTIAGO
        )
        assert (policy.payment_window, policy.retract_days, policy.legal_timezone) == (
            timedelta(seconds=1),
            1,
            SANTIAGO,
        )

    @pytest.mark.parametrize(
        ("window", "text"), [(timedelta(0), "0:00:00"), (timedelta(minutes=-1), "-1 day, 23:59:00")]
    )
    def test_payment_window_must_be_positive(self, window, text):
        with raises_exactly(InvalidOrderError, f"La ventana de pago debe ser positiva: {text}"):
            OrderPolicy(payment_window=window)

    @pytest.mark.parametrize("days", [0, -1, True, 1.5, "10", timedelta(days=10)])
    def test_retract_days_must_be_a_positive_whole_number(self, days):
        message = f"El plazo de retracto debe ser un número positivo de días: {days!r}"
        with raises_exactly(InvalidOrderError, message):
            OrderPolicy(retract_days=days)

    def test_legal_timezone_must_be_a_tzinfo(self):
        message = "La zona horaria legal no es válida: 'America/Santiago'"
        with raises_exactly(InvalidOrderError, message):
            OrderPolicy(legal_timezone="America/Santiago")  # type: ignore[arg-type]


class TestRetractDeadline:
    """Días corridos desde el día siguiente a la entrega; vence a la medianoche del último."""

    @pytest.mark.parametrize(
        ("policy", "delivered_at", "deadline"),
        [
            pytest.param(POLICY, DELIVERED_AT, RETRACT_UNTIL, id="utc"),
            pytest.param(
                POLICY,
                datetime(2026, 12, 10, 23, 59, 59, 999999, tzinfo=UTC),
                RETRACT_UNTIL,
                id="utc-ultimo-instante-del-dia",
            ),
            pytest.param(
                CHILE,
                datetime(2026, 12, 10, 15, tzinfo=SANTIAGO),
                datetime(2026, 12, 21, 3, tzinfo=UTC),
                id="chile-verano",
            ),
            pytest.param(
                CHILE,
                datetime(2026, 12, 11, 2, tzinfo=UTC),
                datetime(2026, 12, 21, 3, tzinfo=UTC),
                id="chile-usa-la-fecha-local-no-la-utc",
            ),
            pytest.param(
                CHILE,
                datetime(2026, 12, 10, 3, tzinfo=UTC),
                datetime(2026, 12, 21, 3, tzinfo=UTC),
                id="chile-entrega-a-medianoche",
            ),
            pytest.param(
                CHILE,
                datetime(2026, 12, 10, 2, 59, 59, 999999, tzinfo=UTC),
                datetime(2026, 12, 20, 3, tzinfo=UTC),
                id="chile-entrega-un-instante-antes-de-medianoche",
            ),
            pytest.param(
                CHILE,
                datetime(2027, 3, 24, 12, tzinfo=SANTIAGO),
                datetime(2027, 4, 4, 4, tzinfo=UTC),
                id="chile-vence-el-dia-que-se-atrasa-la-hora",
            ),
            pytest.param(
                CHILE,
                datetime(2027, 8, 25, 12, tzinfo=SANTIAGO),
                datetime(2027, 9, 5, 4, tzinfo=UTC),
                id="chile-vence-cuando-no-existe-la-medianoche",
            ),
            pytest.param(
                OrderPolicy(retract_days=90),
                DELIVERED_AT,
                datetime(2027, 3, 11, tzinfo=UTC),
                id="ampliado-a-90-dias",
            ),
        ],
    )
    def test_ends_at_midnight_of_the_last_day(self, policy, delivered_at, deadline):
        result = policy.retract_deadline(delivered_at)
        assert result == deadline
        assert result.tzinfo is UTC

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            POLICY.retract_deadline(NAIVE)


class TestShipment:
    def test_strips_both_fields(self):
        shipment = Shipment(courier="  Chilexpress ", tracking_number=" CX-99  ")
        assert (shipment.courier, shipment.tracking_number) == ("Chilexpress", "CX-99")

    @pytest.mark.parametrize("courier", ["", "   ", None, 7])
    def test_rejects_missing_courier(self, courier):
        with raises_exactly(InvalidOrderError, "El courier del despacho no puede estar vacío"):
            Shipment(courier=courier, tracking_number="ST-1")

    @pytest.mark.parametrize(
        ("courier", "tracking_number"), [("Star\x00ken", "ST-1"), ("Starken", "ST\n1")]
    )
    def test_rejects_control_characters(self, courier, tracking_number):
        with raises_exactly(
            InvalidOrderError, "Los datos del despacho tienen caracteres de control"
        ):
            Shipment(courier=courier, tracking_number=tracking_number)

    @pytest.mark.parametrize("tracking_number", ["", "   ", None, 7])
    def test_rejects_missing_tracking_number(self, tracking_number):
        with raises_exactly(InvalidOrderError, "El número de seguimiento no puede estar vacío"):
            Shipment(courier="Starken", tracking_number=tracking_number)


class TestOrderCreation:
    def test_new_order_waits_for_payment_and_holds_stock(self):
        order = new_order()
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pay_until == PAY_UNTIL
        assert order.holds_stock
        assert order.payment_ref is None
        assert order.shipment is None
        assert order.retract_until is None
        assert order.cancel_reason is None

    def test_payment_window_comes_from_the_policy(self):
        policy = OrderPolicy(payment_window=timedelta(minutes=5))
        order = Order.create(OrderId.new(), [order_line()], NOW, policy)
        assert order.pay_until == NOW + timedelta(minutes=5)

    def test_accepts_any_time_zone(self):
        santiago = timezone(timedelta(hours=-3))
        order = Order.create(OrderId.new(), [order_line()], NOW.astimezone(santiago), POLICY)
        assert order.pay_until == PAY_UNTIL

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            Order.create(OrderId.new(), [order_line()], NAIVE, POLICY)

    def test_exposes_id_lines_and_currency(self):
        first, second = order_line("AAA-1"), order_line("BBB-2")
        order = new_order(first, second)
        assert order.id == ORDER_ID
        assert order.lines == (first, second)
        assert order.currency == "USD"

    def test_total_sums_subtotals(self):
        order = new_order(order_line("AAA-1", 2, "10.50"), order_line("BBB-2", 1, "4.00"))
        assert order.total == Money.of("25.00", "USD")

    def test_requires_lines(self):
        with raises_exactly(InvalidOrderError, "La orden debe tener al menos una línea"):
            Order(OrderId.new(), [], created_at=NOW, pay_until=PAY_UNTIL)

    def test_rejects_repeated_sku(self):
        with raises_exactly(
            InvalidOrderError, "Cada SKU puede aparecer en una sola línea de la orden"
        ):
            new_order(order_line("AAA-1"), order_line("aaa-1"))

    def test_rejects_mixed_currencies(self):
        with raises_exactly(
            InvalidOrderError, "Todas las líneas deben usar la misma moneda: ['EUR', 'USD']"
        ):
            new_order(order_line("AAA-1", currency="USD"), order_line("BBB-2", currency="EUR"))

    def test_accepts_any_iterable_of_lines(self):
        order = Order(
            OrderId.new(), (item for item in [order_line()]), created_at=NOW, pay_until=PAY_UNTIL
        )
        assert len(order.lines) == 1

    def test_accepts_lines_up_to_the_platform_limit(self):
        assert PLATFORM_MAX_ORDER_LINES == 150
        order = new_order(*(order_line(f"SKU-{n}") for n in range(150)))
        assert len(order.lines) == 150

    def test_rejects_one_line_over_the_platform_limit(self):
        with raises_exactly(InvalidOrderError, "La orden admite hasta 150 líneas: tiene 151"):
            new_order(*(order_line(f"SKU-{n}") for n in range(151)))


class TestOrderRehydration:
    def test_a_saved_order_over_the_limit_can_still_be_read(self):
        """Bajar el tope no puede dejar ilegibles las órdenes guardadas antes."""
        lines = [order_line(f"SKU-{n}") for n in range(151)]
        assert len(Order(ORDER_ID, lines, created_at=NOW, pay_until=PAY_UNTIL).lines) == 151

    def test_rebuilds_every_field_without_events(self):
        order = Order(
            ORDER_ID,
            [order_line()],
            created_at=NOW,
            pay_until=PAY_UNTIL,
            status=OrderStatus.RETURNED,
            payment_ref=PAYMENT_REF,
            shipment=SHIPMENT,
            retract_until=RETRACT_UNTIL,
            cancel_reason=None,
        )
        assert (order.status, order.payment_ref, order.shipment, order.retract_until) == (
            OrderStatus.RETURNED,
            PAYMENT_REF,
            SHIPMENT,
            RETRACT_UNTIL,
        )
        assert order.pull_events() == []

    def test_rebuilds_an_order_with_its_payment_in_progress(self):
        """Si se perdiera al leerla, la orden se podría cancelar mientras se cobra."""
        order = Order(
            ORDER_ID, [order_line()], created_at=NOW, pay_until=PAY_UNTIL, payment_token=TOKEN
        )
        assert order.payment_token == TOKEN
        with raises_exactly(PaymentInProgressError, IN_PROGRESS):
            order.cancel(CancelReason.CUSTOMER)

    def test_rebuilds_a_cancelled_order(self):
        order = Order(
            ORDER_ID,
            [order_line()],
            created_at=NOW,
            pay_until=PAY_UNTIL,
            status=OrderStatus.CANCELLED,
            cancel_reason=CancelReason.STORE,
        )
        assert order.cancel_reason is CancelReason.STORE

    @pytest.mark.parametrize(
        ("status", "missing"),
        [
            (OrderStatus.AWAITING_DISPATCH, "la referencia de pago"),
            (OrderStatus.IN_DISPATCH, "la referencia de pago, el despacho"),
            (
                OrderStatus.DELIVERED,
                "la referencia de pago, el despacho, el plazo de retracto",
            ),
            (
                OrderStatus.RETURN_PENDING,
                "la referencia de pago, el despacho, el plazo de retracto",
            ),
            (
                OrderStatus.DELIVERY_FAILED,
                "la referencia de pago, el despacho, el motivo de la entrega fallida",
            ),
            (
                OrderStatus.RETURNED,
                "la referencia de pago, el despacho, "
                "el plazo de retracto o el motivo de la entrega fallida",
            ),
            (OrderStatus.CANCELLED, "el motivo de cancelación"),
        ],
    )
    def test_requires_the_data_of_its_status(self, status, missing):
        message = f"La orden {ORDER_ID} en estado {status} requiere {missing}"
        with raises_exactly(InvalidOrderError, message):
            Order(ORDER_ID, [order_line()], created_at=NOW, pay_until=PAY_UNTIL, status=status)

    def test_delivered_order_needs_only_the_retract_deadline_when_the_rest_is_there(self):
        message = f"La orden {ORDER_ID} en estado DELIVERED requiere el plazo de retracto"
        with raises_exactly(InvalidOrderError, message):
            Order(
                ORDER_ID,
                [order_line()],
                created_at=NOW,
                pay_until=PAY_UNTIL,
                status=OrderStatus.DELIVERED,
                payment_ref=PAYMENT_REF,
                shipment=SHIPMENT,
            )

    def test_a_returned_order_may_come_from_a_failed_delivery(self):
        order = Order(
            ORDER_ID,
            [order_line()],
            created_at=NOW,
            pay_until=PAY_UNTIL,
            status=OrderStatus.RETURNED,
            payment_ref=PAYMENT_REF,
            shipment=SHIPMENT,
            delivery_failure_reason=DeliveryFailureReason.LOST,
        )
        assert (order.retract_until, order.delivery_failure_reason) == (
            None,
            DeliveryFailureReason.LOST,
        )

    @pytest.mark.parametrize(
        ("status", "retract_until"),
        [
            (OrderStatus.IN_DISPATCH, None),
            (OrderStatus.DELIVERED, RETRACT_UNTIL),
            (OrderStatus.RETURNED, RETRACT_UNTIL),
        ],
    )
    def test_a_delivered_or_travelling_order_has_no_failure_reason(self, status, retract_until):
        message = (
            f"La orden {ORDER_ID} en estado {status} no puede tener el motivo de la "
            "entrega fallida: se entregó o sigue en camino"
        )
        with raises_exactly(InvalidOrderError, message):
            Order(
                ORDER_ID,
                [order_line()],
                created_at=NOW,
                pay_until=PAY_UNTIL,
                status=status,
                payment_ref=PAYMENT_REF,
                shipment=SHIPMENT,
                retract_until=retract_until,
                delivery_failure_reason=DeliveryFailureReason.LOST,
            )

    def test_an_order_keeps_when_it_was_created(self):
        order = new_order()
        order.cancel(CancelReason.CUSTOMER)
        assert order.created_at == NOW

    def test_rejects_a_naive_creation_date(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            Order(OrderId.new(), [order_line()], created_at=NAIVE, pay_until=PAY_UNTIL)

    def test_rejects_a_naive_payment_deadline(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            Order(OrderId.new(), [order_line()], created_at=NOW, pay_until=NAIVE)

    def test_rejects_a_naive_retract_deadline(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            Order(
                OrderId.new(),
                [order_line()],
                created_at=NOW,
                pay_until=PAY_UNTIL,
                retract_until=NAIVE,
            )


class TestHoldsStock:
    @pytest.mark.parametrize(
        ("status", "holds"),
        [
            (OrderStatus.PENDING_PAYMENT, True),
            (OrderStatus.AWAITING_DISPATCH, True),
            (OrderStatus.IN_DISPATCH, False),
            (OrderStatus.DELIVERED, False),
            (OrderStatus.DELIVERY_FAILED, False),
            (OrderStatus.RETURN_PENDING, False),
            (OrderStatus.RETURNED, False),
            (OrderStatus.CANCELLED, False),
        ],
    )
    def test_only_unpaid_or_undispatched_orders_hold_stock(self, status, holds):
        assert order_in(status).holds_stock is holds


class TestPaymentDeadline:
    def test_not_expired_one_second_before(self):
        assert not new_order().payment_expired(PAY_UNTIL - timedelta(seconds=1))

    def test_expired_exactly_at_the_deadline(self):
        assert new_order().payment_expired(PAY_UNTIL)

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            new_order().payment_expired(NAIVE)


class TestRequirePayable:
    def test_a_pending_order_within_its_term_can_start_a_payment(self):
        order = new_order()
        events = len(order.pull_events())

        order.require_payable(PAY_UNTIL - timedelta(seconds=1))

        assert events == 1
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pull_events() == []

    def test_the_term_ends_exactly_at_the_deadline(self):
        message = f"El plazo de pago de la orden {ORDER_ID} terminó el {PAY_UNTIL.isoformat()}"
        with raises_exactly(InvalidOrderTransitionError, message):
            new_order().require_payable(PAY_UNTIL)

    @pytest.mark.parametrize("status", [*PAID_STATUSES, OrderStatus.CANCELLED])
    def test_an_order_that_does_not_wait_for_its_payment_cannot_start_one(self, status):
        message = f"La orden {ORDER_ID} está {status}: no se puede iniciar su pago"
        with raises_exactly(InvalidOrderTransitionError, message):
            order_in(status).require_payable(NOW)

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            new_order().require_payable(NAIVE)


class TestBeginPayment:
    def test_leaves_the_payment_in_progress_without_changing_the_status(self):
        order = new_order()
        order.pull_events()

        order.begin_payment(TOKEN, PAY_UNTIL - timedelta(seconds=1))

        assert order.payment_token == TOKEN
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.holds_stock
        assert order.pull_events() == []

    def test_is_refused_from_the_deadline_on(self):
        order = new_order()
        message = f"El plazo de pago de la orden {ORDER_ID} terminó el {PAY_UNTIL.isoformat()}"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.begin_payment(TOKEN, PAY_UNTIL)
        assert order.payment_token is None

    @pytest.mark.parametrize("status", [*PAID_STATUSES, OrderStatus.CANCELLED])
    def test_is_refused_if_the_order_does_not_wait_for_its_payment(self, status):
        order = order_in(status)
        message = f"La orden {ORDER_ID} está {status}: no se puede iniciar su pago"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.begin_payment(TOKEN, NOW)
        assert order.payment_token is None

    def test_only_one_payment_at_a_time(self):
        order = paying()
        with raises_exactly(PaymentInProgressError, IN_PROGRESS):
            order.begin_payment("tbk-2", NOW)
        with raises_exactly(PaymentInProgressError, IN_PROGRESS):
            order.require_payable(NOW)
        assert order.payment_token == TOKEN

    def test_the_same_payment_again_changes_nothing_even_after_the_deadline(self):
        order = paying()

        order.begin_payment(TOKEN, PAY_UNTIL + timedelta(hours=1))

        assert order.payment_token == TOKEN


class TestReleasePayment:
    def test_the_order_waits_for_another_payment(self):
        order = paying()

        order.release_payment(TOKEN)

        assert order.payment_token is None
        assert order.status is OrderStatus.PENDING_PAYMENT
        order.begin_payment("tbk-2", NOW)
        assert order.payment_token == "tbk-2"

    def test_another_token_does_not_release_the_payment_in_progress(self):
        order = paying()
        order.release_payment("tbk-2")
        assert order.payment_token == TOKEN


class TestConfirmPayment:
    def test_pays_the_order(self):
        order = paying(order_line(quantity=2, price="19.99"))
        order.confirm_payment(f"  {PAYMENT_REF} ", order.total)

        assert order.status is OrderStatus.AWAITING_DISPATCH
        assert (order.payment_ref, order.payment_token) == (PAYMENT_REF, None)
        assert order.holds_stock
        (event,) = order.pull_events()
        assert isinstance(event, OrderPaid)
        assert (event.order_id, event.payment_ref, event.total, event.currency) == (
            str(ORDER_ID),
            PAYMENT_REF,
            "39.98",
            "USD",
        )

    @pytest.mark.parametrize("status", ALL_STATUSES)
    def test_requires_a_payment_in_progress(self, status):
        order = order_in(status)
        message = f"La orden {ORDER_ID} no tiene un pago en curso"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.confirm_payment("WP-0002", order.total)
        assert order.status is status
        assert order.pull_events() == []

    @pytest.mark.parametrize(
        ("amount", "currency"), [("39.97", "USD"), ("39.99", "USD"), ("39.98", "EUR")]
    )
    def test_another_amount_or_currency_is_a_failure_of_the_gateway(self, amount, currency):
        order = paying(order_line(quantity=2, price="19.99"))
        message = (
            f"El pago {PAYMENT_REF} cobró {amount} {currency} por la orden {ORDER_ID}, "
            "que vale 39.98 USD"
        )
        with raises_exactly(PaymentMismatchError, message):
            order.confirm_payment(PAYMENT_REF, Money.of(amount, currency))

        assert order.status is OrderStatus.PENDING_PAYMENT
        assert (order.payment_ref, order.payment_token) == (None, TOKEN)
        assert order.pull_events() == []

    @pytest.mark.parametrize("payment_ref", ["", "   ", None, 7])
    def test_requires_a_payment_reference(self, payment_ref):
        order = paying()
        with raises_exactly(InvalidOrderError, "La referencia de pago no puede estar vacía"):
            order.confirm_payment(payment_ref, order.total)
        assert order.payment_token == TOKEN
        assert order.pull_events() == []


class TestRejectPayment:
    def test_cancels_without_refund(self):
        order = paying()
        order.reject_payment()

        assert order.status is OrderStatus.CANCELLED
        assert order.cancel_reason is CancelReason.PAYMENT_REJECTED
        assert order.payment_token is None
        (event,) = order.pull_events()
        assert isinstance(event, OrderCancelled)
        assert event.reason == "PAYMENT_REJECTED"

    @pytest.mark.parametrize("status", ALL_STATUSES)
    def test_requires_a_payment_in_progress(self, status):
        order = order_in(status)
        message = f"La orden {ORDER_ID} no tiene un pago en curso"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.reject_payment()
        assert order.status is status


class TestPaymentInProgress:
    """Mientras se cobra, nada puede dejar a la orden sin esperar ese pago."""

    def test_the_order_does_not_expire(self):
        order = paying()
        with raises_exactly(PaymentInProgressError, IN_PROGRESS):
            order.expire(PAY_UNTIL)
        assert order.status is OrderStatus.PENDING_PAYMENT

    @pytest.mark.parametrize("reason", [CancelReason.CUSTOMER, CancelReason.STORE])
    def test_the_order_is_not_cancelled(self, reason):
        order = paying()
        with raises_exactly(PaymentInProgressError, IN_PROGRESS):
            order.cancel(reason)
        assert order.status is OrderStatus.PENDING_PAYMENT

    def test_once_released_the_order_expires_as_usual(self):
        order = paying()
        order.release_payment(TOKEN)
        order.expire(PAY_UNTIL)
        assert order.cancel_reason is CancelReason.PAYMENT_EXPIRED

    def test_once_released_the_order_is_cancelled_as_usual(self):
        order = paying()
        order.release_payment(TOKEN)
        order.cancel(CancelReason.STORE)
        assert order.cancel_reason is CancelReason.STORE


class TestExpire:
    def test_cancels_exactly_at_the_deadline(self):
        order = order_in(OrderStatus.PENDING_PAYMENT)
        order.expire(PAY_UNTIL)

        assert order.status is OrderStatus.CANCELLED
        assert order.cancel_reason is CancelReason.PAYMENT_EXPIRED
        (event,) = order.pull_events()
        assert isinstance(event, OrderCancelled)
        assert event.reason == "PAYMENT_EXPIRED"

    def test_cannot_expire_before_the_deadline(self):
        order = order_in(OrderStatus.PENDING_PAYMENT)
        message = f"La orden {ORDER_ID} tiene plazo de pago hasta 2026-12-08T15:20:00+00:00"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.expire(PAY_UNTIL - timedelta(seconds=1))
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pull_events() == []

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            order_in(OrderStatus.PENDING_PAYMENT).expire(NAIVE)


class TestCancel:
    @pytest.mark.parametrize("reason", [CancelReason.CUSTOMER, CancelReason.STORE])
    def test_unpaid_order_is_cancelled_without_refund(self, reason):
        order = new_order(order_line("AAA-1", 2, "5"), order_line("BBB-2", 1, "3"))
        order.pull_events()
        order.cancel(reason)

        assert order.status is OrderStatus.CANCELLED
        assert order.cancel_reason is reason
        assert not order.holds_stock
        (event,) = order.pull_events()
        assert isinstance(event, OrderCancelled)
        assert (event.order_id, event.reason, event.currency) == (str(ORDER_ID), reason, "USD")
        assert event.released == (
            OrderLineSnapshot(sku="AAA-1", quantity=2, unit_price="5.00"),
            OrderLineSnapshot(sku="BBB-2", quantity=1, unit_price="3.00"),
        )

    @pytest.mark.parametrize("reason", [CancelReason.CUSTOMER, CancelReason.STORE])
    def test_paid_order_is_cancelled_and_refunded(self, reason):
        order = order_in(OrderStatus.AWAITING_DISPATCH, order_line(quantity=3, price="7.50"))
        order.cancel(reason)

        cancelled, refunded = order.pull_events()
        assert isinstance(cancelled, OrderCancelled)
        assert isinstance(refunded, RefundRequested)
        assert refund_fields(refunded) == (
            str(ORDER_ID),
            PAYMENT_REF,
            "22.50",
            "USD",
            f"CANCELLED_{reason}",
        )

    @pytest.mark.parametrize(
        "reason",
        [CancelReason.PAYMENT_REJECTED, CancelReason.PAYMENT_EXPIRED, "CUSTOMER", None],
    )
    def test_only_customer_or_store_can_cancel(self, reason):
        order = order_in(OrderStatus.PENDING_PAYMENT)
        with raises_exactly(InvalidOrderError, f"Motivo de cancelación no permitido: {reason}"):
            order.cancel(reason)
        assert order.status is OrderStatus.PENDING_PAYMENT
        assert order.pull_events() == []


class TestDispatch:
    def test_hands_the_order_to_the_courier(self):
        order = order_in(OrderStatus.AWAITING_DISPATCH)
        order.dispatch(SHIPMENT, POLICY)

        assert order.status is OrderStatus.IN_DISPATCH
        assert order.shipment == SHIPMENT
        assert not order.holds_stock
        (event,) = order.pull_events()
        assert isinstance(event, OrderDispatched)
        assert (event.order_id, event.courier, event.tracking_number) == (
            str(ORDER_ID),
            "Starken",
            "ST-123",
        )

    def test_requires_a_shipment(self):
        order = order_in(OrderStatus.AWAITING_DISPATCH)
        with raises_exactly(InvalidOrderError, "El despacho debe ser un Shipment: 'Starken'"):
            order.dispatch("Starken", POLICY)  # type: ignore[arg-type]
        assert order.status is OrderStatus.AWAITING_DISPATCH


class TestDeliver:
    def test_opens_the_retract_period(self):
        order = order_in(OrderStatus.IN_DISPATCH)
        order.deliver(DELIVERED_AT, POLICY)

        assert order.status is OrderStatus.DELIVERED
        assert order.retract_until == RETRACT_UNTIL
        (event,) = order.pull_events()
        assert isinstance(event, OrderDelivered)
        assert (event.order_id, event.delivered_at, event.retract_until) == (
            str(ORDER_ID),
            DELIVERED_AT,
            RETRACT_UNTIL,
        )

    def test_retract_deadline_comes_from_the_policy(self):
        order = order_in(OrderStatus.IN_DISPATCH)
        order.deliver(datetime(2026, 12, 11, 2, tzinfo=UTC), CHILE)
        assert order.retract_until == datetime(2026, 12, 21, 3, tzinfo=UTC)

    def test_rejects_a_naive_instant(self):
        order = order_in(OrderStatus.IN_DISPATCH)
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            order.deliver(NAIVE, POLICY)
        assert order.status is OrderStatus.IN_DISPATCH


class TestRetract:
    def test_accepted_on_the_last_instant_of_the_period(self):
        order = order_in(
            OrderStatus.DELIVERED, order_line(quantity=2, price="19990", currency="CLP")
        )
        order.retract(RETRACT_UNTIL - timedelta(microseconds=1))

        assert order.status is OrderStatus.RETURN_PENDING
        (retracted,) = order.pull_events()  # sin reembolso: el producto no ha vuelto
        assert isinstance(retracted, OrderRetracted)
        assert retracted.order_id == str(ORDER_ID)

    def test_rejected_from_midnight_of_the_last_day(self):
        order = order_in(OrderStatus.DELIVERED)
        message = (
            f"El plazo de retracto de la orden {ORDER_ID} terminó el 2026-12-21T00:00:00+00:00"
        )
        with raises_exactly(RetractPeriodExpiredError, message):
            order.retract(RETRACT_UNTIL)
        assert order.status is OrderStatus.DELIVERED
        assert order.pull_events() == []

    def test_works_on_a_rehydrated_order(self):
        order = Order(
            ORDER_ID,
            [order_line()],
            created_at=NOW,
            pay_until=PAY_UNTIL,
            status=OrderStatus.DELIVERED,
            payment_ref="WP-0009",
            shipment=SHIPMENT,
            retract_until=RETRACT_UNTIL,
        )
        order.retract(NOW)
        order.receive_return()
        refunded = order.pull_events()[-1]
        assert isinstance(refunded, RefundRequested)
        assert refunded.payment_ref == "WP-0009"

    def test_rejects_a_naive_instant(self):
        with raises_exactly(InvalidOrderError, NAIVE_MESSAGE):
            order_in(OrderStatus.DELIVERED).retract(NAIVE)


class TestFailDelivery:
    @pytest.mark.parametrize(
        "reason", [DeliveryFailureReason.REFUSED, DeliveryFailureReason.UNREACHABLE]
    )
    def test_a_package_on_its_way_back_is_refunded_when_it_arrives(self, reason):
        order = order_in(OrderStatus.IN_DISPATCH)
        order.fail_delivery(reason)

        assert (order.status, order.delivery_failure_reason) == (
            OrderStatus.DELIVERY_FAILED,
            reason,
        )
        (failed,) = order.pull_events()
        assert isinstance(failed, OrderDeliveryFailed)
        assert (failed.order_id, failed.reason) == (str(ORDER_ID), reason.value)

        order.receive_return()
        assert order.status is OrderStatus.RETURNED
        returned, refunded = order.pull_events()
        assert isinstance(returned, OrderReturned)
        assert isinstance(refunded, RefundRequested)
        assert refunded.reason == "DELIVERY_FAILED"

    @pytest.mark.parametrize("status", [OrderStatus.IN_DISPATCH, OrderStatus.DELIVERY_FAILED])
    def test_a_lost_package_is_refunded_at_once_going_or_coming_back(self, status):
        order = order_in(status, order_line(quantity=2, price="19990", currency="CLP"))
        order.fail_delivery(DeliveryFailureReason.LOST)

        assert (order.status, order.delivery_failure_reason) == (
            OrderStatus.DELIVERY_FAILED,
            DeliveryFailureReason.LOST,
        )
        failed, refunded = order.pull_events()
        assert isinstance(failed, OrderDeliveryFailed)
        assert (failed.order_id, failed.reason) == (str(ORDER_ID), "LOST")
        assert isinstance(refunded, RefundRequested)
        assert refund_fields(refunded) == (
            str(ORDER_ID),
            PAYMENT_REF,
            "39980",
            "CLP",
            "DELIVERY_FAILED",
        )

    def test_rejects_an_unknown_reason(self):
        order = order_in(OrderStatus.IN_DISPATCH)
        with raises_exactly(InvalidOrderError, "Motivo de entrega fallida no permitido: LOST"):
            order.fail_delivery("LOST")  # type: ignore[arg-type]
        assert order.status is OrderStatus.IN_DISPATCH

    @pytest.mark.parametrize("reason", list(DeliveryFailureReason))
    def test_a_lost_package_cannot_fail_again(self, reason):
        order = order_in(OrderStatus.IN_DISPATCH)
        order.fail_delivery(DeliveryFailureReason.LOST)
        order.pull_events()
        message = f"La orden {ORDER_ID} no puede pasar de DELIVERY_FAILED a DELIVERY_FAILED"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.fail_delivery(reason)
        assert order.delivery_failure_reason is DeliveryFailureReason.LOST
        assert order.pull_events() == []

    def test_a_lost_package_that_appears_does_not_ask_for_another_refund(self):
        order = order_in(OrderStatus.IN_DISPATCH)
        order.fail_delivery(DeliveryFailureReason.LOST)
        order.pull_events()
        order.receive_return()

        assert order.status is OrderStatus.RETURNED
        assert [type(event).__name__ for event in order.pull_events()] == ["OrderReturned"]


class TestReceiveReturn:
    def test_closes_the_return_and_asks_for_the_refund(self):
        order = order_in(
            OrderStatus.RETURN_PENDING, order_line(quantity=2, price="19990", currency="CLP")
        )
        order.receive_return()

        assert order.status is OrderStatus.RETURNED
        returned, refunded = order.pull_events()
        assert isinstance(returned, OrderReturned)
        assert (returned.order_id, returned.currency) == (str(ORDER_ID), "CLP")
        assert returned.returned == (
            OrderLineSnapshot(sku="TSH-001", quantity=2, unit_price="19990"),
        )
        assert isinstance(refunded, RefundRequested)
        assert refund_fields(refunded) == (str(ORDER_ID), PAYMENT_REF, "39980", "CLP", "RETRACT")


def _transition(target: str) -> str:
    return f"no puede pasar de {{status}} a {target}"


ACTIONS: dict[str, tuple[Callable[[Order], object], set[OrderStatus], str]] = {
    "vencer": (
        lambda order: order.expire(PAY_UNTIL),
        {OrderStatus.PENDING_PAYMENT},
        "está {status}: no se puede vencer su plazo de pago",
    ),
    "despachar": (
        lambda order: order.dispatch(SHIPMENT, POLICY),
        {OrderStatus.AWAITING_DISPATCH},
        _transition("IN_DISPATCH"),
    ),
    "entregar": (
        lambda order: order.deliver(DELIVERED_AT, POLICY),
        {OrderStatus.IN_DISPATCH},
        _transition("DELIVERED"),
    ),
    "no entregar": (
        lambda order: order.fail_delivery(DeliveryFailureReason.UNREACHABLE),
        {OrderStatus.IN_DISPATCH},
        _transition("DELIVERY_FAILED"),
    ),
    "perder": (
        lambda order: order.fail_delivery(DeliveryFailureReason.LOST),
        {OrderStatus.IN_DISPATCH, OrderStatus.DELIVERY_FAILED},
        _transition("DELIVERY_FAILED"),
    ),
    "retracto": (
        lambda order: order.retract(DELIVERED_AT),
        {OrderStatus.DELIVERED},
        "está {status}: no se puede aceptar un retracto",
    ),
    "recibir": (
        lambda order: order.receive_return(),
        {OrderStatus.RETURN_PENDING, OrderStatus.DELIVERY_FAILED},
        _transition("RETURNED"),
    ),
}
REJECTED = [
    pytest.param(action, status, id=f"{action}-{status}")
    for action, (_, allowed, _) in ACTIONS.items()
    for status in ALL_STATUSES
    if status not in allowed
]


class TestTransitionMatrix:
    @pytest.mark.parametrize(("action", "status"), REJECTED)
    def test_action_outside_its_status_is_rejected_without_changes(self, action, status):
        run, _, template = ACTIONS[action]
        order = order_in(status)
        message = f"La orden {ORDER_ID} {template.format(status=status)}"
        with raises_exactly(InvalidOrderTransitionError, message):
            run(order)
        assert order.status is status
        assert order.pull_events() == []

    @pytest.mark.parametrize(
        "status",
        [
            OrderStatus.IN_DISPATCH,
            OrderStatus.DELIVERY_FAILED,
            OrderStatus.DELIVERED,
            OrderStatus.RETURN_PENDING,
            OrderStatus.RETURNED,
        ],
    )
    def test_cannot_cancel_once_dispatched(self, status):
        order = order_in(status)
        message = f"La orden {ORDER_ID} no puede pasar de {status} a CANCELLED"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.cancel(CancelReason.CUSTOMER)
        assert order.status is status
        assert order.pull_events() == []

    def test_cancelled_order_cannot_be_cancelled_again(self):
        order = order_in(OrderStatus.CANCELLED)
        message = f"La orden {ORDER_ID} no puede pasar de CANCELLED a CANCELLED"
        with raises_exactly(InvalidOrderTransitionError, message):
            order.cancel(CancelReason.STORE)
        assert order.cancel_reason is CancelReason.CUSTOMER

    def test_full_happy_path(self):
        order = new_order()
        order.begin_payment(TOKEN, NOW)
        order.confirm_payment(PAYMENT_REF, order.total)
        order.dispatch(SHIPMENT, POLICY)
        order.deliver(DELIVERED_AT, POLICY)
        order.retract(DELIVERED_AT)
        order.receive_return()
        assert [type(event).__name__ for event in order.pull_events()] == [
            "OrderCreated",
            "OrderPaid",
            "OrderDispatched",
            "OrderDelivered",
            "OrderRetracted",
            "OrderReturned",
            "RefundRequested",
        ]


class TestOrderIdentity:
    def test_equal_by_id(self):
        order_id = OrderId.new()
        a = Order(order_id, [order_line("AAA-1")], created_at=NOW, pay_until=PAY_UNTIL)
        b = Order(order_id, [order_line("BBB-2")], created_at=NOW, pay_until=PAY_UNTIL)
        assert a == b
        assert hash(a) == hash(b)
        assert a != new_order()
        assert a != "orden"

    def test_hash_depends_on_the_id(self):
        first = new_order(order_id=OrderId.parse("00000000-0000-4000-8000-000000000001"))
        second = new_order(order_id=OrderId.parse("00000000-0000-4000-8000-000000000002"))
        assert hash(first) != hash(second)

    def test_repr(self):
        assert repr(new_order()) == (
            "Order(id=12345678-1234-5678-1234-567812345678, status=PENDING_PAYMENT, lines=1)"
        )


class TestTenantLimits:
    def test_the_platform_limit_is_the_default_maximum(self):
        assert OrderPolicy().max_lines == 150
        assert OrderPolicy().couriers == ()

    @pytest.mark.parametrize("maximum", [1, 150])
    def test_the_maximum_may_be_any_number_up_to_the_platform_limit(self, maximum):
        assert OrderPolicy(max_lines=maximum).max_lines == maximum

    @pytest.mark.parametrize("maximum", [0, 151])
    def test_the_maximum_cannot_exceed_the_platform_limit(self, maximum):
        with raises_exactly(
            InvalidOrderError, f"El máximo de líneas debe estar entre 1 y 150: {maximum}"
        ):
            OrderPolicy(max_lines=maximum)

    def test_an_order_respects_the_maximum_of_its_store(self):
        policy = OrderPolicy(max_lines=2)
        lines = [order_line(f"SKU-{n}") for n in range(3)]
        assert len(Order.create(ORDER_ID, lines[:2], NOW, policy).lines) == 2
        with raises_exactly(InvalidOrderError, "La orden admite hasta 2 líneas: tiene 3"):
            Order.create(ORDER_ID, lines, NOW, policy)

    def test_dispatches_with_any_spelling_of_an_allowed_courier(self):
        order = order_in(OrderStatus.AWAITING_DISPATCH)
        order.dispatch(SHIPMENT, OrderPolicy(couriers=("Chilexpress", "STARKEN")))
        assert order.status is OrderStatus.IN_DISPATCH

    def test_does_not_dispatch_with_another_courier(self):
        order = order_in(OrderStatus.AWAITING_DISPATCH)
        with raises_exactly(
            InvalidOrderError, "La tienda no despacha con Starken: use Chilexpress, Blue Express"
        ):
            order.dispatch(SHIPMENT, OrderPolicy(couriers=("Chilexpress", "Blue Express")))
        assert (order.status, order.shipment) == (OrderStatus.AWAITING_DISPATCH, None)
        assert order.pull_events() == []
