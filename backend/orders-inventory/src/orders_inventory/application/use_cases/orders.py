"""Casos de uso de las órdenes.

``create_order`` es el corazón de la prevención de sobreventa: bloquea todos los productos de
la orden en una sola consulta ``SELECT ... FOR NO KEY UPDATE`` ordenada por SKU (dos órdenes con los
mismos productos siempre los bloquean en el mismo orden, así que no se interbloquean) y, con
las filas ya bloqueadas, vuelve a validar precio y stock: el precio de cada línea es el actual
del producto, aunque el cliente haya visto otro antes. Si alguna línea no tiene stock, no se
reserva nada (todo o nada).

La creación exige una ``Idempotency-Key`` (ver ``application.idempotency``): antes de bloquear
productos se toma la clave; si ya se usó, se devuelve la misma orden con su estado actual (o se
rechaza si el cuerpo es otro) sin crear otra. Si otra petición con la misma clave sigue en curso,
se rechaza sin esperarla. La clave se guarda en la misma transacción que la orden.

``cancel_order`` bloquea primero la orden y después sus productos (en el mismo orden por SKU):
dos cancelaciones simultáneas de la misma orden se serializan en la fila de la orden, y la
segunda ya la ve cancelada, así que el stock se libera una sola vez.

``expire_unpaid_orders`` vence en lote las órdenes cuyo plazo de pago pasó. Toma las órdenes
con ``SELECT ... FOR UPDATE SKIP LOCKED`` (varios procesos se reparten las vencidas sin tomar
la misma) y después bloquea sus productos en una sola consulta ordenada por SKU, el mismo
orden que usan la creación y la cancelación.

El ciclo de vida sigue con ``confirm_payment``, ``dispatch_order``, ``deliver_order``,
``fail_delivery``, ``retract_order`` y ``receive_return``; todos bloquean primero la orden y, si
mueven stock, después sus productos.

El pago tiene dos pasos, como en Webpay. ``start_payment`` crea la transacción en la pasarela por
el total de la orden y la guarda antes de entregar el token. ``confirm_payment`` cobra, en tres
transacciones cortas para no mantener la orden bloqueada mientras responde la pasarela:

1. toma el pago: con la orden bloqueada comprueba que se pueda pagar y la deja con ese pago en
   curso. Si no se puede (cancelada, vencida, pagada u otro pago en curso), no se cobra;
2. le pide a la pasarela que cobre;
3. registra el resultado. Mientras tanto la orden no vence, no se cancela y no admite otro pago,
   así que un cobro siempre encuentra a la orden esperándolo.

Si la tienda se cae entre el paso 1 y el 3, la orden queda con su pago en curso y
``reconcile_payment`` repite los pasos 2 y 3. Repetirlos es seguro: la pasarela no cobra dos veces
el mismo token y el pago se registra una sola vez por su referencia.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from orders_inventory.application.idempotency import (
    request_hash,
    run_once,
    validated_key,
)
from orders_inventory.application.ports import (
    IdempotencyRecord,
    InvalidPaymentTokenError,
    PaymentGateway,
    PaymentNotCompletedError,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
    UnitOfWork,
)
from orders_inventory.application.use_case_logging import logged_use_case
from orders_inventory.domain import services
from orders_inventory.domain.errors import (
    InvalidOrderError,
    OrderNotFoundError,
    PaymentConflictError,
    PaymentMismatchError,
)
from orders_inventory.domain.order import (
    CancelReason,
    DeliveryFailureReason,
    Order,
    OrderId,
    OrderPolicy,
    OrderStatus,
    Shipment,
)
from orders_inventory.domain.product import Product
from orders_inventory.domain.services import place_order
from orders_inventory.domain.value_objects import Quantity, Sku, has_control_characters

Clock = Callable[[], datetime]

DEFAULT_EXPIRATION_BATCH_SIZE = 100
DEFAULT_PAGE_SIZE = 20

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

    Los datos del ciclo de vida (pago, despacho, plazo de retracto y motivos de cancelación o de
    entrega fallida) son ``None`` hasta que la orden llega al estado que los define.

    ``replayed`` marca la respuesta a una ``Idempotency-Key`` repetida (la API lo indica con el
    encabezado ``Idempotent-Replayed``).
    """

    order_id: str
    status: str
    lines: tuple[OrderLineView, ...]
    total: str
    currency: str
    created_at: datetime
    pay_until: datetime
    payment_ref: str | None = None
    courier: str | None = None
    tracking_number: str | None = None
    retract_until: datetime | None = None
    cancel_reason: str | None = None
    delivery_failure_reason: str | None = None
    payment_in_progress: bool = False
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
            created_at=order.created_at,
            pay_until=order.pay_until,
            payment_ref=order.payment_ref,
            courier=None if order.shipment is None else order.shipment.courier,
            tracking_number=None if order.shipment is None else order.shipment.tracking_number,
            retract_until=order.retract_until,
            cancel_reason=None if order.cancel_reason is None else order.cancel_reason.value,
            delivery_failure_reason=(
                None
                if order.delivery_failure_reason is None
                else order.delivery_failure_reason.value
            ),
            payment_in_progress=order.payment_token is not None,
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
            "created_at": self.created_at.isoformat(),
            "pay_until": self.pay_until.isoformat(),
            "payment_ref": self.payment_ref,
            "courier": self.courier,
            "tracking_number": self.tracking_number,
            "retract_until": None if self.retract_until is None else self.retract_until.isoformat(),
            "cancel_reason": self.cancel_reason,
            "delivery_failure_reason": self.delivery_failure_reason,
        }


