"""Pasarela de pago simulada con la forma del *commit* de Webpay.

En Webpay la tienda crea la transacción, el cliente paga en el sitio de la pasarela y vuelve
con un token; la tienda confirma ese token (``commit``) y recién ahí sabe si el pago se
aprobó. Esta simulación conserva ese último paso sin llamar a nadie:

- el token debe tener entre 1 y 64 caracteres entre letras ASCII, dígitos, ``-`` y ``_``;
- un token que empieza con ``RECHAZO`` (sin importar mayúsculas) es un pago rechazado; el
  resto, aprobado;
- la referencia del pago es ``WP-`` más los primeros 20 caracteres hexadecimales del SHA-256
  del token: el mismo token da siempre la misma referencia.

No guarda estado, así que varios procesos de la API la comparten sin coordinarse y una
confirmación repetida se reconoce por su referencia (tabla ``payments``).
"""

import hashlib
import re

from orders_inventory.application.ports import GatewayPayment, InvalidPaymentTokenError

TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
REJECTED_PREFIX = "RECHAZO"


class SimulatedWebpay:
    """Implementa ``PaymentGateway`` de forma determinista, para desarrollo y demostración."""

    def commit(self, token: str) -> GatewayPayment:
        if not isinstance(token, str) or TOKEN.fullmatch(token) is None:
            raise InvalidPaymentTokenError(f"La pasarela no reconoce el token {token!r}")
        digest = hashlib.sha256(token.encode()).hexdigest()[:20]
        approved = not token.upper().startswith(REJECTED_PREFIX)
        return GatewayPayment(payment_ref=f"WP-{digest}", approved=approved)
