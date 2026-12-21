"""Vencimiento de órdenes impagas contra PostgreSQL real (tarea 2.11).

Varios workers vencen a la vez sin pisarse: cada uno toma sus órdenes con
``SELECT ... FOR UPDATE SKIP LOCKED``, así ninguna orden se vence dos veces y el stock se
libera una sola vez. Se prueba con hilos (cada uno con su transacción) y con dos procesos
reales del job, que solo comparten la base.
"""

import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine

from orders_inventory.application.outbox_relay import relay_outbox
from orders_inventory.application.use_cases.orders import (
    create_order,
    expire_unpaid_orders,
    utc_now,
)
from orders_inventory.domain.order import CancelReason, OrderId, OrderPolicy, OrderStatus
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.value_objects import Money, Quantity, Sku
from orders_inventory.infrastructure import expiration
from orders_inventory.infrastructure.messaging.publisher import RabbitMqPublisher
from orders_inventory.infrastructure.persistence.outbox import SqlOutbox
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.locks import hold_product, wait_for_product_queue
from tests.integration.test_create_order import clock, order, stock
from tests.integration.test_outbox_relay import broker, pending, publisher
from tests.integration.test_sql_unit_of_work import read_outbox
from tests.unit.infrastructure.messaging.test_relay_process import CountingStop

__all__ = ["broker", "publisher"]  # fixtures compartidas

POLICY = OrderPolicy()
OVERDUE = 24
UNITS = 2
KEEPER_UNITS = 5
ON_HAND = 100
RUN_SECONDS = 60
SKU = "TSH-001"


def expire(engine: Engine, batch_size: int = 100) -> tuple[str, ...]:
    return expire_unpaid_orders(SqlAlchemyUnitOfWork(engine), batch_size)


def status(engine: Engine, order_id: str) -> tuple[OrderStatus, CancelReason | None]:
    with SqlAlchemyUnitOfWork(engine) as uow:
        saved = uow.orders.get(OrderId.parse(order_id))
    assert saved is not None
    return saved.status, saved.cancel_reason


def cancelled_events(engine: Engine) -> Counter[str]:
    return Counter(
        row["aggregate_id"] for row in read_outbox(engine) if row["event_type"] == "OrderCancelled"
    )


@dataclass(frozen=True)
class Expirer:
    process: subprocess.Popen[bytes]
    log: Path

    def assert_alive(self) -> None:
        assert self.process.poll() is None, self.log.read_text(encoding="utf-8", errors="replace")


class Shop:
    def __init__(self, engine: Engine, overdue: list[str], keeper: str) -> None:
        self.engine = engine
        self.overdue = overdue
        self.keeper = keeper


@pytest.fixture
def shop(clean_engine: Engine) -> Shop:
    """24 órdenes ya vencidas y una vigente que debe conservar su reserva."""
    tshirt = Sku(SKU)
    with SqlAlchemyUnitOfWork(clean_engine) as uow:
        uow.products.add(
            Product(
                tshirt, "Polera", Money.of("9990", "CLP"), Stock(Quantity(ON_HAND), Quantity(0))
            )
        )
        uow.commit()
    overdue = [
        create_order(
            SqlAlchemyUnitOfWork(clean_engine), order((SKU, UNITS)), POLICY, clock
        ).order_id
        for _ in range(OVERDUE)
    ]
    keeper = create_order(
        SqlAlchemyUnitOfWork(clean_engine), order((SKU, KEEPER_UNITS)), POLICY, utc_now
    ).order_id
    assert stock(clean_engine)[SKU] == (ON_HAND, OVERDUE * UNITS + KEEPER_UNITS)
    return Shop(clean_engine, overdue, keeper)


