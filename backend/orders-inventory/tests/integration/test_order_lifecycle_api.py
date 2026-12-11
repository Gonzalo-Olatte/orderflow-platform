"""Ciclo de vida de la orden sobre PostgreSQL real: pagos simultáneos se aplican una sola vez."""

import threading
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
from orders_inventory.domain.order import Order, OrderId, OrderLine, OrderPolicy
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.payments import SimulatedWebpay
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.test_sql_unit_of_work import read_outbox

PAYMENTS = metadata.tables["payments"]
POLICY = OrderPolicy(legal_timezone=ZoneInfo("America/Santiago"))
TSHIRT = Sku("TSH-001")
BUYERS = 6


def shop(engine: Engine) -> TestClient:
    client = TestClient(
        create_app(unit_of_work=lambda: SqlAlchemyUnitOfWork(engine), policy=POLICY)
    )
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

    responses = pay_all(client, order_id, [f"tbk-{n}" for n in range(BUYERS)])

    assert Counter(response.status_code for response in responses) == {200: 1, 202: BUYERS - 1}
    (accepted,) = [response.json() for response in responses if response.status_code == 200]
    assert accepted["order"]["status"] == "AWAITING_DISPATCH"
    assert order_events(clean_engine, order_id).count("OrderPaid") == 1
    assert refund_reasons(clean_engine, order_id) == ["DUPLICATE_PAYMENT"] * (BUYERS - 1)
    assert payment_rows(clean_engine) == BUYERS
    assert reserved(client) == (10, 2)


def test_the_same_confirmation_at_once_is_applied_once(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    responses = pay_all(client, order_id, ["tbk-42"] * BUYERS)

    assert [response.status_code for response in responses] == [200] * BUYERS
    assert {response.json()["result"] for response in responses} == {"ACCEPTED"}
    assert order_events(clean_engine, order_id) == ["OrderCreated", "OrderPaid"]
    assert payment_rows(clean_engine) == 1


def test_the_same_late_payment_at_once_asks_for_one_refund(clean_engine):
    client = shop(clean_engine)
    order_id = OrderId.new()
    created_at = datetime.now(UTC) - POLICY.payment_window - timedelta(minutes=1)
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        products = uow.products.get_many_for_update([TSHIRT])
        products[TSHIRT].reserve(Quantity(1))
        line = OrderLine(TSHIRT, Quantity(1), Money.of("9990", "CLP"))
        uow.orders.add(Order.create(order_id, [line], created_at, POLICY))
        uow.commit()

    responses = pay_all(client, str(order_id), ["tbk-tarde"] * 3)

    assert [response.status_code for response in responses] == [202] * 3
    assert refund_reasons(clean_engine, str(order_id)) == ["LATE_PAYMENT"]
    assert payment_rows(clean_engine) == 1


def test_a_payment_racing_the_expirer_never_leaves_a_mix(clean_engine):
    """Pago a tiempo contra el job de vencimiento, varias rondas sobre órdenes nuevas.

    Gane quien gane el bloqueo de la orden, queda pagada con su reserva o cancelada sin
    reserva y con el pago pedido de vuelta; nunca ambas cosas ni ninguna.
    """
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.products.add(
            Product(TSHIRT, "Polera", Money.of("9990", "CLP"), Stock(Quantity(50), Quantity(0)))
        )
        uow.commit()
    created_at = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    pay_until = created_at + POLICY.payment_window
    outcomes = Counter[str]()
    for round_ in range(6):
        order_id = OrderId.new()
        with SqlAlchemyUnitOfWork(clean_engine) as uow:
            products = uow.products.get_many_for_update([TSHIRT])
            products[TSHIRT].reserve(Quantity(1))
            line = OrderLine(TSHIRT, Quantity(1), Money.of("9990", "CLP"))
            uow.orders.add(Order.create(order_id, [line], created_at, POLICY))
            uow.commit()
        command = ConfirmPayment(order_id=str(order_id), token=f"tbk-carrera-{round_}")

        payment, expired = together(
            [
                partial(
                    confirm_payment,
                    SqlAlchemyUnitOfWork(clean_engine),
                    SimulatedWebpay(),
                    command,
                    lambda: pay_until - timedelta(seconds=1),
                ),
                lambda: expire_unpaid_orders(
                    SqlAlchemyUnitOfWork(clean_engine), clock=lambda: pay_until
                ),
            ]
        )

        order = get_order(SqlAlchemyUnitOfWork(clean_engine), str(order_id))
        refunds = refund_reasons(clean_engine, str(order_id))
        if payment.result == "ACCEPTED":
            assert (order.status, expired, refunds) == ("AWAITING_DISPATCH", (), [])
        else:
            assert payment.result == "REFUND_REQUESTED"
            assert (order.status, expired, refunds) == (
                "CANCELLED",
                (str(order_id),),
                ["LATE_PAYMENT"],
            )
        outcomes[order.status] += 1
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        stock = uow.products.get(TSHIRT)
        assert stock is not None
        assert stock.stock.reserved.value == outcomes["AWAITING_DISPATCH"]


def test_the_lifecycle_through_postgres_and_the_outbox(clean_engine):
    client = shop(clean_engine)
    order_id = new_order(client)

    paid = client.post(f"/orders/{order_id}/payment", json={"token": "tbk-ok"})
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

    response = client.post(f"/orders/{order_id}/payment", json={"token": "RECHAZO-1"})

    assert response.json()["result"] == "REJECTED"
    assert response.json()["order"]["cancel_reason"] == "PAYMENT_REJECTED"
    assert reserved(client) == (10, 0)
