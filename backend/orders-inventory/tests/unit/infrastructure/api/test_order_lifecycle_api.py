"""Rutas del ciclo de vida de la orden sobre la unidad de trabajo en memoria."""

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from orders_inventory.application.ports import PaymentGatewayUnavailableError
from orders_inventory.application.use_cases.tenants import change_policies
from orders_inventory.domain.order import OrderId
from orders_inventory.domain.tenant import TenantPolicies
from orders_inventory.domain.value_objects import Money
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.payments import PAYMENT_PAGE, SimulatedWebpay
from tests.unit.application.fakes import FakePaymentGateway, InMemoryStore, InMemoryUnitOfWork

SANTIAGO = ZoneInfo("America/Santiago")


@pytest.fixture
def gateway(store: InMemoryStore) -> FakePaymentGateway:
    return FakePaymentGateway(store)


@pytest.fixture
def client(store: InMemoryStore, gateway: FakePaymentGateway) -> TestClient:
    policies = TenantPolicies(timezone="America/Santiago")
    change_policies(InMemoryUnitOfWork(store), "default", policies)
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store), gateway=gateway)
    return TestClient(app)


@pytest.fixture
def order_id(client: TestClient) -> str:
    product = {"sku": "TSH-001", "name": "Polera", "price": "9990", "currency": "CLP"}
    assert client.post("/products", json={**product, "initial_stock": 5}).status_code == 201
    response = client.post(
        "/orders",
        json={"items": [{"sku": "TSH-001", "quantity": 2}]},
        headers={"Idempotency-Key": "pedido-1"},
    )
    assert response.status_code == 201
    order: str = response.json()["order_id"]
    return order


def pay(client: TestClient, order_id: str, token: str) -> Any:
    return client.post(f"/orders/{order_id}/payment", json={"token": token})


def dispatch(client: TestClient, order_id: str) -> Any:
    body = {"courier": "Starken", "tracking_number": "ST-1"}
    return client.post(f"/orders/{order_id}/dispatch", json=body)


def stock(client: TestClient) -> tuple[int, int]:
    product = client.get("/products/TSH-001").json()
    return product["on_hand"], product["reserved"]


def test_starting_a_payment_returns_the_transaction(client, gateway, order_id):
    gateway.expires_at = datetime(2100, 1, 1, tzinfo=UTC)

    response = client.post(f"/orders/{order_id}/payment-transactions")

    assert response.status_code == 201
    assert response.json() == {
        "token": "tbk-1",
        "url": "/pagar",
        "amount": "19980",
        "currency": "CLP",
        "expires_at": client.get(f"/orders/{order_id}").json()["pay_until"],
    }


def test_a_paid_order_cannot_start_another_payment(client, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))

    response = client.post(f"/orders/{order_id}/payment-transactions")

    assert (response.status_code, response.json()["error"]) == (409, "InvalidOrderTransitionError")


def test_a_gateway_that_charges_another_amount_is_502(client, gateway, order_id):
    response = pay(client, order_id, gateway.approve("t", order_id, charged=Money.of(1, "CLP")))

    assert (response.status_code, response.json()["error"]) == (502, "PaymentMismatchError")


def test_a_transaction_the_customer_has_not_answered_is_409(client, gateway, order_id):
    response = pay(client, order_id, gateway.register("tbk-1", order_id))

    assert (response.status_code, response.json()["error"]) == (409, "PaymentNotCompletedError")


def test_a_gateway_that_does_not_answer_is_503(client, gateway, order_id, monkeypatch):
    def down(*_: Any) -> Any:
        raise PaymentGatewayUnavailableError("La pasarela no responde; reintentar")

    token = gateway.approve("tbk-ok", order_id)
    monkeypatch.setattr(gateway, "create", down)
    monkeypatch.setattr(gateway, "commit", down)

    started = client.post(f"/orders/{order_id}/payment-transactions")
    confirmed = pay(client, order_id, token)

    expected = {
        "error": "PaymentGatewayUnavailableError",
        "detail": "La pasarela no responde; reintentar",
    }
    assert (started.status_code, started.json()) == (503, expected)
    assert (confirmed.status_code, confirmed.json()) == (503, expected)

    # No se sabe si cobró: la orden queda con ese pago en curso y no se puede cancelar.
    assert client.get(f"/orders/{order_id}").json()["payment_in_progress"] is True
    cancelled = client.post(f"/orders/{order_id}/cancellation", json={"reason": "CUSTOMER"})
    assert (cancelled.status_code, cancelled.json()["error"]) == (409, "PaymentInProgressError")


