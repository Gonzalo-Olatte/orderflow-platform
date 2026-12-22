"""Peticiones generadas a partir del OpenAPI de cada servicio, válidas e inválidas.

Ninguna debe responder 500 ni algo fuera del contrato publicado (estado, tipo de contenido y forma
del cuerpo), y ninguna respuesta debe mostrar trazas, consultas ni nombres internos.
"""

import re
from typing import Any

import pytest
import schemathesis
from hypothesis import strategies as st
from schemathesis import checks
from schemathesis.core import NOT_SET
from schemathesis.core.result import Ok
from schemathesis.generation import GenerationMode

from tests.security.conftest import Fuzzer
from tests.security.support import Shop
from tests.stack import Stack, http

INTERNALS = re.compile(
    r"Traceback|site-packages|\.py\b|psycopg|sqlalchemy|pymongo|pydantic|pamqp|"
    r"\bSELECT\b.*\bFROM\b|\bINSERT INTO\b|postgresql:|mongodb:|amqp:",
    re.IGNORECASE | re.DOTALL,
)
CONTRACT = [
    checks.not_a_server_error,
    checks.status_code_conformance,
    checks.content_type_conformance,
    checks.response_headers_conformance,
    checks.response_schema_conformance,
]
UNAVAILABLE = 503


@pytest.fixture(scope="module")
def real_ids(attacked: Any) -> dict[str, list[str]]:
    """Recursos que existen, en distintos estados: con ids al azar casi todo respondería 404."""
    stack, shop, _ = attacked
    sku = shop.product(stock=1_000_000)
    cancelled, cart = shop.order(sku), shop.post("/carts").body["cart_id"]
    assert shop.cancel(cancelled).status == 200
    assert shop.post(f"/carts/{cart}/items", {"sku": sku, "quantity": 1}).status == 200
    product = {"sku": sku, "attributes": {"color": "azul"}}
    assert http("POST", f"{stack.audit_url}/catalog/products", product).status == 201
    return {
        "sku": [sku],
        "order_id": [shop.order(sku), shop.paid(sku), shop.delivered(sku), cancelled],
        "cart_id": [cart],
        "name": ["color"],
    }


def shown(generated: Any) -> str:
    """Lo que se generó de una petición, sin el id que schemathesis le asigna a cada una."""
    case, choice = generated if isinstance(generated, tuple) else (generated, 0)
    body = None if case.body is NOT_SET else case.body
    parts = (case.method, case.path, case.path_parameters, case.query, case.headers, body, choice)
    return repr(parts)


def aim(case: Any, choice: int, real_ids: dict[str, list[str]]) -> None:
    """Dirige la petición a un recurso real, según ``choice``; 0 la deja como se generó."""
    if choice == 0:
        return
    for name in case.path_parameters or {}:
        if name in real_ids:
            candidates = real_ids[name]
            case.path_parameters[name] = candidates[choice % len(candidates)]
    if isinstance(case.body, dict) and "sku" in case.body:
        case.body["sku"] = real_ids["sku"][0]


def send(case: Any, extra_checks: list[Any]) -> None:
    response = case.call(timeout=30)
    # 503 está en el contrato, pero aquí todas las dependencias están arriba.
    assert response.status_code != UNAVAILABLE, case.as_curl_command()
    case.validate_response(response, checks=[*CONTRACT, *extra_checks])
    exposed = INTERNALS.search(response.text)
    # Un valor que el propio cliente envió y vuelve en el mensaje no es una fuga.
    if exposed is not None:
        sent = f"{case.path_parameters} {case.query} {case.headers} {case.body}"
        assert exposed.group() in sent, f"{exposed.group()!r} en: {response.text}"


@pytest.mark.parametrize("service", ["orders_url", "audit_url"])
def test_no_request_breaks_the_contract(
    stack: Stack,
    shop: Shop,
    real_ids: dict[str, list[str]],
    fuzzer: Fuzzer,
    subtests: pytest.Subtests,
    service: str,
) -> None:
    schema = schemathesis.openapi.from_url(f"{getattr(stack, service)}/openapi.json")
    operations = [result.ok() for result in schema.get_all_operations() if isinstance(result, Ok)]
    assert len(operations) > 5
    for operation in operations:
        valid = st.tuples(
            operation.as_strategy(generation_mode=GenerationMode.POSITIVE), st.integers(0, 4)
        )
        invalid = operation.as_strategy(generation_mode=GenerationMode.NEGATIVE)
        with subtests.test(f"{operation.label} válidas"):

            def attack(generated: tuple[Any, int]) -> None:
                case, choice = generated
                aim(case, choice, real_ids)
                send(case, [])

            fuzzer.run(f"{service} {operation.label} válidas", valid, attack, shown=shown)
        # Un id de la ruta o una cabecera admiten cualquier texto: no hay cómo invalidarlos.
        if operation.body or operation.query:
            with subtests.test(f"{operation.label} inválidas"):
                fuzzer.run(
                    f"{service} {operation.label} inválidas",
                    invalid,
                    lambda case: send(case, [checks.negative_data_rejection]),
                    shown=shown,
                )
