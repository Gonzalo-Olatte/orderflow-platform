"""El proxy que simula caídas conserva su puerto y corta de verdad."""

import asyncio
import contextlib
import socket
import socketserver
import struct
import sys
import threading
from collections.abc import Iterator

import pytest

from tests.integration.live_support import eventually
from tests.integration.proxy import TcpProxy

# SO_LINGER con espera 0: al cerrar envía RST. Sus campos miden distinto en Windows.
RESET_ON_CLOSE = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)


class Echo(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        with contextlib.suppress(ConnectionError):  # el proxy cortó la conexión
            while data := self.request.recv(64):
                self.request.sendall(data)


@pytest.fixture
def echo() -> Iterator[int]:
    """Un servicio que devuelve lo que recibe."""
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        yield server.server_address[1]
        server.shutdown()
        thread.join(timeout=10)


def connect(proxy: TcpProxy) -> socket.socket:
    return socket.create_connection(("127.0.0.1", proxy.port), timeout=10)


def answers(client: socket.socket) -> bool:
    try:
        client.sendall(b"hola")
        return client.recv(64) == b"hola"
    except ConnectionError:
        return False


def reaches_the_service(proxy: TcpProxy) -> bool:
    with connect(proxy) as client:
        return answers(client)


def is_taken(port: int) -> bool:
    with socket.socket() as other:
        try:
            other.bind(("127.0.0.1", port))
        except OSError:
            return True
        return False


def test_an_outage_cuts_the_connections_and_keeps_the_port(echo: int) -> None:
    with TcpProxy("127.0.0.1", echo) as proxy, connect(proxy) as before:
        port = proxy.port
        assert answers(before)
        proxy.down()
        assert not answers(before)
        assert not reaches_the_service(proxy)
        assert is_taken(port)
        proxy.up()
        assert proxy.port == port
        assert reaches_the_service(proxy)


def test_it_can_start_during_an_outage(echo: int) -> None:
    with TcpProxy("127.0.0.1", echo, up=False) as proxy:
        assert is_taken(proxy.port)
        assert not reaches_the_service(proxy)
        proxy.up()
        assert reaches_the_service(proxy)


def test_clients_that_reset_the_connection_do_not_stop_it(echo: int) -> None:
    """Un cliente que corta con RST antes de ser atendido no cierra la escucha."""
    with TcpProxy("127.0.0.1", echo) as proxy:
        attend = threading.Event()
        proxy._loop.call_soon_threadsafe(attend.wait, 10)  # el proxy no atiende mientras tanto
        for _ in range(5):
            client = connect(proxy)
            client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RESET_ON_CLOSE)
            client.close()
        attend.set()
        assert reaches_the_service(proxy)


def test_an_outage_while_connecting_to_the_service_leaves_nothing_open(
    echo: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    connecting, release = threading.Event(), threading.Event()
    opened: list[asyncio.StreamWriter] = []
    real = asyncio.open_connection

    async def slow(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        connecting.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        reader, writer = await real(host, port)
        opened.append(writer)
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", slow)
    with TcpProxy("127.0.0.1", echo) as proxy, connect(proxy) as client:
        assert connecting.wait(timeout=10)
        proxy.down()
        proxy.up()  # aunque el servicio vuelva, esa conexión ya se cortó
        release.set()
        eventually(lambda: bool(opened) and opened[0].transport.is_closing())
        assert not answers(client)
