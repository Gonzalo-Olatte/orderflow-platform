"""Traducción entre agregados del dominio y filas de PostgreSQL.

Cada agregado se convierte en valores de fila con una sola función (``*_values``). La unidad
de trabajo la usa dos veces: al cargar (foto inicial) y al confirmar; si los valores cambian,
escribe. Para reconstruir se usan siempre los constructores, nunca ``create``: crear emitiría
eventos y reiniciaría los plazos.
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from orders_inventory.application.ports import (
    IdempotencyRecord,
    PaymentRecord,
    PaymentResult,
    PaymentTransaction,
)
from orders_inventory.domain.cart import Cart, CartId, CartItem, CartStatus
from orders_inventory.domain.events import DomainEvent
from orders_inventory.domain.order import (
    CancelReason,
    DeliveryFailureReason,
    Order,
    OrderId,
    OrderLine,
    OrderStatus,
    Shipment,
)
from orders_inventory.domain.product import Product, Stock
from orders_inventory.domain.tenant import Tenant, TenantPolicies
from orders_inventory.domain.value_objects import Money, Quantity, Sku

Values = dict[str, Any]
Row = Mapping[str, Any]


@dataclasses.dataclass(frozen=True, slots=True)
class AggregateValues:
    """Fila principal del agregado más sus filas hijas (líneas o ítems), en orden."""

    root: Values
    children: tuple[Values, ...] = ()


# Tenants


def tenant_policy_values(policies: TenantPolicies) -> Values:
    return {
        "timezone": policies.timezone,
        "locale": policies.locale,
        "payment_window_minutes": policies.payment_window_minutes,
        "retract_days": policies.retract_days,
        "cart_ttl_minutes": policies.cart_ttl_minutes,
        "max_order_lines": policies.max_order_lines,
        "couriers": list(policies.couriers),
        "low_stock_threshold": policies.low_stock_threshold,
    }


def tenant_values(tenant: Tenant) -> Values:
    return {
        "id": tenant.id,
        "currency": tenant.currency,
        **tenant_policy_values(tenant.policies),
    }


def tenant_from_row(row: Row) -> Tenant:
    return Tenant(
        row["currency"],
        row["id"],
        TenantPolicies(
            timezone=row["timezone"],
            locale=row["locale"],
            payment_window_minutes=row["payment_window_minutes"],
            retract_days=row["retract_days"],
            cart_ttl_minutes=row["cart_ttl_minutes"],
            max_order_lines=row["max_order_lines"],
            couriers=tuple(row["couriers"]),
            low_stock_threshold=row["low_stock_threshold"],
        ),
    )


# Productos


def product_values(product: Product) -> AggregateValues:
    return AggregateValues(
        {
            "sku": product.sku.value,
            "name": product.name,
            "price_amount": product.price.amount,
            "currency": product.price.currency,
            "on_hand": product.stock.on_hand.value,
            "reserved": product.stock.reserved.value,
        }
    )


def product_from_row(row: Row) -> Product:
    return Product(
        Sku(row["sku"]),
        row["name"],
        Money(row["price_amount"], row["currency"]),
        Stock(on_hand=Quantity(row["on_hand"]), reserved=Quantity(row["reserved"])),
    )


# Órdenes


def order_values(order: Order) -> AggregateValues:
    shipment = order.shipment
    failure = order.delivery_failure_reason
    return AggregateValues(
        {
            "id": order.id.value,
            "status": order.status.value,
            "currency": order.currency,
            "created_at": order.created_at,
            "pay_until": order.pay_until,
            "payment_token": order.payment_token,
            "payment_ref": order.payment_ref,
            "courier": shipment.courier if shipment else None,
            "tracking_number": shipment.tracking_number if shipment else None,
            "retract_until": order.retract_until,
            "cancel_reason": order.cancel_reason.value if order.cancel_reason else None,
            "delivery_failure_reason": failure.value if failure else None,
        },
        tuple(
            {
                "order_id": order.id.value,
                "position": position,
                "sku": line.sku.value,
                "quantity": line.quantity.value,
                "unit_price_amount": line.unit_price.amount,
            }
            for position, line in enumerate(order.lines)
        ),
    )


def order_from_rows(row: Row, lines: Sequence[Row]) -> Order:
    """Reconstruye la orden; ``lines`` deben venir ordenadas por ``position``."""
    currency = row["currency"]
    courier, tracking_number = row["courier"], row["tracking_number"]
    reason, failure = row["cancel_reason"], row["delivery_failure_reason"]
    return Order(
        OrderId(row["id"]),
        [
            OrderLine(
                Sku(line["sku"]),
                Quantity(line["quantity"]),
                Money(line["unit_price_amount"], currency),
            )
            for line in lines
        ],
        created_at=row["created_at"],
        pay_until=row["pay_until"],
        status=OrderStatus(row["status"]),
        payment_token=row["payment_token"],
        payment_ref=row["payment_ref"],
        shipment=Shipment(courier, tracking_number) if courier is not None else None,
        retract_until=row["retract_until"],
        cancel_reason=CancelReason(reason) if reason is not None else None,
        delivery_failure_reason=DeliveryFailureReason(failure) if failure is not None else None,
    )


# Carritos


def cart_values(cart: Cart) -> AggregateValues:
    return AggregateValues(
        {
            "id": cart.id.value,
            "status": cart.status.value,
            "expires_at": cart.expires_at,
            "order_id": cart.order_id.value if cart.order_id else None,
        },
        tuple(
            {
                "cart_id": cart.id.value,
                "position": position,
                "sku": item.sku.value,
                "quantity": item.quantity.value,
                "unit_price_amount": item.unit_price.amount,
                "currency": item.unit_price.currency,
            }
            for position, item in enumerate(cart.items)
        ),
    )


def cart_from_rows(row: Row, items: Sequence[Row]) -> Cart:
    """Reconstruye el carrito; ``items`` deben venir ordenados por ``position``."""
    order_id = row["order_id"]
    return Cart(
        CartId(row["id"]),
        [
            CartItem(
                Sku(item["sku"]),
                Quantity(item["quantity"]),
                Money(item["unit_price_amount"], item["currency"]),
            )
            for item in items
        ],
        expires_at=row["expires_at"],
        status=CartStatus(row["status"]),
        order_id=OrderId(order_id) if order_id is not None else None,
    )


# Outbox

_ENVELOPE_FIELDS = frozenset({"event_id", "occurred_at"})


def _plain(value: object) -> object:
    """Convierte un valor de evento a JSON: instantes en ISO 8601 y snapshots como objetos."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _plain(getattr(value, field.name)) for field in dataclasses.fields(value)
        }
    return value


