# mypy: ignore-errors
"""One short life of a host process, for row X4: runs scripts, closes the pool as asked, and exits.

Argument: `pause` (the helper), `at once` (no pause after closing) or `open` (exits with the pool open).
"""

import asyncio
import sys

from candidate import CLOSE_PAUSE_S, make_pool, run_script

how = sys.argv[1]


async def f(i):
    return i


async def main() -> None:
    async with make_pool(close_pause=CLOSE_PAUSE_S if how == "pause" else 0) as pool:
        for _ in range(3):
            await run_script(pool, "import asyncio\nawait asyncio.gather(*[f(i) for i in range(5)])", {"f": f}, "async def f(i: int) -> int: ...")
        if how == "open":
            sys.exit(0)


asyncio.run(main())
