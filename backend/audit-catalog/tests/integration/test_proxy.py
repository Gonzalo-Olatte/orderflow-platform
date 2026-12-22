"""El proxy que simula caídas conserva su puerto y corta de verdad."""

import socket
import threading
from collections.abc import Iterator

import pytest

from tests.integration.proxy import TcpProxy


@pytest.fixture
def echo() -> Iterator[int]:
    """Un servicio que devuelve lo que recibe."""
    server = socket.create_server(("127.0.0.1", 0))

    def answer(client: socket.socket) -> None:
        with client:
            try:
                while data := client.recv(64):
                    client.sendall(data)
            except OSError:
                pass  # el proxy cortó la conexión

    def serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return  # terminó la prueba
            threading.Thread(target=answer, args=(client,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


def reaches_the_service(client: socket.socket) -> bool:
    try:
        client.sendall(b"hola")
        return client.recv(64) == b"hola"
    except ConnectionError:
        return False


def is_taken(port: int) -> bool:
    with socket.socket() as other:
        try:
            other.bind(("127.0.0.1", port))
        except OSError:
            return True
        return False


def connect(proxy: TcpProxy) -> socket.socket:
    return socket.create_connection(("127.0.0.1", proxy.port), timeout=10)


@pytest.mark.parametrize("up", [True, False])
def test_the_port_is_never_released_during_an_outage(echo: int, up: bool) -> None:
    with TcpProxy("127.0.0.1", echo, up=up) as proxy:
        port = proxy.port
        proxy.down()
        assert is_taken(port)
        proxy.up()
        assert proxy.port == port
        with connect(proxy) as client:
            assert reaches_the_service(client)


def test_an_outage_cuts_open_and_new_connections(echo: int) -> None:
    with TcpProxy("127.0.0.1", echo) as proxy, connect(proxy) as before:
        assert reaches_the_service(before)
        proxy.down()
        assert not reaches_the_service(before)
        with connect(proxy) as during:
            assert not reaches_the_service(during)
        proxy.up()
        with connect(proxy) as after:
            assert reaches_the_service(after)
