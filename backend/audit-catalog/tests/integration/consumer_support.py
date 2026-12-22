"""El proceso consumidor real en un hilo, para las pruebas que lo necesitan arriba."""

import asyncio
import threading

from audit_catalog.infrastructure.messaging.consumer import consume
from audit_catalog.infrastructure.messaging.process import run
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings
from audit_catalog.infrastructure.persistence.event_store import MongoEventStore, create_client
from tests.integration.conftest import TEST_DATABASE, mongo_test_settings


class Consumer:
    """El proceso real (``run`` + ``consume``) en un hilo, conectado a través de los proxies."""

    def __init__(self, broker: RabbitMqSettings, mongo_port: int) -> None:
        self._broker = broker
        self._mongo_port = mongo_port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()))

    async def _main(self) -> None:
        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        settings = mongo_test_settings(host="127.0.0.1", port=self._mongo_port)
        with create_client(settings, timeout=0.5) as client:
            store = MongoEventStore(client, TEST_DATABASE)
            await run(
                lambda stop, ready: consume(self._broker, store, stop, ready),
                self._stop,
                first_delay=0.1,
            )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=20)
        assert not self._thread.is_alive(), "el consumidor no se detuvo"
