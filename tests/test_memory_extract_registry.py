import asyncio

import pytest
from loguru import logger

from ziro.memory.extract import drain_extractions, pending_extractions, schedule_extraction


@pytest.fixture
def caplog_loguru():
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    yield messages
    logger.remove(sink)


async def test_schedule_returns_immediately_and_drain_awaits():
    done = asyncio.Event()

    async def job():
        await asyncio.sleep(0.05)
        done.set()

    schedule_extraction("t1", job())
    assert pending_extractions("t1") == 1 and not done.is_set()
    await drain_extractions()
    assert done.is_set() and pending_extractions() == 0


async def test_drain_cancels_quietly():
    schedule_extraction("t1", asyncio.sleep(30))
    await drain_extractions(timeout=0.05)
    assert pending_extractions() == 0


async def test_failure_and_timeout_only_warn(caplog_loguru):
    async def boom():
        raise ValueError("x")

    schedule_extraction("t1", boom())
    schedule_extraction("t1", asyncio.sleep(5), timeout=0.01)
    await drain_extractions()
    assert pending_extractions() == 0 and len(caplog_loguru) == 2


async def test_drain_by_thread_leaves_other_threads():
    schedule_extraction("a", asyncio.sleep(0.01))
    schedule_extraction("b", asyncio.sleep(30))
    await drain_extractions("a", timeout=1)
    assert pending_extractions("a") == 0 and pending_extractions("b") == 1
    await drain_extractions(timeout=0.01)


def test_no_task_destroyed_message(capfd):
    async def main():
        schedule_extraction("t", asyncio.sleep(30))
        await drain_extractions(timeout=0.05)

    asyncio.run(main())
    assert capfd.readouterr().err == ""