def assert_expired_exactly_once(shop: Shop, expired: list[str]) -> None:
    assert len(expired) == len(set(expired)), "una orden se venció más de una vez"
    assert sorted(expired) == sorted(shop.overdue)
    assert stock(shop.engine)[SKU] == (ON_HAND, KEEPER_UNITS)
    assert cancelled_events(shop.engine) == Counter(dict.fromkeys(shop.overdue, 1))
    assert status(shop.engine, shop.overdue[0]) == (
        OrderStatus.CANCELLED,
        CancelReason.PAYMENT_EXPIRED,
    )
    assert status(shop.engine, shop.keeper) == (OrderStatus.PENDING_PAYMENT, None)


def test_one_pass_expires_the_overdue_orders_and_keeps_the_rest(shop):
    expired = expire(shop.engine)

    assert_expired_exactly_once(shop, list(expired))
    assert expire(shop.engine) == ()


def test_an_order_locked_by_another_transaction_is_skipped_without_waiting(shop):
    """SKIP LOCKED: mientras otra transacción tiene bloqueada una orden, el job sigue con las
    demás en vez de esperarla; la vence en la pasada siguiente."""
    held = shop.overdue[0]
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with SqlAlchemyUnitOfWork(shop.engine) as uow:
            uow.orders.get_for_update(OrderId.parse(held))
            locked.set()
            release.wait(timeout=30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert locked.wait(timeout=10)
        started = time.monotonic()
        first = expire(shop.engine)
        elapsed = time.monotonic() - started
    finally:
        release.set()
        holder.join(timeout=10)

    assert held not in first
    assert len(first) == OVERDUE - 1
    assert elapsed < 5, f"la pasada esperó el bloqueo ({elapsed:.1f} s)"
    assert expire(shop.engine) == (held,)
    assert_expired_exactly_once(shop, [*first, held])


def test_two_parallel_workers_never_expire_the_same_order(shop):
    """Dos workers con lotes chicos compiten por las mismas órdenes vencidas.

    Cada uno toma su lote y espera el producto, que se suelta cuando ambos están en la cola. Usan
    un motor sin ``lock_timeout``: esperar al otro worker no es un error.
    """
    engine = create_engine(shop.engine.url, hide_parameters=True)
    by_worker: dict[str, list[str]] = {"A": [], "B": []}
    errors: list[str] = []

    def worker(name: str) -> None:
        try:
            while batch := expire(engine, batch_size=2):
                by_worker[name].extend(batch)
        except Exception as error:
            errors.append(repr(error))

    threads = [threading.Thread(target=worker, args=(name,)) for name in by_worker]

    def both_waiting(queue: Counter[str]) -> bool:
        assert errors == []
        return queue.total() == 2

    try:
        with hold_product(shop.engine, SKU):
            for thread in threads:
                thread.start()
            wait_for_product_queue(shop.engine, both_waiting, RUN_SECONDS)
    finally:
        for thread in threads:
            thread.join(timeout=RUN_SECONDS)
        engine.dispose()

    assert errors == []
    assert by_worker["A"]
    assert by_worker["B"]
    assert not set(by_worker["A"]) & set(by_worker["B"])
    assert_expired_exactly_once(shop, by_worker["A"] + by_worker["B"])


@pytest.fixture
def expirer_env(clean_engine: Engine) -> dict[str, str]:
    url = clean_engine.url
    return {
        **os.environ,
        "POSTGRES_HOST": str(url.host),
        "POSTGRES_PORT": str(url.port),
        "POSTGRES_USER": str(url.username),
        "POSTGRES_PASSWORD": str(url.password),
        "POSTGRES_DB": str(url.database),
        "LOG_LEVEL": "INFO",
        "ORDER_EXPIRATION_BATCH_SIZE": "2",
        "ORDER_EXPIRATION_INTERVAL_SECONDS": "0.2",
        "PYTHONIOENCODING": "utf-8",
    }


@pytest.fixture
def start_expirer(
    expirer_env: dict[str, str], tmp_path: Path
) -> Iterator[Callable[[str], Expirer]]:
    """Lanza procesos del job, cada uno con su nombre en PostgreSQL y sus logs JSON en un archivo
    (un pipe sin leer lo bloquearía). Al terminar la prueba no queda ninguno vivo."""
    command = [
        sys.executable,
        "-c",
        "from orders_inventory.infrastructure.expiration import main; main()",
    ]
    expirers: list[Expirer] = []

    def start(name: str) -> Expirer:
        log = tmp_path / f"{name}.log"
        with log.open("w", encoding="utf-8") as output:
            process = subprocess.Popen(
                command,
                env={**expirer_env, "PGAPPNAME": name},
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        expirers.append(Expirer(process, log))
        return expirers[-1]

    yield start
    for expirer in expirers:
        expirer.process.kill()
        expirer.process.wait(timeout=10)


def expired_by(expirer: Expirer) -> list[str]:
    """Los ids que el proceso registró como vencidos, sin contar una línea a medio escribir."""
    ids: list[str] = []
    for line in expirer.log.read_bytes().splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        record: dict[str, Any] = json.loads(line)
        if record["message"] == "orders.expiration.run":
            ids.extend(record["expired_order_ids"])
    return ids


def test_two_expirer_processes_share_the_work_without_duplicates(shop, start_expirer):
    """Dos procesos reales del job (como dos réplicas) contra la misma base.

    El job toma sus órdenes y después bloquea el producto. La prueba lo retiene hasta que ambos
    procesos lo esperan, cada uno con su propio lote ya tomado: así los dos vencen órdenes sin
    depender de cuál arranca primero.
    """
    names = ("expirer-0", "expirer-1")
    with hold_product(shop.engine, SKU):
        expirers = [start_expirer(name) for name in names]

        def both_waiting(queue: Counter[str]) -> bool:
            for expirer in expirers:
                expirer.assert_alive()
            return queue == dict.fromkeys(names, 1)

        wait_for_product_queue(shop.engine, both_waiting, RUN_SECONDS)

    # Cada proceso registra su lote después de confirmarlo: se espera el registro, no el stock.
    deadline = time.monotonic() + RUN_SECONDS
    while sum(len(expired_by(expirer)) for expirer in expirers) < OVERDUE:
        assert time.monotonic() < deadline, "los procesos no vencieron las órdenes a tiempo"
        for expirer in expirers:
            expirer.assert_alive()
        time.sleep(0.05)

    first, second = (expired_by(expirer) for expirer in expirers)
    assert first, "el primer proceso no venció ninguna orden"
    assert second, "el segundo proceso no venció ninguna orden"
    assert not set(first) & set(second)
    assert_expired_exactly_once(shop, first + second)


def test_the_job_survives_an_unreachable_database(shop, caplog):
    """Primera pasada contra un puerto sin PostgreSQL; la siguiente, contra el real."""
    url = shop.engine.url.set(port=1)
    engines = iter([create_engine(url, connect_args={"connect_timeout": 2})])

    expiration.run(
        lambda: SqlAlchemyUnitOfWork(next(engines, shop.engine)),
        CountingStop(waits=2),
        expiration.ExpirationSettings(0.01, 100),
    )

    assert caplog.messages.count("orders.expiration.database_unavailable") == 1
    assert stock(shop.engine)[SKU] == (ON_HAND, KEEPER_UNITS)
    assert cancelled_events(shop.engine) == Counter(dict.fromkeys(shop.overdue, 1))


def test_with_rabbitmq_down_the_orders_expire_and_their_events_wait(shop, broker, publisher):
    down = RabbitMqPublisher(replace(broker.settings, port=1), timeout=2)
    try:
        assert len(expire(shop.engine)) == OVERDUE
        assert relay_outbox(SqlOutbox(shop.engine), down) == 0
    finally:
        down.close()
    waiting = len(pending(shop.engine))
    assert waiting >= OVERDUE

    assert relay_outbox(SqlOutbox(shop.engine), publisher) == waiting
    assert pending(shop.engine) == []
    assert cancelled_events(shop.engine) == Counter(dict.fromkeys(shop.overdue, 1))
