"""Crear y cancelar una orden produce su línea de tiempo completa en audit-catalog (tarea 3.6).

Recorre el camino real: API de orders-inventory → PostgreSQL (orden + outbox en la misma
transacción) → relay → RabbitMQ → consumidor → MongoDB → API de audit-catalog. Lo esperado no se
escribe a mano: es lo que orders-inventory dejó en su outbox para esa orden (ids, tipos, orden de
publicación, correlation_id y payload), así que la prueba detecta un evento perdido, duplicado,
desordenado o alterado en el camino.
"""

import uuid
from collections.abc import Callable
from typing import Any

import psycopg
from psycopg.rows import dict_row

from tests.conftest import StackFactory
from tests.proxy import TcpProxy
from tests.stack import Reply, Stack, http, wait_for

TIMELINE_SECONDS = 90
INITIAL_STOCK = 5
QUANTITY = 2


def outbox_events(conninfo: str, order_id: str) -> list[dict[str, Any]]:
    """Los eventos de la orden según orders-inventory, en orden de publicación."""
    with psycopg.connect(conninfo, row_factory=dict_row) as connection:
        rows = connection.execute(
            "SELECT event_id, event_type, event_version, position, correlation_id, payload,"
            " published_at FROM outbox WHERE aggregate_id = %s ORDER BY position",
            (order_id,),
        ).fetchall()
    return rows


def created_orders(conninfo: str) -> int:
    """Órdenes creadas en toda la base de la prueba, según el outbox."""
    with psycopg.connect(conninfo) as connection:
        row = connection.execute(
            "SELECT count(*) FROM outbox WHERE event_type = 'OrderCreated'"
        ).fetchone()
    assert row is not None
    return int(row[0])


def pending_events(conninfo: str) -> int:
    with psycopg.connect(conninfo) as connection:
        row = connection.execute(
            "SELECT count(*) FROM outbox WHERE published_at IS NULL"
        ).fetchone()
    assert row is not None
    return int(row[0])


def as_timeline(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "event_id": str(row["event_id"]),
            "event_type": row["event_type"],
            "event_version": row["event_version"],
            "position": row["position"],
            "correlation_id": row["correlation_id"],
            "payload": row["payload"],
        }
        for row in rows
    ]


def timeline(stack: Stack, order_id: str) -> Reply:
    return http("GET", f"{stack.audit_url}/orders/{order_id}/timeline", timeout=10)


