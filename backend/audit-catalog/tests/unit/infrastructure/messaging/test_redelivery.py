"""Colas de reintento y de dead-letter."""

import asyncio
from typing import Any, cast

from aio_pika.abc import AbstractChannel

from audit_catalog.application.retry import RetryPolicy
from audit_catalog.infrastructure.messaging.redelivery import declare_redelivery_queues
from audit_catalog.infrastructure.messaging.settings import RabbitMqSettings


class FakeChannel:
    def __init__(self) -> None:
        self.queues: dict[str, dict[str, Any] | None] = {}

    async def declare_queue(
        self, name: str, durable: bool, arguments: dict[str, Any] | None = None
    ) -> None:
        assert durable
        assert name not in self.queues, "cada cola se declara una vez"
        self.queues[name] = arguments


def declared(policy: RetryPolicy) -> dict[str, dict[str, Any] | None]:
    channel = FakeChannel()
    settings = RabbitMqSettings("broker", 5672, "user", "pass", "/", "x", "q", policy)
    asyncio.run(declare_redelivery_queues(cast(AbstractChannel, channel), settings))
    return channel.queues


def test_there_is_one_retry_queue_per_distinct_wait():
    policy = RetryPolicy(max_retries=5, first_delay=0.5, max_delay=2)
    assert list(declared(policy)) == ["q.dead", "q.retry.500", "q.retry.1000", "q.retry.2000"]


def test_an_expired_message_returns_to_the_main_queue_without_being_lost():
    """at-least-once exige quorum y reject-publish; si falta uno, RabbitMQ lo degrada."""
    assert declared(RetryPolicy(max_retries=1))["q.retry.1000"] == {
        "x-queue-type": "quorum",
        "x-dead-letter-strategy": "at-least-once",
        "x-overflow": "reject-publish",
        "x-message-ttl": 1000,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": "q",
    }


def test_without_retries_only_the_dead_letter_queue_exists():
    assert declared(RetryPolicy(max_retries=0)) == {"q.dead": None}
