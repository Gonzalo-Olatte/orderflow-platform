"""Repositorios SQLAlchemy de orders-inventory.

Leen con SQL explícito sobre la conexión de la unidad de trabajo y llevan un registro de los
agregados que entregan (mapa de identidad + foto de sus valores al cargarlos). No escriben
nada por su cuenta: al confirmar, la unidad de trabajo les pide ``flush`` y solo se escriben
los agregados nuevos o los que cambiaron.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from functools import partial
from typing import Any

from sqlalchemy import Connection, Select, Table, delete, func, insert, select, tuple_, update

from orders_inventory.application.idempotency import IdempotencyKeyInProgressError
from orders_inventory.application.ports import (
    IdempotencyRecord,
    PaymentRecord,
    PaymentTransaction,
)
from orders_inventory.domain.cart import Cart, CartId
from orders_inventory.domain.order import Order, OrderId, OrderStatus
from orders_inventory.domain.product import Product
from orders_inventory.domain.tenant import Tenant
from orders_inventory.domain.value_objects import Sku
from orders_inventory.infrastructure.persistence.mappers import (
    Row,
    cart_from_rows,
    cart_values,
    idempotency_record_from_row,
    idempotency_values,
    order_from_rows,
    order_values,
    payment_record_from_row,
    payment_transaction_from_row,
    payment_transaction_values,
    payment_values,
    product_from_row,
    product_values,
    tenant_from_row,
    tenant_policy_values,
    tenant_values,
)
from orders_inventory.infrastructure.persistence.models import metadata
from orders_inventory.infrastructure.persistence.tracking import (
    AggregateTracker,
    PersistenceUsageError,
)

TENANTS: Table = metadata.tables["tenants"]
PRODUCTS: Table = metadata.tables["products"]
ORDERS: Table = metadata.tables["orders"]
ORDER_LINES: Table = metadata.tables["order_lines"]
CARTS: Table = metadata.tables["carts"]
CART_ITEMS: Table = metadata.tables["cart_items"]
IDEMPOTENCY_KEYS: Table = metadata.tables["idempotency_keys"]
PAYMENTS: Table = metadata.tables["payments"]
PAYMENT_TRANSACTIONS: Table = metadata.tables["payment_transactions"]


def _one(connection: Connection, statement: Select[Any]) -> Row | None:
    row = connection.execute(statement).mappings().first()
    return None if row is None else dict(row)


def _children(connection: Connection, table: Table, parent: str, key: object) -> list[Row]:
    statement = select(table).where(table.c[parent] == key).order_by(table.c.position)
    return [dict(row) for row in connection.execute(statement).mappings().all()]


class SqlProductRepository:
    """Bloquea productos con ``FOR NO KEY UPDATE``.

    Es exclusivo entre quienes mueven stock o cambian el precio, igual que ``FOR UPDATE``, pero
    no frena a la clave foránea de un carrito que guarda sus ítems (``FOR KEY SHARE``): así un
    carrito y una orden con los mismos productos no pueden interbloquearse. El SKU, la clave,
    nunca cambia, por eso no hace falta el bloqueo más fuerte.
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self.tracker: AggregateTracker[Sku, Product] = AggregateTracker(
            "El producto", product_values
        )

    def _read(self, sku: Sku, *, locked: bool) -> Product | None:
        cached = self.tracker.cached(sku, locked=locked)
        if cached is not None:
            return cached
        statement = select(PRODUCTS).where(PRODUCTS.c.sku == sku.value)
        if locked:
            statement = statement.with_for_update(key_share=True)
        row = _one(self._connection, statement)
        if row is None:
            return None
        return self.tracker.loaded(sku, lambda: product_from_row(row), locked=locked)

    def get(self, sku: Sku) -> Product | None:
        return self._read(sku, locked=False)

    def get_for_update(self, sku: Sku) -> Product | None:
        return self._read(sku, locked=True)

    def get_many_for_update(self, skus: Iterable[Sku]) -> dict[Sku, Product]:
        wanted = sorted({sku.value for sku in skus})
        if not wanted:
            return {}
        statement = (
            select(PRODUCTS)
            .where(PRODUCTS.c.sku.in_(wanted))
            .order_by(PRODUCTS.c.sku.collate("C"))
            .with_for_update(key_share=True)
        )
        found: dict[Sku, Product] = {}
        for row in self._connection.execute(statement).mappings().all():
            sku = Sku(row["sku"])
            found[sku] = self.tracker.loaded(sku, partial(product_from_row, dict(row)), locked=True)
        return found

    def list(self) -> Sequence[Product]:
        rows = self._connection.execute(
            select(PRODUCTS).order_by(PRODUCTS.c.sku.collate("C"))
        ).mappings()
        return [
            self.tracker.loaded(Sku(row["sku"]), partial(product_from_row, dict(row)), locked=False)
            for row in rows.all()
        ]

    def other_currency_in_use(self, currency: str) -> str | None:
        found: str | None = self._connection.scalar(
            select(PRODUCTS.c.currency).where(PRODUCTS.c.currency != currency).limit(1)
        )
        return found

    def add(self, product: Product) -> None:
        self.tracker.added(product.sku, product)

    def flush(self) -> None:
        for change in self.tracker.changes():
            current, snapshot = change.current, change.snapshot
            if snapshot is None:
                self._connection.execute(insert(PRODUCTS).values(current.root))
            else:
                self._connection.execute(
                    update(PRODUCTS)
                    .where(PRODUCTS.c.sku == current.root["sku"])
                    .values(current.root)
                )