def event_payload(event: DomainEvent) -> dict[str, object]:
    """Campos propios del evento; ``event_id`` y ``occurred_at`` van en sus columnas."""
    return {
        field.name: _plain(getattr(event, field.name))
        for field in dataclasses.fields(event)
        if field.name not in _ENVELOPE_FIELDS
    }


def aggregate_id_of(event: DomainEvent) -> str:
    """La orden o el producto al que pertenece el evento."""
    for name in ("order_id", "sku"):
        value = getattr(event, name, None)
        if isinstance(value, str):
            return value
    raise TypeError(f"{event.event_type} no tiene order_id ni sku para el outbox")


def outbox_values(event: DomainEvent, correlation_id: str | None) -> Values:
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "event_version": event.version,
        "aggregate_id": aggregate_id_of(event),
        "payload": event_payload(event),
        "correlation_id": correlation_id,
        "occurred_at": event.occurred_at,
    }


# Claves de idempotencia


def idempotency_values(record: IdempotencyRecord) -> Values:
    return {
        "key": record.key,
        "request_hash": record.request_hash,
        "response_status": record.response_status,
        "response_body": dict(record.response_body),
        "order_id": None if record.order_id is None else uuid.UUID(record.order_id),
    }


def idempotency_record_from_row(row: Row) -> IdempotencyRecord:
    order_id = row["order_id"]
    return IdempotencyRecord(
        key=row["key"],
        request_hash=row["request_hash"],
        response_status=row["response_status"],
        response_body=row["response_body"],
        order_id=None if order_id is None else str(order_id),
    )


# Pagos


def payment_values(record: PaymentRecord) -> Values:
    return {
        "payment_ref": record.payment_ref,
        "order_id": uuid.UUID(record.order_id),
        "amount": record.amount,
        "currency": record.currency,
        "outcome": record.result.value,
        "received_at": record.received_at,
    }


def payment_record_from_row(row: Row) -> PaymentRecord:
    return PaymentRecord(
        payment_ref=row["payment_ref"],
        order_id=str(row["order_id"]),
        amount=row["amount"],
        currency=row["currency"],
        result=PaymentResult(row["outcome"]),
        received_at=row["received_at"],
    )


def payment_transaction_values(transaction: PaymentTransaction) -> Values:
    return {
        "token": transaction.token,
        "order_id": uuid.UUID(transaction.order_id),
        "amount": transaction.amount,
        "currency": transaction.currency,
        "payment_ref": transaction.payment_ref,
        "created_at": transaction.created_at,
    }


def payment_transaction_from_row(row: Row) -> PaymentTransaction:
    return PaymentTransaction(
        token=row["token"],
        order_id=str(row["order_id"]),
        amount=row["amount"],
        currency=row["currency"],
        created_at=row["created_at"],
        payment_ref=row["payment_ref"],
    )
