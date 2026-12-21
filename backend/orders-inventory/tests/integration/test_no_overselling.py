"""Sin sobreventa con varios procesos de la API a la vez (tarea 2.9).

Levanta dos procesos uvicorn independientes sobre la misma base temporal (como dos réplicas
detrás de un balanceador) y lanza N peticiones simultáneas por un SKU con stock K, repartidas
entre ambos. Cada proceso tiene su propio pool de conexiones: lo único que comparten es
PostgreSQL, así que la prueba verifica el bloqueo ``SELECT ... FOR UPDATE`` y la clave de
idempotencia en la base, no un candado dentro de un proceso.

La competencia no depende del reloj: la prueba retiene el producto hasta que ambos procesos
tienen peticiones esperándolo y recién entonces lo suelta. A quién le toca cada unidad lo
decide PostgreSQL y no se comprueba.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import Engine, func, select, text

from orders_inventory.infrastructure.persistence.models import metadata
from tests.integration.locks import hold_product, wait_for_product_queue

PROCESSES = 2
REQUESTS = 40
STOCK = 10
SKU = "TSH-001"
STARTUP_SECONDS = 30
ORDERS = metadata.tables["orders"]
OUTBOX = metadata.tables["outbox"]


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any]
    process: str


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def call(base: str, method: str, path: str, body: Any = None, key: str | None = None) -> Reply:
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = key
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return Reply(response.status, json.loads(response.read()), base)
    except urllib.error.HTTPError as error:
        return Reply(error.code, json.loads(error.read()), base)


def wait_until_healthy(base: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"El proceso de {base} terminó al arrancar")
        try:
            if call(base, "GET", "/health").status == 200:
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"{base} no respondió /health en {STARTUP_SECONDS} s")


@pytest.fixture
def api_processes(clean_engine: Engine) -> Iterator[list[str]]:
    """Dos procesos uvicorn reales contra la base temporal de la prueba."""
    url = clean_engine.url
    env = {
        **os.environ,
        "POSTGRES_HOST": str(url.host),
        "POSTGRES_PORT": str(url.port),
        "POSTGRES_USER": str(url.username),
        "POSTGRES_PASSWORD": str(url.password),
        "POSTGRES_DB": str(url.database),
        "LOG_LEVEL": "WARNING",
    }
    processes: list[subprocess.Popen[bytes]] = []
    bases: list[str] = []
    try:
        for _ in range(PROCESSES):
            port = free_port()
            base = f"http://127.0.0.1:{port}"
            command = [
                sys.executable,
                "-m",
                "uvicorn",
                "orders_inventory.infrastructure.api.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ]
            processes.append(
                subprocess.Popen(
                    command,
                    env={**env, "PGAPPNAME": base},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
            bases.append(base)
        for base, process in zip(bases, processes, strict=True):
            wait_until_healthy(base, process)
        yield bases
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            process.wait(timeout=10)


def all_at_once(bases: list[str], keys: list[str], quantity: int = 1) -> list[Reply]:
    """Una petición por clave, repartidas por turnos entre los procesos y lanzadas a la vez."""
    start = threading.Barrier(len(keys))
    replies: list[Reply | None] = [None] * len(keys)
    body = {"items": [{"sku": SKU, "quantity": quantity}]}

    def send(index: int, key: str) -> None:
        start.wait(timeout=10)
        replies[index] = call(bases[index % len(bases)], "POST", "/orders", body, key)

    threads = [threading.Thread(target=send, args=pair) for pair in enumerate(keys)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert all(reply is not None for reply in replies)
    return [reply for reply in replies if reply is not None]


def compete(engine: Engine, bases: list[str], quantity: int = 1) -> list[Reply]:
    """REQUESTS órdenes que se disputan el producto desde ambos procesos a la vez.

    El producto se suelta cuando cada proceso tiene al menos STOCK peticiones esperándolo:
    cualquiera de los dos podría agotarlo solo.
    """
    keys = [uuid.uuid4().hex for _ in range(REQUESTS)]
    with ThreadPoolExecutor(max_workers=1) as executor:
        with hold_product(engine, SKU):
            race = executor.submit(all_at_once, bases, keys, quantity)
            wait_for_product_queue(engine, lambda queue: all(queue[b] >= STOCK for b in bases))
        return race.result()


def create_stock(bases: list[str]) -> None:
    """Crea el producto y comprueba que cada proceso lo ve."""
    product = {"sku": SKU, "name": "Polera", "price": "9990", "currency": "CLP"}
    assert call(bases[0], "POST", "/products", {**product, "initial_stock": STOCK}).status == 201
    for base in bases:
        assert call(base, "GET", f"/products/{SKU}").status == 200


def count(engine: Engine, query: Any) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(query) or 0)


def test_n_simultaneous_orders_reserve_exactly_the_stock(api_processes, clean_engine):
    create_stock(api_processes)

    replies = compete(clean_engine, api_processes)

    assert Counter(reply.status for reply in replies) == {201: STOCK, 409: REQUESTS - STOCK}
    assert {r.body["error"] for r in replies if r.status == 409} == {"InsufficientStockError"}

    for base in api_processes:
        product = call(base, "GET", f"/products/{SKU}").body
        assert (product["on_hand"], product["reserved"], product["available"]) == (STOCK, STOCK, 0)
    assert count(clean_engine, select(func.count()).select_from(ORDERS)) == STOCK
    assert (
        count(
            clean_engine,
            select(func.count()).where(OUTBOX.c.event_type == "OrderCreated"),
        )
        == STOCK
    )


def test_the_stock_never_goes_negative_with_multi_unit_orders(api_processes, clean_engine):
    create_stock(api_processes)

    replies = compete(clean_engine, api_processes, quantity=3)

    sold = Counter(reply.status for reply in replies)[201]
    assert sold == STOCK // 3
    product = call(api_processes[1], "GET", f"/products/{SKU}").body
    assert product["reserved"] == 3 * sold
    assert product["available"] == STOCK - 3 * sold >= 0
    with clean_engine.connect() as connection:
        negative = connection.scalar(
            text(
                "SELECT count(*) FROM products"
                " WHERE on_hand < 0 OR reserved < 0 OR reserved > on_hand"
            )
        )
    assert negative == 0


def test_the_same_key_on_both_processes_creates_one_order(api_processes, clean_engine):
    create_stock(api_processes)

    replies = all_at_once(api_processes, ["checkout-2-9"] * 12)

    assert {reply.status for reply in replies} == {201}
    assert len({reply.body["order_id"] for reply in replies}) == 1
    assert count(clean_engine, select(func.count()).select_from(ORDERS)) == 1
    assert call(api_processes[1], "GET", f"/products/{SKU}").body["reserved"] == 1
