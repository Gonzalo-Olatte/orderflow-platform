import io
import json
import logging
import sys

import pytest

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.infrastructure.observability.json_logging import (
    JsonFormatter,
    JsonStreamHandler,
    configure_logging,
    ensure_utf8,
    resolve_log_level,
)

logger = logging.getLogger("orders_inventory.test")


def json_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if isinstance(h, JsonStreamHandler)]


def test_each_line_is_a_json_object_with_the_base_fields(json_logs):
    logger.info("evento.simple")

    [line] = json_logs()
    assert set(line) == {"timestamp", "level", "logger", "message", "request_id"}
    assert line["level"] == "INFO"
    assert line["logger"] == "orders_inventory.test"
    assert line["message"] == "evento.simple"
    assert line["request_id"] is None
    assert line["timestamp"].endswith("+00:00")


def test_extra_fields_are_added_and_the_request_id_is_included(json_logs):
    token = bind_request_id("req-7")
    try:
        logger.warning("evento.con_datos", extra={"sku": "SKU-1", "quantity": 3})
    finally:
        unbind_request_id(token)

    [line] = json_logs()
    assert line["request_id"] == "req-7"
    assert line["sku"] == "SKU-1"
    assert line["quantity"] == 3
    assert line["level"] == "WARNING"


def test_exceptions_include_their_traceback(json_logs):
    try:
        raise ValueError("fallo")
    except ValueError:
        logger.exception("evento.con_error")

    [line] = json_logs()
    assert line["level"] == "ERROR"
    assert "ValueError: fallo" in line["exception"]


def test_values_that_are_not_json_are_written_as_text():
    record = logging.makeLogRecord({"msg": "evento", "levelname": "INFO", "objeto": object()})
    line = json.loads(JsonFormatter().format(record))
    assert line["objeto"].startswith("<object object")


def test_non_ascii_text_is_kept_readable():
    record = logging.makeLogRecord({"msg": "canción", "levelname": "INFO"})
    assert "canción" in JsonFormatter().format(record)


def test_handler_writes_to_standard_output():
    assert JsonStreamHandler().stream is sys.stdout


def test_redirected_windows_output_is_written_in_utf8(monkeypatch):
    """En Windows, la salida redirigida a un archivo se abre en cp1252."""
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", stdout)
    configure_logging("INFO")
    try:
        logger.info("orden creada → ✓")
    finally:
        root = logging.getLogger()
        for handler in [h for h in root.handlers if isinstance(h, JsonStreamHandler)]:
            root.removeHandler(handler)

    line = json.loads(raw.getvalue().decode("utf-8"))
    assert line["message"] == "orden creada → ✓"


@pytest.mark.parametrize("encoding", ["utf-8", "UTF8", "utf_8"])
def test_output_already_in_utf8_is_left_untouched(encoding):
    stdout = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    assert ensure_utf8(stdout) is stdout
    assert stdout.encoding == encoding


def test_in_memory_streams_are_left_untouched():
    stream = io.StringIO()
    assert ensure_utf8(stream) is stream


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "INFO"),
        ("", "INFO"),
        ("debug", "DEBUG"),
        (" Warning ", "WARNING"),
        ("ERROR", "ERROR"),
    ],
)
def test_log_level_is_normalised(value, expected):
    assert resolve_log_level(value) == expected


def test_unknown_log_level_stops_with_a_clear_error():
    with pytest.raises(ValueError, match=r"^LOG_LEVEL inválido: 'verbose'\. Valores permitidos"):
        resolve_log_level("verbose")


def test_level_comes_from_log_level_variable(json_logs, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "warning")
    configure_logging(stream=json_logs.stream)

    logger.info("evento.descartado")
    logger.warning("evento.visible")

    assert [line["message"] for line in json_logs()] == ["evento.visible"]
    assert logging.getLogger().level == logging.WARNING


def test_default_level_is_info(json_logs, monkeypatch):
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    configure_logging(stream=json_logs.stream)

    logger.debug("evento.descartado")
    logger.info("evento.visible")

    assert [line["message"] for line in json_logs()] == ["evento.visible"]


def test_configuring_twice_does_not_duplicate_lines(json_logs):
    configure_logging("INFO", json_logs.stream)
    configure_logging("INFO", json_logs.stream)

    logger.info("evento.unico")

    assert len(json_handlers()) == 1
    assert [line["message"] for line in json_logs()] == ["evento.unico"]


def test_uvicorn_logs_go_through_the_json_handler(json_logs):
    logging.getLogger("uvicorn.error").addHandler(logging.NullHandler())
    configure_logging("INFO", json_logs.stream)

    logging.getLogger("uvicorn.error").info("Started server process")

    server = logging.getLogger("uvicorn.error")
    assert server.handlers == []
    assert server.propagate is True
    assert logging.getLogger("uvicorn.access").disabled is True
    [line] = json_logs()
    assert line["logger"] == "uvicorn.error"


def test_uvicorn_logs_respect_the_level_of_the_service(json_logs):
    """uvicorn configura sus loggers en INFO antes de cargar la aplicación."""
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).setLevel(logging.INFO)

    configure_logging("WARNING", json_logs.stream)
    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.error").warning("algo salió mal")

    assert [line["message"] for line in json_logs()] == ["algo salió mal"]


def test_uvicorn_color_copy_of_the_message_is_dropped():
    record = logging.makeLogRecord(
        {"msg": "Started", "levelname": "INFO", "color_message": "\x1b[36mStarted\x1b[0m"}
    )
    assert "color_message" not in json.loads(JsonFormatter().format(record))
