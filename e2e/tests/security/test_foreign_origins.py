"""Una página de otro sitio no obtiene permiso para enviar JSON a las APIs ni para abrir ``/ws``."""

import http.client
import json
from urllib.parse import urlparse

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect
from websockets.typing import Origin

from tests.stack import PANEL_ORIGIN, Stack

FOREIGN = ["https://otro.example.com", f"{PANEL_ORIGIN}.otro.test", f"{PANEL_ORIGIN}0", "null"]


def preflight(url: str, path: str, origin: str) -> tuple[int, str | None]:
    """La pregunta que hace el navegador antes de enviar un POST con JSON a otro origen."""
    address = urlparse(url)
    connection = http.client.HTTPConnection(str(address.hostname), address.port, timeout=30)
    try:
        asked = {
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        }
        connection.request("OPTIONS", path, headers=asked)
        response = connection.getresponse()
        return response.status, response.getheader("Access-Control-Allow-Origin")
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("service", "path"), [("orders_url", "/orders"), ("audit_url", "/catalog/products")]
)
def test_only_the_panel_gets_permission_to_send_json(stack: Stack, service: str, path: str) -> None:
    url = getattr(stack, service)
    assert preflight(url, path, PANEL_ORIGIN) == (200, PANEL_ORIGIN)
    for origin in FOREIGN:
        assert preflight(url, path, origin) == (400, None)


def test_only_the_panel_opens_the_live_connection(stack: Stack) -> None:
    url = stack.audit_url.replace("http", "ws", 1) + "/ws"
    for origin in FOREIGN:
        with pytest.raises(InvalidStatus) as rejected:
            connect(url, origin=Origin(origin))
        assert rejected.value.response.status_code == 403
    with connect(url, origin=Origin(PANEL_ORIGIN)) as panel:
        panel.send('{"type": "ping"}')
        assert json.loads(panel.recv(timeout=30))["type"] == "pong"
