import asyncio
import time

from audit_catalog.infrastructure.api.health import Health, check_health


async def answers() -> None:
    return None


async def refuses() -> None:
    raise ConnectionRefusedError("no responde")


async def hangs() -> None:
    await asyncio.sleep(60)


def test_everything_up_is_ok(json_logs):
    health = asyncio.run(check_health({"mongodb": answers, "rabbitmq": answers}))
    assert health == Health(status="ok", dependencies={"mongodb": "up", "rabbitmq": "up"})
    assert [line for line in json_logs() if line["logger"] == "audit_catalog.health"] == []


def test_each_dependency_is_reported_on_its_own(json_logs):
    health = asyncio.run(check_health({"mongodb": answers, "rabbitmq": refuses}))
    assert health == Health(status="degraded", dependencies={"mongodb": "up", "rabbitmq": "down"})
    [line] = [line for line in json_logs() if line["logger"] == "audit_catalog.health"]
    assert (line["level"], line["dependency"], line["error"]) == (
        "WARNING",
        "rabbitmq",
        "no responde",
    )


def test_a_dependency_that_hangs_is_down(json_logs):
    started = time.perf_counter()
    health = asyncio.run(check_health({"mongodb": hangs, "rabbitmq": answers}, timeout=0.05))
    assert time.perf_counter() - started < 5
    assert health.dependencies == {"mongodb": "down", "rabbitmq": "up"}
    assert "TimeoutError" in [line.get("error") for line in json_logs()]
