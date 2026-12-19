"""Casos de uso de las órdenes.

``create_order`` es el corazón de la prevención de sobreventa: bloquea todos los productos de
la orden en una sola consulta ``SELECT ... FOR NO KEY UPDATE`` ordenada por SKU (dos órdenes con los
mismos productos siempre los bloquean en el mismo orden, así que no se interbloquean) y, con
las filas ya bloqueadas, vuelve a validar precio y stock: el precio de cada línea es el actual
del producto, aunque el cliente haya visto otro antes. Si alguna línea no tiene stock, no se
reserva nada (todo o nada).

La creación exige una ``Idempotency-Key`` (ver ``application.idempotency``): antes de bloquear
productos se toma la clave; si ya se usó, se devuelve la misma orden con su estado actual (o se
rechaza si el cuerpo es otro) sin crear otra. La clave se guarda en la misma transacción
que la orden.

``cancel_order`` bloquea primero la orden y después sus productos (en el mismo orden por SKU):
dos cancelaciones simultáneas de la misma orden se serializan en la fila de la orden, y la
segunda ya la ve cancelada, así que el stock se libera una sola vez.

``expire_unpaid_orders`` vence en lote las órdenes cuyo plazo de pago pasó. Toma las órdenes
con ``SELECT ... FOR UPDATE SKIP LOCKED`` (varios procesos se reparten las vencidas sin tomar
la misma) y después bloquea sus productos en una sola consulta ordenada por SKU, el mismo
orden que usan la creación y la cancelación.

El ciclo de vida sigue con ``confirm_payment``, ``dispatch_order``, ``deliver_order`` y
``retract_order``; todos bloquean primero la orden y, si mueven stock, después sus productos.

El pago tiene dos pasos, como en Webpay. ``start_payment`` crea la transacción en la pasarela por
el total de la orden y la guarda antes de entregar el token. ``confirm_payment`` le pide a la
pasarela que la confirme y registra el resultado en ``payments`` por su referencia: repetir la
misma confirmación devuelve lo registrado la primera vez, sin aplicar el pago dos veces ni pedir
dos reembolsos.

Si la pasarela cobra y la tienda no alcanza a registrarlo (por ejemplo, se cae la base), la
transacción queda abierta: ``reconcile_payment`` le pregunta a la pasarela cómo terminó y
registra el cobro por el mismo camino que ``confirm_payment``.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from orders_inventory.application.idempotency import (
    IdempotencyKeyReusedError,
    request_hash,
    validated_key,
)
from orders_inventory.application.ports import (
    DuplicateAggregateError,
    GatewayPayment,
    IdempotencyRecord,
    InvalidPaymentTokenError,
    PaymentGateway,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
    PaymentTransactionStatus,
    UnconfirmedTransaction,
    UnitOfWork,
)
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain import services
from orders_inventory.domain.errors import (
    InvalidOrderError,
    OrderNotFoundError,
    PaymentConflictError,
)
from orders_inventory.domain.order import (
    CancelReason,
    Order,
    OrderId,
    OrderPolicy,
    OrderStatus,
    PaymentOutcome,
    Shipment,
)
from orders_inventory.domain.product import Product
from orders_inventory.domain.services import place_order
from orders_inventory.domain.value_objects import Quantity, Sku, has_control_characters

Clock = Callable[[], datetime]

DEFAULT_EXPIRATION_BATCH_SIZE = 100

ORDER_CREATED = 201
"""Estado HTTP con que la API (2.7) responde una creación; se guarda con la clave para
repetir exactamente la misma respuesta."""


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderItem:
    sku: str
    quantity: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateOrder:
    """Lo que pide el cliente: SKU y cantidad de cada línea; los precios los pone la tienda.

    ``idempotency_key`` es obligatoria y no forma parte del cuerpo que se compara.
    """

    idempotency_key: str
    items: Sequence[OrderItem]

    def body(self) -> dict[str, Any]:
        return {"items": [{"sku": item.sku, "quantity": item.quantity} for item in self.items]}


@dataclass(frozen=True, slots=True)
class OrderLineView:
    sku: str
    quantity: int
    unit_price: str
    subtotal: str


@dataclass(frozen=True, slots=True)
class OrderView:
    """Una orden lista para responder: estado, líneas con su precio congelado y plazos.

    Los datos del ciclo de vida (pago, despacho, plazo de retracto y motivo de cancelación)
    son opcionales: las respuestas guardadas con una ``Idempotency-Key`` antes de que
    existieran se siguen leyendo sin ellos.

    ``replayed`` marca la respuesta a una ``Idempotency-Key`` repetida (la API lo indica con el
    encabezado ``Idempotent-Replayed``).
    """

    order_id: str
    status: str
    lines: tuple[OrderLineView, ...]
    total: str
    currency: str
    pay_until: datetime
    payment_ref: str | None = None
    courier: str | None = None
    tracking_number: str | None = None
    retract_until: datetime | None = None
    cancel_reason: str | None = None
    replayed: bool = field(default=False, compare=False)

    @classmethod
    def of(cls, order: Order) -> "OrderView":
        return cls(
            order_id=str(order.id),
            status=order.status.value,
            lines=tuple(
                OrderLineView(
                    sku=line.sku.value,
                    quantity=line.quantity.value,
                    unit_price=str(line.unit_price.amount),
                    subtotal=str(line.subtotal.amount),
                )
                for line in order.lines
            ),
            total=str(order.total.amount),
            currency=order.currency,
            pay_until=order.pay_until,
            payment_ref=order.payment_ref,
            courier=None if order.shipment is None else order.shipment.courier,
            tracking_number=None if order.shipment is None else order.shipment.tracking_number,
            retract_until=order.retract_until,
            cancel_reason=None if order.cancel_reason is None else order.cancel_reason.value,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "status": self.status,
            "lines": [
                {
                    "sku": line.sku,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "subtotal": line.subtotal,
                }
                for line in self.lines
            ],
            "total": self.total,
            "currency": self.currency,
            "pay_until": self.pay_until.isoformat(),
            "payment_ref": self.payment_ref,
            "courier": self.courier,
            "tracking_number": self.tracking_number,
            "retract_until": None if self.retract_until is None else self.retract_until.isoformat(),
            "cancel_reason": self.cancel_reason,
        }

    @classmethod
    def from_json(cls, body: Mapping[str, Any]) -> "OrderView":
        return cls(
            order_id=body["order_id"],
            status=body["status"],
            lines=tuple(OrderLineView(**line) for line in body["lines"]),
            total=body["total"],
            currency=body["currency"],
            pay_until=datetime.fromisoformat(body["pay_until"]),
            payment_ref=body.get("payment_ref"),
            courier=body.get("courier"),
            tracking_number=body.get("tracking_number"),
            retract_until=_optional_moment(body.get("retract_until")),
            cancel_reason=body.get("cancel_reason"),
        )


def _optional_moment(raw: str | None) -> datetime | None:
    return None if raw is None else datetime.fromisoformat(raw)


def replay(uow: UnitOfWork, stored: IdempotencyRecord, body_hash: str) -> OrderView:
    """La orden creada con la clave, como está ahora; con otro cuerpo, error de clave reusada.

    No crea otra orden ni toca el stock. Responde con el estado actual (pagada, cancelada…) para
    que el cliente no muestre una orden pendiente que ya no lo está. La clave se guarda en la misma
    transacción que su orden (``order_id`` con clave foránea), así que la orden siempre existe;
    si no, ``OrderNotFoundError`` antes que una cuenta regresiva desde datos viejos.
    """
    if stored.request_hash != body_hash:
        raise IdempotencyKeyReusedError(
            f"La clave de idempotencia {stored.key} ya se usó con otro cuerpo"
        )
    order = None if stored.order_id is None else uow.orders.get(OrderId.parse(stored.order_id))
    if order is None:
        raise OrderNotFoundError(f"La clave de idempotencia {stored.key} no tiene una orden")
    return replace(OrderView.of(order), replayed=True)


@logged_use_case("create_order")
def create_order(
    uow: UnitOfWork, command: CreateOrder, policy: OrderPolicy, clock: Clock = utc_now
) -> OrderView:
    """Crea la orden en PENDING_PAYMENT con su stock reservado hasta ``now + payment_window``.

    ``policy`` es la del tenant que vende (``TenantPolicies.order_policy``). Con una clave ya
    usada devuelve la misma orden con su estado actual, sin bloquear productos ni crear otra.
    """
    key = validated_key(command.idempotency_key)
    items = [(Sku(item.sku), Quantity(item.quantity)) for item in command.items]
    body_hash = request_hash(command.body())  # con los datos ya validados
    with uow:
        stored = uow.idempotency_keys.claim(key)
        if stored is not None:
            return replay(uow, stored, body_hash)
        products = uow.products.get_many_for_update(sku for sku, _ in items)
        order = place_order(OrderId.new(), items, products, clock(), policy)
        view = OrderView.of(order)
        uow.orders.add(order)
        uow.idempotency_keys.add(
            IdempotencyRecord(key, body_hash, ORDER_CREATED, view.to_json(), view.order_id)
        )
        try:
            uow.commit()
        except DuplicateAggregateError:
            # Respaldo de la clave primaria: otra petición guardó la clave primero.
            stored = uow.idempotency_keys.claim(key)
            if stored is None:
                raise
            return replay(uow, stored, body_hash)
    return view


def _locked_order(uow: UnitOfWork, order_id: OrderId) -> Order:
    order = uow.orders.get_for_update(order_id)
    if order is None:
        raise OrderNotFoundError(f"No existe la orden {order_id}")
    return order


def _locked_products(uow: UnitOfWork, order: Order) -> dict[Sku, Product]:
    return uow.products.get_many_for_update(line.sku for line in order.lines)


MANUAL_CANCEL_REASONS = (CancelReason.CUSTOMER, CancelReason.STORE)


@dataclass(frozen=True, slots=True, kw_only=True)
class CancelOrder:
    """Cancelación pedida por el cliente (``CUSTOMER``) o por la tienda (``STORE``)."""

    order_id: str
    reason: str


def _manual_reason(raw: str) -> CancelReason:
    if raw not in {reason.value for reason in MANUAL_CANCEL_REASONS}:
        allowed = ", ".join(reason.value for reason in MANUAL_CANCEL_REASONS)
        raise InvalidOrderError(f"Motivo de cancelación no permitido: {raw!r} (use {allowed})")
    return CancelReason(raw)


@logged_use_case("cancel_order")
def cancel_order(uow: UnitOfWork, command: CancelOrder) -> OrderView:
    """Cancela la orden desde PENDING_PAYMENT o AWAITING_DISPATCH y libera su reserva.

    Registra ``OrderCancelled`` y, si la orden estaba pagada, ``RefundRequested``. En otro
    estado (también si ya estaba cancelada) lanza ``InvalidOrderTransitionError`` sin cambios.
    """
    order_id = OrderId.parse(command.order_id)
    reason = _manual_reason(command.reason)
    with uow:
        order = _locked_order(uow, order_id)
        products = _locked_products(uow, order)
        services.cancel_order(order, products, reason)
        uow.commit()
    return OrderView.of(order)


@logged_use_case("expire_unpaid_orders")
def expire_unpaid_orders(
    uow: UnitOfWork, batch_size: int = DEFAULT_EXPIRATION_BATCH_SIZE, clock: Clock = utc_now
) -> tuple[str, ...]:
    """Vence hasta ``batch_size`` órdenes impagas y devuelve sus ids, en una transacción.

    Cada una pasa a CANCELLED con motivo PAYMENT_EXPIRED, libera su reserva y registra
    ``OrderCancelled``. Un pago que llegue después ya no la revive: el dominio lo deja como
    ``RefundRequested(LATE_PAYMENT)``. Si el pago llega antes que el job, ``confirm_payment``
    vence la orden del mismo modo.
    """
    now = clock()
    with uow:
        orders = uow.orders.lock_expired_unpaid(now, batch_size)
        if not orders:
            return ()
        skus = (line.sku for order in orders for line in order.lines)
        products = uow.products.get_many_for_update(skus)
        for order in orders:
            services.expire_order(order, products, now)
        uow.commit()
    return tuple(str(order.id) for order in orders)


@logged_use_case("get_order")
def get_order(uow: UnitOfWork, order_id: str) -> OrderView:
    """La orden con su estado actual; ``OrderNotFoundError`` si no existe."""
    parsed = OrderId.parse(order_id)
    with uow:
        order = uow.orders.get(parsed)
    if order is None:
        raise OrderNotFoundError(f"No existe la orden {parsed}")
    return OrderView.of(order)


@dataclass(frozen=True, slots=True)
class PaymentTransactionView:
    """La transacción creada: el cliente va a ``url`` con ``token`` y paga ``amount``."""

    token: str
    url: str
    amount: str
    currency: str
    expires_at: datetime


@logged_use_case("start_payment")
def start_payment(
    uow: UnitOfWork, gateway: PaymentGateway, order_id: str, clock: Clock = utc_now
) -> PaymentTransactionView:
    """Crea en la pasarela una transacción por el total de la orden. No cobra ni cambia la orden.

    Una orden que no espera pago, o cuyo plazo venció, lanza ``InvalidOrderTransitionError`` sin
    llamar a la pasarela. La transacción se guarda antes de devolver el token: si no se puede
    guardar, el cliente nunca lo recibe y no hay nada que cobrar.
    """
    parsed = OrderId.parse(order_id)
    now = clock()
    with uow:
        order = uow.orders.get(parsed)
        if order is None:
            raise OrderNotFoundError(f"No existe la orden {parsed}")
        order.require_payable(now)
    total = order.total
    created = gateway.create(str(parsed), total)
    with uow:
        uow.payment_transactions.add(
            PaymentTransaction(created.token, str(parsed), total.amount, total.currency, now)
        )
        uow.commit()
    return PaymentTransactionView(
        token=created.token,
        url=created.url,
        amount=str(total.amount),
        currency=total.currency,
        expires_at=created.expires_at,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmPayment:
    """El cliente volvió de la pasarela con el token de su transacción."""

    order_id: str
    token: str


@dataclass(frozen=True, slots=True)
class PaymentView:
    """Qué se hizo con la confirmación y cómo quedó la orden."""

    result: str
    payment_ref: str
    order: OrderView


_RESULT_OF_OUTCOME = {
    PaymentOutcome.ACCEPTED: PaymentResult.ACCEPTED,
    PaymentOutcome.ALREADY_APPLIED: PaymentResult.ACCEPTED,
    PaymentOutcome.REFUND_REQUESTED: PaymentResult.REFUND_REQUESTED,
}


def _apply_payment(
    uow: UnitOfWork, order: Order, payment: GatewayPayment, now: datetime
) -> PaymentResult:
    if payment.approved:
        if order.status is OrderStatus.PENDING_PAYMENT and order.payment_expired(now):
            # Igual que un rechazo tardío: la orden se vence (como haría el job) y libera su
            # reserva; después el dominio pide el reembolso del pago (LATE_PAYMENT).
            services.expire_order(order, _locked_products(uow, order), now)
        # ALREADY_APPLIED solo ocurre si la orden quedó pagada con esta referencia sin que se
        # registrara (por ejemplo, datos cargados a mano): se registra como aceptado.
        return _RESULT_OF_OUTCOME[order.confirm_payment(payment.payment_ref, payment.charged, now)]
    if order.status is OrderStatus.PENDING_PAYMENT:
        # Un rechazo cancela la orden (regla del dominio): otro intento requiere otra orden.
        # Si el plazo de pago ya pasó, la cancelación es por vencimiento, como haría el job.
        products = _locked_products(uow, order)
        if order.payment_expired(now):
            services.expire_order(order, products, now)
        else:
            services.reject_payment(order, products)
    # Un rechazo sobre una orden que ya no espera pago no mueve dinero: solo se registra.
    return PaymentResult.REJECTED


def _register_payment(
    uow: UnitOfWork, order_id: OrderId, token: str, payment: GatewayPayment, clock: Clock
) -> PaymentView:
    """Aplica a la orden un resultado de la pasarela y lo registra, una vez por referencia."""
    with uow:
        stored = uow.payments.claim(payment.payment_ref)
        order = _locked_order(uow, order_id)
        if stored is not None:
            return _replay_payment(stored, order)
        if payment.order_id != str(order_id):
            raise PaymentConflictError(
                f"El pago {payment.payment_ref} corresponde a la orden {payment.order_id}, "
                f"no a {order_id}"
            )
        now = clock()
        result = _apply_payment(uow, order, payment, now)
        uow.payments.add(
            PaymentRecord(
                payment_ref=payment.payment_ref,
                order_id=str(order_id),
                amount=payment.charged.amount,
                currency=payment.charged.currency,
                result=result,
                received_at=now,
            )
        )
        uow.payment_transactions.close(token, PaymentTransactionStatus.REGISTERED)
        try:
            uow.commit()
        except DuplicateAggregateError:
            # Respaldo de la restricción única: otra confirmación registró la referencia primero.
            stored = uow.payments.claim(payment.payment_ref)
            if stored is None:
                raise
            return _replay_payment(stored, _locked_order(uow, order_id))
    return PaymentView(result.value, payment.payment_ref, OrderView.of(order))


@logged_use_case("confirm_payment")
def confirm_payment(
    uow: UnitOfWork, gateway: PaymentGateway, command: ConfirmPayment, clock: Clock = utc_now
) -> PaymentView:
    """Confirma la transacción en la pasarela y aplica su resultado a la orden, una sola vez.

    Aprobado, a tiempo y por el total: la orden pasa a AWAITING_DISPATCH (``OrderPaid``). Aprobado
    por otro monto: la orden sigue pendiente y se registra ``RefundRequested(AMOUNT_MISMATCH)``
    por lo cobrado. Aprobado pero tarde sobre una orden pendiente: la orden se vence (CANCELLED,
    PAYMENT_EXPIRED), libera su reserva y se registra ``RefundRequested(LATE_PAYMENT)``. Aprobado
    sobre una orden ya cancelada o pagada con otra referencia: la orden no cambia y se registra
    ``RefundRequested`` (motivos en ``Order.confirm_payment``). Rechazado: la orden se cancela y
    libera su reserva. La misma transacción otra vez devuelve el resultado registrado sin cambiar
    nada. El instante del pago se toma con la orden ya bloqueada.

    Un token que la tienda no creó (``InvalidPaymentTokenError``) o que creó para otra orden
    (``PaymentConflictError``) se rechaza antes de llamar a la pasarela: no se cobra nada.
    """
    order_id = OrderId.parse(command.order_id)
    with uow:
        if uow.orders.get(order_id) is None:
            raise OrderNotFoundError(f"No existe la orden {order_id}")
        transaction = _known_transaction(uow, command.token)
    if transaction.order_id != str(order_id):
        raise PaymentConflictError("La transacción de pago se creó para otra orden")
    payment = gateway.commit(command.token)
    return _register_payment(uow, order_id, command.token, payment, clock)


def _known_transaction(uow: UnitOfWork, token: str) -> PaymentTransaction:
    # Un token con NUL o Unicode inválido no puede existir, y la base ni siquiera lo acepta.
    transaction = None if has_control_characters(token) else uow.payment_transactions.get(token)
    if transaction is None:
        raise InvalidPaymentTokenError("El token no corresponde a ninguna transacción de pago")
    return transaction


def open_payment_transactions(uow: UnitOfWork) -> Sequence[str]:
    """Los tokens de las transacciones cuyo resultado la tienda todavía no conoce."""
    with uow:
        return uow.payment_transactions.open_tokens()


@logged_use_case("reconcile_payment")
def reconcile_payment(
    uow: UnitOfWork, gateway: PaymentGateway, token: str, clock: Clock = utc_now
) -> PaymentView | None:
    """Pregunta a la pasarela cómo terminó una transacción abierta y lo registra.

    Si ya se confirmó, aplica el resultado igual que ``confirm_payment`` (el pago cuenta desde
    que la tienda lo registra: si el plazo ya venció, se devuelve). Si venció sin cobrarse, la
    cierra como ABANDONED. Si aún puede confirmarse, no cambia nada. Devuelve el pago registrado
    o ``None``. Nunca confirma ella misma: no cobra nada que el cliente no haya terminado.
    """
    with uow:
        transaction = _known_transaction(uow, token)
    state = gateway.status(token)
    if state is UnconfirmedTransaction.PENDING:
        return None
    if state is UnconfirmedTransaction.EXPIRED:
        with uow:
            uow.payment_transactions.close(token, PaymentTransactionStatus.ABANDONED)
            uow.commit()
        return None
    return _register_payment(uow, OrderId.parse(transaction.order_id), token, state, clock)


def _replay_payment(stored: PaymentRecord, order: Order) -> PaymentView:
    if stored.order_id != str(order.id):
        raise PaymentConflictError(
            f"El pago {stored.payment_ref} ya está registrado para otra orden"
        )
    return PaymentView(stored.result.value, stored.payment_ref, OrderView.of(order))


@dataclass(frozen=True, slots=True, kw_only=True)
class DispatchOrder:
    order_id: str
    courier: str
    tracking_number: str


@logged_use_case("dispatch_order")
def dispatch_order(uow: UnitOfWork, command: DispatchOrder, policy: OrderPolicy) -> OrderView:
    """Entrega la orden pagada al courier: pasa a IN_DISPATCH y consume su reserva.

    El courier debe ser uno de los que admite ``policy``.
    """
    order_id = OrderId.parse(command.order_id)
    shipment = Shipment(courier=command.courier, tracking_number=command.tracking_number)
    with uow:
        order = _locked_order(uow, order_id)
        services.dispatch_order(order, _locked_products(uow, order), shipment, policy)
        uow.commit()
    return OrderView.of(order)


@logged_use_case("deliver_order")
def deliver_order(
    uow: UnitOfWork, order_id: str, policy: OrderPolicy, clock: Clock = utc_now
) -> OrderView:
    """Marca la orden entregada y fija su plazo de retracto según ``policy``."""
    parsed = OrderId.parse(order_id)
    with uow:
        order = _locked_order(uow, parsed)
        order.deliver(clock(), policy)
        uow.commit()
    return OrderView.of(order)


@logged_use_case("retract_order")
def retract_order(uow: UnitOfWork, order_id: str, clock: Clock = utc_now) -> OrderView:
    """Acepta el retracto dentro del plazo: reingresa las unidades y pide el reembolso.

    Fuera de plazo, ``RetractPeriodExpiredError`` sin cambios.
    """
    parsed = OrderId.parse(order_id)
    with uow:
        order = _locked_order(uow, parsed)
        services.retract_order(order, _locked_products(uow, order), clock())
        uow.commit()
    return OrderView.of(order)