def test_the_whole_lifecycle(client, gateway, order_id):
    paid = pay(client, order_id, gateway.approve("tbk-ok", order_id, "WP-1"))
    dispatched = dispatch(client, order_id)
    stock_after_dispatch = stock(client)
    delivered = client.post(f"/orders/{order_id}/deliver")
    retracted = client.post(f"/orders/{order_id}/retract")
    stock_after_retract = stock(client)
    returned = client.post(f"/orders/{order_id}/receive-return")

    assert paid.status_code == 200
    assert paid.json()["result"] == "ACCEPTED"
    assert paid.json()["payment_ref"] == "WP-1"
    assert paid.json()["order"]["status"] == "AWAITING_DISPATCH"
    assert dispatched.json()["status"] == "IN_DISPATCH"
    assert (dispatched.json()["courier"], dispatched.json()["tracking_number"]) == (
        "Starken",
        "ST-1",
    )
    assert stock_after_dispatch == (3, 0)
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "DELIVERED"
    assert (retracted.status_code, retracted.json()["status"]) == (200, "RETURN_PENDING")
    assert stock_after_retract == (3, 0)
    assert (returned.status_code, returned.json()["status"]) == (200, "RETURNED")
    assert stock(client) == (5, 0)
    assert client.get(f"/orders/{order_id}").json() == returned.json()


def test_a_failed_delivery_waits_for_the_package(client, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))
    dispatch(client, order_id)

    failed = client.post(f"/orders/{order_id}/fail-delivery", json={"reason": "UNREACHABLE"})
    delivered = client.post(f"/orders/{order_id}/deliver")
    stock_while_out = stock(client)
    returned = client.post(f"/orders/{order_id}/receive-return")

    assert (failed.status_code, failed.json()["status"]) == (200, "DELIVERY_FAILED")
    assert failed.json()["delivery_failure_reason"] == "UNREACHABLE"
    assert (delivered.status_code, delivered.json()["error"]) == (
        409,
        "InvalidOrderTransitionError",
    )
    assert stock_while_out == (3, 0)
    assert (returned.status_code, returned.json()["status"]) == (200, "RETURNED")
    assert stock(client) == (5, 0)


def test_the_retract_deadline_ends_at_midnight_in_santiago(client, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))
    dispatch(client, order_id)

    order = client.post(f"/orders/{order_id}/deliver").json()

    deadline = datetime.fromisoformat(order["retract_until"]).astimezone(SANTIAGO)
    assert (deadline.hour, deadline.minute, deadline.second) == (0, 0, 0)
    assert timedelta(days=30) < deadline - datetime.now(SANTIAGO) <= timedelta(days=31, hours=1)


def test_a_paid_order_is_not_charged_again(client, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))

    duplicate = pay(client, order_id, gateway.approve("tbk-otro", order_id))

    assert (duplicate.status_code, duplicate.json()["error"]) == (
        409,
        "InvalidOrderTransitionError",
    )
    assert gateway.committed == ["tbk-ok"]


def test_repeating_a_confirmation_repeats_its_answer(client, gateway, order_id):
    token = gateway.approve("tbk-ok", order_id)

    first, again = pay(client, order_id, token), pay(client, order_id, token)

    assert (first.status_code, first.json()["result"]) == (200, "ACCEPTED")
    assert (again.status_code, again.json()) == (200, first.json())


def test_a_rejected_payment_cancels_the_order(client, gateway, order_id):
    response = pay(client, order_id, gateway.reject("tbk-no", order_id))

    assert response.status_code == 200
    assert response.json()["result"] == "REJECTED"
    assert response.json()["order"]["cancel_reason"] == "PAYMENT_REJECTED"
    assert stock(client) == (5, 0)


def test_a_late_retract_is_409(client, store, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))
    dispatch(client, order_id)
    client.post(f"/orders/{order_id}/deliver")
    order = store.orders[OrderId.parse(order_id)]
    order._retract_until -= timedelta(days=40)  # el plazo ya terminó

    response = client.post(f"/orders/{order_id}/retract")

    assert response.status_code == 409
    assert response.json()["error"] == "RetractPeriodExpiredError"


