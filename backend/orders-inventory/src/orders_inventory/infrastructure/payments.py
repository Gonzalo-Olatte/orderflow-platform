"""Pasarela de pago simulada con la forma del *commit* de Webpay.

En Webpay la tienda crea la transacción para una orden (``buy_order``), el cliente paga en el
sitio de la pasarela y vuelve con un token; la tienda confirma ese token (``commit``) y recién
ahí sabe si el pago se aprobó y para qué orden era. Esta simulación conserva ese último paso
sin llamar a nadie, con un token que se lee así:

- ``<id de la orden>`` o ``<id de la orden>-<sufijo>``: pago aprobado para esa orden; el sufijo
  (letras ASCII, dígitos, ``-`` y ``_``, hasta 64) distingue intentos de pago;
- con el prefijo ``RECHAZO-`` (sin importar mayúsculas): el mismo pago, rechazado;
- la referencia del pago es ``WP-`` más los primeros 20 caracteres hexadecimales del SHA-256
  del token completo: el mismo token da siempre la misma referencia.

No guarda estado, así que varios procesos de la API la comparten sin coordinarse y una
confirmación repetida se reconoce por su referencia (tabla ``payments``). El paso de creación
de la transacción (y el monto que cobra la pasarela) queda fuera de la simulación.
"""

import hashlib
import re

from orders_inventory.application.ports import GatewayPayment, InvalidPaymentTokenError

REJECTED_PREFIX = "RECHAZO-"
TOKEN = re.compile(
    r"(?P<order_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"(?:-[A-Za-z0-9_-]{1,64})?"
)


class SimulatedWebpay:
    """Implementa ``PaymentGateway`` de forma determinista, para desarrollo y demostración."""

    def commit(self, token: str) -> GatewayPayment:
        if not isinstance(token, str):
            raise InvalidPaymentTokenError(f"La pasarela no reconoce el token {token!r}")
        rejected = token[: len(REJECTED_PREFIX)].upper() == REJECTED_PREFIX
        match = TOKEN.fullmatch(token[len(REJECTED_PREFIX) :] if rejected else token)
        if match is None:
            raise InvalidPaymentTokenError(f"La pasarela no reconoce el token {token!r}")
        digest = hashlib.sha256(token.encode()).hexdigest()[:20]
        return GatewayPayment(
            payment_ref=f"WP-{digest}",
            approved=not rejected,
            order_id=match["order_id"].lower(),
        )
