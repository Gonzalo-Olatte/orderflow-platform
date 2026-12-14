import pytest

from audit_catalog.infrastructure.messaging.settings import (
    MessagingConfigError,
    RabbitMqSettings,
    rabbitmq_settings,
)

REQUIRED = {"RABBITMQ_DEFAULT_USER": "user", "RABBITMQ_DEFAULT_PASS": "p#ss"}


def test_local_defaults():
    settings = rabbitmq_settings(REQUIRED)
    assert settings == RabbitMqSettings(
        host="127.0.0.1",
        port=5672,
        login="user",
        password="p#ss",
        virtualhost="/",
        exchange="orderflow.events",
        queue="audit-catalog.events",
    )
    assert settings.dead_letter_queue == "audit-catalog.events.dead"
    assert "p#ss" not in repr(settings)


def test_every_value_is_configurable(monkeypatch):
    for name, value in {
        **REQUIRED,
        "RABBITMQ_HOST": "broker",
        "RABBITMQ_PORT": "5673",
        "RABBITMQ_VHOST": "shop",
        "RABBITMQ_EXCHANGE": "x",
        "AUDIT_EVENTS_QUEUE": "q",
    }.items():
        monkeypatch.setenv(name, value)
    assert rabbitmq_settings() == RabbitMqSettings("broker", 5673, "user", "p#ss", "shop", "x", "q")


def test_missing_credentials_stop_the_start():
    with pytest.raises(MessagingConfigError, match="RABBITMQ_DEFAULT_USER, RABBITMQ_DEFAULT_PASS"):
        rabbitmq_settings({"RABBITMQ_DEFAULT_USER": " "})


@pytest.mark.parametrize(
    ("raw", "text"), [("x", "debe ser un número"), ("0", "rango"), ("65536", "rango")]
)
def test_an_invalid_port_stops_the_start(raw, text):
    with pytest.raises(MessagingConfigError, match=text):
        rabbitmq_settings({**REQUIRED, "RABBITMQ_PORT": raw})
