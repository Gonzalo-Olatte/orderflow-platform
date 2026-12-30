"""Modelo relacional de orders-inventory (SQLAlchemy 2, estilo declarativo tipado).

Estas clases describen filas, no reglas de negocio: los agregados del dominio siguen siendo
Python puro y los repositorios (tarea 2.2) traducen entre filas y agregados. Las CHECK
repiten las invariantes del dominio como última defensa ante escrituras fuera de él.

Decisiones:

- Importes en ``NUMERIC(19, 4)`` con su moneda: 4 decimales alcanzan para CLF.
- Instantes en ``TIMESTAMPTZ``: el dominio rechaza fechas sin zona horaria.
- Estados y motivos como texto con CHECK en vez de tipos ENUM de PostgreSQL, para que una
  migración que agrega un valor (o el downgrade) no dependa de alterar tipos.
- ``position`` conserva el orden de líneas e ítems: el carrito compara su contenido con la
  orden en ese orden.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from orders_inventory.domain.cart import CartStatus
from orders_inventory.domain.order import (
    PLATFORM_MAX_ORDER_LINES,
    CancelReason,
    DeliveryFailureReason,
    OrderStatus,
)

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Resultado de un pago registrado. REFUND_REQUESTED solo está en filas anteriores a la 0003: desde
# entonces no se cobra una orden que no se pueda pagar.
PAYMENT_OUTCOMES = ("ACCEPTED", "REFUND_REQUESTED", "REJECTED")

_DELIVERED = ("DELIVERED", "RETURN_PENDING")
_SHIPPED = ("IN_DISPATCH", "DELIVERY_FAILED", *_DELIVERED, "RETURNED")
_PAID = ("AWAITING_DISPATCH", *_SHIPPED)


def sql_in(column: str, values: tuple[str, ...] | list[str]) -> str:
    """Condición ``column IN ('A', 'B')`` para una CHECK sobre valores fijos."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def _money() -> Mapped[Decimal]:
    return mapped_column(Numeric(19, 4), nullable=False)


