"""Tabla de errores de dominio a estados HTTP."""

import pytest

from orders_inventory.application.idempotency import (
    IdempotencyKeyInProgressError,
    IdempotencyKeyReusedError,
    InvalidIdempotencyKeyError,
)
from orders_inventory.application.ports import InvalidPaymentTokenError
from orders_inventory.domain import errors
from orders_inventory.infrastructure.api.errors import STATUS_BY_ERROR, status_for


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (InvalidIdempotencyKeyError, 400),
        (errors.ProductNotFoundError, 404),
        (errors.OrderNotFoundError, 404),
        (errors.InsufficientStockError, 409),
        (errors.InvalidStockOperationError, 409),
        (errors.InvalidOrderTransitionError, 409),
        (errors.ProductAlreadyExistsError, 409),
        (errors.CartNotFoundError, 404),
        (errors.InvalidCartStateError, 409),
        (errors.CartExpiredError, 410),
        (errors.RetractPeriodExpiredError, 409),
        (errors.PaymentConflictError, 409),
        (errors.PaymentInProgressError, 409),
        (errors.PaymentMismatchError, 502),
        (InvalidPaymentTokenError, 422),
        (errors.InvalidCartError, 422),
        (IdempotencyKeyInProgressError, 409),
        (IdempotencyKeyReusedError, 422),
        (errors.InvalidOrderError, 422),
        (errors.InvalidSkuError, 422),
        (errors.InvalidMoneyError, 422),
        (errors.InvalidQuantityError, 422),
        (errors.CurrencyMismatchError, 422),
    ],
    ids=lambda value: getattr(value, "__name__", str(value)),
)
def test_each_domain_error_has_its_status(error, status):
    assert status_for(error("x")) == status


def test_a_price_change_is_a_conflict():
    assert status_for(errors.CartPriceChangedError("c-1", ())) == 409


def test_an_unlisted_subclass_inherits_the_status_of_its_base():
    class OutOfStockAgain(errors.InsufficientStockError):
        pass

    class SomethingNew(errors.DomainError):
        pass

    assert (status_for(OutOfStockAgain("x")), status_for(SomethingNew("x"))) == (409, 422)


def test_the_table_only_uses_the_documented_statuses():
    assert set(STATUS_BY_ERROR.values()) == {400, 404, 409, 410, 422, 502, 503}
