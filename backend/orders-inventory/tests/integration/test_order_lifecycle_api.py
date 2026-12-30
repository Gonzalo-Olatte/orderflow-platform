"""Ciclo de vida de la orden sobre PostgreSQL real: pagos simultáneos se aplican una sola vez."""

import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select

from orders_inventory.application.ports import GatewayPayment, GatewayTransaction
from orders_inventory.application.use_cases.orders import (
    CancelOrder,
    ConfirmPayment,
    cancel_order,
    confirm_payment,
    expire_unpaid_orders,
    get_order,
)
from orders_inventory.application.use_cases.tenants import change_policies
from orders_inventory.domain import services
from orders_inventory.domain.errors import InvalidOrderTransitionError, PaymentInProgressError
from orders_inventory.domain.order import CancelReason, Order, OrderId, OrderLine, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import TenantPolicies
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.payments import (
    answered,
    charges,
    open_transaction,
    payment_in_progress,
    webpay,
)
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


def test_different_payments_at_once_charge_only_one(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    responses = pay_all(client, order_id, [answered(clean_engine, order_id) for _ in range(BUYERS)])

    assert Counter(response.status_code for response in responses) == {200: 1, 409: BUYERS - 1}
    (accepted,) = [response.json() for response in responses if response.status_code == 200]
    assert accepted["order"]["status"] == "AWAITING_DISPATCH"
    # Las demás llegaron con el pago en curso o con la orden ya pagada: no se cobraron.
    assert {r.json()["error"] for r in responses if r.status_code == 409} <= {
        "PaymentInProgressError",
        "InvalidOrderTransitionError",
    }
    assert (charges(clean_engine), payment_rows(clean_engine)) == (1, 1)
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderPaid"]
    assert reserved(client) == (10, 2)


def test_a_payment_waits_for_a_cancellation_in_progress(clean_engine):
    """La tienda cancela la orden mientras llega el pago: el pago espera la fila de la orden,
    la ve cancelada y no cobra."""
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
    assert responses[0].status_code == 409
    assert charges(clean_engine) == 0
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderCancelled"]
    assert reserved(client) == (10, 0)


def test_the_same_confirmation_at_once_is_applied_once(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    responses = pay_all(client, order_id, [answered(clean_engine, order_id)] * BUYERS)

    assert [response.status_code for response in responses] == [200] * BUYERS
    assert {response.json()["result"] for response in responses} == {"ACCEPTED"}
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderPaid"]
    assert payment_rows(clean_engine) == 1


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
        products[TSHIRT].reserve(Quantity(1), OrderId.new())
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


def assert_expired_without_charge(
    engine: Engine, order_id: str, payment: Any, expired: tuple[str, ...]
) -> None:
    order = get_order(SqlAlchemyUnitOfWork(engine), order_id)
    assert isinstance(payment, InvalidOrderTransitionError)
    assert (order.status, order.cancel_reason) == ("CANCELLED", "PAYMENT_EXPIRED")
    assert expired == (order_id,)
    assert refund_reasons(engine, order_id) == []


def refused[T](call: Callable[[], T]) -> T | InvalidOrderTransitionError:
    """El resultado de ``call``, o el error si la orden ya no se podía pagar."""
    try:
        return call()
    except InvalidOrderTransitionError as error:
        return error


def test_paid_before_the_expirer_runs_the_order_stays_paid(clean_engine):
    order_id = due_order(clean_engine)

    payment = pay_on_time(clean_engine, order_id)
    expired = expire(clean_engine)

    assert_paid(clean_engine, order_id, payment, expired)
    assert reserved_units(clean_engine) == 1


def test_expired_before_the_payment_arrives_nothing_is_charged(clean_engine):
    order_id = due_order(clean_engine)

    expired = expire(clean_engine)
    payment = refused(partial(pay_on_time, clean_engine, order_id))

    assert_expired_without_charge(clean_engine, order_id, payment, expired)
    assert charges(clean_engine) == 0
    assert reserved_units(clean_engine) == 0


class SlowGateway:
    """La pasarela simulada, que tarda en responder: ``during`` ocurre mientras cobra."""

    def __init__(self, engine: Engine, during: Callable[[], object]) -> None:
        self._webpay = webpay(engine)
        self._during = during

    def create(self, order_id: str, amount: Money) -> GatewayTransaction:
        return self._webpay.create(order_id, amount)

    def commit(self, token: str) -> GatewayPayment:
        payment = self._webpay.commit(token)
        self._during()
        return payment


def test_an_order_does_not_expire_nor_is_cancelled_while_it_is_being_charged(clean_engine):
    """El plazo termina y la tienda cancela mientras la pasarela cobra: gana el pago tomado."""
    order_id = due_order(clean_engine)
    during: list[Any] = []

    def meanwhile() -> None:
        during.append(expire(clean_engine))
        with pytest.raises(PaymentInProgressError):
            cancel_order(
                SqlAlchemyUnitOfWork(clean_engine), CancelOrder(order_id=order_id, reason="STORE")
            )

    payment = confirm_payment(
        SqlAlchemyUnitOfWork(clean_engine),
        SlowGateway(clean_engine, meanwhile),
        ConfirmPayment(order_id=order_id, token=answered(clean_engine, order_id)),
        lambda: PAY_UNTIL - timedelta(seconds=1),
    )

    assert during == [()]
    assert_paid(clean_engine, order_id, payment, expire(clean_engine))


def test_a_payment_racing_the_expirer_never_leaves_a_mix(clean_engine):
    """Pago a tiempo contra el job de vencimiento a la vez, varias rondas sobre órdenes nuevas.

    Gane quien gane el bloqueo de la orden, queda pagada con su reserva o cancelada sin reserva
    y sin cobro; nunca ambas cosas ni ninguna. Las pruebas anteriores fijan cada desenlace; esta
    comprueba que la carrera no produce un tercero.
    """
    paid = 0
    for round_ in range(ROUNDS):
        order_id = due_order(clean_engine)
        token = answered(clean_engine, order_id)
        # Las rondas pares dan ventaja al job y las impares al pago: ocurren los dos desenlaces.
        payment_delay, job_delay = (0.0, 0.03) if round_ % 2 else (0.03, 0.0)

        payment, expired = together(
            [
                partial(
                    after,
                    payment_delay,
                    partial(refused, partial(pay_on_time, clean_engine, order_id, token)),
                ),
                partial(after, job_delay, partial(expire, clean_engine)),
            ]
        )

        if isinstance(payment, InvalidOrderTransitionError):
            assert_expired_without_charge(clean_engine, order_id, payment, expired)
        else:
            assert_paid(clean_engine, order_id, payment, expired)
            paid += 1
        assert charges(clean_engine) == paid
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
    client.post(f"/orders/{order_id}/retract")
    on_the_way_back = client.get("/products/TSH-001").json()["on_hand"]
    refunds_on_the_way_back = refund_reasons(clean_engine, order_id)
    returned = client.post(f"/orders/{order_id}/receive-return").json()

    assert paid.json()["payment_ref"].startswith("WP-")
    assert (on_the_way_back, refunds_on_the_way_back) == (8, [])
    assert returned["status"] == "RETURNED"
    assert reserved(client) == (10, 0)
    assert order_events(clean_engine, order_id) == [
        "OrderCreated",
        "OrderPaid",
        "OrderDispatched",
        "OrderDelivered",
        "OrderRetracted",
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


def test_after_a_payment_without_answer_the_order_can_be_paid_with_another(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)
    url = f"/orders/{order_id}/payment"

    early = client.post(url, json={"token": open_transaction(clean_engine, order_id)})

    assert (early.status_code, early.json()["error"]) == (409, "PaymentNotCompletedError")
    assert payment_in_progress(clean_engine, order_id) is None
    retry = client.post(url, json={"token": answered(clean_engine, order_id)})
    assert (retry.status_code, retry.json()["order"]["status"]) == (200, "AWAITING_DISPATCH")


def test_a_token_of_another_order_is_refused_before_charging(clean_engine):
    client = shop(clean_engine)
    token = answered(clean_engine, new_order(client))
    other = new_order(client, "pedido-2")

    response = client.post(f"/orders/{other}/payment", json={"token": token})

    assert (response.status_code, response.json()["error"]) == (409, "PaymentConflictError")
    assert charges(clean_engine) == 0
