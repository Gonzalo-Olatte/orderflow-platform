"""Ataques a las reglas del negocio, muchos simultáneos.

Después de cada uno, la fixture ``shop`` comprueba en la base que stock, órdenes y pagos cuadran
(``support.RULES``).
"""

import uuid

import pytest

from tests.security.support import Shop, at_once, statuses
from tests.stack import Reply, http, wait_for


def test_simultaneous_purchases_never_oversell(shop: Shop) -> None:
    sku = shop.product(stock=10)

    replies = at_once(40, lambda _: shop.buy(sku))

    assert statuses(replies) == {201: 10, 409: 30}
    assert shop.stock(sku) == (10, 10)


def test_carts_and_direct_orders_compete_for_the_same_units(shop: Shop) -> None:
    sku = shop.product(stock=5)
    carts = [shop.post("/carts").body["cart_id"] for _ in range(10)]
    for cart in carts:
        assert shop.post(f"/carts/{cart}/items", {"sku": sku, "quantity": 1}).status == 200

    def attack(index: int) -> int:
        if index % 2:
            return shop.buy(sku).status
        return shop.post(f"/carts/{carts[index // 2]}/checkout", key=str(uuid.uuid4())).status

    assert sorted(at_once(20, attack)) == [201] * 5 + [409] * 15
    assert shop.stock(sku) == (5, 5)


def test_an_idempotency_key_buys_once(shop: Shop) -> None:
    sku, key = shop.product(stock=10), str(uuid.uuid4())

    replies = at_once(20, lambda _: shop.buy(sku, key=key))

    # La repetida que llega con la primera en curso se rechaza; cuántas son depende del reloj.
    bought = [reply for reply in replies if reply.status == 201]
    refused = {(reply.status, reply.body["error"]) for reply in replies if reply.status != 201}
    assert refused <= {(409, "IdempotencyKeyInProgressError")}
    assert len({reply.body["order_id"] for reply in bought}) == 1
    assert shop.buy(sku, key=key).body["order_id"] == bought[0].body["order_id"]
    assert shop.stock(sku) == (10, 1)


def test_an_idempotency_key_does_not_serve_another_purchase(shop: Shop) -> None:
    sku, key = shop.product(stock=10), str(uuid.uuid4())
    assert shop.buy(sku, 1, key).status == 201
    cart = shop.post("/carts").body["cart_id"]
    assert shop.post(f"/carts/{cart}/items", {"sku": sku, "quantity": 1}).status == 200

    assert shop.buy(sku, 9, key).status == 422
    assert shop.post(f"/carts/{cart}/checkout", key=key).status == 422
    assert shop.stock(sku) == (10, 1)


@pytest.mark.parametrize(
    "line",
    [
        {"unit_price": "1"},
        {"price": "0"},
        {"quantity": 0},
        {"quantity": -5},
        {"quantity": True},
        {"quantity": "2"},
        {"quantity": 1.5},
        {"quantity": 2**31},
        {"quantity": 10**30},
    ],
)
def test_price_and_quantity_cannot_be_altered(shop: Shop, line: dict[str, object]) -> None:
    sku = shop.product(stock=10)
    items = [{"sku": sku, "quantity": 1, **line}]

    assert shop.post("/orders", {"items": items}, str(uuid.uuid4())).status == 422
    assert shop.stock(sku) == (10, 0)


def test_the_customer_pays_the_price_frozen_in_the_order(shop: Shop) -> None:
    sku = shop.product(stock=1, price="5000")
    order_id = shop.order(sku)
    assert http("PUT", f"{shop.url}/products/{sku}/price", {"price": "1"}).status == 200

    paid = shop.confirm(order_id, shop.approved_payment(order_id))

    assert (paid.status, paid.body["order"]["total"]) == (200, "5000")


def test_confirming_a_payment_many_times_charges_once(shop: Shop) -> None:
    order_id = shop.order(shop.product(stock=1))
    token = shop.approved_payment(order_id)

    replies = at_once(15, lambda _: shop.confirm(order_id, token))

    assert set(statuses(replies)) <= {200, 409}
    assert shop.accepted_payments(order_id) == 1


