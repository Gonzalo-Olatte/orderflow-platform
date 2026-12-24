"""Un stack para todos los ataques y las opciones del fuzzing.

El fuzzing es reproducible: con la misma semilla y la misma cantidad de ejemplos genera los mismos
casos. ``SECURITY_FUZZ_SEED`` (un número, o ``random`` para sortear una) y
``SECURITY_FUZZ_EXAMPLES`` las cambian. La semilla, los casos generados y las fallas quedan en
``e2e/security-report/``.
"""

import hashlib
import json
import os
import random
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, Phase, given, seed, settings
from hypothesis.strategies import SearchStrategy
from pymongo import MongoClient

from tests.conftest import audit_database, orders_database, own_resources, stack_factory
from tests.security.support import HostilePublisher, Shop
from tests.stack import Stack

REPORT = Path(__file__).resolve().parents[2] / "security-report"
CATEGORIES = {
    "test_api_fuzz": "Fuzzing de las APIs",
    "test_message_fuzz": "Mensajes hostiles (RabbitMQ y WebSocket)",
    "test_business_abuse": "Abuso de reglas de negocio",
    "test_resource_limits": "Consumo de recursos",
    "test_foreign_origins": "Páginas de otros sitios",
}
_results: dict[str, Counter[str]] = {}
_saved: set[str] = set()


def _chosen_seed() -> int:
    chosen = os.environ.get("SECURITY_FUZZ_SEED", "").strip() or "314"
    return random.SystemRandom().randrange(2**32) if chosen == "random" else int(chosen)


FUZZ_SEED = _chosen_seed()
FUZZ_EXAMPLES = int(os.environ.get("SECURITY_FUZZ_EXAMPLES", "").strip() or 15)


class Fuzzer:
    """Corre un caso de prueba con muchos valores generados y anota cuáles fueron."""

    def __init__(self) -> None:
        self.generated: dict[str, dict[str, Any]] = {}

    def run(
        self,
        name: str,
        strategy: SearchStrategy[Any],
        attack: Callable[[Any], None],
        examples: int = FUZZ_EXAMPLES,
        shown: Callable[[Any], str] = repr,
    ) -> None:
        digest, count = hashlib.sha256(), 0

        def body(value: Any) -> None:
            nonlocal count
            count += 1
            digest.update(shown(value).encode("utf-8", "surrogatepass"))
            attack(value)

        fuzz = settings(
            max_examples=examples,
            deadline=None,  # un equipo lento no es una falla
            database=None,  # los casos dependen solo de la semilla
            phases=[Phase.generate, Phase.shrink],
            suppress_health_check=list(HealthCheck),
        )(given(value=strategy)(lambda value: body(value)))
        try:
            seed(FUZZ_SEED)(fuzz)()
        finally:
            self.generated[name] = {"cases": count, "sha256": digest.hexdigest()}


@pytest.fixture(scope="session")
def fuzzer() -> Iterator[Fuzzer]:
    fuzzer = Fuzzer()
    yield fuzzer
    run = {"seed": FUZZ_SEED, "examples": FUZZ_EXAMPLES, "generated": fuzzer.generated}
    REPORT.mkdir(exist_ok=True)
    (REPORT / "fuzz.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")


@pytest.fixture(scope="session")
def attacked(
    infra: dict[str, str],
    pythons: tuple[str, str],
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[Stack, Shop, MongoClient[dict[str, Any]]]]:
    resources, logs = own_resources(), tmp_path_factory.mktemp("logs")
    with (
        orders_database(infra, resources, pythons) as conninfo,
        audit_database(infra, resources) as mongo,
        stack_factory(infra, resources, pythons, logs) as build,
        build(expirer=True) as stack,
    ):
        yield stack, Shop(stack.orders_url, conninfo), mongo


@pytest.fixture
def stack(attacked: tuple[Stack, Shop, MongoClient[dict[str, Any]]]) -> Iterator[Stack]:
    """El stack atacado; al terminar cada prueba, todos sus procesos siguen vivos."""
    yield attacked[0]
    attacked[0].assert_alive()


@pytest.fixture
def shop(stack: Stack, attacked: tuple[Stack, Shop, MongoClient[dict[str, Any]]]) -> Iterator[Shop]:
    """La tienda atacada; al terminar cada prueba, stock, órdenes y pagos cuadran en la base."""
    yield attacked[1]
    attacked[1].assert_consistent()


@pytest.fixture
def events(stack: Stack, attacked: tuple[Stack, Shop, MongoClient[dict[str, Any]]]) -> Any:
    """La colección donde audit-catalog registra los eventos."""
    return attacked[2][stack.resources.mongo_db]["events"]


@pytest.fixture
def publisher(stack: Stack) -> HostilePublisher:
    return HostilePublisher(stack)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    module = Path(report.nodeid.split("::")[0]).stem
    if module not in CATEGORIES or (report.when != "call" and not report.failed):
        return
    _results.setdefault(module, Counter())[report.outcome] += 1
    if report.failed:
        REPORT.mkdir(exist_ok=True)
        name = "".join(c if c.isalnum() or c in "-_" else "_" for c in report.nodeid)[-150:]
        text = f"semilla={FUZZ_SEED} ejemplos={FUZZ_EXAMPLES}\n\n{report.longreprtext}\n"
        # Los subtests de una prueba comparten nombre: la primera falla reemplaza el archivo de la
        # corrida anterior y las demás se agregan.
        mode = "a" if name in _saved else "w"
        _saved.add(name)
        with (REPORT / f"{name}.txt").open(mode, encoding="utf-8", errors="replace") as file:
            file.write(text)


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if not _results:
        return
    terminalreporter.section("seguridad por categoría")
    for module, title in CATEGORIES.items():
        counts = _results.get(module, Counter())
        verdict = "FALLA" if counts["failed"] else "ok" if counts["passed"] else "no corrió"
        terminalreporter.line(
            f"{title:<44} {verdict:<9} {counts['passed']} pasan, {counts['failed']} fallan"
        )
    terminalreporter.line(f"Fuzzing: semilla {FUZZ_SEED}, {FUZZ_EXAMPLES} ejemplos por operación")