class SqlOrderRepository:
    """Las líneas de una orden no cambian después de crearla: se insertan una sola vez."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self.tracker: AggregateTracker[OrderId, Order] = AggregateTracker("La orden", order_values)

    def _read(self, order_id: OrderId, *, locked: bool) -> Order | None:
        cached = self.tracker.cached(order_id, locked=locked)
        if cached is not None:
            return cached
        statement = select(ORDERS).where(ORDERS.c.id == order_id.value)
        if locked:
            statement = statement.with_for_update()
        row = _one(self._connection, statement)
        if row is None:
            return None
        lines = _children(self._connection, ORDER_LINES, "order_id", order_id.value)
        return self.tracker.loaded(order_id, lambda: order_from_rows(row, lines), locked=locked)

    def get(self, order_id: OrderId) -> Order | None:
        return self._read(order_id, locked=False)

    def get_for_update(self, order_id: OrderId) -> Order | None:
        return self._read(order_id, locked=True)

    def lock_expired_unpaid(self, now: datetime, limit: int) -> Sequence[Order]:
        """Usa el índice parcial ``ix_orders_pending_payment_pay_until``."""
        statement = (
            select(ORDERS)
            .where(ORDERS.c.status == OrderStatus.PENDING_PAYMENT.value)
            .where(ORDERS.c.pay_until <= now)
            .where(ORDERS.c.payment_token.is_(None))
            .order_by(ORDERS.c.pay_until, ORDERS.c.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return self._read_many(statement, locked=True)

    def newest_first(
        self, statuses: Collection[OrderStatus], after: Order | None, limit: int
    ) -> Sequence[Order]:
        """Sigue desde la posición de ``after`` en vez de saltar filas (``OFFSET``): las órdenes
        nuevas no mueven las páginas.

        PostgreSQL elige entre ``ix_orders_created_at_id``, para recorrer las órdenes desde la más
        nueva, y ``ix_orders_status_created_at_id``, cuando hay pocas en esos estados.
        Con varios estados cuyas órdenes son todas antiguas puede recorrer muchas filas: con un
        millón de órdenes se midieron 142 ms.
        """
        position = tuple_(ORDERS.c.created_at, ORDERS.c.id)
        statement = (
            select(ORDERS).order_by(ORDERS.c.created_at.desc(), ORDERS.c.id.desc()).limit(limit)
        )
        if statuses:
            statement = statement.where(ORDERS.c.status.in_({s.value for s in statuses}))
        if after is not None:
            statement = statement.where(position < (after.created_at, after.id.value))
        return self._read_many(statement, locked=False)

    def _read_many(self, statement: Select[Any], *, locked: bool) -> Sequence[Order]:
        """Las órdenes de ``statement``, en su orden, con las líneas de todas en una consulta."""
        rows = [dict(row) for row in self._connection.execute(statement).mappings().all()]
        if not rows:
            return []
        lines: dict[Any, list[Row]] = defaultdict(list)
        line_rows = self._connection.execute(
            select(ORDER_LINES)
            .where(ORDER_LINES.c.order_id.in_([row["id"] for row in rows]))
            .order_by(ORDER_LINES.c.order_id, ORDER_LINES.c.position)
        ).mappings()
        for line in line_rows.all():
            lines[line["order_id"]].append(dict(line))
        return [
            self.tracker.loaded(
                OrderId(row["id"]), partial(order_from_rows, row, lines[row["id"]]), locked=locked
            )
            for row in rows
        ]

    def add(self, order: Order) -> None:
        self.tracker.added(order.id, order)

    def flush(self) -> None:
        for change in self.tracker.changes():
            current, snapshot = change.current, change.snapshot
            if snapshot is None:
                self._connection.execute(insert(ORDERS).values(current.root))
                self._connection.execute(insert(ORDER_LINES), list(current.children))
            else:
                self._connection.execute(
                    update(ORDERS).where(ORDERS.c.id == current.root["id"]).values(current.root)
                )


class SqlCartRepository:
    """Los ítems cambian de cantidad, precio y posición: se reemplazan completos."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self.tracker: AggregateTracker[CartId, Cart] = AggregateTracker("El carrito", cart_values)

    def _read(self, cart_id: CartId, *, locked: bool) -> Cart | None:
        cached = self.tracker.cached(cart_id, locked=locked)
        if cached is not None:
            return cached
        statement = select(CARTS).where(CARTS.c.id == cart_id.value)
        if locked:
            statement = statement.with_for_update()
        row = _one(self._connection, statement)
        if row is None:
            return None
        items = _children(self._connection, CART_ITEMS, "cart_id", cart_id.value)
        return self.tracker.loaded(cart_id, lambda: cart_from_rows(row, items), locked=locked)

    def get(self, cart_id: CartId) -> Cart | None:
        return self._read(cart_id, locked=False)

    def get_for_update(self, cart_id: CartId) -> Cart | None:
        return self._read(cart_id, locked=True)

    def add(self, cart: Cart) -> None:
        self.tracker.added(cart.id, cart)

    def flush(self) -> None:
        for change in self.tracker.changes():
            current, snapshot = change.current, change.snapshot
            cart_id = current.root["id"]
            if snapshot is None:
                self._connection.execute(insert(CARTS).values(current.root))
            else:
                self._connection.execute(
                    update(CARTS).where(CARTS.c.id == cart_id).values(current.root)
                )
                self._connection.execute(delete(CART_ITEMS).where(CART_ITEMS.c.cart_id == cart_id))
            if current.children:
                self._connection.execute(insert(CART_ITEMS), list(current.children))


