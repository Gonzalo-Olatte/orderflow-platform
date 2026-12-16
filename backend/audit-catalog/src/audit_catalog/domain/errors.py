"""Errores de dominio de audit-catalog."""


class DomainError(Exception):
    """Base de todas las violaciones de reglas de negocio."""


class InvalidEventError(DomainError):
    """El evento no cumple las reglas de la auditoría y no se puede registrar."""


class OrderTimelineNotFoundError(DomainError):
    """No hay eventos registrados de esa orden: no existe o sus eventos todavía no llegan."""


class InvalidCatalogProductError(DomainError):
    """El tenant, el SKU o un atributo del catálogo no cumplen las reglas."""


class CatalogProductNotFoundError(DomainError):
    """El producto no está en el catálogo del tenant."""


class CatalogProductAlreadyExistsError(DomainError):
    """El producto ya está en el catálogo del tenant."""


class CatalogAttributeNotFoundError(DomainError):
    """El producto no tiene ese atributo."""


class CatalogUpdateConflictError(DomainError):
    """Otros cambios simultáneos al mismo producto impidieron guardar este: reintentar."""
