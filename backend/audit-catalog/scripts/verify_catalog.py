"""Recorrido de verificación del catálogo con atributos dinámicos (``make verify-catalog``).

Levanta la API de audit-catalog en un puerto libre, dentro de este mismo proceso, conectada a
MongoDB y RabbitMQ a través de dos proxys TCP que se pueden cortar: así simula la caída de cada
servicio sin detener sus contenedores (que pueden estar usando otros procesos). Cada recorrido usa
su propia base, ``<MONGO_DB>_verificacion_<sufijo único>``, y la borra al terminar, también si
falla un paso.

Cada paso muestra lo que respondió la API y si era lo esperado; termina con código 1 si alguno no
lo fue. Se ejecuta desde ``backend/audit-catalog`` con
``uv run --env-file ../../.env python -m scripts.verify_catalog``.
"""

import contextlib
import io
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import uvicorn

from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.messaging.settings import rabbitmq_settings
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from audit_catalog.infrastructure.persistence.event_store import create_client
from audit_catalog.infrastructure.persistence.settings import mongo_settings
from tests.integration.proxy import TcpProxy

SKU = "TSH-001"

type Answer = tuple[int, Any]


def health_without(service: str) -> object:
    """Lo que informa ``/health`` cuando solo falta ese servicio: demuestra que el corte ocurrió."""
    up = {"mongodb": "up", "rabbitmq": "up"}
    return {"status": "degraded", "dependencies": {**up, service: "down"}}


class Api:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, body: object = None) -> Answer:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.base + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw, status = error.read(), error.code
        return status, json.loads(raw) if raw else None


class Run:
    def __init__(self) -> None:
        self.failures = 0

    def step(
        self,
        title: str,
        expected: int,
        answer: Answer,
        seconds: float | None = None,
        body_expected: object = None,
    ) -> None:
        """Compara el estado y, si se indica ``body_expected``, también el cuerpo."""
        status, body = answer
        ok = status == expected and (body_expected is None or body == body_expected)
        mark = "OK " if ok else "MAL"
        self.failures += not ok
        timing = "" if seconds is None else f" en {seconds:.1f} s"
        differs = " (el cuerpo no es el esperado)" if status == expected and not ok else ""
        print(f"[{mark}] {title}: {status} (esperado {expected}){timing}{differs}")
        if body is not None:
            print(f"      {json.dumps(body, ensure_ascii=False)}")

    def finish(self) -> int:
        """Muestra el resumen y devuelve el código de salida."""
        ok = not self.failures
        print(f"\n{'Todo como se esperaba.' if ok else f'{self.failures} pasos fallaron.'}")
        return 0 if ok else 1


def until(request: Callable[[], Answer], status: int, timeout: float = 30) -> Answer:
    deadline = time.monotonic() + timeout
    while (answer := request())[0] != status and time.monotonic() < deadline:
        time.sleep(0.5)
    return answer


def timed(request: Callable[[], Answer]) -> tuple[Answer, float]:
    started = time.monotonic()
    answer = request()
    return answer, time.monotonic() - started


