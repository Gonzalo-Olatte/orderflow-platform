"""Errores de dominio de audit-catalog."""


class DomainError(Exception):
    """Base de todas las violaciones de reglas de negocio."""


class InvalidEventError(DomainError):
    """El evento no cumple las reglas de la auditoría y no se puede registrar."""
