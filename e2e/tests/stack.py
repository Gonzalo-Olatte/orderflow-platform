"""Los cuatro procesos reales de OrderFlow sobre recursos propios de cada prueba.

- orders-inventory: API (uvicorn), relay del outbox y, si se pide, el job de vencimiento.
- audit-catalog: consumidor de eventos y API (uvicorn).

Cada proceso corre con el intérprete del entorno de su servicio (``uv sync`` en
``backend/<servicio>``), sin ``uv run`` de por medio: así ``terminate`` detiene el proceso real y
no deja un hijo huérfano. La salida de cada uno va a un archivo (un PIPE sin leer lo bloquearía)
y se adjunta al mensaje cuando una prueba falla.
"""

import base64
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Self

REPO_ROOT = Path(__file__).resolve().parents[2]
ORDERS_ROOT = REPO_ROOT / "backend" / "orders-inventory"
AUDIT_ROOT = REPO_ROOT / "backend" / "audit-catalog"
STARTUP_SECONDS = 60
LOG_TAIL_LINES = 40


@dataclass(frozen=True)
class Reply:
    status: int
    body: Any
    headers: Mapping[str, str]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def http(
    method: str,
    url: str,
    body: Any = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30,
) -> Reply:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return Reply(response.status, json.loads(raw) if raw else None, dict(response.headers))
    except urllib.error.HTTPError as error:
        raw = error.read()
        return Reply(error.code, json.loads(raw) if raw else None, dict(error.headers))


def wait_for[T](
    what: str, probe: Callable[[], T | None], timeout: float, on_timeout: Callable[[], str]
) -> T:
    """Repite ``probe`` hasta que devuelva algo distinto de ``None`` o se cumpla el plazo."""
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result is not None:
            return result
        if time.monotonic() > deadline:
            raise AssertionError(f"{what}: no ocurrió en {timeout:.0f} s\n{on_timeout()}")
        time.sleep(0.25)


def service_python(service_root: Path) -> str:
    """El intérprete del entorno del servicio, sincronizado con su ``uv.lock``.

    Sin ``UV_ENV_FILE``: su ruta es relativa a ``e2e/`` y desde el servicio no existe. Las
    variables ya están en el entorno de la prueba.
    """
    env = {key: value for key, value in os.environ.items() if key != "UV_ENV_FILE"}
    result = subprocess.run(
        ["uv", "run", "--locked", "python", "-c", "import sys; print(sys.executable)"],
        cwd=service_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"uv no pudo preparar {service_root.name}:\n{result.stderr}")
    return result.stdout.strip().splitlines()[-1]


@dataclass
class Process:
    name: str
    command: list[str]
    cwd: Path
    env: Mapping[str, str] = field(repr=False)
    log: Path
    popen: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        with self.log.open("ab") as out:
            self.popen = subprocess.Popen(
                self.command, cwd=self.cwd, env=dict(self.env), stdout=out, stderr=out
            )

    def stop(self) -> None:
        if self.popen is None:
            return
        self.popen.terminate()
        try:
            self.popen.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.popen.kill()
            self.popen.wait(timeout=15)
        self.popen = None

    def alive(self) -> bool:
        return self.popen is not None and self.popen.poll() is None

    def tail(self) -> str:
        if not self.log.exists():
            return f"--- {self.name}: sin salida"
        lines = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        return f"--- {self.name} (últimas líneas)\n" + "\n".join(lines[-LOG_TAIL_LINES:])


@dataclass(frozen=True)
class Resources:
    """Nombres propios de una prueba: nunca la base, el exchange ni la cola de desarrollo."""

    postgres_db: str
    mongo_db: str
    exchange: str
    queue: str


