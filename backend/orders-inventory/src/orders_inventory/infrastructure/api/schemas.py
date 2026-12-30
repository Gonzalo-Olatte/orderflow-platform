"""Esquemas Pydantic de la API: solo forma y tipos.

Las reglas del negocio (formato del SKU, importes, cantidades) las valida el dominio y sus
errores responden 422 con ``ErrorResponse``; aquí no se duplican.
"""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, computed_field

from orders_inventory.domain.order import PLATFORM_MAX_ORDER_LINES
from orders_inventory.domain.tenant import MAX_COURIERS


def now() -> datetime:
    """El instante de la respuesta (las pruebas lo fijan)."""
    return datetime.now(UTC)


def seconds_until(deadline: datetime) -> int:
    """Segundos enteros que faltan para ``deadline``, calculados al responder; nunca negativos.

    El panel cuenta hacia atrás desde aquí con un reloj monótono, así que el reloj del equipo
    del cliente no influye; al recargar o volver a la pestaña, vuelve a pedirlo.
    """
    return max(0, int((deadline - now()).total_seconds()))


def _without_decimals(value: object) -> object:
    return int(value) if isinstance(value, float) and value.is_integer() else value


# JSON no distingue 2 de 2.0, y el ``integer`` de OpenAPI admite los dos.
WholeNumber = Annotated[int, BeforeValidator(_without_decimals)]


class RequestBody(BaseModel):
    """Base de todo cuerpo que envía un cliente.

    Un campo que la ruta no admite responde 422 en vez de ignorarse: quien envía ``unit_price`` o
    ``status`` debe saber que no tuvo efecto. Los tipos no se convierten: ``true`` o ``"2"`` no son
    una cantidad.
    """

    model_config = ConfigDict(extra="forbid", strict=True)


class PoliciesBody(BaseModel):
    """Las políticas completas: al cambiarlas se envían todas, así ninguna queda sin querer en su
    valor por defecto. Los rangos los valida el dominio."""

    model_config = ConfigDict(extra="forbid", strict=True, from_attributes=True)

    timezone: str = Field(
        description="Zona horaria IANA de las fechas y del plazo de retracto",
        examples=["America/Santiago"],
    )
    locale: str = Field(description="Formato de montos y fechas", examples=["es-CL"])
    payment_window_minutes: WholeNumber = Field(description="Plazo para pagar", examples=[20])
    retract_days: WholeNumber = Field(
        description="Días corridos para devolver el producto", examples=[30]
    )
    cart_ttl_minutes: WholeNumber = Field(
        description="Vigencia del carrito desde su último cambio", examples=[120]
    )
    max_order_lines: WholeNumber | None = Field(
        description=f"Máximo de líneas por orden, hasta {PLATFORM_MAX_ORDER_LINES}; null si la "
        "tienda no usa uno propio y rige solo el de la plataforma",
        examples=[50],
    )
    couriers: list[str] = Field(
        max_length=MAX_COURIERS,
        description="Empresas con las que se despacha; vacía admite cualquiera",
        examples=[["Chilexpress", "Starken"]],
    )
    low_stock_threshold: WholeNumber = Field(
        description='Con cuántas unidades o menos el panel avisa "pocas unidades"', examples=[5]
    )


class TenantOut(BaseModel):
    id: str = Field(examples=["default"])
    currency: str = Field(
        description="Moneda de venta y en la que se muestran los montos (ISO 4217); se fija al "
        "crear el tenant y no cambia",
        examples=["CLP"],
    )
    policies: PoliciesBody
    effective_max_order_lines: int = Field(
        description="Máximo de líneas que se aplica: el propio o, sin él, el de la plataforma",
        examples=[50],
    )


class ProductIn(RequestBody):
    sku: str = Field(examples=["TSH-001"])
    name: str = Field(examples=["Polera OrderFlow"])
    price: str = Field(description="Importe decimal como texto", examples=["9990"])
    currency: str = Field(
        description="Código ISO 4217; debe ser la moneda de la tienda", examples=["CLP"]
    )
    initial_stock: WholeNumber = Field(default=0, description="Unidades iniciales en bodega")


class StockAdjustmentIn(RequestBody):
    change: WholeNumber = Field(
        description="Unidades a sumar (positivo) o restar (negativo); no puede ser cero",
        examples=[10, -2],
    )


class PriceIn(RequestBody):
    price: str = Field(
        description="Nuevo importe como texto, en la moneda actual del producto", examples=["8990"]
    )


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    price: str
    currency: str
    on_hand: int = Field(description="Unidades en bodega")
    reserved: int = Field(description="Unidades reservadas por órdenes pendientes")
    available: int = Field(description="on_hand - reserved: lo que se puede vender")


class OrderItemIn(RequestBody):
    sku: str = Field(examples=["TSH-001"])
    quantity: WholeNumber = Field(description="Unidades; debe ser positiva", examples=[2])


class OrderIn(RequestBody):
    items: list[OrderItemIn] = Field(
        max_length=PLATFORM_MAX_ORDER_LINES,
        description="Líneas de la orden; el precio de cada una lo pone la tienda al reservar",
    )


class CancellationIn(RequestBody):
    reason: str = Field(
        description="Quién cancela: CUSTOMER (cliente) o STORE (tienda)", examples=["CUSTOMER"]
    )


class OrderLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int
    unit_price: str = Field(description="Precio unitario congelado al crear la orden")
    subtotal: str


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    status: str = Field(examples=["PENDING_PAYMENT"])
    lines: list[OrderLineOut]
    total: str
    currency: str
    created_at: datetime = Field(description="Cuándo se creó (UTC)")
    pay_until: datetime = Field(description="Hasta cuándo se mantiene la reserva sin pago (UTC)")
    payment_ref: str | None = Field(
        default=None, description="Referencia del pago aplicado, si la orden está pagada"
    )
    courier: str | None = Field(default=None, description="Courier, desde el despacho")
    tracking_number: str | None = Field(default=None, description="Seguimiento del courier")
    retract_until: datetime | None = Field(
        default=None,
        description="Fin del plazo de retracto (UTC), desde la entrega; el último día se cuenta "
        "en la zona horaria legal de la tienda",
    )
    cancel_reason: str | None = Field(
        default=None,
        description="PAYMENT_REJECTED, PAYMENT_EXPIRED, CUSTOMER o STORE, si se canceló",
    )
    delivery_failure_reason: str | None = Field(
        default=None,
        description="LOST, REFUSED o UNREACHABLE, si el courier no logró entregarla",
    )

    payment_in_progress: bool = Field(
        default=False,
        description="La pasarela está cobrando un pago de esta orden: hasta conocer el resultado "
        "no vence, no se cancela y no admite otro pago",
    )

    @computed_field(  # type: ignore[prop-decorator]
        description="Segundos que quedan para pagar, calculados al responder; null si la orden "
        "no está en PENDING_PAYMENT. El panel cuenta hacia atrás desde aquí"
    )
    @property
    def seconds_left(self) -> int | None:
        if self.status != "PENDING_PAYMENT":
            return None
        return seconds_until(self.pay_until)


class OrderPageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    orders: list[OrderOut] = Field(description="De la más nueva a la más antigua")
    next_after: str | None = Field(
        description="Valor de `after` para pedir la página siguiente; null si no hay más"
    )


class PaymentIn(RequestBody):
    token: str = Field(
        max_length=128,
        description=(
            "Token con que el cliente vuelve de la pasarela: el que entregó "
            "POST /orders/{id}/payment-transactions"
        ),
        examples=["9f3b6c0d52e84a17b1c4d7e0f2a5968c3d1e4b7a0c9f8e6d5b4a39281706f5e4"],
    )


class PaymentTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    token: str = Field(description="Identifica la transacción en la pasarela")
    url: str = Field(
        description="Dónde paga el cliente; en la pasarela simulada, una ruta de esta API",
        examples=["/simulated-webpay/payments"],
    )
    amount: str = Field(description="Lo que debe cobrar la pasarela: el total de la orden")
    currency: str = Field(examples=["CLP"])
    expires_at: datetime = Field(
        description="Hasta cuándo se puede confirmar (UTC): lo que venza antes entre la "
        "transacción y el plazo de la orden"
    )


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    result: str = Field(
        description=(
            "ACCEPTED (orden pagada) o REJECTED (pago rechazado: la orden se cancela y libera su "
            "reserva)"
        ),
        examples=["ACCEPTED"],
    )
    payment_ref: str = Field(description="Referencia del pago en la pasarela")
    order: OrderOut


class DispatchIn(RequestBody):
    courier: str = Field(max_length=80, examples=["Chilexpress"])
    tracking_number: str = Field(max_length=80, examples=["CX123456789"])


class DeliveryFailureIn(RequestBody):
    reason: str = Field(
        description="LOST (el courier lo perdió), REFUSED (el cliente lo rechazó) o UNREACHABLE "
        "(dirección incorrecta o nadie que lo reciba)",
        examples=["UNREACHABLE"],
    )


class CartItemIn(RequestBody):
    sku: str = Field(examples=["TSH-001"])
    quantity: WholeNumber = Field(description="Unidades a agregar; debe ser positiva", examples=[1])


class QuantityIn(RequestBody):
    quantity: WholeNumber = Field(description="Nueva cantidad del ítem; al menos 1", examples=[3])


class PriceAcceptanceIn(RequestBody):
    price: str = Field(
        description="El precio nuevo que vio el cliente (`current_price`), como texto y en la "
        "moneda del producto",
        examples=["10990"],
    )


class CartItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity: int
    unit_price: str = Field(description="Precio que vio el cliente al agregarlo o aceptarlo")
    currency: str
    current_price: str = Field(description="Precio actual del catálogo")
    current_currency: str
    price_change: str | None = Field(
        description="UP si el precio subió, DOWN si bajó; null si sigue igual",
        examples=["UP"],
    )
    subtotal: str = Field(description="Cantidad por el precio que vio el cliente")


class CartOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    cart_id: str
    status: str = Field(examples=["ACTIVE"], description="ACTIVE o CHECKED_OUT")
    items: list[CartItemOut]
    total: str | None = Field(description="Suma con los precios que vio el cliente; null si vacío")
    currency: str | None
    expires_at: datetime = Field(description="Vence si no cambia antes de este instante (UTC)")
    order_id: str | None = Field(description="Orden que generó la compra, si ya se compró")
    price_changes: bool = Field(description="Hay precios que aceptar antes de comprar")

    @computed_field(  # type: ignore[prop-decorator]
        description="Segundos que quedan antes de que venza, calculados al responder; null si ya "
        "se compró. El panel cuenta hacia atrás desde aquí"
    )
    @property
    def seconds_left(self) -> int | None:
        if self.status != "ACTIVE":
            return None
        return seconds_until(self.expires_at)
