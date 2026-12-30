"""Ninguna entrada del cliente provoca un 500 (tarea 2.7).

Recorre cada campo que acepta la API, en el cuerpo, en la ruta y en la consulta, con valores que
PostgreSQL o JSON no admiten: enteros que no caben en su columna, importes fuera de rango, el
carácter NUL, Unicode inválido y los NaN e infinitos que acepta el lector de JSON de Python. Los
cuerpos se envían como texto porque ``json.dumps`` no produce varios de esos valores.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select

from orders_inventory.application.use_cases.tenants import create_tenant
from orders_inventory.domain.tenant import Tenant
from orders_inventory.infrastructure.api.app import create_app
from orders_inventory.infrastructure.payments import PAYMENT_PAGE, SimulatedWebpay
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from tests.integration.payments import charges, webpay

ORDERS = metadata.tables["orders"]
JSON = {"Content-Type": "application/json"}
MAX_INT = 2**31 - 1
MAX_PRICE = "999999999999999"

TEXTS = (
    r'"a\u0000b"',
    r'"\ud800"',
    r'"\u0085\u001b[31m"',
    '""',
    '"' + "x" * 5000 + '"',
    "null",
    "7",
    "NaN",
    "[]",
)
NUMBERS = (
    str(MAX_INT + 1),
    str(-MAX_INT - 2),
    "9" * 400,
    "9" * 5000,
    "NaN",
    "Infinity",
    "-Infinity",
    "1e400",
    "1.5",
    "null",
    '"x"',
)
PRICES = (
    '"1000000000000000"',
    '"999999999999999.99999"',
    '"1e400"',
    '"NaN"',
    '"-Infinity"',
    '"-1"',
    r'"\u0000"',
    r'"\ud800"',
    "NaN",
    "1e400",
)

POLICIES = {
    "timezone": '"UTC"',
    "locale": '"es-CL"',
    "payment_window_minutes": "20",
    "retract_days": "10",
    "cart_ttl_minutes": "120",
    "max_order_lines": "null",
    "couriers": "[]",
    "low_stock_threshold": "5",
}


def policies_with(attacked: str) -> str:
    """Las políticas completas con «?» en el campo atacado."""
    pairs = {**POLICIES, attacked: "?"}.items()
    return "{" + ", ".join(f'"{name}": {value}' for name, value in pairs) + "}"


# Ruta, plantilla del cuerpo con «?» en el campo atacado y valores que recibe.
FIELDS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "producto.sku": (
        "POST",
        "/products",
        '{"sku": ?, "name": "Gorro", "price": "1", "currency": "CLF"}',
        TEXTS,
    ),
    "producto.name": (
        "POST",
        "/products",
        '{"sku": "NEW-1", "name": ?, "price": "1", "currency": "CLF"}',
        TEXTS,
    ),
    "producto.currency": (
        "POST",
        "/products",
        '{"sku": "NEW-1", "name": "Gorro", "price": "1", "currency": ?}',
        TEXTS,
    ),
    "producto.price": (
        "POST",
        "/products",
        '{"sku": "NEW-1", "name": "Gorro", "price": ?, "currency": "CLF"}',
        PRICES,
    ),
    "producto.initial_stock": (
        "POST",
        "/products",
        '{"sku": "NEW-1", "name": "Gorro", "price": "1", "currency": "CLF", "initial_stock": ?}',
        NUMBERS,
    ),
    "ajuste.change": ("POST", "/products/TSH-001/stock-adjustments", '{"change": ?}', NUMBERS),
    "ajuste.desborda": (
        "POST",
        "/products/TSH-001/stock-adjustments",
        '{"change": ?}',
        (str(MAX_INT),),
    ),
    "precio.price": ("PUT", "/products/TSH-001/price", '{"price": ?}', PRICES),
    "orden.sku": ("POST", "/orders", '{"items": [{"sku": ?, "quantity": 1}]}', TEXTS),
    "orden.quantity": (
        "POST",
        "/orders",
        '{"items": [{"sku": "TSH-001", "quantity": ?}]}',
        NUMBERS,
    ),
    "orden.items": ("POST", "/orders", '{"items": ?}', ("[]", "null", "NaN", '"x"')),
    "entrega fallida.reason": ("POST", "/orders/{order}/fail-delivery", '{"reason": ?}', TEXTS),
    "cancelación.reason": ("POST", "/orders/{order}/cancellation", '{"reason": ?}', TEXTS),
    "pago.token": ("POST", "/orders/{order}/payment", '{"token": ?}', TEXTS),
    "pasarela.token": ("POST", PAYMENT_PAGE, '{"token": ?, "approve": true}', TEXTS),
    "pasarela.approve": ("POST", PAYMENT_PAGE, '{"token": "{token}", "approve": ?}', TEXTS),
    "despacho.courier": (
        "POST",
        "/orders/{paid}/dispatch",
        '{"courier": ?, "tracking_number": "CX-1"}',
        TEXTS,
    ),
    "despacho.tracking_number": (
        "POST",
        "/orders/{paid}/dispatch",
        '{"courier": "Starken", "tracking_number": ?}',
        TEXTS,
    ),
    "carrito.sku": ("POST", "/carts/{cart}/items", '{"sku": ?, "quantity": 1}', TEXTS),
    "carrito.quantity": (
        "POST",
        "/carts/{cart}/items",
        '{"sku": "TSH-001", "quantity": ?}',
        (*NUMBERS, str(MAX_INT)),
    ),
    "aceptación.price": (
        "POST",
        "/carts/{cart}/items/TSH-001/price-acceptance",
        '{"price": ?}',
        PRICES,
    ),
    "ítem.quantity": ("PUT", "/carts/{cart}/items/TSH-001", '{"quantity": ?}', NUMBERS),
    **{
        f"políticas.{name}": ("PUT", "/tenants/default/policies", policies_with(name), values)
        for name, values in (
            ("timezone", (*TEXTS, '"../etc"', f'"{"a/" * 500}a"', f'"UTC{"." * 80}"')),
            ("locale", TEXTS),
            ("payment_window_minutes", NUMBERS),
            ("retract_days", NUMBERS),
            ("cart_ttl_minutes", NUMBERS),
            ("max_order_lines", (*(n for n in NUMBERS if n != "null"), "0", "151")),
            ("couriers", (*(f"[{text}]" for text in TEXTS if text != "[]"), "null", '"x"')),
            ("low_stock_threshold", NUMBERS),
        )
    },
    "cuerpo": ("POST", "/products", "?", ("", "{", "[1]", "NaN", "null", "[" * 5000)),
}

PATHS = (
    ("GET", "/products/{bad}"),
    ("PUT", "/products/{bad}/price"),
    ("POST", "/products/{bad}/stock-adjustments"),
    ("GET", "/orders/{bad}"),
    ("POST", "/orders/{bad}/deliver"),
    ("POST", "/orders/{bad}/retract"),
    ("POST", "/orders/{bad}/receive-return"),
    ("POST", "/orders/{bad}/payment-transactions"),
    ("GET", "/tenants/{bad}"),
    ("GET", "/carts/{bad}"),
    ("DELETE", "/carts/{cart}/items/{bad}"),
    ("POST", "/carts/{cart}/items/{bad}/price-acceptance"),
)
BAD_SEGMENTS = ("%00", "a%00b", "%FF", "%ED%A0%80", "x" * 3000)


@dataclass(frozen=True)
class Shop:
    client: TestClient
    gateway: SimulatedWebpay
    ids: dict[str, str]

    def send(self, method: str, path: str, body: str = "{}", key: str = "k") -> Any:
        for name, value in self.ids.items():
            path = path.replace(f"{{{name}}}", value)
            body = body.replace(f"{{{name}}}", value)
        headers = {**JSON, "Idempotency-Key": key}
        return self.client.request(method, path, content=body.encode(), headers=headers)

    def ok(self, method: str, path: str, body: str = "{}", key: str = "k") -> dict[str, Any]:
        response = self.send(method, path, body, key)
        assert response.status_code < 300, response.text
        data: dict[str, Any] = response.json()
        return data

    def pay(self, order_id: str) -> dict[str, Any]:
        token = self.ok("POST", f"/orders/{order_id}/payment-transactions")["token"]
        self.gateway.answer(token, approve=True)
        return self.ok("POST", f"/orders/{order_id}/payment", f'{{"token": "{token}"}}')


@pytest.fixture
def shop(clean_engine: Engine) -> Shop:
    gateway = webpay(clean_engine)
    with clean_engine.begin() as connection:
        connection.execute(delete(metadata.tables["tenants"]))
    # 4 decimales: los precios hostiles llegan hasta la base.
    create_tenant(SqlAlchemyUnitOfWork(clean_engine), Tenant("CLF"))
    app = create_app(
        unit_of_work=lambda: SqlAlchemyUnitOfWork(clean_engine),
        gateway=gateway,
    )
    ids: dict[str, str] = {}
    shop = Shop(TestClient(app, raise_server_exceptions=False), gateway, ids)
    shop.ok(
        "POST",
        "/products",
        '{"sku": "TSH-001", "name": "Polera", "price": "1", "currency": "CLF", '
        '"initial_stock": 10}',
    )
    one = '{"items": [{"sku": "TSH-001", "quantity": 1}]}'
    ids["order"] = shop.ok("POST", "/orders", one, "preparar-1")["order_id"]
    ids["paid"] = shop.ok("POST", "/orders", one, "preparar-2")["order_id"]
    shop.pay(ids["paid"])
    ids["token"] = shop.ok("POST", "/orders/{order}/payment-transactions")["token"]
    ids["cart"] = shop.ok("POST", "/carts")["cart_id"]
    shop.ok("POST", "/carts/{cart}/items", '{"sku": "TSH-001", "quantity": 1}')
    return shop


def assert_client_error(response: Any, sent: str) -> None:
    assert 400 <= response.status_code < 500, f"{sent[:80]} -> {response.status_code}"
    body = response.json()
    assert set(body) == {"error", "detail"}, f"{sent[:80]} -> {body}"
    assert all(isinstance(value, str) for value in body.values())


@pytest.mark.parametrize("field", FIELDS)
def test_a_hostile_value_is_a_client_error(shop, field):
    method, path, template, values = FIELDS[field]
    for number, value in enumerate(values):
        body = template.replace("?", value)
        assert_client_error(shop.send(method, path, body, f"hostil-{number}"), body)


@pytest.mark.parametrize(("method", "path"), PATHS)
def test_a_hostile_path_is_a_client_error(shop, method, path):
    body = '{"price": "1"}' if "price" in path else '{"change": 1}'
    for segment in BAD_SEGMENTS:
        target = path.replace("{bad}", segment)
        assert_client_error(shop.send(method, target, body), target)


@pytest.mark.parametrize(
    "query",
    [
        *(f"after={segment}" for segment in (*BAD_SEGMENTS, "", "o-1", str(uuid.UUID(int=1)))),
        *(f"status={segment}" for segment in (*BAD_SEGMENTS, "", "delivered")),
        "status=DELIVERED&status=x",
        *(f"limit={limit}" for limit in (*NUMBERS, "0", "-1", "101", "")),
    ],
)
def test_a_hostile_query_is_a_client_error(shop, query):
    assert_client_error(shop.send("GET", f"/orders?{query}"), query)


def test_an_order_whose_total_does_not_fit_is_rejected_before_any_charge(shop, clean_engine):
    """El importe de cada unidad cabe, el total no: se rechaza al crear la orden.

    Si la orden se creara, el error aparecería al registrar el pago, cuando la pasarela ya
    cobró.
    """
    shop.ok("PUT", "/products/TSH-001/price", f'{{"price": "{MAX_PRICE}"}}')
    two = '{"items": [{"sku": "TSH-001", "quantity": 2}]}'

    response = shop.send("POST", "/orders", two, "total-enorme")

    assert_client_error(response, two)
    assert response.json()["error"] == "InvalidMoneyError"
    with clean_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(ORDERS)) == 2  # las del fixture
    assert charges(clean_engine) == 1  # la del fixture
    product = shop.ok("GET", "/products/TSH-001")
    assert product["reserved"] == 2

    # Con una unidad el total es el máximo admitido: se crea, se paga y queda registrado.
    one = '{"items": [{"sku": "TSH-001", "quantity": 1}]}'
    order_id = shop.ok("POST", "/orders", one, "total-maximo")["order_id"]
    paid = shop.pay(order_id)
    assert (paid["result"], paid["order"]["total"]) == ("ACCEPTED", f"{MAX_PRICE}.0000")


def test_an_order_with_too_many_lines_is_a_client_error(shop):
    """Más líneas que parámetros admite una consulta de PostgreSQL (65535)."""
    items = ", ".join(f'{{"sku": "SKU-{n}", "quantity": 1}}' for n in range(70_000))
    body = f'{{"items": [{items}]}}'
    assert_client_error(shop.send("POST", "/orders", body, "enorme"), "70000 líneas")


def test_the_platform_limit_of_lines(shop):
    """150 líneas se guardan; una más se rechaza, sin orden ni reserva."""
    for n in range(151):
        product = f'"sku": "LIN-{n}", "name": "Producto", "price": "990", "currency": "CLF"'
        shop.ok("POST", "/products", f'{{{product}, "initial_stock": 2}}')

    def body(lines: int) -> str:
        items = ", ".join(f'{{"sku": "LIN-{n}", "quantity": 1}}' for n in range(lines))
        return f'{{"items": [{items}]}}'

    assert_client_error(shop.send("POST", "/orders", body(151), "una-de-mas"), "151 líneas")
    assert shop.ok("GET", "/products/LIN-0")["reserved"] == 0
    assert len(shop.ok("POST", "/orders", body(150), "justo")["lines"]) == 150
