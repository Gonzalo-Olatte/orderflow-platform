import asyncio

import aio_pika


async def _round_trip(url: str, body: bytes) -> bytes:
    connection = await aio_pika.connect_robust(url, timeout=10)
    async with connection:
        channel = await connection.channel()
        queue = await channel.declare_queue(exclusive=True, auto_delete=True)
        await channel.default_exchange.publish(aio_pika.Message(body), routing_key=queue.name)
        message = await queue.get(timeout=5, fail=True)
        assert message is not None
        await message.ack()
        return message.body


def test_publish_and_consume_round_trip(rabbitmq_url):
    assert asyncio.run(_round_trip(rabbitmq_url, b"orders-inventory")) == b"orders-inventory"