class SqlTenantRepository:
    """Tenants; las escrituras esperan al commit, como en los demás repositorios."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._added: list[Tenant] = []
        self._changed: list[Tenant] = []

    def get(self, tenant_id: str) -> Tenant | None:
        row = _one(self._connection, select(TENANTS).where(TENANTS.c.id == tenant_id))
        return None if row is None else tenant_from_row(row)

    def add(self, tenant: Tenant) -> None:
        self._added.append(tenant)

    def save_policies(self, tenant: Tenant) -> None:
        self._changed.append(tenant)

    def flush(self) -> None:
        for tenant in self._added:
            self._connection.execute(insert(TENANTS).values(tenant_values(tenant)))
        for tenant in self._changed:
            self._connection.execute(
                update(TENANTS)
                .where(TENANTS.c.id == tenant.id)
                .values(tenant_policy_values(tenant.policies))
            )


class SqlIdempotencyKeyRepository:
    """Claves de idempotencia: una sola petición en curso por clave, sin que las demás esperen.

    ``claim`` intenta ``pg_try_advisory_xact_lock`` sobre un hash de la clave y después la lee. El
    orden importa: el bloqueo se libera cuando la transacción ya terminó y cada sentencia de READ
    COMMITTED (el aislamiento por defecto) ve lo ya confirmado, así que quien lo obtiene ve la
    orden de la petición anterior, si la creó. Sin bloqueo y sin nada guardado, otra petición sigue
    en curso. Si hay algo guardado se devuelve aunque falte el bloqueo: quien lo tiene es otro
    reintento.

    El bloqueo es el mismo de la v0.3.0: durante un despliegue gradual, las dos versiones se
    excluyen entre sí. El hash es de 64 bits: que dos claves distintas coincidan es casi imposible,
    y bastaría con reintentar, igual que si una clave imitara la referencia de un pago en curso
    (``payment:<referencia>``). La clave primaria de ``idempotency_keys`` sigue siendo la garantía
    final.
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._added: dict[str, IdempotencyRecord] = {}

    def claim(self, key: str) -> IdempotencyRecord | None:
        lock_key = func.hashtextextended(key, 0)
        taken = self._connection.scalar(select(func.pg_try_advisory_xact_lock(lock_key)))
        row = _one(self._connection, select(IDEMPOTENCY_KEYS).where(IDEMPOTENCY_KEYS.c.key == key))
        if row is not None:
            return idempotency_record_from_row(row)
        if not taken:
            raise IdempotencyKeyInProgressError(
                f"Otra petición con la clave de idempotencia {key} sigue en curso"
            )
        return None

    def add(self, record: IdempotencyRecord) -> None:
        if record.key in self._added:
            raise PersistenceUsageError(
                f"La clave de idempotencia {record.key} ya existe en esta unidad de trabajo"
            )
        self._added[record.key] = record

    def flush(self) -> None:
        if self._added:
            self._connection.execute(
                insert(IDEMPOTENCY_KEYS),
                [idempotency_values(record) for record in self._added.values()],
            )


