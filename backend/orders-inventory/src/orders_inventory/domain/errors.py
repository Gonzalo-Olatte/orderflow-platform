"""Errores de dominio de orders-inventory."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from orders_inventory.domain.cart import PriceChange


class DomainError(Exception):
    """Base de todas las violaciones de reglas de negocio."""


class InvalidSkuError(DomainError):
    """El SKU no cumple el formato permitido."""


class InvalidQuantityError(DomainError):
    """La cantidad es negativa, no entera o no es válida para la operación."""


class InvalidMoneyError(DomainError):
    """El importe o la moneda no son válidos."""


class CurrencyMismatchError(DomainError):
    """Se intentó operar importes con monedas distintas."""


class InvalidProductError(DomainError):
    """Los datos del producto no son válidos."""


class InsufficientStockError(DomainError):
    """No hay stock disponible suficiente para la operación."""


class InvalidStockOperationError(DomainError):
    """La operación dejaría el stock en un estado inconsistente."""


class InvalidTenantError(DomainError):
    """El identificador o alguna política del tenant no es válida."""


class TenantNotFoundError(DomainError):
    """Se referencia un tenant que no existe."""


class TenantAlreadyExistsError(DomainError):
    """Ya hay un tenant con ese identificador; su moneda quedó fija al crearlo."""


class InvalidOrderError(DomainError):
    """La orden o alguna de sus líneas no es válida."""


class InvalidOrderTransitionError(DomainError):
    """El cambio de estado no está permitido desde el estado actual."""


class ProductNotFoundError(DomainError):
    """Se referencia un SKU que no existe en el catálogo."""


class RetractPeriodExpiredError(DomainError):
    """El plazo del derecho a retracto ya terminó."""


class InvalidCartError(DomainError):
    """El carrito o alguno de sus ítems no es válido."""


class InvalidCartStateError(DomainError):
    """La acción no está permitida en el estado actual del carrito."""


class CartExpiredError(DomainError):
    """El carrito venció: ya no acepta cambios ni se puede comprar."""


class CartPriceChangedError(DomainError):
    """Algún precio cambió desde que el cliente lo vio: no se compra ni se acepta sin verlo."""

    def __init__(self, cart_id: str, changes: "tuple[PriceChange, ...]") -> None:
        self.cart_id = cart_id
        self.changes = changes
        detail = "; ".join(str(change) for change in changes)
        super().__init__(f"Cambió el precio en el carrito {cart_id}: {detail}")


class ProductAlreadyExistsError(DomainError):
    """Ya hay un producto con ese SKU en el catálogo."""


class OrderNotFoundError(DomainError):
    """Se referencia una orden que no existe."""


class CartNotFoundError(DomainError):
    """Se referencia un carrito que no existe."""


class PaymentConflictError(DomainError):
    """La transacción es de otra orden, o el cliente ya la respondió."""


class PaymentMismatchError(DomainError):
    """La pasarela informó un pago que no es el que la tienda creó: hay que revisarlo a mano."""


class PaymentInProgressError(DomainError):
    """La orden tiene un pago en curso: hasta conocer su resultado no se paga, cancela ni vence."""
