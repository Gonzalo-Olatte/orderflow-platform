"""Crear y cancelar una orden produce su línea de tiempo completa en audit-catalog (tarea 3.6).

Recorre el camino real: API de orders-inventory → PostgreSQL (orden + outbox en la misma
transacción) → relay → RabbitMQ → consumidor → MongoDB → API de audit-catalog. Lo esperado no se
escribe a mano: es lo que orders-inventory dejó en su outbox para esa orden (ids, tipos, orden de
publicación, correlation_id y payload), así que la prueba detecta un evento perdido, duplicado,
desordenado o alterado en el camino.
"""

import uuid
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

    # Reintento del cliente con la misma clave: misma respuesta y ninguna orden ni evento nuevos.
    replay = create_order(stack, sku, key, f"e2e-retry-{run}")
    assert (replay.status, replay.body) == (created.status, created.body)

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


def test_timeline_completes_after_postgresql_rabbitmq_and_mongodb_outages(
    make_stack: StackFactory, orders_db: str, infra: dict[str, str]
) -> None:
    """Cada dependencia cae y vuelve; ningún proceso se cae y la línea de tiempo se completa.

    1. El relay pierde PostgreSQL y RabbitMQ cae: la API igual crea y cancela la orden (escribe
       directo en PostgreSQL) y sus eventos esperan en el outbox.
    2. PostgreSQL vuelve, RabbitMQ no: el relay lee el outbox pero no logra publicar.
    3. RabbitMQ vuelve y MongoDB cae: el relay publica, la auditoría responde 503.
    4. MongoDB vuelve: el consumidor registra lo que quedó en la cola, sin pérdidas ni duplicados.
    """
    run = uuid.uuid4().hex[:8]
    sku = f"E2E-{run.upper()}"
    postgres = TcpProxy(infra["POSTGRES_HOST"], int(infra["POSTGRES_PORT"]))
    rabbitmq = TcpProxy(infra["RABBITMQ_HOST"], int(infra["RABBITMQ_PORT"]))
    mongodb = TcpProxy(infra["MONGO_HOST"], int(infra["MONGO_PORT"]))
    with (
        postgres,
        rabbitmq,
        mongodb,
        make_stack(rabbitmq.port, mongodb.port, relay_postgres_port=postgres.port) as stack,
    ):
        create_product(stack, sku)

        def published(order_id: str) -> list[bool]:
            return [row["published_at"] is not None for row in outbox_events(orders_db, order_id)]

        # 1.
        postgres.down()
        rabbitmq.down()
        order_id = create_and_cancel(stack, sku, run)
        wait_for(
            "el relay reporta que perdió su base",
            lambda: True if "outbox.relay.database_unavailable" in stack.log("relay") else None,
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        stack.assert_alive()
        assert published(order_id) == [False, False]
        assert timeline(stack, order_id).status == 404

        # 2.
        postgres.up()
        wait_for(
            "el relay intenta publicar sin broker",
            lambda: True if "outbox.event.publish_failed" in stack.log("relay") else None,
            TIMELINE_SECONDS,
            stack.diagnostics,
        )
        stack.assert_alive()
        assert published(order_id) == [False, False]
        assert timeline(stack, order_id).status == 404

        # 3.
        mongodb.down()
        rabbitmq.up()
        wait_for(
            "el relay publica los eventos pendientes",
            lambda: True if all(published(order_id)) else None,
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
        stack.assert_alive()
        assert "events.consumer.unavailable" in stack.log("consumer")