def replayed_order(uow: UnitOfWork, stored: IdempotencyRecord) -> OrderView:
    """La orden creada con la clave, como está ahora.

    No crea otra orden ni toca el stock. Responde con el estado actual (pagada, cancelada…) para
    que el cliente no muestre una orden pendiente que ya no lo está. La clave se guarda en la misma
    transacción que su orden (``order_id`` con clave foránea), así que la orden siempre existe;
    si no, ``OrderNotFoundError`` antes que una cuenta regresiva desde datos viejos.
    """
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

    def place() -> tuple[OrderView, IdempotencyRecord]:
        products = uow.products.get_many_for_update(sku for sku, _ in items)
        order = place_order(OrderId.new(), items, products, clock(), policy)
        uow.orders.add(order)
        view = OrderView.of(order)
        return view, IdempotencyRecord(key, body_hash, ORDER_CREATED, view.to_json(), view.order_id)

    return run_once(uow, key, body_hash, place, lambda stored: replayed_order(uow, stored))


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

    Registra un ``StockReleased`` por producto, ``OrderCancelled`` y, si la orden estaba pagada,
    ``RefundRequested``. En otro estado (también si ya estaba cancelada) lanza
    ``InvalidOrderTransitionError`` sin cambios, y con un pago en curso,
    ``PaymentInProgressError``.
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

    Cada una pasa a CANCELLED con motivo PAYMENT_EXPIRED, libera su reserva y registra un
    ``StockReleased`` por producto y ``OrderCancelled``. Una orden con un pago en curso no vence:
    queda pagada o cancelada por su resultado, o vence en una pasada posterior si el pago terminó
    sin cobrarse.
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


@dataclass(frozen=True, slots=True, kw_only=True)
class ListOrders:
    """Una página del listado; ``after`` es el id de la última orden de la página anterior."""

    statuses: Collection[OrderStatus] = ()
    after: str | None = None
    limit: int = DEFAULT_PAGE_SIZE


@dataclass(frozen=True, slots=True)
class OrderPage:
    """``next_after`` es el ``after`` de la página siguiente; ``None`` si no hay más órdenes."""

    orders: tuple[OrderView, ...]
    next_after: str | None


@logged_use_case("list_orders")
def list_orders(uow: UnitOfWork, query: ListOrders) -> OrderPage:
    """Las órdenes de la más nueva a la más antigua, en alguno de los estados o en todos.

    Las que se crean entre una página y la siguiente no repiten ni saltan ninguna de las que ya
    estaban; las nuevas se ven al volver a la primera. ``after`` sirve aunque esa orden ya no esté
    en los estados pedidos; si no existe, ``InvalidOrderError``.
    """
    after_id = None if query.after is None else OrderId.parse(query.after)
    with uow:
        after = None if after_id is None else uow.orders.get(after_id)
        if after_id is not None and after is None:
            raise InvalidOrderError(f"No se puede seguir desde la orden {after_id}: no existe")
        # Una de más dice si hay otra página, sin contar todas las órdenes.
        found = uow.orders.newest_first(query.statuses, after, query.limit + 1)
    page = tuple(OrderView.of(order) for order in found[: query.limit])
    return OrderPage(page, page[-1].order_id if len(found) > query.limit else None)


