"""Registro de la invocación y el resultado de cada caso de uso.

Cada caso de uso se decora con ``@logged_use_case("nombre")``. El decorador registra solo el
nombre, el resultado y la duración: nunca los argumentos, que pueden traer datos de clientes.
Los errores de dominio son resultados esperados (``WARNING`` con su tipo), igual que un almacén
que no responde (``StoreUnavailableError``: se reintenta o se informa con un 503); cualquier otra
excepción es una falla (``ERROR``). En ambos casos la excepción se vuelve a lanzar intacta.
"""

import functools
import logging
import time
from collections.abc import Callable

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.domain.errors import DomainError

logger = logging.getLogger("audit_catalog.use_cases")


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


def logged_use_case[**P, R](name: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Envuelve un caso de uso para registrar ``use_case.invoked`` y su resultado."""

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            logger.info("use_case.invoked", extra={"use_case": name})
            started = time.perf_counter()
            try:
                result = func(*args, **kwargs)
            except DomainError as error:
                logger.warning(
                    "use_case.failed",
                    extra={
                        "use_case": name,
                        "outcome": "domain_error",
                        "error_type": type(error).__name__,
                        "duration_ms": _elapsed_ms(started),
                    },
                )
                raise
            except StoreUnavailableError as error:
                logger.warning(
                    "use_case.failed",
                    extra={
                        "use_case": name,
                        "outcome": "store_unavailable",
                        "error_type": type(error).__name__,
                        "duration_ms": _elapsed_ms(started),
                    },
                )
                raise
            except Exception as error:
                logger.error(
                    "use_case.failed",
                    extra={
                        "use_case": name,
                        "outcome": "unexpected_error",
                        "error_type": type(error).__name__,
                        "duration_ms": _elapsed_ms(started),
                    },
                )
                raise
            logger.info(
                "use_case.succeeded",
                extra={"use_case": name, "outcome": "success", "duration_ms": _elapsed_ms(started)},
            )
            return result

        return wrapper

    return decorator
