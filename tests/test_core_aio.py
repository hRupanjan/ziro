import functools
import threading

from ziro.core.aio import call


async def test_coroutine_function_runs_on_loop():
    loop_thread = threading.get_ident()

    async def f(x: int) -> tuple[int, int]:
        return x, threading.get_ident()

    assert await call(f, 2) == (2, loop_thread)


async def test_sync_function_runs_in_worker_thread():
    loop_thread = threading.get_ident()

    def f(x: int) -> tuple[int, int]:
        return x * 2, threading.get_ident()

    value, thread_id = await call(f, 3)
    assert value == 6 and thread_id != loop_thread


async def test_partial_of_async_is_awaited():
    async def f(x: int) -> int:
        return x + 1

    assert await call(functools.partial(f, 1)) == 2
