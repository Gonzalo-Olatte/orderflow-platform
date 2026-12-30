"""Avisos en vivo de punta a punta (tarea 3.9).

Un cliente WebSocket real conectado a ``/ws`` de audit-catalog recibe lo que hace orders-inventory
por su API y su job de vencimiento, a través del outbox, el relay y RabbitMQ:

- ``price_changed`` y ``stock_changed`` de un SKU de su carrito (y nada de otro SKU).
- El cambio de precio de cualquier producto por el canal ``stock``, que sigue el catálogo (4.2.3).
- ``stock_changed`` cuando la orden de otro cliente reserva la última unidad y cuando, al vencer,
  la libera (4.2.1).
- ``OrderCancelled`` con motivo ``PAYMENT_EXPIRED`` por el canal de la orden cuando vence sin pago,
  y ``seconds_left`` de la orden por REST (el plazo al crearla; ``null`` una vez cancelada).

El plazo de pago es de 1 minuto (el mínimo que admite la política del tenant), así que la
prueba espera a que venza de verdad: el job corre cada segundo.
"""

import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from websockets.sync.client import ClientConnection, connect

from tests.conftest import StackFactory
from tests.stack import Stack, http, wait_for

LIVE_SECONDS = 60
EXPIRY_SECONDS = 150
HEARTBEAT_SECONDS = 15


def receive(ws: ClientConnection, timeout: float = LIVE_SECONDS) -> dict[str, Any]:
    return dict(json.loads(ws.recv(timeout=timeout)))


def ask(ws: ClientConnection, message: dict[str, Any]) -> dict[str, Any]:
    ws.send(json.dumps(message))
    return receive(ws)


def live_queues(stack: Stack) -> int:
    """Colas en vivo enlazadas al exchange de eventos registrados de la prueba (el consumidor
    anuncia ahí lo que guardó): la API está lista para repartir."""
    recorded = f"{stack.resources.queue}.recorded"
    path = stack.resource_path("exchanges", recorded) + "/bindings/source"
    reply = stack.rabbitmq("GET", path)
    if reply.status != 200:
        return 0
    return sum(1 for b in reply.body if b["destination"].startswith("audit-catalog.live."))


def create_product(stack: Stack, sku: str, price: str, stock: int) -> None:
    body = {"sku": sku, "name": f"Producto {sku}", "price": price, "currency": "CLP"}
    reply = http("POST", f"{stack.orders_url}/products", {**body, "initial_stock": stock})
    assert reply.status == 201, reply.body


def set_payment_window(stack: Stack, minutes: int) -> None:
    url = f"{stack.orders_url}/tenants/default"
    policies = http("GET", url).body["policies"]
    reply = http("PUT", f"{url}/policies", {**policies, "payment_window_minutes": minutes})
    assert reply.status == 200, reply.body