class SqlPaymentRepository:
    """Confirmaciones de pago, serializadas por referencia.

    ``claim`` toma ``pg_advisory_xact_lock`` sobre un hash de ``payment:<referencia>`` (el
    prefijo separa este espacio del de las claves de idempotencia) antes de leerla: una
    confirmación repetida espera a la primera y luego lee lo que registró. La restricción
    única de ``payments.payment_ref`` sigue siendo la garantía final.
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._added: dict[str, PaymentRecord] = {}

    def claim(self, payment_ref: str) -> PaymentRecord | None:
        lock_key = func.hashtextextended(f"payment:{payment_ref}", 0)
        self._connection.execute(select(func.pg_advisory_xact_lock(lock_key)))
        row = _one(self._connection, select(PAYMENTS).where(PAYMENTS.c.payment_ref == payment_ref))
        return None if row is None else payment_record_from_row(row)

    def add(self, record: PaymentRecord) -> None:
        if record.payment_ref in self._added:
            raise PersistenceUsageError(
                f"El pago {record.payment_ref} ya existe en esta unidad de trabajo"
            )
        self._added[record.payment_ref] = record

    def flush(self) -> None:
        if self._added:
            self._connection.execute(
                insert(PAYMENTS), [payment_values(record) for record in self._added.values()]
            )


class SqlPaymentTransactionRepository:
    """Transacciones creadas en la pasarela; las escrituras esperan al commit."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._added: list[PaymentTransaction] = []
        self._registered: dict[str, str] = {}

    def get(self, token: str) -> PaymentTransaction | None:
        row = _one(
            self._connection,
            select(PAYMENT_TRANSACTIONS).where(PAYMENT_TRANSACTIONS.c.token == token),
        )
        return None if row is None else payment_transaction_from_row(row)

    def list_in_progress(self) -> Sequence[PaymentTransaction]:
        """Usa el índice parcial ``ix_orders_payment_in_progress``."""
        statement = (
            select(PAYMENT_TRANSACTIONS)
            .join(ORDERS, ORDERS.c.payment_token == PAYMENT_TRANSACTIONS.c.token)
            .order_by(PAYMENT_TRANSACTIONS.c.created_at, PAYMENT_TRANSACTIONS.c.token)
        )
        rows = self._connection.execute(statement).mappings()
        return [payment_transaction_from_row(dict(row)) for row in rows]

    def add(self, transaction: PaymentTransaction) -> None:
        self._added.append(transaction)

    def register(self, token: str, payment_ref: str) -> None:
        self._registered[token] = payment_ref

    def flush(self) -> None:
        for transaction in self._added:
            self._connection.execute(
                insert(PAYMENT_TRANSACTIONS).values(payment_transaction_values(transaction))
            )
        for token, payment_ref in self._registered.items():
            self._connection.execute(
                update(PAYMENT_TRANSACTIONS)
                .where(PAYMENT_TRANSACTIONS.c.token == token)
                .values(payment_ref=payment_ref)
            )
