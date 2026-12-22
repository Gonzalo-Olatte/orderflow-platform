"""Proxy TCP que se puede cortar y restablecer: simula la caída de un servicio real.

Conserva su puerto desde que arranca hasta que termina, también durante la caída: si lo soltara,
otro programa podría ocuparlo antes de que el servicio vuelva.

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
        self._up = up
        # El bucle por defecto de Windows (Proactor) deja de escuchar, y suelta el puerto, si un
        # cliente corta con RST antes de ser atendido.
        self._loop = asyncio.SelectorEventLoop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._server: asyncio.Server | None = None
        self._pipes: set[asyncio.StreamWriter] = set()
        self.port = 0

    def __enter__(self) -> Self:
        self._thread.start()
        self._call(self._listen())
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.down()
        self._call(self._close())
        self._call(asyncio.sleep(0.05))  # deja terminar las copias en curso
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()

    def _call[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(timeout=10)

    def up(self) -> None:
        """Vuelve a pasar las conexiones al servicio."""

        async def go() -> None:
            self._up = True

        self._call(go())

    def down(self) -> None:
        """Corta las conexiones abiertas y, apenas llegan, las nuevas."""

        async def go() -> None:
            self._up = False
            for writer in self._pipes:
                writer.transport.abort()
            self._pipes.clear()

        self._call(go())

    async def _listen(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _close(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not self._up:
            writer.transport.abort()
            return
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