def comparable(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("event_id", "event_type", "event_version", "position", "correlation_id", "payload")
    return [{key: event[key] for key in keys} for event in events]


def create_product(stack: Stack, sku: str) -> None:
    reply = http(
        "POST",
        f"{stack.orders_url}/products",
        {
            "sku": sku,
            "name": "Polera E2E",
            "price": "9990",
            "currency": "CLP",
            "initial_stock": INITIAL_STOCK,
        },
    )
    assert reply.status == 201, reply.body


def create_order(stack: Stack, sku: str, key: str, request_id: str) -> Reply:
    return http(
        "POST",
        f"{stack.orders_url}/orders",
        {"items": [{"sku": sku, "quantity": QUANTITY}]},
        headers={"Idempotency-Key": key, "X-Request-ID": request_id},
    )


def cancel_order(stack: Stack, order_id: str, request_id: str) -> Reply:
    return http(
        "POST",
        f"{stack.orders_url}/orders/{order_id}/cancellation",
        {"reason": "CUSTOMER"},
        headers={"X-Request-ID": request_id},
    )


def available(stack: Stack, sku: str) -> int:
    reply = http("GET", f"{stack.orders_url}/products/{sku}")
    assert reply.status == 200, reply.body
    return int(reply.body["available"])


def complete_timeline(stack: Stack, conninfo: str, order_id: str) -> list[dict[str, Any]]:
    """Espera a que la auditoría muestre todos los eventos que el outbox tiene de la orden."""
    expected = as_timeline(outbox_events(conninfo, order_id))
    assert expected, "orders-inventory no dejó eventos de la orden en su outbox"

    def probe() -> list[dict[str, Any]] | None:
        stack.assert_alive()
        reply = timeline(stack, order_id)
        if reply.status == 200 and len(reply.body["events"]) >= len(expected):
            events: list[dict[str, Any]] = reply.body["events"]
            return events
        return None

    events = wait_for(
        "la línea de tiempo completa en audit-catalog",
        probe,
        TIMELINE_SECONDS,
        stack.diagnostics,
    )
    assert comparable(events) == expected
    return events


def create_and_cancel(stack: Stack, sku: str, run: str) -> str:
    key = f"e2e-{run}"
    created = create_order(stack, sku, key, f"e2e-create-{run}")
    assert created.status == 201, created.body
    order_id: str = created.body["order_id"]
    assert available(stack, sku) == INITIAL_STOCK - QUANTITY

    # Reintento del cliente con la misma clave: la misma orden, marcada como repetida, y ninguna
    # orden ni evento nuevos. seconds_left es el de ahora, así que puede haber bajado.
    replay = create_order(stack, sku, key, f"e2e-retry-{run}")
    assert replay.status == 201, replay.body
    assert {name.lower(): value for name, value in replay.headers.items()}.get(
        "idempotent-replayed"
    ) == "true"
    left = replay.body.pop("seconds_left")
    assert 0 < left <= created.body["seconds_left"]
    assert replay.body == {k: v for k, v in created.body.items() if k != "seconds_left"}

    cancelled = cancel_order(stack, order_id, f"e2e-cancel-{run}")
    assert cancelled.status == 200, cancelled.body
    assert cancelled.body["status"] == "CANCELLED"
    assert available(stack, sku) == INITIAL_STOCK
    return order_id


def test_create_and_cancel_produce_the_full_audit_timeline(
    make_stack: StackFactory, orders_db: str
) -> None:
    run = uuid.uuid4().hex[:8]
    sku = f"E2E-{run.upper()}"
    with make_stack() as stack:
        create_product(stack, sku)
        order_id = create_and_cancel(stack, sku, run)

        events = complete_timeline(stack, orders_db, order_id)

        assert [event["event_type"] for event in events] == ["OrderCreated", "OrderCancelled"]
        assert [event["correlation_id"] for event in events] == [
            f"e2e-create-{run}",
            f"e2e-cancel-{run}",
        ]
        created, cancelled = (event["payload"] for event in events)
        assert created["order_id"] == cancelled["order_id"] == order_id
        assert [(line["sku"], line["quantity"]) for line in created["lines"]] == [(sku, QUANTITY)]
        assert [(line["sku"], line["quantity"]) for line in cancelled["released"]] == [
            (sku, QUANTITY)
        ]
        assert cancelled["reason"] == "CUSTOMER"
        positions = [event["position"] for event in events]
        assert positions == sorted(positions)
        assert all(row["published_at"] is not None for row in outbox_events(orders_db, order_id))
        assert stack.queue_messages(f"{stack.resources.queue}.dead") == 0
        assert created_orders(orders_db) == 1  # el reintento con la misma clave no creó otra


def logged(stack: Stack, process: str, since: int, *messages: str) -> Callable[[], bool | None]:
    """Sonda para ``wait_for``: el proceso registró alguno de ``messages`` después de ``since``."""

    def probe() -> bool | None:
        stack.assert_alive()
        text = stack.log(process, since)
        return True if any(f'"message": "{message}"' in text for message in messages) else None

    return probe


def test_timeline_completes_after_postgresql_rabbitmq_and_mongodb_outages(
    make_stack: StackFactory, orders_db: str, infra: dict[str, str]
) -> None:
    """Cada dependencia cae y vuelve; ningún proceso se cae y la línea de tiempo se completa.

    0. La API pierde PostgreSQL: responde 500 sin crear nada y vuelve a atender cuando la base
       vuelve.
    1. El relay pierde PostgreSQL y RabbitMQ cae: la API igual crea y cancela la orden (su
       conexión no pasa por ese proxy) y los eventos esperan en el outbox.
    2. PostgreSQL vuelve, RabbitMQ no: el relay lee el outbox pero no logra publicar.
    3. RabbitMQ vuelve y MongoDB cae: el relay publica, el consumidor no puede guardar y la
       auditoría responde 503.
    4. MongoDB vuelve: el consumidor registra lo que quedó en la cola, sin pérdidas ni duplicados.

    Cada fase lee solo lo que los logs escribieron después de su corte.
    """
    run = uuid.uuid4().hex[:8]
    sku = f"E2E-{run.upper()}"
    api_postgres = TcpProxy(infra["POSTGRES_HOST"], int(infra["POSTGRES_PORT"]))
    relay_postgres = TcpProxy(infra["POSTGRES_HOST"], int(infra["POSTGRES_PORT"]))
    rabbitmq = TcpProxy(infra["RABBITMQ_HOST"], int(infra["RABBITMQ_PORT"]))
    mongodb = TcpProxy(infra["MONGO_HOST"], int(infra["MONGO_PORT"]))
    with (
        api_postgres,
        relay_postgres,
        rabbitmq,
        mongodb,
        make_stack(
            rabbitmq.port,
            mongodb.port,
            api_postgres_port=api_postgres.port,
            relay_postgres_port=relay_postgres.port,
        ) as stack,
    ):
        create_product(stack, sku)
        # El StockAdjusted del alta sale antes de los cortes: no se confunde con los de la orden.
        wait_for(
            "el relay publica el alta del producto",
            lambda: True if pending_events(orders_db) == 0 else None,
            TIMELINE_SECONDS,
            stack.diagnostics,
        )

        def published(order_id: str) -> list[bool]:
            return [row["published_at"] is not None for row in outbox_events(orders_db, order_id)]

        # 0.
        api_postgres.down()
        refused = create_order(stack, sku, f"e2e-{run}", f"e2e-down-{run}")
        assert refused.status == 500, refused.body
        assert refused.headers.get("x-request-id") == f"e2e-down-{run}"
        stack.assert_alive()
        api_postgres.up()

        # 1.
        relay, consumer = stack.log_mark("relay"), stack.log_mark("consumer")
        relay_postgres.down()
        rabbitmq.down()
        order_id = create_and_cancel(stack, sku, run)
        wait_for(
            "el relay reporta que perdió su base",
            logged(stack, "relay", relay, "outbox.relay.database_unavailable"),
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        wait_for(
            "el consumidor reporta que perdió RabbitMQ",
            logged(stack, "consumer", consumer, "events.consumer.unavailable"),
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        assert published(order_id) == [False, False]
        assert timeline(stack, order_id).status == 404

        # 2.
        relay = stack.log_mark("relay")
        relay_postgres.up()
        wait_for(
            "el relay lee el outbox e intenta publicar sin broker",
            logged(stack, "relay", relay, "outbox.event.publish_failed"),
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        assert published(order_id) == [False, False]
        assert timeline(stack, order_id).status == 404

        # 3.
        consumer = stack.log_mark("consumer")
        mongodb.down()
        rabbitmq.up()
        wait_for(
            "el relay publica los eventos pendientes",
            lambda: True if all(published(order_id)) else None,
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        wait_for(
            "el consumidor no logra guardar en MongoDB",
            logged(
                stack,
                "consumer",
                consumer,
                "events.message.retry_scheduled",
                "events.consumer.unavailable",
            ),
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        unavailable = timeline(stack, order_id)
        assert unavailable.status == 503, unavailable.body
        assert unavailable.body["error"]

        # 4.
        mongodb.up()
        events = complete_timeline(stack, orders_db, order_id)
        assert [event["event_type"] for event in events] == ["OrderCreated", "OrderCancelled"]
        assert stack.queue_messages(f"{stack.resources.queue}.dead") == 0
        assert created_orders(orders_db) == 1  # el 500 de la fase 0 no creó nada
        stack.assert_alive()