def _currency() -> Mapped[str]:
    return mapped_column(String(3), nullable=False)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TenantRow(Base):
    """Tenant con su moneda y sus políticas.

    La moneda es definitiva: además del dominio, el trigger ``tenants_currency_is_fixed`` (en la
    migración 0002) rechaza cualquier UPDATE que la cambie, también uno escrito a mano.
    """

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("payment_window_minutes > 0", name="payment_window_positive"),
        CheckConstraint("retract_days > 0", name="retract_days_positive"),
        CheckConstraint("cart_ttl_minutes > 0", name="cart_ttl_positive"),
        CheckConstraint(
            f"max_order_lines BETWEEN 1 AND {PLATFORM_MAX_ORDER_LINES}",
            name="max_order_lines_within_platform",
        ),
        CheckConstraint("low_stock_threshold >= 0", name="low_stock_threshold_not_negative"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    currency: Mapped[str] = _currency()
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    locale: Mapped[str] = mapped_column(String(16), nullable=False)
    payment_window_minutes: Mapped[int] = mapped_column(nullable=False)
    retract_days: Mapped[int] = mapped_column(nullable=False)
    cart_ttl_minutes: Mapped[int] = mapped_column(nullable=False)
    max_order_lines: Mapped[int | None] = mapped_column()
    couriers: Mapped[list[str]] = mapped_column(ARRAY(String(80)), nullable=False)
    low_stock_threshold: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class ProductRow(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("on_hand >= 0", name="on_hand_not_negative"),
        CheckConstraint("reserved >= 0", name="reserved_not_negative"),
        CheckConstraint("reserved <= on_hand", name="reserved_within_on_hand"),
        CheckConstraint("price_amount >= 0", name="price_not_negative"),
    )

    sku: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    price_amount: Mapped[Decimal] = _money()
    currency: Mapped[str] = _currency()
    on_hand: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    reserved: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class OrderRow(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(sql_in("status", [s.value for s in OrderStatus]), name="valid_status"),
        CheckConstraint(
            sql_in("cancel_reason", [r.value for r in CancelReason]), name="valid_cancel_reason"
        ),
        CheckConstraint(
            "(status = 'CANCELLED') = (cancel_reason IS NOT NULL)",
            name="cancel_reason_only_when_cancelled",
        ),
        CheckConstraint(
            f"NOT {sql_in('status', _PAID)} OR payment_ref IS NOT NULL",
            name="paid_has_payment_ref",
        ),
        CheckConstraint(
            "payment_token IS NULL OR status = 'PENDING_PAYMENT'",
            name="payment_in_progress_only_when_pending",
        ),
        CheckConstraint("(courier IS NULL) = (tracking_number IS NULL)", name="shipment_complete"),
        CheckConstraint(
            f"NOT {sql_in('status', _SHIPPED)} OR courier IS NOT NULL",
            name="shipped_has_shipment",
        ),
        CheckConstraint(
            f"NOT {sql_in('status', _DELIVERED)} OR retract_until IS NOT NULL",
            name="delivered_has_retract_until",
        ),
        CheckConstraint(
            sql_in("delivery_failure_reason", [r.value for r in DeliveryFailureReason]),
            name="valid_delivery_failure_reason",
        ),
        CheckConstraint(
            "status <> 'DELIVERY_FAILED' OR delivery_failure_reason IS NOT NULL",
            name="failed_delivery_has_reason",
        ),
        CheckConstraint(
            "delivery_failure_reason IS NULL OR status IN ('DELIVERY_FAILED', 'RETURNED')",
            name="delivery_failure_reason_only_when_failed",
        ),
        # Vuelve por un retracto o por una entrega fallida, nunca por los dos.
        CheckConstraint(
            "status <> 'RETURNED' OR (retract_until IS NULL) <> (delivery_failure_reason IS NULL)",
            name="returned_has_one_origin",
        ),
        # Para el job de vencimiento (2.11): solo las órdenes que esperan pago.
        Index(
            "ix_orders_pending_payment_pay_until",
            "pay_until",
            postgresql_where=text("status = 'PENDING_PAYMENT'"),
        ),
        # Para la conciliación: solo las órdenes con un pago en curso.
        Index(
            "ix_orders_payment_in_progress",
            "payment_token",
            postgresql_where=text("payment_token IS NOT NULL"),
        ),
        # Para listarlas de la más nueva a la más antigua: todas o por estado.
        Index(None, "created_at", "id"),
        Index(None, "status", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = _currency()
    pay_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payment_token: Mapped[str | None] = mapped_column(String(128))
    payment_ref: Mapped[str | None] = mapped_column(String(128))
    courier: Mapped[str | None] = mapped_column(String(80))
    tracking_number: Mapped[str | None] = mapped_column(String(80))
    retract_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(32))
    delivery_failure_reason: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class OrderLineRow(Base):
    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint("order_id", "sku"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_amount >= 0", name="unit_price_not_negative"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    sku: Mapped[str] = mapped_column(ForeignKey("products.sku"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(nullable=False)
    unit_price_amount: Mapped[Decimal] = _money()


class CartRow(Base):
    __tablename__ = "carts"
    __table_args__ = (
        CheckConstraint(sql_in("status", [s.value for s in CartStatus]), name="valid_status"),
        CheckConstraint(
            "(status = 'CHECKED_OUT') = (order_id IS NOT NULL)",
            name="order_only_when_checked_out",
        ),
        # Para vencer carritos abandonados: solo los activos.
        Index(
            "ix_carts_active_expires_at",
            "expires_at",
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), unique=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class CartItemRow(Base):
    """Ítem del carrito; guarda su moneda porque un carrito vacío todavía no tiene una."""

    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "sku"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_amount >= 0", name="unit_price_not_negative"),
    )

    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    sku: Mapped[str] = mapped_column(ForeignKey("products.sku"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(nullable=False)
    unit_price_amount: Mapped[Decimal] = _money()
    currency: Mapped[str] = _currency()


class PaymentRow(Base):
    """Cada pago que la pasarela aprobó o rechazó.

    ``payment_ref`` es única en toda la tabla: una confirmación repetida se reconoce y no se
    aplica dos veces.
    """

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(sql_in("outcome", PAYMENT_OUTCOMES), name="valid_outcome"),
        CheckConstraint("amount >= 0", name="amount_not_negative"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    payment_ref: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    amount: Mapped[Decimal] = _money()
    currency: Mapped[str] = _currency()
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class PaymentTransactionRow(Base):
    """Transacción que la tienda creó en la pasarela, guardada antes de entregar el token.

    ``payment_ref`` se anota al registrar su pago, en la misma transacción.
    """

    __tablename__ = "payment_transactions"
    __table_args__ = (CheckConstraint("amount >= 0", name="amount_not_negative"),)

    token: Mapped[str] = mapped_column(String(128), primary_key=True)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    amount: Mapped[Decimal] = _money()
    currency: Mapped[str] = _currency()
    payment_ref: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SimulatedWebpayRow(Base):
    """Lo que sabe la pasarela simulada; la tienda nunca lee esta tabla.

    Hace de base de datos de otra empresa: ``SimulatedWebpay`` la escribe en transacciones
    propias, así un cobro queda hecho aunque la tienda falle al registrarlo. Por eso tampoco tiene
    clave foránea a ``orders``.
    """

    __tablename__ = "simulated_webpay_transactions"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_not_negative"),
        CheckConstraint(
            "committed_at IS NULL OR approved IS NOT NULL", name="committed_has_answer"
        ),
    )

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    buy_order: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[Decimal] = _money()
    currency: Mapped[str] = _currency()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved: Mapped[bool | None] = mapped_column()
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class IdempotencyKeyRow(Base):
    """Respuesta guardada de una orden o de un ajuste de stock, por su ``Idempotency-Key``.

    ``request_hash`` es el SHA-256 en hexadecimal de los datos: la misma clave con otros datos
    se detecta comparándolo. ``order_id`` queda en ``NULL`` en un ajuste de stock.
    """

    __tablename__ = "idempotency_keys"
    __table_args__ = (CheckConstraint("length(request_hash) = 64", name="request_hash_is_sha256"),)

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orders.id"), index=True)
    created_at: Mapped[datetime] = _created_at()


class OutboxRow(Base):
    """Evento de dominio pendiente de publicar (outbox transaccional, tareas 2.2 y 2.8).

    ``position`` da el orden de publicación. ``correlation_id`` se guarda en la fila porque
    el relay publica fuera de la petición que originó el evento.
    """

    __tablename__ = "outbox"
    __table_args__ = (
        Index(
            "ix_outbox_unpublished_position",
            "position",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    event_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    event_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


metadata = Base.metadata
