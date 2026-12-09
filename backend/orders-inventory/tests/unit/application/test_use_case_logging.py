from typing import Any

import pytest

from orders_inventory.application.correlation import bind_request_id, unbind_request_id
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain.errors import InsufficientStockError


@logged_use_case("reserve_stock")
def reserve_stock(sku: str, password: str, *, fail_with: Exception | None = None) -> str:
    """Caso de uso de prueba."""
    if fail_with is not None:
        raise fail_with
    return f"reservado {sku}"


def by_message(logs: list[dict[str, Any]], message: str) -> list[dict[str, Any]]:
    return [line for line in logs if line["message"] == message]


def test_success_logs_invocation_and_result(json_logs):
    assert reserve_stock("SKU-1", "secreto") == "reservado SKU-1"

    invoked, succeeded = json_logs()
    assert invoked["message"] == "use_case.invoked"
    assert invoked["level"] == "INFO"
    assert invoked["logger"] == "orders_inventory.use_cases"
    assert invoked["use_case"] == "reserve_stock"
    assert succeeded["message"] == "use_case.succeeded"
    assert succeeded["level"] == "INFO"
    assert succeeded["use_case"] == "reserve_stock"
    assert succeeded["outcome"] == "success"
    assert isinstance(succeeded["duration_ms"], float)
    assert succeeded["duration_ms"] >= 0


def test_domain_error_is_logged_with_its_type_and_reraised(json_logs):
    error = InsufficientStockError("sin stock")
    with pytest.raises(InsufficientStockError) as raised:
        reserve_stock("SKU-1", "secreto", fail_with=error)

    assert raised.value is error
    [failed] = by_message(json_logs(), "use_case.failed")
    assert failed["level"] == "WARNING"
    assert failed["outcome"] == "domain_error"
    assert failed["error_type"] == "InsufficientStockError"
    assert failed["use_case"] == "reserve_stock"
    assert failed["duration_ms"] >= 0


def test_unexpected_error_is_logged_as_error_and_reraised(json_logs):
    with pytest.raises(RuntimeError, match="base de datos caída"):
        reserve_stock("SKU-1", "secreto", fail_with=RuntimeError("base de datos caída"))

    logs = json_logs()
    [failed] = by_message(logs, "use_case.failed")
    assert failed["level"] == "ERROR"
    assert failed["outcome"] == "unexpected_error"
    assert failed["error_type"] == "RuntimeError"
    assert not by_message(logs, "use_case.succeeded")


def test_arguments_are_never_logged(json_logs):
    reserve_stock("SKU-PRIVADO", "secreto-123")
    with pytest.raises(InsufficientStockError):
        reserve_stock("SKU-PRIVADO", "secreto-123", fail_with=InsufficientStockError("x"))

    output = str(json_logs())
    assert "secreto-123" not in output
    assert "SKU-PRIVADO" not in output


def test_logs_carry_the_request_id_of_the_current_request(json_logs):
    token = bind_request_id("req-42")
    try:
        reserve_stock("SKU-1", "secreto")
    finally:
        unbind_request_id(token)

    assert {line["request_id"] for line in json_logs()} == {"req-42"}


def test_decorator_keeps_name_and_docstring():
    assert reserve_stock.__name__ == "reserve_stock"
    assert reserve_stock.__doc__ == "Caso de uso de prueba."