@contextlib.contextmanager
def serving() -> Iterator[int]:
    """La API en un hilo de este proceso; sus logs JSON van a un búfer, no a la pantalla.

    Entrega el puerto que tomó uvicorn: elegirlo antes dejaría un lapso en que otro programa
    podría ocuparlo.
    """
    app = create_app()
    configure_logging("WARNING", io.StringIO())
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            sys.exit("La API no arrancó")
        time.sleep(0.1)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def scenario(api: Api, mongo: TcpProxy, broker: TcpProxy) -> int:
    run = Run()
    products, product = "/catalog/products", f"/catalog/products/{SKU}"
    attributes = {"color": "azul", "talla": ["S", "M", "L"], "garantia_meses": 12}

    print("\n== CRUD de atributos libres ==")
    created = api.call("POST", products, {"sku": SKU.lower(), "attributes": attributes})
    run.step("Crear el producto con sus atributos", 201, created)
    run.step("Crear el mismo SKU otra vez", 409, api.call("POST", products, {"sku": SKU}))
    changes = {"color": "rojo", "garantia_meses": None, "peso_kg": 0.2, "apto_lavadora": True}
    run.step(
        "Cambiar, agregar y quitar (null)",
        200,
        api.call("PATCH", f"{product}/attributes", {"attributes": changes}),
    )
    run.step("Quitar un atributo", 204, api.call("DELETE", f"{product}/attributes/peso_kg"))
    image = {"url": "/assets/products/jacket.webp", "alt": "Chaqueta azul y naranja"}
    imaged = api.call("PUT", f"{product}/image", image)
    run.step("Poner la imagen", 200, imaged)
    run.step(
        "Cambiar un atributo no toca la imagen",
        200,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"color": "rojo"}}),
        body_expected={**(imaged[1] or {}), "image": image},
    )
    before_outage = api.call("GET", product)
    run.step("Leer el producto", 200, before_outage)
    run.step("Listar el catálogo", 200, api.call("GET", f"{products}?limit=10"))

    print("\n== Validación de tipos ==")
    run.step(
        "Atributo reservado (price)",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"price": 9990}}),
    )
    run.step(
        "Precio y moneda en español",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"precio": 1, "moneda": "USD"}}),
    )
    run.step(
        "Plural reservado (precios)",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"precios": [9990]}}),
    )
    run.step(
        "Prefijo reservado (stock_actual)",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"stock_actual": 5}}),
    )
    run.step(
        "Objeto anidado",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"medida": {"alto": 10}}}),
    )
    run.step(
        "Nombre con punto",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"color.base": "azul"}}),
    )
    run.step(
        "Entero fuera de rango",
        422,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"umbral_minimo": 2**60}}),
    )

    for title, change in {
        "Imagen que no es WebP": {"url": "/assets/products/jacket.png"},
        "Imagen WebP sin https": {"url": "http://cdn.example.com/jacket.webp"},
        "Imagen sin texto alternativo": {"alt": ""},
    }.items():
        run.step(title, 422, api.call("PUT", f"{product}/image", {**image, **change}))

    print("\n== MongoDB caído y de vuelta ==")
    mongo.down()
    answer, seconds = timed(lambda: api.call("GET", product))
    run.step("Leer con MongoDB caído", 503, answer, seconds)
    run.step(
        "Cambiar con MongoDB caído",
        503,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"color": "verde"}}),
    )
    run.step(
        "Health informa MongoDB caído",
        200,
        api.call("GET", "/health"),
        body_expected=health_without("mongodb"),
    )
    mongo.up()
    run.step(
        "Leer al volver MongoDB (nada cambió)",
        200,
        until(lambda: api.call("GET", product), 200),
        body_expected=before_outage[1],
    )

    print("\n== RabbitMQ caído ==")
    broker.down()
    run.step(
        "Health informa RabbitMQ caído",
        200,
        api.call("GET", "/health"),
        body_expected=health_without("rabbitmq"),
    )
    run.step(
        "Cambiar con RabbitMQ caído",
        200,
        api.call("PATCH", f"{product}/attributes", {"attributes": {"color": "verde"}}),
    )
    broker.up()

    print("\n== Borrar ==")
    run.step("Quitar la imagen", 204, api.call("DELETE", f"{product}/image"))
    without_image = {
        "sku": SKU,
        "attributes": {**before_outage[1]["attributes"], "color": "verde"},
        "image": None,
    }
    run.step(
        "Leer el producto sin imagen", 200, api.call("GET", product), body_expected=without_image
    )
    run.step("Borrar el producto", 204, api.call("DELETE", product))
    run.step("Leer el producto borrado", 404, api.call("GET", product))

    return run.finish()


def main(scenario: Callable[[Api, TcpProxy, TcpProxy], int] = scenario) -> int:
    mongo_config, broker_config = mongo_settings(), rabbitmq_settings()
    database = f"{mongo_config.database}_verificacion_{uuid.uuid4().hex[:12]}"
    try:
        with (
            TcpProxy(mongo_config.host, mongo_config.port) as mongo,
            TcpProxy(broker_config.host, broker_config.port) as broker,
        ):
            os.environ.update(
                {
                    "MONGO_HOST": "127.0.0.1",
                    "MONGO_PORT": str(mongo.port),
                    "MONGO_DB": database,
                    "RABBITMQ_HOST": "127.0.0.1",
                    "RABBITMQ_PORT": str(broker.port),
                }
            )
            with serving() as port:
                api = Api(port)
                print(f"API de audit-catalog en {api.base} (base {database})")
                return scenario(api, mongo, broker)
    finally:
        with create_client(mongo_config) as client:
            client.drop_database(database)


if __name__ == "__main__":
    sys.exit(main())
