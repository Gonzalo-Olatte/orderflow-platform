"""Ciclo de vida de la orden sobre PostgreSQL real: pagos simultáneos se aplican una sola vez."""

import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select

from orders_inventory.application.use_cases.orders import (
    ConfirmPayment,
    confirm_payment,
    expire_unpaid_orders,
    get_order,
)
from orders_inventory.application.use_cases.tenants import change_policies
from orders_inventory.domain import services
from orders_inventory.domain.order import CancelReason, Order, OrderId, OrderLine, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import TenantPolicies
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.payments import answered, charges, transaction_status, webpay
from tests.integration.test_sql_unit_of_work import read_outbox

PAYMENTS = metadata.tables["payments"]
POLICY = OrderPolicy(legal_timezone=ZoneInfo("America/Santiago"))
TSHIRT = Sku("TSH-001")
BUYERS = 6
ROUNDS = 10


def shop(engine: Engine) -> TestClient:
    client = TestClient(
        create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine), gateway=webpay(engine))
    )
    policies = TenantPolicies(timezone="America/Santiago")
    change_policies(SqlAlchemyUnitOfWork(engine), "default", policies)
    product = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
    assert client.post("/products", json={**product, "initial_stock": 10}).status_code == 201
    return client


def new_order(client: TestClient, key: str = "pedido-1") -> str:
    response = client.post(
        "/orders",
        json={"items": [{"sku": "TSH-001", "quantity": 2}]},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201, response.text
    order_id: str = response.json()["order_id"]
    return order_id


def together(calls: list[Callable[[], Any]]) -> list[Any]:
    """Ejecuta cada llamada en su hilo, todas a la vez, y devuelve sus resultados en orden."""
    start = threading.Barrier(len(calls))
    results: list[Any] = [None] * len(calls)
    errors: list[BaseException] = []

    def run(index: int, call: Callable[[], Any]) -> None:
        start.wait(timeout=5)
        try:
            results[index] = call()
        except BaseException as error:  # se relanza en el hilo principal
            errors.append(error)

    threads = [threading.Thread(target=run, args=pair) for pair in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    if errors:
        raise errors[0]
    return results


def pay_all(client: TestClient, order_id: str, tokens: list[str]) -> list[Any]:
    url = f"/orders/{order_id}/payment"
    return together([partial(client.post, url, json={"token": token}) for token in tokens])


def order_events(engine: Engine, order_id: str) -> list[str]:
    return [row["event_type"] for row in read_outbox(engine) if row["aggregate_id"] == order_id]


def refund_reasons(engine: Engine, order_id: str) -> list[str]:
    return [
        row["payload"]["reason"]
        for row in read_outbox(engine)
        if row["aggregate_id"] == order_id and row["event_type"] == "RefundRequested"
    ]


def payment_rows(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.execute(select(func.count()).select_from(PAYMENTS)).scalar_one()


def reserved(client: TestClient) -> tuple[int, int]:
    product = client.get("/products/TSH-001").json()
    return product["on_hand"], product["reserved"]


def test_different_payments_at_once_pay_the_order_once(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    responses = pay_all(client, order_id, [answered(clean_engine, order_id) for _ in range(BUYERS)])

    assert Counter(response.status_code for response in responses) == {200: 1, 202: BUYERS - 1}
    (accepted,) = [response.json() for response in responses if response.status_code == 200]
    assert accepted["order"]["status"] == "AWAITING_DISPATCH"
    assert order_events(clean_engine, order_id).count("OrderPaid") == 1
    assert refund_reasons(clean_engine, order_id) == ["DUPLICATE_PAYMENT"] * (BUYERS - 1)
    assert payment_rows(clean_engine) == BUYERS
    assert reserved(client) == (10, 2)


def test_a_payment_waits_for_a_cancellation_in_progress(clean_engine):
    """La tienda cancela la orden mientras llega el pago: el pago espera la fila de la orden,
    la ve cancelada y pide el reembolso, en vez de pisar la cancelación."""
    client = shop(clean_engine)
    order_id = new_order(client)
    token = answered(clean_engine, order_id)
    done = threading.Event()
    responses: list[Any] = []

    def pay() -> None:
        responses.append(client.post(f"/orders/{order_id}/payment", json={"token": token}))
        done.set()

    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        order = uow.orders.get_for_update(OrderId.parse(order_id))
        assert order is not None
        products = uow.products.get_many_for_update(line.sku for line in order.lines)
        services.cancel_order(order, products, CancelReason.STORE)
        payer = threading.Thread(target=pay)
        payer.start()
        waited = not done.wait(timeout=0.5)
        uow.commit()
    payer.join(timeout=10)

    assert waited, "el pago no esperó el bloqueo de la orden"
    assert responses[0].status_code == 202
    assert responses[0].json()["order"]["status"] == "CANCELLED"
    assert refund_reasons(clean_engine, order_id) == ["ORDER_CANCELLED"]
    assert reserved(client) == (10, 0)


def test_the_same_confirmation_at_once_is_applied_once(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    responses = pay_all(client, order_id, [answered(clean_engine, order_id)] * BUYERS)

    assert [response.status_code for response in responses] == [200] * BUYERS
    assert {response.json()["result"] for response in responses} == {"ACCEPTED"}
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderPaid"]
    assert payment_rows(clean_engine) == 1


def test_the_same_late_payment_at_once_expires_the_order_and_asks_for_one_refund(clean_engine):
    client = shop(clean_engine)
    order_id = OrderId.new()
    created_at = datetime.now(UTC) - POLICY.payment_window - timedelta(minutes=1)
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        products = uow.products.get_many_for_update([TSHIRT])
        products[TSHIRT].reserve(Quantity(1))
        line = OrderLine(TSHIRT, Quantity(1), Money.of("9990", "CLP"))
        uow.orders.add(Order.create(order_id, [line], created_at, POLICY))
        uow.commit()

    responses = pay_all(client, str(order_id), [answered(clean_engine, str(order_id))] * 3)

    assert [response.status_code for response in responses] == [202] * 3
    assert {response.json()["order"]["status"] for response in responses} == {"CANCELLED"}
    assert {response.json()["order"]["cancel_reason"] for response in responses} == {
        "PAYMENT_EXPIRED"
    }
    assert order_events(clean_engine, str(order_id)) == [
        "OrderCreated",
        "OrderCancelled",
        "RefundRequested",
    ]
    assert refund_reasons(clean_engine, str(order_id)) == ["LATE_PAYMENT"]
    assert payment_rows(clean_engine) == 1
    assert reserved(client) == (10, 0)


CREATED_AT = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
PAY_UNTIL = CREATED_AT + POLICY.payment_window


def due_order(engine: Engine) -> str:
    """Orden pendiente con 1 polera reservada; su plazo de pago termina en ``PAY_UNTIL``."""
    order_id = OrderId.new()
    with SqlAlchemyUnitOfWork(engine) as uow:
        products = uow.products.get_many_for_update([TSHIRT])
        if TSHIRT not in products:
            products[TSHIRT] = Product(
                TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(50), Quantity(0))
            )
            uow.products.add(products[TSHIRT])
        products[TSHIRT].reserve(Quantity(1))
        line = OrderLine(TSHIRT, Quantity(1), Money.of("9990", "CLP"))
        uow.orders.add(Order.create(order_id, [line], CREATED_AT, POLICY))
        uow.commit()
    return str(order_id)


def pay_on_time(engine: Engine, order_id: str, token: str | None = None) -> Any:
    """Pago aprobado un segundo antes de que venza el plazo."""
    return confirm_payment(
        SqlAlchemyUnitOfWork(engine),
        webpay(engine),
        ConfirmPayment(order_id=order_id, token=token or answered(engine, order_id)),
        lambda: PAY_UNTIL - timedelta(seconds=1),
    )


def pay_late(engine: Engine, order_id: str, token: str | None = None) -> Any:
    """Pago aprobado justo al cumplirse el plazo, el mismo instante en que corre el job."""
    return confirm_payment(
        SqlAlchemyUnitOfWork(engine),
        webpay(engine),
        ConfirmPayment(order_id=order_id, token=token or answered(engine, order_id)),
        lambda: PAY_UNTIL,
    )


def expire(engine: Engine) -> tuple[str, ...]:
    """El job de vencimiento justo al cumplirse el plazo."""
    return expire_unpaid_orders(SqlAlchemyUnitOfWork(engine), clock=lambda: PAY_UNTIL)


def reserved_units(engine: Engine) -> int:
    with SqlAlchemyUnitOfWork(engine) as uow:
        product = uow.products.get(TSHIRT)
    assert product is not None
    return product.stock.reserved.value


def after[T](seconds: float, call: Callable[[], T]) -> T:
    time.sleep(seconds)
    return call()


def assert_paid(engine: Engine, order_id: str, payment: Any, expired: tuple[str, ...]) -> None:
    order = get_order(SqlAlchemyUnitOfWork(engine), order_id)
    assert (payment.result, order.status, expired) == ("ACCEPTED", "AWAITING_DISPATCH", ())
    assert refund_reasons(engine, order_id) == []


def assert_expired(engine: Engine, order_id: str, payment: Any, expired: tuple[str, ...]) -> None:
    order = get_order(SqlAlchemyUnitOfWork(engine), order_id)
    assert (payment.result, order.status, expired) == ("REFUND_REQUESTED", "CANCELLED", (order_id,))
    assert refund_reasons(engine, order_id) == ["LATE_PAYMENT"]


def test_paid_before_the_expirer_runs_the_order_stays_paid(clean_engine):
    order_id = due_order(clean_engine)

    payment = pay_on_time(clean_engine, order_id)
    expired = expire(clean_engine)

    assert_paid(clean_engine, order_id, payment, expired)
    assert reserved_units(clean_engine) == 1


def test_expired_before_the_payment_arrives_the_payment_is_refunded(clean_engine):
    order_id = due_order(clean_engine)

    expired = expire(clean_engine)
    payment = pay_on_time(clean_engine, order_id)

    assert_expired(clean_engine, order_id, payment, expired)
    assert reserved_units(clean_engine) == 0


def test_a_payment_racing_the_expirer_never_leaves_a_mix(clean_engine):
    """Pago a tiempo contra el job de vencimiento a la vez, varias rondas sobre órdenes nuevas.

    Gane quien gane el bloqueo de la orden, queda pagada con su reserva o cancelada sin
    reserva y con el pago pedido de vuelta; nunca ambas cosas ni ninguna. Las dos pruebas
    anteriores fijan cada desenlace; esta comprueba que la carrera no produce un tercero.
    """
    paid = 0
    for round_ in range(ROUNDS):
        order_id = due_order(clean_engine)
        token = answered(clean_engine, order_id)
        # El pago primero consulta la orden y la pasarela; sin ventaja, el job siempre llega
        # antes al bloqueo. Retrasar el job de 0 a 36 ms reparte quién gana entre las rondas.
        head_start = round_ * 0.004

        payment, expired = together(
            [
                partial(pay_on_time, clean_engine, order_id, token),
                partial(after, head_start, partial(expire, clean_engine)),
            ]
        )

        if payment.result == "ACCEPTED":
            assert_paid(clean_engine, order_id, payment, expired)
            paid += 1
        else:
            assert_expired(clean_engine, order_id, payment, expired)
    assert reserved_units(clean_engine) == paid
    assert 0 < paid < ROUNDS, "la carrera debe terminar alguna vez con cada desenlace"


def test_the_lifecycle_through_postgres_and_the_outbox(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    created = client.post(f"/orders/{order_id}/payment-transactions").json()
    approval = client.post(created["url"], json={"token": created["token"], "approve": True})
    assert (approval.status_code, charges(clean_engine)) == (204, 0)
    paid = client.post(f"/orders/{order_id}/payment", json={"token": created["token"]})
    client.post(
        f"/orders/{order_id}/dispatch", json={"courier": "Starken", "tracking_number": "ST-1"}
    )
    delivered = client.post(f"/orders/{order_id}/deliver").json()
    returned = client.post(f"/orders/{order_id}/retract").json()

    assert paid.json()["payment_ref"].startswith("WP-")
    assert returned["status"] == "RETURNED"
    assert reserved(client) == (10, 0)
    assert order_events(clean_engine, order_id) == [
        "OrderCreated",
        "OrderPaid",
        "OrderDispatched",
        "OrderDelivered",
        "OrderReturned",
        "RefundRequested",
    ]
    (delivered_event,) = [
        row["payload"] for row in read_outbox(clean_engine) if row["event_type"] == "OrderDelivered"
    ]
    assert delivered_event["retract_until"] == delivered["retract_until"].replace("Z", "+00:00")
    deadline = datetime.fromisoformat(delivered["retract_until"]).astimezone(POLICY.legal_timezone)
    assert (deadline.hour, deadline.minute) == (0, 0)
    assert refund_reasons(clean_engine, order_id) == ["RETRACT"]


def test_a_rejected_payment_releases_the_stock(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)
    token = answered(clean_engine, order_id, approve=False)

    response = client.post(f"/orders/{order_id}/payment", json={"token": token})

    assert response.json()["result"] == "REJECTED"
    assert response.json()["order"]["cancel_reason"] == "PAYMENT_REJECTED"
    assert reserved(client) == (10, 0)


def test_another_amount_is_refunded_and_the_order_can_be_paid_again(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)
    wrong = answered(clean_engine, order_id, charged_amount="1000")

    response = client.post(f"/orders/{order_id}/payment", json={"token": wrong})

    assert response.status_code == 202
    assert response.json()["order"]["status"] == "PENDING_PAYMENT"
    refund = read_outbox(clean_engine)[-1]["payload"]
    assert (refund["reason"], refund["amount"]) == ("AMOUNT_MISMATCH", "1000")
    assert reserved(client) == (10, 2)
    assert transaction_status(clean_engine, wrong) == "REGISTERED"

    token = answered(clean_engine, order_id)
    retry = client.post(f"/orders/{order_id}/payment", json={"token": token})

    assert (retry.status_code, retry.json()["order"]["status"]) == (200, "AWAITING_DISPATCH")


def test_a_token_of_another_order_is_refused_before_charging(clean_engine):
    client = shop(clean_engine)
    token = answered(clean_engine, new_order(client))
    other = new_order(client, "pedido-2")

    response = client.post(f"/orders/{other}/payment", json={"token": token})

    assert (response.status_code, response.json()["error"]) == (409, "PaymentConflictError")
    assert charges(clean_engine) == 0


def test_different_late_payments_at_once_expire_the_order_once(clean_engine):
    """Tres pagos tardíos distintos a la vez: uno vence la orden y cada uno pide su reembolso."""
    client = shop(clean_engine)
    order_id = due_order(clean_engine)

    payments = together(
        [
            partial(
                confirm_payment,
                SqlAlchemyUnitOfWork(clean_engine),
                webpay(clean_engine),
                ConfirmPayment(order_id=order_id, token=answered(clean_engine, order_id)),
                lambda: PAY_UNTIL,
            )
            for _ in range(3)
        ]
    )

    assert {payment.result for payment in payments} == {"REFUND_REQUESTED"}
    assert order_events(clean_engine, order_id) == [
        "OrderCreated",
        "OrderCancelled",
        "RefundRequested",
        "RefundRequested",
        "RefundRequested",
    ]
    assert refund_reasons(clean_engine, order_id) == ["LATE_PAYMENT"] * 3
    assert payment_rows(clean_engine) == 3
    assert reserved(client) == (10, 0)


def test_a_late_payment_racing_the_expirer_cancels_the_order_once(clean_engine):
    """Pago tardío contra el job a la vez: los dos quieren vencer la orden.

    Gane quien gane el bloqueo, la orden se cancela una sola vez (PAYMENT_EXPIRED), libera su
    reserva y el pago se pide de vuelta una vez, siempre después de la cancelación.
    """
    by_payment = 0
    for round_ in range(ROUNDS):
        order_id = due_order(clean_engine)
        token = answered(clean_engine, order_id)
        head_start = round_ * 0.004

        payment, expired = together(
            [
                partial(pay_late, clean_engine, order_id, token),
                partial(after, head_start, partial(expire, clean_engine)),
            ]
        )

        order = get_order(SqlAlchemyUnitOfWork(clean_engine), order_id)
        assert (payment.result, order.status, order.cancel_reason) == (
            "REFUND_REQUESTED",
            "CANCELLED",
            "PAYMENT_EXPIRED",
        )
        assert expired in {(), (order_id,)}
        assert order_events(clean_engine, order_id)[1:] == ["OrderCancelled", "RefundRequested"]
        assert refund_reasons(clean_engine, order_id) == ["LATE_PAYMENT"]
        by_payment += expired == ()
    assert reserved_units(clean_engine) == 0
    assert 0 < by_payment < ROUNDS, "la carrera debe terminar alguna vez con cada desenlace"
