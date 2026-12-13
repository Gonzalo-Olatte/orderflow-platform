"""Validación de la clave y hash del cuerpo."""

import pytest

from orders_inventory.application.idempotency import (
    InvalidIdempotencyKeyError,
    request_hash,
    validated_key,
)


def test_a_valid_key_is_returned_as_is():
    assert validated_key("3f1c-AB_9.~!") == "3f1c-AB_9.~!"
    assert validated_key("x" * 255) == "x" * 255


@pytest.mark.parametrize("key", [None, "", "x" * 256, "con espacio", "ñandú", "tab\t"], ids=repr)
def test_invalid_keys_are_refused(key):
    with pytest.raises(InvalidIdempotencyKeyError):
        validated_key(key)


def test_the_hash_ignores_field_order_and_spacing():
    one = request_hash({"items": [{"sku": "MUG-002", "quantity": 1}]})
    other = request_hash({"items": [{"quantity": 1, "sku": "MUG-002"}]})
    assert one == other
    assert len(one) == 64
    assert int(one, 16) >= 0


def test_the_hash_changes_with_quantities_skus_and_line_order():
    base = {"items": [{"sku": "MUG-002", "quantity": 1}, {"sku": "TSH-001", "quantity": 1}]}
    variants = [
        {"items": [{"sku": "MUG-002", "quantity": 2}, {"sku": "TSH-001", "quantity": 1}]},
        {"items": [{"sku": "MUG-003", "quantity": 1}, {"sku": "TSH-001", "quantity": 1}]},
        {"items": list(reversed(base["items"]))},
    ]
    assert len({request_hash(body) for body in [base, *variants]}) == 4
