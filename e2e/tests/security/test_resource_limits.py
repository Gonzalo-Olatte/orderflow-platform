"""Una petición, un mensaje o una ráfaga no agotan los servicios."""

import contextlib
import http.client
import json
import socket
from urllib.parse import urlparse

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from tests.security.support import Shop, at_once, statuses
from tests.stack import Stack
from tests.stack import http as call

MEGABYTE = 1024 * 1024


@pytest.mark.parametrize(
    ("service", "path"), [("orders_url", "/products"), ("audit_url", "/catalog/products")]
)
@pytest.mark.parametrize("chunked", [False, True])
def test_a_huge_body_is_rejected_before_reading_it_whole(
    stack: Stack, service: str, path: str, chunked: bool
) -> None:
    """Envía hasta 200 MB: el servicio debe responder 413 o cortar mucho antes."""
    url = urlparse(getattr(stack, service))
    connection = http.client.HTTPConnection(str(url.hostname), url.port, timeout=30)
    connection.putrequest("POST", path)
    connection.putheader("Content-Type", "application/json")
    if chunked:
        connection.putheader("Transfer-Encoding", "chunked")
    else:
        connection.putheader("Content-Length", str(200 * MEGABYTE))
    connection.endheaders()
    block = b"x" * MEGABYTE
    frame = b"%x\r\n%s\r\n" % (len(block), block) if chunked else block
    sent = 0
    try:
        for _ in range(200):
            connection.send(frame)
            sent += 1
    except OSError:
        pass  # el servicio cerró la conexión sin leer el resto
    assert sent < 200
    connection.close()
    assert call("GET", f"{getattr(stack, service)}/health").status == 200


@pytest.mark.parametrize(
    ("service", "path", "limit"),
    [("orders_url", "/products", 64 * 1024), ("audit_url", "/catalog/products", 6 * MEGABYTE)],
)
def test_one_byte_over_the_limit_answers_413(
    stack: Stack, service: str, path: str, limit: int
) -> None:
    """Un byte de más: el servicio lo lee todo antes de responder y la respuesta nunca se pierde."""
    body = {"sku": ""}
    body["sku"] = "x" * (limit + 1 - len(json.dumps(body)))
    reply = call("POST", f"{getattr(stack, service)}{path}", body)
    assert (reply.status, reply.body["error"]) == (413, "ContentTooLarge")


def test_an_order_cannot_have_unlimited_lines(shop: Shop) -> None:
    items = [{"sku": f"SEC-{number}", "quantity": 1} for number in range(1000)]
    assert shop.post("/orders", {"items": items}, "muchas-lineas").status == 422


def test_the_catalog_page_has_a_maximum(stack: Stack) -> None:
    url = f"{stack.audit_url}/catalog/products?limit="
    assert call("GET", f"{url}100").status == 200
    assert call("GET", f"{url}101").status == 422


def test_a_burst_of_requests_gets_an_answer(shop: Shop) -> None:
    sku = shop.product(stock=1000)
    replies = at_once(100, lambda _: shop.buy(sku))
    assert statuses(replies) == {201: 100}


def test_an_enormous_live_message_only_closes_its_own_connection(stack: Stack) -> None:
    url = stack.audit_url.replace("http", "ws", 1) + "/ws"
    with connect(url) as attacker, connect(url) as victim:
        with contextlib.suppress(ConnectionClosed, OSError):  # puede cortarla antes de leerlo
            attacker.send("x" * (20 * MEGABYTE))
        with pytest.raises((ConnectionClosed, OSError)):
            attacker.recv(timeout=30)
        victim.send('{"type": "ping"}')
        assert json.loads(victim.recv(timeout=30))["type"] == "pong"


def test_clients_that_vanish_do_not_block_the_others(stack: Stack) -> None:
    """Doscientas conexiones que se cortan sin despedirse."""
    url = stack.audit_url.replace("http", "ws", 1) + "/ws"
    dropped = [connect(url) for _ in range(200)]
    for connection in dropped:
        connection.socket.shutdown(socket.SHUT_RDWR)
    with connect(url) as client:
        client.send('{"type": "ping"}')
        assert json.loads(client.recv(timeout=30))["type"] == "pong"
