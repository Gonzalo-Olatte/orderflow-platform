from typing import Any

import pytest

from audit_catalog.application.correlation import bind_request_id, unbind_request_id
from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_case_logging import logged_use_case
from audit_catalog.domain.errors import DomainError


class InsufficientStockError(DomainError):
    """Error de dominio de ejemplo: la prueba solo necesita una subclase de DomainError."""


@logged_use_case("record_event")
def record_event(sku: str, password: str, *, fail_with: Exception | None = None) -> str:
    """Caso de uso de prueba."""
    if fail_with is not None:
        raise fail_with
    return f"registrado {sku}"


def by_message(logs: list[dict[str, Any]], message: str) -> list[dict[str, Any]]:
    return [line for line in logs if line["message"] == message]


def test_success_logs_invocation_and_result(json_logs):
    assert record_event("SKU-1", "secreto") == "registrado SKU-1"

    invoked, succeeded = json_logs()
    assert invoked["message"] == "use_case.invoked"
    assert invoked["level"] == "INFO"
    assert invoked["logger"] == "audit_catalog.use_cases"
    assert invoked["use_case"] == "record_event"
    assert succeeded["message"] == "use_case.succeeded"
    assert succeeded["level"] == "INFO"
    assert succeeded["use_case"] == "record_event"
    assert succeeded["outcome"] == "success"
    assert isinstance(succeeded["duration_ms"], float)
    assert succeeded["duration_ms"] >= 0


def test_domain_error_is_logged_with_its_type_and_reraised(json_logs):
    error = InsufficientStockError("sin stock")
    with pytest.raises(InsufficientStockError) as raised:
        record_event("SKU-1", "secreto", fail_with=error)

    assert raised.value is error
    [failed] = by_message(json_logs(), "use_case.failed")
    assert failed["level"] == "WARNING"
    assert failed["outcome"] == "domain_error"
    assert failed["error_type"] == "InsufficientStockError"
    assert failed["use_case"] == "record_event"
    assert failed["duration_ms"] >= 0


def test_unexpected_error_is_logged_as_error_and_reraised(json_logs):
    with pytest.raises(RuntimeError, match="base de datos caída"):
        record_event("SKU-1", "secreto", fail_with=RuntimeError("base de datos caída"))

    logs = json_logs()
    [failed] = by_message(logs, "use_case.failed")
    assert failed["level"] == "ERROR"
    assert failed["outcome"] == "unexpected_error"
    assert failed["error_type"] == "RuntimeError"
    assert not by_message(logs, "use_case.succeeded")


def test_an_unavailable_store_is_logged_as_warning_and_reraised(json_logs):
    """Es una caída conocida (reintento o 503), no una falla del código."""
    with pytest.raises(StoreUnavailableError, match="sin respuesta"):
        record_event("SKU-1", "secreto", fail_with=StoreUnavailableError("sin respuesta"))

    [failed] = by_message(json_logs(), "use_case.failed")
    assert failed["level"] == "WARNING"
    assert failed["outcome"] == "store_unavailable"
    assert failed["error_type"] == "StoreUnavailableError"


def test_arguments_are_never_logged(json_logs):
    record_event("SKU-PRIVADO", "secreto-123")
    with pytest.raises(InsufficientStockError):
        record_event("SKU-PRIVADO", "secreto-123", fail_with=InsufficientStockError("x"))

    output = str(json_logs())
    assert "secreto-123" not in output
    assert "SKU-PRIVADO" not in output


def test_logs_carry_the_request_id_of_the_current_request(json_logs):
    token = bind_request_id("req-42")
    try:
        record_event("SKU-1", "secreto")
    finally:
        unbind_request_id(token)

    assert {line["request_id"] for line in json_logs()} == {"req-42"}


def test_decorator_keeps_name_and_docstring():
    assert record_event.__name__ == "record_event"
    assert record_event.__doc__ == "Caso de uso de prueba."