def until(ws: ClientConnection, last: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
    """Lo que llega hasta el primer mensaje que cumple ``last``, incluido."""
    received = []
    while True:
        received.append(receive(ws))
        if last(received[-1]):
            return received


def subscribe_order(ws: ClientConnection, order_id: str) -> None:
    """Como el panel: reintenta mientras la auditoría aún no registra la orden."""
    deadline = time.monotonic() + LIVE_SECONDS
    while True:
        reply = ask(ws, {"type": "subscribe", "channel": "order", "order_id": order_id})
        if reply["type"] == "subscribed":
            return
        assert reply["code"] == "order_not_found", reply
        assert time.monotonic() < deadline, "la auditoría no registró la orden"
        time.sleep(1)


def test_cart_notices_and_payment_expiry_arrive_through_the_live_connection(
    make_stack: StackFactory,
) -> None:
    run = uuid.uuid4().hex[:6].upper()
    in_cart, other = f"CART-{run}", f"OTHER-{run}"
    env = {"ORDER_EXPIRATION_INTERVAL_SECONDS": "1"}
    with make_stack(expirer=True, extra_env=env) as stack:
        set_payment_window(stack, minutes=1)
        create_product(stack, in_cart, "10000", 5)
        create_product(stack, other, "5000", 5)
        wait_for(
            "la API de audit-catalog enlaza su cola en vivo",
            lambda: True if live_queues(stack) > 0 else None,
            LIVE_SECONDS,
            stack.diagnostics,
        )
        ws_url = stack.audit_url.replace("http://", "ws://") + "/ws"
        with connect(ws_url, open_timeout=10) as ws, connect(ws_url, open_timeout=10) as catalog:
            assert ask(catalog, {"type": "subscribe", "channel": "stock"})["type"] == "subscribed"
            cart = ask(ws, {"type": "subscribe", "channel": "cart", "skus": [in_cart.lower()]})
            assert (cart["type"], cart["skus"]) == ("subscribed", [in_cart])

            # Cambios por la API de orders-inventory: solo los del SKU del carrito llegan.
            for sku in (other, in_cart):
                reply = http("PUT", f"{stack.orders_url}/products/{sku}/price", {"price": "12000"})
                assert reply.status == 200, reply.body
                reply = http(
                    "POST",
                    f"{stack.orders_url}/products/{sku}/stock-adjustments",
                    {"change": -4},
                    {"Idempotency-Key": str(uuid.uuid4())},
                )
                assert reply.status == 200, reply.body

            # El alta del producto pudo dejar un ajuste inicial en camino: se salta.
            notices = until(ws, lambda m: m["type"] == "stock_changed" and m["available"] == 1)
            assert all(notice["sku"] == in_cart for notice in notices)
            prices = [notice for notice in notices if notice["type"] == "price_changed"]
            assert [(n["old_price"], n["new_price"]) for n in prices] == [("10000", "12000")]

            # El catálogo recibe los dos cambios de precio, con el anterior y el nuevo.
            changes: list[tuple[str, ...]] = []
            while len(changes) < 2:
                event = receive(catalog)["event"]
                if event["event_type"] == "ProductPriceChanged":
                    fields = ("sku", "old_price", "old_currency", "new_price", "new_currency")
                    changes.append(tuple(event["payload"][field] for field in fields))
            assert changes == [
                (other, "5000", "CLP", "12000", "CLP"),
                (in_cart, "10000", "CLP", "12000", "CLP"),
            ]

            # Una orden que no se paga: vence al minuto y el canal de la orden lo avisa.
            created = http(
                "POST",
                f"{stack.orders_url}/orders",
                {"items": [{"sku": in_cart, "quantity": 1}]},
                headers={"Idempotency-Key": f"e2e-live-{run}"},
            )
            assert created.status == 201, created.body
            order_id, pay_until = created.body["order_id"], created.body["pay_until"]
            # El servidor dice cuánto falta (ventana de 1 minuto): el panel cuenta desde aquí.
            assert 0 < created.body["seconds_left"] <= 60
            # La orden reservó la última unidad: el carrito se entera sin esperar al checkout.
            reserved = until(ws, lambda m: m["type"] == "stock_changed")[-1]
            assert (reserved["sku"], reserved["available"]) == (in_cart, 0)
            subscribe_order(ws, order_id)

            available: list[int] = []
            deadline = time.monotonic() + EXPIRY_SECONDS
            while True:
                assert time.monotonic() < deadline, stack.diagnostics()
                try:
                    message = receive(ws, timeout=HEARTBEAT_SECONDS)
                except TimeoutError:
                    # Como el panel: un ping cada 15 s mantiene viva la conexión (cierra a los 90).
                    ws.send(json.dumps({"type": "ping"}))
                    continue
                if message["type"] == "stock_changed":
                    available.append(message["available"])
                # OrderCreated puede llegar en vivo si se guardó justo al suscribirse: se salta.
                if message["type"] == "event" and (
                    message["event"]["event_type"] == "OrderCancelled"
                ):
                    break
            # La liberación sale antes que la cancelación, en la misma transacción.
            assert available == [1]
            cancelled = message["event"]
            assert message["order_id"] == order_id
            assert cancelled["payload"]["reason"] == "PAYMENT_EXPIRED"
            # Venció recién cuando pasó el plazo que la API entregó para la cuenta regresiva.
            assert datetime.fromisoformat(cancelled["occurred_at"]) >= datetime.fromisoformat(
                pay_until
            )
            pong = ask(ws, {"type": "ping"})
            assert pong["type"] == "pong"
            # Al recargar, el panel relee la orden: ya no hay cuenta regresiva.
            read = http("GET", f"{stack.orders_url}/orders/{order_id}")
            assert (read.body["status"], read.body["seconds_left"]) == ("CANCELLED", None)
            assert datetime.fromisoformat(pong["server_time"]).tzinfo is not None
