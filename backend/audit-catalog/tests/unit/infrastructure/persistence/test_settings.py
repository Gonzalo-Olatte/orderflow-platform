import pytest

from audit_catalog.infrastructure.persistence.settings import (
    MongoConfigError,
    MongoSettings,
    mongo_settings,
)

REQUIRED = {
    "MONGO_INITDB_ROOT_USERNAME": "user",
    "MONGO_INITDB_ROOT_PASSWORD": "p#ss",
    "MONGO_DB": "audit",
}


def test_local_defaults():
    settings = mongo_settings(REQUIRED)
    assert settings == MongoSettings("127.0.0.1", 27017, "user", "p#ss", "audit")
    assert "p#ss" not in repr(settings)


def test_host_and_port_come_from_the_process_environment(monkeypatch):
    for name, value in {**REQUIRED, "MONGO_HOST": "db", "MONGO_PORT": "27018"}.items():
        monkeypatch.setenv(name, value)
    assert mongo_settings() == MongoSettings("db", 27018, "user", "p#ss", "audit")


def test_missing_variables_stop_the_start():
    with pytest.raises(MongoConfigError, match="MONGO_INITDB_ROOT_PASSWORD, MONGO_DB"):
        mongo_settings({"MONGO_INITDB_ROOT_USERNAME": "user"})


@pytest.mark.parametrize(
    ("raw", "text"), [("x", "debe ser un número"), ("0", "rango"), ("65536", "rango")]
)
def test_an_invalid_port_stops_the_start(raw, text):
    with pytest.raises(MongoConfigError, match=text):
        mongo_settings({**REQUIRED, "MONGO_PORT": raw})
