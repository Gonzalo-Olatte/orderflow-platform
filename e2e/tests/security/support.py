"""Lo que usan los ataques: una tienda de prueba, un publicador hostil y la revisión de la base."""

import asyncio
import json
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import aio_pika
import pamqp.encode
import psycopg

from tests.stack import Reply, Stack, http

ACCEPTED = "ACCEPTED"

# Cada consulta devuelve las filas que rompen una regla; sin filas, la regla se cumple.
RULES = {
    "reserved es la suma de las órdenes que aún no se despachan": """
        SELECT p.sku, p.reserved, COALESCE(live.units, 0)
        FROM products p LEFT JOIN (
            SELECT l.sku, SUM(l.quantity) AS units
            FROM order_lines l JOIN orders o ON o.id = l.order_id
            WHERE o.status IN ('PENDING_PAYMENT', 'AWAITING_DISPATCH') GROUP BY l.sku
        ) live USING (sku)
        WHERE p.reserved <> COALESCE(live.units, 0)""",
    "nunca hay más unidades reservadas que en bodega": """
        SELECT sku, on_hand, reserved FROM products WHERE reserved > on_hand OR reserved < 0""",
    "una orden tiene a lo más un pago aceptado": """
        SELECT order_id, COUNT(*) FROM payments WHERE outcome = 'ACCEPTED'
        GROUP BY order_id HAVING COUNT(*) > 1""",
    "una orden pagada tiene su pago aceptado": """
        SELECT o.id, o.status FROM orders o
        WHERE o.status NOT IN ('PENDING_PAYMENT', 'CANCELLED') AND NOT EXISTS (
            SELECT 1 FROM payments p WHERE p.order_id = o.id AND p.outcome = 'ACCEPTED')""",
    "se cobra exactamente el total de la orden": """
        SELECT p.order_id, p.amount, l.total FROM payments p JOIN (
            SELECT order_id, SUM(quantity * unit_price_amount) AS total
            FROM order_lines GROUP BY order_id
        ) l USING (order_id) WHERE p.outcome = 'ACCEPTED' AND p.amount <> l.total""",
    "la pasarela no cobró nada que la tienda no registrara": """
        SELECT g.token, t.order_id
        FROM simulated_webpay_transactions g JOIN payment_transactions t USING (token)
        WHERE g.committed_at IS NOT NULL AND g.approved AND NOT EXISTS (
            SELECT 1 FROM payments p WHERE p.payment_ref = t.payment_ref)""",
    "cada clave de idempotencia creó una orden distinta": """
        SELECT order_id, COUNT(*) FROM idempotency_keys WHERE order_id IS NOT NULL
        GROUP BY order_id HAVING COUNT(*) > 1""",
}


def broken_rules(conninfo: str) -> dict[str, list[Any]]:
    """Las reglas de stock, órdenes y pagos que la base no cumple."""
    with psycopg.connect(conninfo) as connection:
        found = {rule: connection.execute(query).fetchall() for rule, query in RULES.items()}
    return {rule: rows for rule, rows in found.items() if rows}


def at_once[T](times: int, action: Callable[[int], T]) -> list[T]:
    """Ejecuta ``action`` en ``times`` hilos simultáneos."""
    with ThreadPoolExecutor(times) as pool:
        return list(pool.map(action, range(times)))


def statuses(replies: Sequence[Reply]) -> Counter[int]:
    return Counter(reply.status for reply in replies)


