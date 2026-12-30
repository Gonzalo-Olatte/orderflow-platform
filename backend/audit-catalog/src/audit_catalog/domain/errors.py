"""Errores de dominio de audit-catalog."""


class DomainError(Exception):
    """Base de todas las violaciones de reglas de negocio."""


class InvalidEventError(DomainError):
    """El evento no cumple las reglas de la auditoría y no se puede registrar."""


class OrderTimelineNotFoundError(DomainError):
    """No hay eventos registrados de esa orden: no existe o sus eventos todavía no llegan."""


class InvalidTenantError(DomainError):
    """El identificador del tenant no cumple las reglas."""


class InvalidBrandError(DomainError):
    """La marca trae un token desconocido, un valor inválido o un contraste insuficiente."""


class InvalidCatalogProductError(DomainError):
    """El SKU, un atributo o la imagen de un producto del catálogo no cumplen las reglas."""


class CatalogProductNotFoundError(DomainError):
    """El producto no está en el catálogo del tenant."""


class CatalogProductAlreadyExistsError(DomainError):
    """El producto ya está en el catálogo del tenant."""


class CatalogAttributeNotFoundError(DomainError):
    """El producto no tiene ese atributo."""


class CatalogUpdateConflictError(DomainError):
    """Otros cambios simultáneos al mismo producto impidieron guardar este: reintentar."""