@dataclass(frozen=True, slots=True)
class PaymentTransactionView:
    """La transacción creada: el cliente va a ``url`` con ``token`` y paga ``amount``.

    ``expires_at`` es hasta cuándo se puede confirmar: lo que venza antes entre la transacción en
    la pasarela y el plazo de la orden.
    """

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
    llamar a la pasarela; con otro pago en curso, ``PaymentInProgressError``. La transacción se
    guarda antes de devolver el token: si no se puede guardar, el cliente nunca lo recibe y no hay
    nada que cobrar.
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
        expires_at=min(created.expires_at, order.pay_until),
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


@logged_use_case("confirm_payment")
def confirm_payment(
    uow: UnitOfWork, gateway: PaymentGateway, command: ConfirmPayment, clock: Clock = utc_now
) -> PaymentView:
    """Cobra la transacción que el cliente respondió y aplica el resultado a la orden.

    Aprobada: la orden pasa a AWAITING_DISPATCH (``OrderPaid``). Rechazada: se cancela y libera
    su reserva. La misma transacción otra vez devuelve el resultado registrado sin cambiar nada.

    No se cobra, y la orden no cambia, si la tienda no creó el token
    (``InvalidPaymentTokenError``) o lo creó para otra orden (``PaymentConflictError``), si la
    orden no espera pago o su plazo venció (``InvalidOrderTransitionError``), si tiene otro pago
    en curso (``PaymentInProgressError``) o si el cliente no respondió a tiempo en la pasarela
    (``PaymentNotCompletedError``). El instante se toma con la orden ya bloqueada.

    Si la pasarela informa un pago de otra orden o por otro monto, falló ella: no se registra y
    la orden sigue con el pago en curso, para que nadie cobre otra vez (``PaymentMismatchError``).
    """
    order_id = OrderId.parse(command.order_id)
    with uow:
        order = _locked_order(uow, order_id)
        transaction = _known_transaction(uow, command.token)
        if transaction.order_id != str(order_id):
            raise PaymentConflictError("La transacción de pago se creó para otra orden")
        if transaction.payment_ref is not None:
            stored = uow.payments.claim(transaction.payment_ref)
            assert stored is not None  # se anotan juntos, en la misma transacción
            return _replay_payment(stored, order)
        order.begin_payment(command.token, clock())
        uow.commit()
    return _charge(uow, gateway, transaction, clock)


def _known_transaction(uow: UnitOfWork, token: str) -> PaymentTransaction:
    # Un token con NUL o Unicode inválido no puede existir, y la base ni siquiera lo acepta.
    transaction = None if has_control_characters(token) else uow.payment_transactions.get(token)
    if transaction is None:
        raise InvalidPaymentTokenError("El token no corresponde a ninguna transacción de pago")
    return transaction


def _charge(
    uow: UnitOfWork, gateway: PaymentGateway, transaction: PaymentTransaction, clock: Clock
) -> PaymentView:
    """Cobra el pago en curso de la orden y registra el resultado; repetirlo es seguro."""
    order_id = OrderId.parse(transaction.order_id)
    try:
        payment = gateway.commit(transaction.token)
    except (PaymentNotCompletedError, InvalidPaymentTokenError):
        with uow:
            _locked_order(uow, order_id).release_payment(transaction.token)
            uow.commit()
        raise
    with uow:
        order = _locked_order(uow, order_id)  # siempre antes que la referencia, como al tomarlo
        stored = uow.payments.claim(payment.payment_ref)
        if stored is not None:
            return _replay_payment(stored, order)
        if payment.order_id != transaction.order_id:
            raise PaymentMismatchError(
                f"El pago {payment.payment_ref} corresponde a la orden {payment.order_id}, "
                f"no a {order_id}"
            )
        if payment.approved:
            order.confirm_payment(payment.payment_ref, payment.charged)
            result = PaymentResult.ACCEPTED
        elif payment.charged.amount:
            raise PaymentMismatchError(
                f"La pasarela rechazó el pago {payment.payment_ref} de la orden {order_id}, "
                f"pero cobró {payment.charged.amount} {payment.charged.currency}"
            )
        else:
            services.reject_payment(order, _locked_products(uow, order))
            result = PaymentResult.REJECTED
        uow.payments.add(
            PaymentRecord(
                payment_ref=payment.payment_ref,
                order_id=transaction.order_id,
                amount=payment.charged.amount,
                currency=payment.charged.currency,
                result=result,
                received_at=clock(),
            )
        )
        uow.payment_transactions.register(transaction.token, payment.payment_ref)
        uow.commit()
    return PaymentView(result.value, payment.payment_ref, OrderView.of(order))