@dataclass
class Stack:
    """API y relay de orders-inventory, consumidor y API de audit-catalog."""

    env: Mapping[str, str] = field(repr=False)  # trae contraseñas
    resources: Resources
    orders_python: str
    audit_python: str
    logs: Path
    rabbitmq_management: str
    overrides: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    """Variables propias de un proceso, por nombre (por ejemplo, el relay detrás de un proxy)."""
    expirer: bool = False
    """Si levanta también el job que vence las órdenes sin pago (2.11)."""
    orders_port: int = field(default_factory=free_port)
    audit_port: int = field(default_factory=free_port)
    processes: dict[str, Process] = field(default_factory=dict)

    @property
    def orders_url(self) -> str:
        return f"http://127.0.0.1:{self.orders_port}"

    @property
    def audit_url(self) -> str:
        return f"http://127.0.0.1:{self.audit_port}"

    def __enter__(self) -> Self:
        uvicorn = ["-m", "uvicorn", "--factory", "--host", "127.0.0.1", "--port"]
        specs = {
            "orders-api": (
                ORDERS_ROOT,
                [
                    self.orders_python,
                    *uvicorn,
                    str(self.orders_port),
                    "orders_inventory.infrastructure.api.app:create_app",
                ],
            ),
            "relay": (
                ORDERS_ROOT,
                [
                    self.orders_python,
                    "-c",
                    "from orders_inventory.infrastructure.messaging.relay import main; main()",
                ],
            ),
            "consumer": (
                AUDIT_ROOT,
                [
                    self.audit_python,
                    "-c",
                    "from audit_catalog.infrastructure.messaging.process import main; main()",
                ],
            ),
            "audit-api": (
                AUDIT_ROOT,
                [
                    self.audit_python,
                    *uvicorn,
                    str(self.audit_port),
                    "audit_catalog.infrastructure.api.app:create_app",
                ],
            ),
        }
        if self.expirer:
            specs["expirer"] = (
                ORDERS_ROOT,
                [
                    self.orders_python,
                    "-c",
                    "from orders_inventory.infrastructure.expiration import main; main()",
                ],
            )
        for name, (cwd, command) in specs.items():
            env = {**self.env, **self.overrides.get(name, {})}
            self.processes[name] = Process(name, command, cwd, env, self.logs / f"{name}.log")
        try:
            # El consumidor primero: declara la cola y su enlace antes de que el relay publique.
            self.start("consumer")
            wait_for(
                "el consumidor escucha su cola",
                lambda: True if self.queue_consumers() > 0 else None,
                STARTUP_SECONDS,
                self.diagnostics,
            )
            for name in specs.keys() - {"consumer"}:
                self.start(name)
            for base in (self.orders_url, self.audit_url):
                wait_for(
                    f"{base}/health responde",
                    partial(self._healthy, base),
                    STARTUP_SECONDS,
                    self.diagnostics,
                )
        except BaseException:
            self.stop_all()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.stop_all()

    def start(self, name: str) -> None:
        self.processes[name].start()

    def stop(self, name: str) -> None:
        self.processes[name].stop()

    def stop_all(self) -> None:
        for process in self.processes.values():
            process.stop()

    def _healthy(self, base: str) -> bool | None:
        self.assert_alive()
        try:
            return True if http("GET", f"{base}/health", timeout=5).status == 200 else None
        except OSError:
            return None

    def assert_alive(self) -> None:
        dead = [p.name for p in self.processes.values() if p.popen is not None and not p.alive()]
        if dead:
            raise AssertionError(f"Procesos caídos: {', '.join(dead)}\n{self.diagnostics()}")

    def log_mark(self, name: str) -> int:
        """Hasta dónde escribió el proceso: para leer después solo lo nuevo con ``log``."""
        path = self.processes[name].log
        return path.stat().st_size if path.exists() else 0

    def log(self, name: str, since: int = 0) -> str:
        """Lo que el proceso escribió desde ``since`` (logs JSON, una línea por evento)."""
        path = self.processes[name].log
        if not path.exists():
            return ""
        with path.open("rb") as file:
            file.seek(since)
            return file.read().decode("utf-8", errors="replace")

    def diagnostics(self) -> str:
        return "\n".join(process.tail() for process in self.processes.values())

    # --- RabbitMQ (API de administración) ---

    def rabbitmq(self, method: str, path: str) -> Reply:
        login = f"{self.env['RABBITMQ_DEFAULT_USER']}:{self.env['RABBITMQ_DEFAULT_PASS']}"
        token = base64.b64encode(login.encode()).decode()
        return http(
            method,
            f"{self.rabbitmq_management}/api{path}",
            headers={"Authorization": f"Basic {token}"},
            timeout=10,
        )

    def resource_path(self, kind: str, name: str) -> str:
        """``kind`` es ``queues`` o ``exchanges``."""
        vhost = urllib.parse.quote(self.env.get("RABBITMQ_VHOST") or "/", safe="")
        return f"/{kind}/{vhost}/{urllib.parse.quote(name, safe='')}"

    def queue_path(self, queue: str) -> str:
        return self.resource_path("queues", queue)

    def queue_consumers(self) -> int:
        self.assert_alive()
        reply = self.rabbitmq("GET", self.queue_path(self.resources.queue))
        return int(reply.body.get("consumers", 0)) if reply.status == 200 else 0

    def queue_messages(self, queue: str) -> int:
        """Mensajes de una cola que debe existir; cualquier otra respuesta es un error."""
        reply = self.rabbitmq("GET", self.queue_path(queue))
        assert reply.status == 200, f"RabbitMQ no informó la cola {queue}: {reply.status}"
        return int(reply.body["messages"])
