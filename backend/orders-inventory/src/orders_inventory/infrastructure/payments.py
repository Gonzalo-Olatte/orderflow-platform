"""Pasarela de pago simulada con la forma del *commit* de Webpay.

En Webpay la tienda crea la transacción para una orden (``buy_order``), el cliente paga en el
sitio de la pasarela y vuelve con un token; la tienda confirma ese token (``commit``) y recién
ahí sabe si el pago se aprobó y para qué orden era. Esta simulación conserva ese último paso
sin llamar a nadie, con un token que se lee así:

- ``<id de la orden>`` o ``<id de la orden>-<sufijo>``: pago aprobado para esa orden; el sufijo
  (letras ASCII, dígitos, ``-`` y ``_``, hasta 64) distingue transacciones de la misma orden;
- con el prefijo ``RECHAZO-`` (sin importar mayúsculas): la transacción, rechazada;
- la referencia del pago es ``WP-`` más los primeros 20 caracteres hexadecimales del SHA-256
  del token normalizado (prefijo en mayúsculas e id de la orden en minúsculas): el mismo token
  da siempre la misma referencia, se escriba como se escriba el id.

No guarda estado, así que varios procesos de la API la comparten sin coordinarse y una
confirmación repetida se reconoce por su referencia (tabla ``payments``). El paso de creación
de la transacción (y el monto que cobra la pasarela) queda fuera de la simulación.

Solo para desarrollo y demostración: cualquiera que conozca el id de una orden puede marcarla
pagada o rechazada. Una pasarela real reemplaza este adaptador detrás del mismo puerto.
"""

import hashlib
import re

from orders_inventory.application.ports import GatewayPayment, InvalidPaymentTokenError

REJECTED_PREFIX = "RECHAZO-"
TOKEN = re.compile(
    r"(?P<order_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"(?P<suffix>-[A-Za-z0-9_-]{1,64})?"
)
MAX_TOKEN_LENGTH = len(REJECTED_PREFIX) + 36 + 1 + 64
UNKNOWN_TOKEN = "La pasarela no reconoce el token"


class SimulatedWebpay:
    """Implementa ``PaymentGateway`` de forma determinista, para desarrollo y demostración."""

    def commit(self, token: str) -> GatewayPayment:
        if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        rejected = token[: len(REJECTED_PREFIX)].upper() == REJECTED_PREFIX
        match = TOKEN.fullmatch(token[len(REJECTED_PREFIX) :] if rejected else token)
        if match is None:
            raise InvalidPaymentTokenError(UNKNOWN_TOKEN)
        order_id = match["order_id"].lower()
        canonical = f"{REJECTED_PREFIX if rejected else ''}{order_id}{match['suffix'] or ''}"
        digest = hashlib.sha256(canonical.encode()).hexdigest()[:20]
        return GatewayPayment(payment_ref=f"WP-{digest}", approved=not rejected, order_id=order_id)
