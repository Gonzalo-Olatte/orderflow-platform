"""Recorrido de verificación de la marca por tenant (``make verify-brand``).

Usa la misma API, base propia y proxys que ``verify_catalog``. Se ejecuta desde
``backend/audit-catalog`` con ``uv run --env-file ../../.env python -m scripts.verify_brand``.
"""

import sys

from scripts.verify_catalog import Api, Run, health_without, main, timed, until
from tests.integration.proxy import TcpProxy

ANDES, DEFAULT = "/tenants/tienda-andes/brand", "/tenants/default/brand"
BRAND = {
    "display_name": "Tienda Andes",
    "colors": {"primary": "#7a1f3d", "accent": "#C2410C"},
    "icons": {"logo": "https://cdn.example.com/tienda-andes/logo.svg", "set": "rounded"},
    "images": {"empty_catalog": "https://cdn.example.com/tienda-andes/empty-catalog.svg"},
}


def scenario(api: Api, mongo: TcpProxy, broker: TcpProxy) -> int:
    run = Run()

    print("\n== Una marca por tenant ==")
    default = api.call("GET", DEFAULT)
    run.step("Sin marca propia: la de OrderFlow", 200, default)
    saved = api.call("PUT", ANDES, BRAND)
    run.step("Guardar la marca de Tienda Andes", 200, saved)
    run.step("Leerla completa", 200, api.call("GET", ANDES), body_expected=saved[1])
    run.step("La de default no cambió", 200, api.call("GET", DEFAULT), body_expected=default[1])

    print("\n== Validación ==")
    for title, tokens in {
        "Texto blanco sobre fondo claro": {"colors": {"text": "#FFFFFF"}},
        "Color con nombre y token desconocido": {"colors": {"primary": "red", "neon": "#00FF00"}},
        "Imagen data:": {"icons": {"logo": "data:image/svg+xml;base64,PHN2Zz4="}},
        "Moneda (no es parte de la marca)": {"currency": "USD"},
    }.items():
        run.step(title, 422, api.call("PUT", ANDES, tokens))
    run.step("Tras los rechazos nada cambió", 200, api.call("GET", ANDES), body_expected=saved[1])

    print("\n== MongoDB caído y de vuelta ==")
    mongo.down()
    answer, seconds = timed(lambda: api.call("GET", ANDES))
    run.step("Leer con MongoDB caído", 503, answer, seconds)
    run.step("Guardar con MongoDB caído", 503, api.call("PUT", ANDES, {}))
    mongo.up()
    recovered = until(lambda: api.call("GET", ANDES), 200)
    run.step("Leer al volver MongoDB (nada cambió)", 200, recovered, body_expected=saved[1])

    print("\n== RabbitMQ caído ==")
    broker.down()
    run.step(
        "Health informa RabbitMQ caído",
        200,
        api.call("GET", "/health"),
        body_expected=health_without("rabbitmq"),
    )
    run.step("Guardar con RabbitMQ caído", 200, api.call("PUT", ANDES, BRAND))
    broker.up()

    print("\n== Volver a la marca por defecto ==")
    reset = {**default[1], "tenant_id": "tienda-andes"}
    run.step("Guardar una marca vacía", 200, api.call("PUT", ANDES, {}), body_expected=reset)
    return run.finish()


if __name__ == "__main__":
    sys.exit(main(scenario))
