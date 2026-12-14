"""Reintentos con espera y dead-letter, publicando una copia del mensaje.

- ``<cola>.retry.<ms>``: una cola por cada espera distinta. Nadie la consume: al cumplirse su TTL,
  RabbitMQ devuelve el mensaje a la cola principal. Es una por espera porque RabbitMQ solo vence
  el primer mensaje de cada cola, y uno de 5 minutos retendría a los de 1 segundo. La espera va en
  el nombre para que cambiar la configuración cree colas nuevas en vez de chocar con las que hay.
- ``<cola>.dead``: los mensajes que no se pudieron registrar, con la causa en sus headers.

Publicar y confirmar el original son dos pasos. Primero se publica la copia, con confirmación del
broker, y después se hace el ack: un corte entre los dos repite el mensaje y nunca lo pierde, y el
repetido lo descarta el índice único por ``event_id``.
"""

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, HeadersType

from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings

_PREFIX = "x-audit-"
RETRIES_HEADER = f"{_PREFIX}retries"
DEAD_RETRIES_HEADER = f"{_PREFIX}dead-retries"
REASON_HEADER = f"{_PREFIX}dead-reason"
ERROR_TYPE_HEADER = f"{_PREFIX}dead-error-type"
ERROR_HEADER = f"{_PREFIX}dead-error"

RETRIES_EXHAUSTED = "retries_exhausted"
UNPROCESSABLE = "unprocessable"

PUBLISH_TIMEOUT_SECONDS = 10.0
MAX_ERROR_LENGTH = 500


def _milliseconds(delay: float) -> int:
    return round(delay * 1000)


def retry_queue(settings: RabbitMqSettings, delay: float) -> str:
    return f"{settings.queue}.retry.{_milliseconds(delay)}"


async def declare_redelivery_queues(channel: AbstractChannel, settings: RabbitMqSettings) -> None:
    await channel.declare_queue(settings.dead_letter_queue, durable=True)
    for delay in sorted(set(settings.retry.delays)):
        await channel.declare_queue(
            retry_queue(settings, delay),
            durable=True,
            arguments={
                # Quorum con at-least-once: el mensaje sale de aquí solo cuando la cola principal
                # lo confirmó. Una clásica lo perdería si vence justo cuando esa cola no existe;
                # así, RabbitMQ repite la entrega cada 3 minutos.
                "x-queue-type": "quorum",
                "x-dead-letter-strategy": "at-least-once",
                "x-overflow": "reject-publish",
                "x-message-ttl": _milliseconds(delay),
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": settings.queue,
            },
        )


def retries_done(message: AbstractIncomingMessage) -> int:
    """Reintentos ya hechos; un header ausente o ilegible cuenta como ninguno."""
    value = message.headers.get(RETRIES_HEADER)
    return value if type(value) is int and value > 0 else 0


def _publisher_headers(message: AbstractIncomingMessage) -> HeadersType:
    """Solo los del publicador: sin los de este módulo ni el historial que agrega RabbitMQ."""
    return {
        name: value
        for name, value in message.headers.items()
        if name != "x-death" and not name.startswith((_PREFIX, "x-first-death-", "x-last-death-"))
    }


class Redelivery:
    """Saca un mensaje de la cola principal dejando su copia donde corresponde.

    El canal debe tener confirmaciones y ``on_return_raises``: sin lo segundo, publicar hacia una
    cola borrada parecería un éxito y el ack perdería el mensaje.
    """

    def __init__(self, channel: AbstractChannel, settings: RabbitMqSettings) -> None:
        self._exchange = channel.default_exchange
        self._settings = settings

    async def retry_later(self, message: AbstractIncomingMessage) -> float | None:
        """Programa el siguiente reintento y devuelve su espera; ``None`` si no quedan."""
        done = retries_done(message)
        delay = self._settings.retry.delay_after(done)
        if delay is not None:
            headers = {**_publisher_headers(message), RETRIES_HEADER: done + 1}
            await self._move(message, retry_queue(self._settings, delay), headers)
        return delay

    async def dead_letter(
        self, message: AbstractIncomingMessage, reason: str, error: Exception
    ) -> None:
        # El contador cambia de nombre: si alguien devuelve el mensaje a la cola principal, vuelve a
        # tener todos sus reintentos.
        headers = {
            **_publisher_headers(message),
            DEAD_RETRIES_HEADER: retries_done(message),
            REASON_HEADER: reason,
            ERROR_TYPE_HEADER: type(error).__name__,
            ERROR_HEADER: str(error)[:MAX_ERROR_LENGTH],
        }
        await self._move(message, self._settings.dead_letter_queue, headers)

    async def _move(
        self, message: AbstractIncomingMessage, queue: str, headers: HeadersType
    ) -> None:
        copy = aio_pika.Message(
            message.body,
            headers=headers,
            content_type=message.content_type,
            content_encoding=message.content_encoding,
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            correlation_id=message.correlation_id,
            message_id=message.message_id,
            timestamp=message.timestamp,
            type=message.type,
            app_id=message.app_id,
        )
        await self._exchange.publish(
            copy, routing_key=queue, mandatory=True, timeout=PUBLISH_TIMEOUT_SECONDS
        )
        await message.ack()
