"""La cabecera ``Idempotency-Key`` y la respuesta a una petición repetida, iguales en toda ruta."""

from typing import Annotated, Protocol

from fastapi import Header, Response

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "Obligatoria. Clave única del cliente (1 a 255 caracteres ASCII visibles), una por "
            "operación: repetir la petición con la misma clave y los mismos datos no repite su "
            "efecto; con otros datos o en otra operación, 422. Si la primera sigue en curso, 409 "
            "con `Retry-After`."
        ),
        examples=["9b2f7c1e-checkout-42"],
    ),
]

REPLAYED_HEADER = "Idempotent-Replayed"
REPLAYED = {
    REPLAYED_HEADER: {
        "description": "true cuando la clave ya se había usado: responde lo de entonces con su "
        "estado actual y no se creó ni cambió nada",
        "schema": {"type": "string", "enum": ["true"]},
    }
}


class Replayable(Protocol):
    @property
    def replayed(self) -> bool: ...


def answered[View: Replayable](view: View, response: Response) -> View:
    """Marca con ``Idempotent-Replayed`` la respuesta a una clave repetida."""
    if view.replayed:
        response.headers[REPLAYED_HEADER] = "true"
    return view
