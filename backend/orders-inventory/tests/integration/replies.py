"""Comprobaciones comunes sobre las respuestas a una misma ``Idempotency-Key``."""

from collections.abc import Sequence
from typing import Any

IN_PROGRESS = "IdempotencyKeyInProgressError"


def the_only_order(responses: Sequence[Any]) -> str:
    """El id de la única orden que crearon varios envíos simultáneos con la misma clave.

    Cada envío recibe esa orden o, si la primera seguía en curso, un 409 con ``Retry-After``.
    Cuántos reciben cada cosa depende del reloj y no se comprueba.
    """
    created = [response for response in responses if response.status_code == 201]
    refused = [response for response in responses if response.status_code != 201]
    for response in refused:
        assert (response.status_code, response.json()["error"]) == (409, IN_PROGRESS)
        assert response.headers["Retry-After"] == "1"
    (order_id,) = {response.json()["order_id"] for response in created}
    return str(order_id)