@dataclass(frozen=True)
class Shop:
    """Un cliente y un operador de la tienda, por la API de orders-inventory."""

    url: str
    conninfo: str = field(repr=False)

    def post(self, path: str, body: Any = None, key: str | None = None) -> Reply:
        headers = {} if key is None else {"Idempotency-Key": key}
        return http("POST", f"{self.url}{path}", body, headers)

    def product(self, stock: int, price: str = "1000") -> str:
        sku = f"SEC-{uuid.uuid4().hex[:10].upper()}"
        body = {"sku": sku, "name": "Producto", "price": price, "currency": "CLP"}
        reply = self.post("/products", {**body, "initial_stock": stock})
        assert reply.status == 201, reply.body
        return sku

    def stock(self, sku: str) -> tuple[int, int]:
        """Unidades en bodega y reservadas."""
        body = http("GET", f"{self.url}/products/{sku}").body
        return body["on_hand"], body["reserved"]

    def buy(self, sku: str, quantity: int = 1, key: str | None = None) -> Reply:
        items = [{"sku": sku, "quantity": quantity}]
        return self.post("/orders", {"items": items}, key or str(uuid.uuid4()))

    def order(self, sku: str, quantity: int = 1) -> str:
        reply = self.buy(sku, quantity)
        assert reply.status == 201, reply.body
        return str(reply.body["order_id"])

    def approved_payment(self, order_id: str) -> str:
        """Una transacción que el cliente ya aprobó y la tienda todavía no confirma."""
        started = self.post(f"/orders/{order_id}/payment-transactions")
        assert started.status == 201, started.body
        token = str(started.body["token"])
        answer = {"token": token, "approve": True}
        assert self.post("/simulated-webpay/payments", answer).status == 204
        return token

    def confirm(self, order_id: str, token: str) -> Reply:
        return self.post(f"/orders/{order_id}/payment", {"token": token})

    def cancel(self, order_id: str) -> Reply:
        return self.post(f"/orders/{order_id}/cancellation", {"reason": "CUSTOMER"})

    def paid(self, sku: str) -> str:
        order_id = self.order(sku)
        assert self.confirm(order_id, self.approved_payment(order_id)).status == 200
        return order_id

    def dispatched(self, sku: str) -> str:
        order_id = self.paid(sku)
        shipment = {"courier": "Chilexpress", "tracking_number": "1"}
        assert self.post(f"/orders/{order_id}/dispatch", shipment).status == 200
        return order_id

    def delivered(self, sku: str) -> str:
        order_id = self.dispatched(sku)
        assert self.post(f"/orders/{order_id}/deliver").status == 200
        return order_id

    def status(self, order_id: str) -> str:
        return str(http("GET", f"{self.url}/orders/{order_id}").body["status"])

    def accepted_payments(self, order_id: str) -> int:
        query = "SELECT COUNT(*) FROM payments WHERE order_id = %s AND outcome = %s"
        with psycopg.connect(self.conninfo) as connection:
            row = connection.execute(query, (order_id, ACCEPTED)).fetchone()
        assert row is not None
        return int(row[0])

    def refunds(self, order_id: str) -> int:
        query = "SELECT COUNT(*) FROM outbox WHERE aggregate_id = %s AND event_type = %s"
        with psycopg.connect(self.conninfo) as connection:
            row = connection.execute(query, (order_id, "RefundRequested")).fetchone()
        assert row is not None
        return int(row[0])

    def let_payment_window_pass(self, order_id: str) -> None:
        """Adelanta el plazo de pago en la base: esperar el real tomaría un minuto."""
        with psycopg.connect(self.conninfo) as connection:
            connection.execute(
                "UPDATE orders SET pay_until = now() - interval '1 second' WHERE id = %s",
                (order_id,),
            )

    def assert_consistent(self) -> None:
        assert broken_rules(self.conninfo) == {}


def event(event_type: str = "StockAdjusted", **changes: Any) -> dict[str, Any]:
    """Un sobre válido como los que publica orders-inventory."""
    sku = changes.get("aggregate_id", f"SEC-{uuid.uuid4().hex[:10].upper()}")
    return {
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "event_version": 1,
        "aggregate_id": sku,
        "occurred_at": datetime.now(UTC).isoformat(),
        "position": 1,
        "payload": {"sku": sku, "change": 1, "on_hand": 1, "reserved": 0, "available": 1},
        **changes,
    }


UNREADABLE = "propiedad ilegible"
_encode_short_text = pamqp.encode.METHODS["shortstr"]


def _raw_short_text(value: str) -> bytes:
    """Como el del cliente AMQP, salvo que ``UNREADABLE`` sale como bytes que no son UTF-8."""
    return b"\x04\xff\xfe\xfdA" if value == UNREADABLE else _encode_short_text(value)


class HostilePublisher:
    """Publica en el exchange de los eventos lo que orders-inventory nunca enviaría."""

    def __init__(self, stack: Stack) -> None:
        self._stack = stack

    async def _connect(self) -> aio_pika.abc.AbstractConnection:
        env = self._stack.env
        return await aio_pika.connect(
            host=env["RABBITMQ_HOST"],
            port=int(env["RABBITMQ_PORT"]),
            login=env["RABBITMQ_DEFAULT_USER"],
            password=env["RABBITMQ_DEFAULT_PASS"],
            virtualhost=env.get("RABBITMQ_VHOST") or "/",
        )

    def publish(self, *bodies: bytes | dict[str, Any], **properties: Any) -> None:
        async def go() -> None:
            async with await self._connect() as connection:
                channel = await connection.channel(publisher_confirms=True)
                exchange = await channel.get_exchange(self._stack.resources.exchange)
                for body in bodies:
                    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                    message = aio_pika.Message(raw, **properties)
                    await exchange.publish(message, "orders-inventory.Attack", mandatory=True)

        pamqp.encode.METHODS["shortstr"] = _raw_short_text
        try:
            asyncio.run(go())
        finally:
            pamqp.encode.METHODS["shortstr"] = _encode_short_text

    def waiting(self, queue: str) -> int:
        """Mensajes listos en la cola, contados por el broker en este instante."""

        async def go() -> int:
            async with await self._connect() as connection:
                channel = await connection.channel()
                declared = await channel.declare_queue(queue, passive=True)
                return declared.declaration_result.message_count or 0

        return asyncio.run(go())
