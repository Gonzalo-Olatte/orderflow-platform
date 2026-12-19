"""Agregado Order: líneas, total y ciclo de vida de una compra online.

PENDING_PAYMENT -> AWAITING_DISPATCH -> IN_DISPATCH -> DELIVERED -> RETURNED, y CANCELLED
desde los dos primeros estados. Los plazos (pago y retracto) vienen de ``OrderPolicy`` y el
instante actual llega como parámetro, para que el dominio no dependa del reloj del sistema.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo
from enum import StrEnum

from orders_inventory.domain.aggregate import AggregateRoot
from orders_inventory.domain.errors import (
    InvalidOrderError,
    InvalidOrderTransitionError,
    RetractPeriodExpiredError,
)
from orders_inventory.domain.events import (
    OrderCancelled,
    OrderCreated,
    OrderDelivered,
    OrderDispatched,
    OrderLineSnapshot,
    OrderPaid,
    OrderReturned,
    RefundRequested,
)
from orders_inventory.domain.value_objects import Money, Quantity, Sku, has_control_characters


@dataclass(frozen=True, slots=True)
class OrderId:
    """Identificador de orden basado en UUID."""

    value: uuid.UUID

    @classmethod
    def new(cls) -> "OrderId":
        return cls(uuid.uuid4())

    @classmethod
    def parse(cls, raw: str) -> "OrderId":
        try:
            return cls(uuid.UUID(raw))
        except ValueError as exc:
            raise InvalidOrderError(f"Identificador de orden inválido: {raw!r}") from exc

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class OrderLine:
    """Línea de orden con el precio unitario congelado al momento de la compra."""

    sku: Sku
    quantity: Quantity
    unit_price: Money

    def __post_init__(self) -> None:
        if self.quantity.is_zero:
            raise InvalidOrderError(f"La línea de {self.sku} debe tener al menos una unidad")

    @property
    def subtotal(self) -> Money:
        return self.unit_price * self.quantity


def _require_aware(moment: datetime) -> None:
    if moment.utcoffset() is None:
        raise InvalidOrderError(f"El instante debe tener zona horaria: {moment.isoformat()}")


def _required_text(value: object, message: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidOrderError(message)
    return value.strip()


# Tope de la plataforma, igual para todo tenant; cada uno puede fijar uno menor
# (``OrderPolicy.max_lines``). Se exige al crear la orden y no al leerla, así que cambiarlo no deja
# ilegible ninguna orden guardada.
PLATFORM_MAX_ORDER_LINES = 150


@dataclass(frozen=True, slots=True)
class OrderPolicy:
    """Reglas del ciclo de vida que elige cada tenant (``TenantPolicies``).

    Por defecto: 20 minutos para pagar y 10 días de derecho a retracto (Ley 19.496, art. 3 bis,
    para compras a distancia en Chile). El retracto se cuenta como los plazos legales chilenos
    (Código Civil, arts. 48 y 50): días corridos desde el día siguiente a la entrega, según la
    fecha en ``legal_timezone``, que vencen a la medianoche del último día. Para una empresa
    chilena, ``legal_timezone`` es ``ZoneInfo("America/Santiago")``.

    ``max_lines`` es el máximo de líneas de una orden nueva, nunca mayor que el de la plataforma.
    ``couriers`` son las empresas con las que se despacha; vacío admite cualquiera.
    """

    payment_window: timedelta = timedelta(minutes=20)
    retract_days: int = 10
    legal_timezone: tzinfo = UTC
    max_lines: int = PLATFORM_MAX_ORDER_LINES
    couriers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.payment_window <= timedelta(0):
            raise InvalidOrderError(f"La ventana de pago debe ser positiva: {self.payment_window}")
        if (
            not isinstance(self.retract_days, int)
            or isinstance(self.retract_days, bool)
            or self.retract_days <= 0
        ):
            raise InvalidOrderError(
                f"El plazo de retracto debe ser un número positivo de días: {self.retract_days!r}"
            )
        if not isinstance(self.legal_timezone, tzinfo):
            raise InvalidOrderError(f"La zona horaria legal no es válida: {self.legal_timezone!r}")
        if not 1 <= self.max_lines <= PLATFORM_MAX_ORDER_LINES:
            raise InvalidOrderError(
                f"El máximo de líneas debe estar entre 1 y {PLATFORM_MAX_ORDER_LINES}: "
                f"{self.max_lines}"
            )

    def require_courier(self, courier: str) -> None:
        """Exige una empresa de envío admitida, sin distinguir mayúsculas."""
        allowed = {name.casefold() for name in self.couriers}
        if allowed and courier.casefold() not in allowed:
            raise InvalidOrderError(
                f"La tienda no despacha con {courier}: use {', '.join(self.couriers)}"
            )

    def retract_deadline(self, delivered_at: datetime) -> datetime:
        """Instante (en UTC) en que termina el último día del plazo de retracto."""
        _require_aware(delivered_at)
        delivery_date = delivered_at.astimezone(self.legal_timezone).date()
        day_after_last = delivery_date + timedelta(days=self.retract_days + 1)
        midnight = datetime.combine(day_after_last, time(), tzinfo=self.legal_timezone)
        return midnight.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Shipment:
    """Datos del despacho entregados por el courier."""

    courier: str
    tracking_number: str

    def __post_init__(self) -> None:
        courier = _required_text(self.courier, "El courier del despacho no puede estar vacío")
        tracking_number = _required_text(
            self.tracking_number, "El número de seguimiento no puede estar vacío"
        )
        if has_control_characters(courier + tracking_number):
            raise InvalidOrderError("Los datos del despacho tienen caracteres de control")
        object.__setattr__(self, "courier", courier)
        object.__setattr__(self, "tracking_number", tracking_number)


class OrderStatus(StrEnum):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    AWAITING_DISPATCH = "AWAITING_DISPATCH"
    IN_DISPATCH = "IN_DISPATCH"
    DELIVERED = "DELIVERED"
    RETURNED = "RETURNED"
    CANCELLED = "CANCELLED"


class CancelReason(StrEnum):
    PAYMENT_REJECTED = "PAYMENT_REJECTED"
    PAYMENT_EXPIRED = "PAYMENT_EXPIRED"
    CUSTOMER = "CUSTOMER"
    STORE = "STORE"


class PaymentOutcome(StrEnum):
    """Qué pasó con una confirmación de pago recibida desde la pasarela.

    ACCEPTED: la orden quedó pagada. ALREADY_APPLIED: la misma confirmación llegó otra vez y
    no cambia nada. REFUND_REQUESTED: el pago no se puede aplicar (llegó tarde, la orden ya
    estaba cancelada o pagada con otro, o se cobró un monto distinto) y se pide devolverlo.
    """

    ACCEPTED = "ACCEPTED"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    REFUND_REQUESTED = "REFUND_REQUESTED"


_ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING_PAYMENT: frozenset({OrderStatus.AWAITING_DISPATCH, OrderStatus.CANCELLED}),
    OrderStatus.AWAITING_DISPATCH: frozenset({OrderStatus.IN_DISPATCH, OrderStatus.CANCELLED}),
    OrderStatus.IN_DISPATCH: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset({OrderStatus.RETURNED}),
    OrderStatus.RETURNED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

_RESERVING = frozenset({OrderStatus.PENDING_PAYMENT, OrderStatus.AWAITING_DISPATCH})
_PAID = frozenset(
    {
        OrderStatus.AWAITING_DISPATCH,
        OrderStatus.IN_DISPATCH,
        OrderStatus.DELIVERED,
        OrderStatus.RETURNED,
    }
)
_SHIPPED = frozenset({OrderStatus.IN_DISPATCH, OrderStatus.DELIVERED, OrderStatus.RETURNED})
_DELIVERED = frozenset({OrderStatus.DELIVERED, OrderStatus.RETURNED})
_MANUAL_CANCEL_REASONS = frozenset({CancelReason.CUSTOMER, CancelReason.STORE})


class Order(AggregateRoot):
    """Raíz de agregado de una orden.

    Reglas: al menos una línea, un SKU por línea y una sola moneda; solo las transiciones de
    ``_ALLOWED_TRANSITIONS``. Mientras está pendiente de pago o de despacho, la orden mantiene
    reservadas sus unidades. Toda orden pagada que se cancela o se devuelve pide el reembolso.

    El constructor reconstruye una orden existente (por ejemplo, desde la base de datos)
    sin emitir eventos y exige los datos propios de su estado; ``Order.create`` crea una orden
    nueva y registra ``OrderCreated``.
    """

    __slots__ = (
        "_cancel_reason",
        "_id",
        "_lines",
        "_pay_until",
        "_payment_ref",
        "_retract_until",
        "_shipment",
        "_status",
    )

    def __init__(
        self,
        order_id: OrderId,
        lines: Iterable[OrderLine],
        *,
        pay_until: datetime,
        status: OrderStatus = OrderStatus.PENDING_PAYMENT,
        payment_ref: str | None = None,
        shipment: Shipment | None = None,
        retract_until: datetime | None = None,
        cancel_reason: CancelReason | None = None,
    ) -> None:
        super().__init__()
        _require_aware(pay_until)
        if retract_until is not None:
            _require_aware(retract_until)
        self._id = order_id
        self._lines = self._validate_lines(tuple(lines))
        self._pay_until = pay_until
        self._status = status
        self._payment_ref = payment_ref
        self._shipment = shipment
        self._retract_until = retract_until
        self._cancel_reason = cancel_reason
        self._validate_state_data()

    @classmethod
    def create(
        cls, order_id: OrderId, lines: Iterable[OrderLine], now: datetime, policy: OrderPolicy
    ) -> "Order":
        _require_aware(now)
        order = cls(order_id, lines, pay_until=now + policy.payment_window)
        if len(order.lines) > policy.max_lines:
            raise InvalidOrderError(
                f"La orden admite hasta {policy.max_lines} líneas: tiene {len(order.lines)}"
            )
        order._record(
            OrderCreated(
                order_id=str(order_id),
                lines=order._snapshot(),
                total=str(order.total.amount),
                currency=order.currency,
                pay_until=order._pay_until,
            )
        )
        return order

    @staticmethod
    def _validate_lines(lines: tuple[OrderLine, ...]) -> tuple[OrderLine, ...]:
        if not lines:
            raise InvalidOrderError("La orden debe tener al menos una línea")
        skus = [line.sku for line in lines]
        if len(set(skus)) != len(skus):
            raise InvalidOrderError("Cada SKU puede aparecer en una sola línea de la orden")
        currencies = {line.unit_price.currency for line in lines}
        if len(currencies) > 1:
            raise InvalidOrderError(
                f"Todas las líneas deben usar la misma moneda: {sorted(currencies)}"
            )
        return lines

    def _validate_state_data(self) -> None:
        required = (
            ("la referencia de pago", self._payment_ref, _PAID),
            ("el despacho", self._shipment, _SHIPPED),
            ("el plazo de retracto", self._retract_until, _DELIVERED),
            ("el motivo de cancelación", self._cancel_reason, {OrderStatus.CANCELLED}),
        )
        missing = [
            label
            for label, value, statuses in required
            if self._status in statuses and value is None
        ]
        if missing:
            raise InvalidOrderError(
                f"La orden {self._id} en estado {self._status} requiere {', '.join(missing)}"
            )

    @property
    def id(self) -> OrderId:
        return self._id

    @property
    def lines(self) -> tuple[OrderLine, ...]:
        return self._lines

    @property
    def status(self) -> OrderStatus:
        return self._status

    @property
    def pay_until(self) -> datetime:
        return self._pay_until

    @property
    def payment_ref(self) -> str | None:
        return self._payment_ref

    @property
    def shipment(self) -> Shipment | None:
        return self._shipment

    @property
    def retract_until(self) -> datetime | None:
        return self._retract_until

    @property
    def cancel_reason(self) -> CancelReason | None:
        return self._cancel_reason

    @property
    def currency(self) -> str:
        return self._lines[0].unit_price.currency

    @property
    def total(self) -> Money:
        total = Money.zero(self.currency)
        for line in self._lines:
            total = total + line.subtotal
        return total

    @property
    def holds_stock(self) -> bool:
        """Pendiente de pago o de despacho, la orden mantiene reservadas sus unidades."""
        return self._status in _RESERVING

    def payment_expired(self, now: datetime) -> bool:
        _require_aware(now)
        return now >= self._pay_until

    def require_payable(self, now: datetime) -> None:
        """Exige que la orden espere su pago y siga dentro del plazo, antes de iniciar uno."""
        self._require_status(OrderStatus.PENDING_PAYMENT, "iniciar su pago")
        if self.payment_expired(now):
            raise InvalidOrderTransitionError(
                f"El plazo de pago de la orden {self._id} terminó el {self._pay_until.isoformat()}"
            )

    def confirm_payment(self, payment_ref: str, charged: Money, now: datetime) -> PaymentOutcome:
        """Aplica un pago aprobado por la pasarela, que cobró ``charged``.

        Solo se acepta mientras la orden está pendiente de pago, dentro de su plazo y si lo
        cobrado es exactamente su total. Si no, el estado no cambia y se pide devolver lo
        cobrado, con el motivo de por qué no se aplicó:

        - ``DUPLICATE_PAYMENT``: la orden ya tenía otro pago.
        - ``ORDER_CANCELLED``: la orden ya estaba cancelada por el cliente, la tienda o un pago
          rechazado, a cualquier hora: el pago no se iba a aplicar aunque llegara a tiempo.
        - ``LATE_PAYMENT``: la orden se venció (``PAYMENT_EXPIRED``), o sigue pendiente y el pago
          llegó con el plazo vencido (``now >= pay_until``).
        - ``AMOUNT_MISMATCH``: la orden esperaba el pago, pero se cobró otro monto u otra moneda.
          Sigue pendiente: se puede volver a pagar dentro del plazo.

        Una orden pendiente con el plazo vencido debe vencerse antes (``services.expire_order``),
        como hace la capa de aplicación, para que el reembolso quede después de la cancelación y
        la reserva no siga tomada. Repetir la confirmación del pago ya aplicado no hace nada;
        descartar reintentos de un pago devuelto le corresponde a la capa de aplicación.
        """
        _require_aware(now)
        ref = _required_text(payment_ref, "La referencia de pago no puede estar vacía")
        if ref == self._payment_ref:
            return PaymentOutcome.ALREADY_APPLIED
        awaiting = self._status is OrderStatus.PENDING_PAYMENT and not self.payment_expired(now)
        if awaiting and charged == self.total:
            self._transition_to(OrderStatus.AWAITING_DISPATCH)
            self._payment_ref = ref
            self._record(
                OrderPaid(
                    order_id=str(self._id),
                    payment_ref=ref,
                    total=str(self.total.amount),
                    currency=self.currency,
                )
            )
            return PaymentOutcome.ACCEPTED
        if awaiting:
            reason = "AMOUNT_MISMATCH"
        elif self._payment_ref is not None:
            reason = "DUPLICATE_PAYMENT"
        elif self._status is OrderStatus.CANCELLED and (
            self._cancel_reason is not CancelReason.PAYMENT_EXPIRED
        ):
            reason = "ORDER_CANCELLED"
        else:
            reason = "LATE_PAYMENT"
        self._request_refund(ref, charged, reason)
        return PaymentOutcome.REFUND_REQUESTED

    def reject_payment(self) -> None:
        self._require_status(OrderStatus.PENDING_PAYMENT, "rechazar su pago")
        self._cancel(CancelReason.PAYMENT_REJECTED)

    def expire(self, now: datetime) -> None:
        """Cancela por falta de pago; solo procede una vez vencido ``pay_until``."""
        self._require_status(OrderStatus.PENDING_PAYMENT, "vencer su plazo de pago")
        if not self.payment_expired(now):
            raise InvalidOrderTransitionError(
                f"La orden {self._id} tiene plazo de pago hasta {self._pay_until.isoformat()}"
            )
        self._cancel(CancelReason.PAYMENT_EXPIRED)

    def cancel(self, reason: CancelReason) -> None:
        """Cancelación pedida por el cliente o por la tienda."""
        if not isinstance(reason, CancelReason) or reason not in _MANUAL_CANCEL_REASONS:
            raise InvalidOrderError(f"Motivo de cancelación no permitido: {reason}")
        self._cancel(reason)

    def dispatch(self, shipment: Shipment, policy: OrderPolicy) -> None:
        if not isinstance(shipment, Shipment):
            raise InvalidOrderError(f"El despacho debe ser un Shipment: {shipment!r}")
        policy.require_courier(shipment.courier)
        self._transition_to(OrderStatus.IN_DISPATCH)
        self._shipment = shipment
        self._record(
            OrderDispatched(
                order_id=str(self._id),
                courier=shipment.courier,
                tracking_number=shipment.tracking_number,
            )
        )

    def deliver(self, now: datetime, policy: OrderPolicy) -> None:
        _require_aware(now)
        self._transition_to(OrderStatus.DELIVERED)
        self._retract_until = policy.retract_deadline(now)
        self._record(
            OrderDelivered(
                order_id=str(self._id), delivered_at=now, retract_until=self._retract_until
            )
        )

    def retract(self, now: datetime) -> None:
        """Devolución por derecho a retracto, aceptada mientras ``now < retract_until``."""
        _require_aware(now)
        self._require_status(OrderStatus.DELIVERED, "aceptar un retracto")
        assert self._retract_until is not None  # exigido al reconstruir una orden entregada
        assert self._payment_ref is not None  # exigido al reconstruir una orden pagada
        if now >= self._retract_until:
            raise RetractPeriodExpiredError(
                f"El plazo de retracto de la orden {self._id} terminó el "
                f"{self._retract_until.isoformat()}"
            )
        self._transition_to(OrderStatus.RETURNED)
        self._record(
            OrderReturned(order_id=str(self._id), returned=self._snapshot(), currency=self.currency)
        )
        self._request_refund(self._payment_ref, self.total, "RETRACT")

    def _cancel(self, reason: CancelReason) -> None:
        self._transition_to(OrderStatus.CANCELLED)
        self._cancel_reason = reason
        self._record(
            OrderCancelled(
                order_id=str(self._id),
                reason=reason.value,
                released=self._snapshot(),
                currency=self.currency,
            )
        )
        if self._payment_ref is not None:
            self._request_refund(self._payment_ref, self.total, f"CANCELLED_{reason.value}")

    def _request_refund(self, payment_ref: str, amount: Money, reason: str) -> None:
        self._record(
            RefundRequested(
                order_id=str(self._id),
                payment_ref=payment_ref,
                amount=str(amount.amount),
                currency=amount.currency,
                reason=reason,
            )
        )

    def _snapshot(self) -> tuple[OrderLineSnapshot, ...]:
        return tuple(
            OrderLineSnapshot(
                sku=line.sku.value,
                quantity=line.quantity.value,
                unit_price=str(line.unit_price.amount),
            )
            for line in self._lines
        )

    def _require_status(self, expected: OrderStatus, action: str) -> None:
        if self._status is not expected:
            raise InvalidOrderTransitionError(
                f"La orden {self._id} está {self._status}: no se puede {action}"
            )

    def _transition_to(self, target: OrderStatus) -> None:
        if target not in _ALLOWED_TRANSITIONS[self._status]:
            raise InvalidOrderTransitionError(
                f"La orden {self._id} no puede pasar de {self._status} a {target}"
            )
        self._status = target

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Order):
            return NotImplemented
        return self._id == other._id

    def __hash__(self) -> int:
        return hash(self._id)

    def __repr__(self) -> str:
        return f"Order(id={self._id}, status={self._status}, lines={len(self._lines)})"
