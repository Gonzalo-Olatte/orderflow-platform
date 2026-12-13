"""Configuración de RabbitMQ desde variables de entorno."""

import pytest

from orders_inventory.infrastructure.messaging.settings import (
    MessagingConfigError,
    RabbitMqSettings,
    rabbitmq_settings,
)

CREDENTIALS = {"RABBITMQ_DEFAULT_USER": "orderflow", "RABBITMQ_DEFAULT_PASS": "s3cr#t"}


def test_defaults_point_to_the_local_broker():
    assert rabbitmq_settings(CREDENTIALS) == RabbitMqSettings(
        host="127.0.0.1",
        port=5672,
        login="orderflow",
        password="s3cr#t",
        virtualhost="/",
        exchange="orderflow.events",
    )


def test_reads_every_variable():
    env = {
        **CREDENTIALS,
        "RABBITMQ_HOST": "broker.internal",
        "RABBITMQ_PORT": "5671",
        "RABBITMQ_VHOST": "orderflow",
        "RABBITMQ_EXCHANGE": "custom.events",
    }
    settings = rabbitmq_settings(env)
    assert (settings.host, settings.port, settings.virtualhost, settings.exchange) == (
        "broker.internal",
        5671,
        "orderflow",
        "custom.events",
    )


def test_reads_the_process_environment_by_default(monkeypatch):
    for name, value in CREDENTIALS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("RABBITMQ_HOST", "from-env")
    assert rabbitmq_settings().host == "from-env"


def test_credentials_are_required():
    with pytest.raises(
        MessagingConfigError,
        match="Faltan variables de RabbitMQ: RABBITMQ_DEFAULT_USER, RABBITMQ_DEFAULT_PASS",
    ):
        rabbitmq_settings({"RABBITMQ_DEFAULT_USER": " "})


@pytest.mark.parametrize(
    ("port", "message"),
    [("abc", "debe ser un número"), ("0", "fuera de rango"), ("65536", "fuera de rango")],
)
def test_rejects_an_invalid_port(port, message):
    with pytest.raises(MessagingConfigError, match=message):
        rabbitmq_settings({**CREDENTIALS, "RABBITMQ_PORT": port})