def payments_in_progress(uow: UnitOfWork) -> Sequence[PaymentTransaction]:
    """Los pagos que alguna orden tiene en curso."""
    with uow:
        return uow.payment_transactions.list_in_progress()


@logged_use_case("reconcile_payment")
def reconcile_payment(
    uow: UnitOfWork,
    gateway: PaymentGateway,
    transaction: PaymentTransaction,
    clock: Clock = utc_now,
) -> PaymentView | None:
    """Termina un pago en curso que quedó a medias, igual que ``confirm_payment``.

    La tienda ya decidió cobrarlo a tiempo, así que el plazo de la orden no se mira otra vez.
    Devuelve el pago registrado, o ``None`` si terminó sin cobrarse y la orden quedó libre.
    """
    try:
        return _charge(uow, gateway, transaction, clock)
    except (PaymentNotCompletedError, InvalidPaymentTokenError):
        return None


def _replay_payment(stored: PaymentRecord, order: Order) -> PaymentView:
    if stored.order_id != str(order.id):
        raise PaymentMismatchError(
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


@dataclass(frozen=True, slots=True, kw_only=True)
class FailDelivery:
    """El courier dio la entrega por fallida (``LOST``, ``REFUSED`` o ``UNREACHABLE``)."""

    order_id: str
    reason: str


def _delivery_failure_reason(raw: str) -> DeliveryFailureReason:
    try:
        return DeliveryFailureReason(raw)
    except ValueError as exc:
        allowed = ", ".join(DeliveryFailureReason)
        raise InvalidOrderError(
            f"Motivo de entrega fallida no permitido: {raw!r} (use {allowed})"
        ) from exc


@logged_use_case("fail_delivery")
def fail_delivery(uow: UnitOfWork, command: FailDelivery) -> OrderView:
    """Registra que el courier no logró entregar la orden. El stock no cambia.

    Un paquete perdido (``LOST``) se reembolsa ahora, también si se pierde en el viaje de vuelta de
    una entrega ya fallida. Los demás se reembolsan y reingresan con ``receive_return``.
    """
    order_id = OrderId.parse(command.order_id)
    reason = _delivery_failure_reason(command.reason)
    with uow:
        order = _locked_order(uow, order_id)
        order.fail_delivery(reason)
        uow.commit()
    return OrderView.of(order)


@logged_use_case("retract_order")
def retract_order(uow: UnitOfWork, order_id: str, clock: Clock = utc_now) -> OrderView:
    """Acepta el retracto dentro del plazo y espera la devolución.

    El reembolso y el stock esperan a recibir el producto (``receive_return``). Fuera de plazo,
    ``RetractPeriodExpiredError`` sin cambios.
    """
    parsed = OrderId.parse(order_id)
    with uow:
        order = _locked_order(uow, parsed)
        order.retract(clock())
        uow.commit()
    return OrderView.of(order)


@logged_use_case("receive_return")
def receive_return(uow: UnitOfWork, order_id: str) -> OrderView:
    """Registra que el producto volvió a la bodega: sus unidades vuelven al stock.

    También pide el reembolso, salvo el de un paquete perdido, que ya se pidió. Sirve para un
    retracto y para una entrega fallida.
    """
    parsed = OrderId.parse(order_id)
    with uow:
        order = _locked_order(uow, parsed)
        services.receive_return(order, _locked_products(uow, order))
        uow.commit()
    return OrderView.of(order)
