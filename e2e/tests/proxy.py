"""Proxy TCP que se puede cortar y restablecer: simula la caída de un servicio real.

Los procesos conectan al proxy y no al servicio, así que cortar la red no afecta a nadie más.
Es copia de ``backend/audit-catalog/tests/integration/proxy.py``: cada proyecto de pruebas es un
proyecto uv aparte y no comparten código.
"""

import asyncio
import contextlib
import threading
from collections.abc import Coroutine
from types import TracebackType
from typing import Any, Self


class TcpProxy:
    def __init__(self, host: str, port: int, up: bool = True) -> None:
        self._target = (host, port)
        self._start_up = up
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._server: asyncio.Server | None = None
        self._pipes: set[asyncio.StreamWriter] = set()
        self.port = 0

    def __enter__(self) -> Self:
        self._thread.start()
        self.up()
        if not self._start_up:
            self.down()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.down()
        self._call(asyncio.sleep(0.05))  # deja terminar las copias en curso
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()

    def _call[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(timeout=10)

    def up(self) -> None:
        """Escucha; siempre en el mismo puerto."""

        async def go() -> None:
            self._server = await asyncio.start_server(self._accept, "127.0.0.1", self.port)
            self.port = self._server.sockets[0].getsockname()[1]

        self._call(go())

    def down(self) -> None:
        """Corta las conexiones abiertas y rechaza las nuevas."""

        async def go() -> None:
            if self._server is not None:
                self._server.close()
                self._server = None
            for writer in self._pipes:
                writer.transport.abort()
            self._pipes.clear()

        self._call(go())

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._pipes.add(writer)
        try:
            service_reader, service_writer = await asyncio.open_connection(*self._target)
        except OSError:
            writer.transport.abort()
            return
        self._pipes.add(service_writer)
        await asyncio.gather(self._copy(reader, service_writer), self._copy(service_reader, writer))

    async def _copy(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()