def test_many_transactions_of_an_order_charge_once(shop: Shop) -> None:
    order_id = shop.order(shop.product(stock=1))
    tokens = [shop.approved_payment(order_id) for _ in range(6)]

    replies = at_once(6, lambda index: shop.confirm(order_id, tokens[index]))

    assert statuses(replies) == {200: 1, 409: 5}
    assert shop.accepted_payments(order_id) == 1


def test_the_payment_of_a_cheap_order_does_not_pay_an_expensive_one(shop: Shop) -> None:
    cheap = shop.order(shop.product(stock=1, price="1"))
    expensive = shop.order(shop.product(stock=1, price="999999"))

    assert shop.confirm(expensive, shop.approved_payment(cheap)).status == 409
    assert shop.status(expensive) == "PENDING_PAYMENT"


def test_a_cancelled_order_is_not_charged(shop: Shop) -> None:
    sku = shop.product(stock=1)
    order_id = shop.order(sku)
    token = shop.approved_payment(order_id)
    assert shop.cancel(order_id).status == 200

    assert shop.confirm(order_id, token).status == 409
    assert shop.post(f"/orders/{order_id}/payment-transactions").status == 409
    assert shop.accepted_payments(order_id) == 0
    assert shop.stock(sku) == (1, 0)


def test_an_expired_order_is_not_charged(shop: Shop) -> None:
    sku = shop.product(stock=1)
    order_id = shop.order(sku)
    token = shop.approved_payment(order_id)
    shop.let_payment_window_pass(order_id)

    assert shop.confirm(order_id, token).status == 409
    assert shop.accepted_payments(order_id) == 0


