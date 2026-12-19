"""El sitio de la pasarela simulada, donde el cliente aprueba o rechaza su pago.

Solo existe cuando la aplicación usa ``SimulatedWebpay``. El token viaja en el cuerpo, como el
``token_ws`` de Webpay, para que no quede en los logs de rutas.
"""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from orders_inventory.infrastructure.api.errors import (
    GATEWAY_UNAVAILABLE,
    ErrorResponse,
    error_responses,
)
from orders_inventory.infrastructure.payments import PAYMENT_PAGE, SimulatedWebpay


class AnswerIn(BaseModel):
    token: str = Field(max_length=128, description="Token de la transacción")
    approve: bool = Field(description="true aprueba el pago; false lo rechaza")
    charged_amount: str | None = Field(
        default=None,
        max_length=32,
        description="Solo para pruebas: hace que la pasarela cobre otro monto, para mostrar que la "
        "tienda lo detecta. Sin él se cobra el de la transacción",
        examples=["1000"],
    )


def simulated_webpay_router(gateway: SimulatedWebpay) -> APIRouter:
    router = APIRouter(tags=["pasarela simulada"])

    @router.post(
        PAYMENT_PAGE,
        status_code=status.HTTP_204_NO_CONTENT,
        responses={
            **error_responses(422),
            409: {
                "model": ErrorResponse,
                "description": "La transacción ya se respondió o venció",
            },
            503: GATEWAY_UNAVAILABLE,
        },
    )
    def answer_payment(body: AnswerIn) -> None:
        """Hace de cliente en el sitio de la pasarela: aprueba o rechaza, una sola vez.

        No cobra: el cobro ocurre cuando la tienda confirma con `POST /orders/{id}/payment`.
        """
        gateway.answer(body.token, approve=body.approve, charged_amount=body.charged_amount)

    return router