@pytest.mark.parametrize(
    ("call", "status", "error"),
    [
        (lambda c, o: pay(c, o, "desconocido"), 422, "InvalidPaymentTokenError"),
        (dispatch, 409, "InvalidOrderTransitionError"),
        (lambda c, o: c.post(f"/orders/{o}/deliver"), 409, "InvalidOrderTransitionError"),
        (
            lambda c, o: c.post(f"/orders/{o}/fail-delivery", json={"reason": "LOST"}),
            409,
            "InvalidOrderTransitionError",
        ),
        (
            lambda c, o: c.post(f"/orders/{o}/fail-delivery", json={"reason": "OTRO"}),
            422,
            "InvalidOrderError",
        ),
        (lambda c, o: c.post(f"/orders/{o}/retract"), 409, "InvalidOrderTransitionError"),
        (lambda c, o: c.post(f"/orders/{o}/receive-return"), 409, "InvalidOrderTransitionError"),
        (
            lambda c, o: c.post(
                f"/orders/{o}/dispatch", json={"courier": "", "tracking_number": "1"}
            ),
            422,
            "InvalidOrderError",
        ),
        (lambda c, o: c.post(f"/orders/{OrderId.new()}/deliver"), 404, "OrderNotFoundError"),
        (lambda c, o: c.post("/orders/no-es-uuid/retract"), 422, "InvalidOrderError"),
    ],
    ids=[
        "token",
        "dispatch",
        "deliver",
        "fail-delivery",
        "failure-reason",
        "retract",
        "receive-return",
        "empty-courier",
        "missing",
        "malformed",
    ],
)
def test_errors(client, order_id, call, status, error):
    response = call(client, order_id)

    assert response.status_code == status
    assert response.json()["error"] == error


def test_a_reference_of_another_order_is_409(client, gateway, order_id):
    other = client.post(
        "/orders",
        json={"items": [{"sku": "TSH-001", "quantity": 1}]},
        headers={"Idempotency-Key": "pedido-2"},
    ).json()["order_id"]
    pay(client, other, gateway.approve("tbk-ok", other))

    response = pay(client, order_id, "tbk-ok")

    assert response.status_code == 409
    assert response.json()["error"] == "PaymentConflictError"


def test_openapi_documents_the_lifecycle(client):
    document = client.get("/openapi.json").json()
    assert "RefundRequested" not in document["info"]["description"]  # ya no se cobra para devolver
    paths = document["paths"]

    payment = paths["/orders/{order_id}/payment"]["post"]["responses"]
    assert set(payment) == {"200", "400", "404", "409", "413", "422", "502", "503"}
    started = paths["/orders/{order_id}/payment-transactions"]["post"]["responses"]
    assert {"201", "404", "409", "422", "503"} <= set(started)
    for action in ("dispatch", "deliver", "fail-delivery", "retract", "receive-return"):
        assert {"200", "404", "409", "422"} <= set(
            paths[f"/orders/{{order_id}}/{action}"]["post"]["responses"]
        )


def test_the_default_gateway_is_the_simulated_webpay_with_its_payment_page(store):
    app = create_app(unit_of_work=lambda: InMemoryUnitOfWork(store))

    assert isinstance(app.state.payment_gateway, SimulatedWebpay)
    assert PAYMENT_PAGE in app.openapi()["paths"]


def test_another_gateway_does_not_publish_the_simulated_payment_page(client):
    assert client.post(PAYMENT_PAGE, json={"token": "t", "approve": True}).status_code == 404


def test_a_payment_of_another_order_is_409(client, gateway, order_id):
    response = pay(client, order_id, gateway.approve("tbk-ajeno", str(OrderId.new())))

    assert response.status_code == 409
    assert response.json()["error"] == "PaymentConflictError"


def test_courier_and_tracking_number_fit_their_columns(client, gateway, order_id):
    pay(client, order_id, gateway.approve("tbk-ok", order_id))
    url = f"/orders/{order_id}/dispatch"

    too_long = client.post(url, json={"courier": "C" * 81, "tracking_number": "1"})
    tracking_too_long = client.post(url, json={"courier": "C", "tracking_number": "9" * 81})
    widest = client.post(url, json={"courier": "C" * 80, "tracking_number": "9" * 80})

    assert too_long.status_code == tracking_too_long.status_code == 422
    assert widest.status_code == 200


def test_a_token_longer_than_128_characters_is_422(client, order_id):
    response = pay(client, order_id, "x" * 129)

    assert response.status_code == 422
    assert response.json() == {
        "error": "InvalidRequestError",
        "detail": "body.token: String should have at most 128 characters",
    }
