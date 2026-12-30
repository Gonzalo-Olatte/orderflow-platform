"""Sin sobreventa con varios procesos de la API a la vez (tarea 2.9).

Levanta dos procesos uvicorn independientes sobre la misma base temporal (como dos réplicas
detrás de un balanceador) y lanza N peticiones simultáneas por un SKU con stock K, repartidas
entre ambos. Cada proceso tiene su propio pool de conexiones: lo único que comparten es
PostgreSQL, así que la prueba verifica el bloqueo de la fila del producto y la clave de
idempotencia en la base, no un candado dentro de un proceso.

La competencia por el stock no depende del reloj: la prueba retiene el producto hasta que ambos
procesos tienen peticiones esperándolo y recién entonces lo suelta. A quién le toca cada unidad
lo decide PostgreSQL y no se comprueba.
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select, text

from orders_inventory.infrastructure.persistence.models import metadata
from tests.integration.locks import hold_product, wait_for_product_queue
from tests.integration.replies import IN_PROGRESS

PROCESSES = 2
REQUESTS = 40
STOCK = 10
SKU = "TSH-001"
STARTUP_SECONDS = 120
QUEUE_SECONDS = 60
REPLY_SECONDS = 120  # más que QUEUE_SECONDS: las respuestas esperan a que se suelte el producto
ORDERS = metadata.tables["orders"]
OUTBOX = metadata.tables["outbox"]


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any]


# El proceso toma su puerto y lo conserva: elegirlo antes desde la prueba dejaría un lapso en que
# otro programa podría ocuparlo.
SERVER = """
import os, socket
import uvicorn
from orders_inventory.infrastructure.api.app import create_app

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
base = f"http://127.0.0.1:{sock.getsockname()[1]}"
os.environ["PGAPPNAME"] = base
print(base, flush=True)
uvicorn.Server(uvicorn.Config(create_app, factory=True)).run(sockets=[sock])
"""


def call(base: str, method: str, path: str, body: Any = None, key: str | None = None) -> Reply:
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = key
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=REPLY_SECONDS) as response:
            return Reply(response.status, json.loads(response.read()))
    except urllib.error.HTTPError as error:
        return Reply(error.code, json.loads(error.read()))


def wait_until_healthy(process: subprocess.Popen[bytes], log: Path) -> str:
    """La dirección que el proceso informó en su log, cuando ya responde ``/health``."""
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        output = log.read_text(encoding="utf-8", errors="replace")
        assert process.poll() is None, f"la API terminó al arrancar:\n{output}"
        for line in output.splitlines(keepends=True):
            if line.startswith("http://") and line.endswith("\n"):
                try:
                    if call(line.strip(), "GET", "/health").status == 200:
                        return line.strip()
                except OSError:
                    break  # informó su puerto, pero todavía no atiende
        time.sleep(0.1)
    raise AssertionError(f"la API no respondió /health en {STARTUP_SECONDS} s:\n{output}")


@pytest.fixture
def api_processes(clean_engine: Engine, tmp_path: Path) -> Iterator[list[str]]:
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
    logs = [tmp_path / f"api-{number}.log" for number in range(PROCESSES)]
    try:
        for log in logs:
            with log.open("wb") as output:
                processes.append(
                    subprocess.Popen(
                        [sys.executable, "-c", SERVER],
                        env=env,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                    )
                )
        yield [wait_until_healthy(*pair) for pair in zip(processes, logs, strict=True)]
    finally:
        for process in processes:
            process.kill()
        for process in processes:
            process.wait(timeout=10)


def all_at_once(bases: list[str], keys: list[str], quantity: int = 1) -> list[Reply]:
    """Una petición por clave, repartidas por turnos entre los procesos y lanzadas a la vez."""
    start = threading.Barrier(len(keys))
    body = {"items": [{"sku": SKU, "quantity": quantity}]}

    def send(index: int, key: str) -> Reply:
        start.wait(timeout=QUEUE_SECONDS)
        return call(bases[index % len(bases)], "POST", "/orders", body, key)

    with ThreadPoolExecutor(max_workers=len(keys)) as executor:
        return list(executor.map(send, range(len(keys)), keys))


def buy_one(base: str, key: str) -> Reply:
    return call(base, "POST", "/orders", {"items": [{"sku": SKU, "quantity": 1}]}, key)


def compete(engine: Engine, bases: list[str], quantity: int = 1) -> list[Reply]:
    """REQUESTS órdenes que se disputan el producto desde ambos procesos a la vez.

    El producto se suelta cuando cada proceso tiene al menos STOCK peticiones esperándolo:
    cualquiera de los dos podría agotarlo solo. Cada proceso abre hasta 15 conexiones (el pool
    por defecto de SQLAlchemy), así que nunca se verían esperando sus 20 peticiones.
    """
    keys = [uuid.uuid4().hex for _ in range(REQUESTS)]
    with ThreadPoolExecutor(max_workers=1) as executor:
        with hold_product(engine, SKU):
            race = executor.submit(all_at_once, bases, keys, quantity)
            wait_for_product_queue(
                engine, lambda queue: all(queue[base] >= STOCK for base in bases), QUEUE_SECONDS
            )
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

    sold = STOCK // 3
    assert Counter(reply.status for reply in replies) == {201: sold, 409: REQUESTS - sold}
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

    # El producto retenido deja en curso a la petición que tomó la clave; las otras once, de los dos
    # procesos, tienen que responder mientras tanto.
    with ThreadPoolExecutor(max_workers=12) as executor:
        with hold_product(clean_engine, SKU):
            futures = [
                executor.submit(buy_one, api_processes[number % PROCESSES], "checkout-2-9")
                for number in range(12)
            ]
            refused = list(islice(as_completed(futures, timeout=QUEUE_SECONDS), 11))
            wait_for_product_queue(clean_engine, lambda queue: queue.total() == 1, QUEUE_SECONDS)
        replies = [future.result() for future in futures]

    assert {(f.result().status, f.result().body["error"]) for f in refused} == {(409, IN_PROGRESS)}
    (created,) = [reply for reply in replies if reply.status == 201]
    for base in api_processes:
        again = buy_one(base, "checkout-2-9")
        assert (again.status, again.body["order_id"]) == (201, created.body["order_id"])
    assert count(clean_engine, select(func.count()).select_from(ORDERS)) == 1
    assert call(api_processes[1], "GET", f"/products/{SKU}").body["reserved"] == 1
