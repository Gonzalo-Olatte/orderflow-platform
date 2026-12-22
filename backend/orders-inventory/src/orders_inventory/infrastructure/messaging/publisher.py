"""Publicador de eventos a un exchange ``topic`` de RabbitMQ con confirmación del broker.

Contrato del mensaje (lo consume audit-catalog, 3.2):

- Exchange ``orderflow.events`` (``RABBITMQ_EXCHANGE``), tipo ``topic``, durable.
- Routing key ``orders-inventory.<event_type>``, por ejemplo ``orders-inventory.OrderCreated``;
  un consumidor de todo el servicio se enlaza con ``orders-inventory.#``.
- Propiedades: ``message_id`` = ``event_id``, ``correlation_id``, ``type`` = ``event_type``,
  ``timestamp`` = ``occurred_at``, ``content_type`` JSON y entrega persistente.
- Cuerpo JSON: ``event_id``, ``event_type``, ``event_version``, ``aggregate_id``,
  ``occurred_at`` (ISO 8601), ``position`` y ``payload`` (los campos propios del evento).
  ``position`` es la del outbox: crece con cada evento guardado y da el orden en que ocurrieron
  los eventos de una orden, aun cuando ``occurred_at`` puede empatar (cancelación y reembolso).

Se publica con ``mandatory``: si ninguna cola está enlazada a la routing key, el broker
devuelve el mensaje y se trata como falla. Así un evento nunca se marca publicado sin que
haya quedado en una cola. El publicador es síncrono hacia afuera (como el resto del servicio)
y usa aio-pika por dentro, con su propio bucle de eventos.
"""

import asyncio
import contextlib
import json

import aio_pika
from aio_pika.abc import AbstractConnection, AbstractExchange
from pamqp.commands import Basic

from orders_inventory.application.ports import OutboxMessage, PublishError
from orders_inventory.infrastructure.messaging.settings import RabbitMqSettings

SOURCE = "orders-inventory"
DEFAULT_TIMEOUT_SECONDS = 10.0


def routing_key(event_type: str) -> str:
    return f"{SOURCE}.{event_type}"


def to_amqp(message: OutboxMessage) -> aio_pika.Message:
    body = {
        "event_id": message.event_id,
        "event_type": message.event_type,
        "event_version": message.event_version,
        "aggregate_id": message.aggregate_id,
        "occurred_at": message.occurred_at.isoformat(),
        "position": message.position,
        "payload": dict(message.payload),
    }
    return aio_pika.Message(
        json.dumps(body, ensure_ascii=False).encode("utf-8"),
        content_type="application/json",
        content_encoding="utf-8",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=message.event_id,
        correlation_id=message.correlation_id,
        type=message.event_type,
        timestamp=message.occurred_at,
        app_id=SOURCE,
        headers={"event_version": message.event_version},
    )


class RabbitMqPublisher:
    """Implementa el puerto ``EventPublisher``; conecta al primer uso y tras cada falla."""

    def __init__(
        self, settings: RabbitMqSettings, timeout: float = DEFAULT_TIMEOUT_SECONDS
    ) -> None:
        self._settings = settings
        self._timeout = timeout
        self._runner = asyncio.Runner()
        self._connection: AbstractConnection | None = None
        self._exchange: AbstractExchange | None = None

    def publish(self, message: OutboxMessage) -> None:
        try:
            confirmation = self._runner.run(self._publish(message))
        except Exception as error:
            self._runner.run(self._disconnect())
            raise PublishError(f"RabbitMQ no confirmó {message.event_id}: {error!r}") from error
        if not isinstance(confirmation, Basic.Ack):
            raise PublishError(f"RabbitMQ no enrutó {message.event_id}: sin cola enlazada")

    def close(self) -> None:
        self._runner.run(self._disconnect())
        self._runner.close()

    async def _publish(self, message: OutboxMessage) -> object:
        exchange = await self._ready_exchange()
        return await exchange.publish(
            to_amqp(message),
            routing_key=routing_key(message.event_type),
            mandatory=True,
            timeout=self._timeout,
        )

    async def _ready_exchange(self) -> AbstractExchange:
        if self._exchange is None:
            settings = self._settings
            self._connection = await aio_pika.connect(
                host=settings.host,
                port=settings.port,
                login=settings.login,
                password=settings.password,
                virtualhost=settings.virtualhost,
                timeout=self._timeout,
                # El bucle de eventos solo corre al publicar: en reposo nadie enviaría latidos
                # y el broker cortaría la conexión. Una conexión muerta se detecta al publicar,
                # por el timeout de la confirmación, y se reemplaza.
                heartbeat=0,
            )
            channel = await self._connection.channel(publisher_confirms=True)
            self._exchange = await channel.declare_exchange(
                settings.exchange, aio_pika.ExchangeType.TOPIC, durable=True
            )
        return self._exchange

    async def _disconnect(self) -> None:
        connection, self._connection, self._exchange = self._connection, None, None
        if connection is not None:
            # Tras una falla la conexión puede estar rota: cerrarla es solo limpieza.
            with contextlib.suppress(Exception):
                await connection.close()
