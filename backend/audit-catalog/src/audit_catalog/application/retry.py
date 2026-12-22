"""Política de reintentos: cuántos, y cuánto esperar antes de cada uno."""

from dataclasses import dataclass

DEFAULT_MAX_RETRIES = 30
DEFAULT_FIRST_DELAY_SECONDS = 1.0
DEFAULT_MAX_DELAY_SECONDS = 60.0


@dataclass(frozen=True, slots=True, kw_only=True)
class RetryPolicy:
    """Espera exponencial con tope.

    ``max_retries`` no cuenta el primer intento: con 30, un mensaje se intenta 31 veces. Los
    valores por defecto esperan 1, 2, 4... 32 y luego 60 segundos: cubren al menos 25 minutos
    de caída, y al volver MongoDB ningún mensaje espera más de un minuto.
    """

    max_retries: int = DEFAULT_MAX_RETRIES
    first_delay: float = DEFAULT_FIRST_DELAY_SECONDS
    max_delay: float = DEFAULT_MAX_DELAY_SECONDS

    @property
    def delays(self) -> tuple[float, ...]:
        """Segundos de espera antes de cada reintento, en orden."""
        return tuple(min(self.first_delay * 2**n, self.max_delay) for n in range(self.max_retries))

    def delay_after(self, retries: int) -> float | None:
        """Espera antes del siguiente reintento; ``None`` si ya se hicieron todos."""
        return self.delays[retries] if retries < self.max_retries else None