def test_paying_and_cancelling_at_once_leaves_one_outcome(shop: Shop) -> None:
    sku = shop.product(stock=8)
    orders = [shop.order(sku) for _ in range(8)]
    tokens = [shop.approved_payment(order_id) for order_id in orders]

    def attack(index: int) -> int:
        order_id = orders[index // 2]
        if index % 2:
            return shop.cancel(order_id).status
        return shop.confirm(order_id, tokens[index // 2]).status

    results = at_once(16, attack)

    for index, order_id in enumerate(orders):
        paid, cancelled = results[2 * index], results[2 * index + 1]
        expected = {
            (200, 409): ("AWAITING_DISPATCH", 1),
            (409, 200): ("CANCELLED", 0),
            # Pagó y luego canceló: la cancelación devuelve el dinero.
            (200, 200): ("CANCELLED", 1),
        }
        assert (paid, cancelled) in expected
        assert (shop.status(order_id), shop.accepted_payments(order_id)) == expected[
            (paid, cancelled)
        ]
        assert shop.refunds(order_id) == ((paid, cancelled) == (200, 200))


def test_cancelling_a_paid_order_refunds_it_once(shop: Shop) -> None:
    order_id = shop.paid(shop.product(stock=1))

    replies = at_once(8, lambda _: shop.cancel(order_id))

    assert statuses(replies) == {200: 1, 409: 7}
    assert (shop.status(order_id), shop.accepted_payments(order_id)) == ("CANCELLED", 1)
    assert shop.refunds(order_id) == 1


def test_returning_an_order_many_times_restocks_once(shop: Shop) -> None:
    sku = shop.product(stock=3)
    order_id = shop.delivered(sku)
    assert shop.stock(sku) == (2, 0)

    replies = at_once(10, lambda _: shop.post(f"/orders/{order_id}/retract"))

    assert statuses(replies) == {200: 1, 409: 9}
    # El producto todavía no vuelve a la bodega: ni reembolso ni reingreso.
    assert (shop.refunds(order_id), shop.stock(sku)) == (0, (2, 0))

    replies = at_once(10, lambda _: shop.post(f"/orders/{order_id}/receive-return"))

    assert statuses(replies) == {200: 1, 409: 9}
    assert shop.refunds(order_id) == 1
    assert shop.stock(sku) == (3, 0)


def test_receiving_a_failed_delivery_many_times_restocks_once(shop: Shop) -> None:
    sku = shop.product(stock=3)
    order_id = shop.dispatched(sku)
    failure = {"reason": "REFUSED"}

    replies = at_once(10, lambda _: shop.post(f"/orders/{order_id}/fail-delivery", failure))

    assert statuses(replies) == {200: 1, 409: 9}
    assert (shop.refunds(order_id), shop.stock(sku)) == (0, (2, 0))

    replies = at_once(10, lambda _: shop.post(f"/orders/{order_id}/receive-return"))

    assert statuses(replies) == {200: 1, 409: 9}
    assert (shop.refunds(order_id), shop.stock(sku)) == (1, (3, 0))


def test_a_package_lost_on_the_way_back_is_refunded_once(shop: Shop) -> None:
    sku = shop.product(stock=3)
    order_id = shop.dispatched(sku)
    path = f"/orders/{order_id}/fail-delivery"
    assert shop.post(path, {"reason": "UNREACHABLE"}).status == 200

    replies = at_once(10, lambda _: shop.post(path, {"reason": "LOST"}))

    assert statuses(replies) == {200: 1, 409: 9}
    assert (shop.refunds(order_id), shop.stock(sku)) == (1, (2, 0))
    assert shop.post(f"/orders/{order_id}/receive-return").status == 200
    assert (shop.refunds(order_id), shop.stock(sku)) == (1, (3, 0))


def test_losing_and_receiving_a_package_at_once_refunds_once(shop: Shop) -> None:
    sku = shop.product(stock=3)
    order_id = shop.dispatched(sku)
    path = f"/orders/{order_id}/fail-delivery"
    assert shop.post(path, {"reason": "REFUSED"}).status == 200

    def settle(number: int) -> Reply:
        if number % 2:
            return shop.post(path, {"reason": "LOST"})
        return shop.post(f"/orders/{order_id}/receive-return")

    replies = at_once(10, settle)

    # Si gana la pérdida, el paquete todavía se puede recibir; si gana la recepción, ya terminó.
    assert statuses(replies) in ({200: 1, 409: 9}, {200: 2, 409: 8})
    assert shop.status(order_id) == "RETURNED"
    assert (shop.refunds(order_id), shop.stock(sku)) == (1, (3, 0))


def test_a_delivery_ends_only_one_way(shop: Shop) -> None:
    sku = shop.product(stock=3)
    order_id = shop.dispatched(sku)

    def finish(number: int) -> Reply:
        if number % 2:
            return shop.post(f"/orders/{order_id}/deliver")
        return shop.post(f"/orders/{order_id}/fail-delivery", {"reason": "REFUSED"})

    replies = at_once(10, finish)

    assert statuses(replies) == {200: 1, 409: 9}
    assert shop.status(order_id) in {"DELIVERED", "DELIVERY_FAILED"}
    assert shop.refunds(order_id) == 0
    assert shop.stock(sku) == (2, 0)


def test_cancellation_and_refund_cannot_be_chained(shop: Shop) -> None:
    sku = shop.product(stock=3)
    returned = shop.delivered(sku)
    assert shop.post(f"/orders/{returned}/retract").status == 200

    assert shop.cancel(returned).status == 409
    assert shop.post(f"/orders/{returned}/payment-transactions").status == 409
    assert shop.post(f"/orders/{returned}/deliver").status == 409
    assert shop.stock(sku) == (2, 0)


def test_the_store_expires_the_unpaid_order_and_frees_its_units(shop: Shop) -> None:
    sku = shop.product(stock=1)
    order_id = shop.order(sku)
    shop.let_payment_window_pass(order_id)
    wait_for(
        "la orden vence",
        lambda: True if shop.status(order_id) == "CANCELLED" else None,
        90,
        lambda: shop.status(order_id),
    )
    assert shop.stock(sku) == (1, 0)
