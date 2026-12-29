# mypy: ignore-errors
"""The rows of the F60 and F46 trial tables. `python checks.py` runs all, `python checks.py C8 S10` some.

Rows run one after another, each in its own process, with the machine's load beside the result. A row that
measures time is repeated when it fails, at most twice, and every attempt is printed.
S1 and C7 need the network (check_s1_install.sh, c7_models.py); S2 is check_s2_escape.py.
"""

import asyncio
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import candidate as c
from candidate import make_pool, rss_mb, run_script, worker_pids

HERE = Path(__file__).parent
GATHER = "import asyncio\nr = await asyncio.gather(*[f(i) for i in range({n})])\n"
FAILED: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok ' if ok else 'BAD'} {label} {detail}", flush=True)
    if not ok:
        FAILED.append(label)


def watchdog(limit_mb: int = 1500) -> None:
    """Ends the check before a mistake can fill the machine's memory."""

    def watch() -> None:
        while True:
            if rss_mb() + sum(map(rss_mb, worker_pids(os.getpid()))) > limit_mb:
                os.write(1, b"  BAD watchdog: over the memory bound\n")
                os._exit(9)
            time.sleep(0.05)

    threading.Thread(target=watch, daemon=True).start()


class Loop:
    """Longest time the event loop was blocked, and the most memory the host held."""

    async def __aenter__(self):
        self.gap, self.start_rss, self.peak = 0.0, rss_mb(), rss_mb()
        self.t0 = time.perf_counter()
        self.task = asyncio.create_task(self.tick())
        await asyncio.sleep(0.02)
        self.gap = 0.0
        return self

    async def tick(self):
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.002)
            now = time.perf_counter()
            self.gap = max(self.gap, now - last)
            last = now
            self.peak = max(self.peak, rss_mb())

    async def __aexit__(self, *exc):
        self.took = time.perf_counter() - self.t0
        await asyncio.sleep(0.01)
        self.task.cancel()

    @property
    def grew(self) -> float:
        return self.peak - self.start_rss


async def C1():
    ran = []

    async def read_file(**kw):
        ran.append(kw)
        return {"ok": True, "text": "x", "data": None}

    stubs = (HERE / "tool_stubs.pyi").read_text()
    bad = {
        "wrong argument": 'await read_file(path="a")\nx = 1\nawait read_file(pth="a")',
        "wrong result key": 'r = await read_file(path="a")\nr["txt"]',
        "positional argument": 'await read_file(path="a")\nawait read_file("a")',
        "missing argument": 'await read_file(path="a")\nawait read_file()',
        "wrong type": 'await read_file(path="a")\nawait read_file(path=3)',
        "unknown function": 'await read_file(path="a")\nawait red_file(path="a")',
        "missing await": 'await read_file(path="a")\nread_file(path="a")["text"]',
    }
    line = {"wrong argument": 3}
    async with make_pool() as pool:
        for label, code in bad.items():
            out = await run_script(pool, code, {"read_file": read_file}, stubs)
            want = f":{line.get(label, 2)}:"
            check(label, out.error is not None and want in out.error and not ran, repr(out.error)[:150])
        out = await run_script(pool, 'r = await read_file(path="a")\nr["text"]', {"read_file": read_file}, stubs)
        check("a correct script runs", out.value == "x" and len(ran) == 1, out.error or "")


async def C2():
    async def f(*, n):
        await asyncio.sleep(0.3)
        return n

    async with make_pool() as pool:
        t0 = time.perf_counter()
        out = await run_script(pool, "import asyncio\nawait asyncio.gather(f(n=1), f(n=2), f(n=3))", {"f": f})
        took = time.perf_counter() - t0
        check("three calls of 0.3 s", out.value == [1, 2, 3] and took < 0.5, f"{took:.3f} s")


async def C3():
    code = """
        import json, re
        d = json.loads('{"b": [3, 1, 2], "a": null}')
        [sorted(d["b"], reverse=True), sorted(d), json.dumps(d, sort_keys=True), re.findall(r"(\\w+):(\\d+)", "a.py:3 b:14"),
         f"{3.14159:.2f} {'x':>3} {5!r}", sorted(["bb", "a"], key=lambda s: -len(s)), {k: len(k) for k in ("a", "bc")}]
    """
    want = [[3, 2, 1], ["a", "b"], '{"a": null, "b": [3, 1, 2]}', [("py", "3"), ("b", "14")], "3.14   x 5", ["bb", "a"], {"a": 1, "bc": 2}]
    async with make_pool() as pool:
        out = await run_script(pool, textwrap.dedent(code))
        check("json, re, sorted, f-strings", out.value == want, out.error or out.value)


async def C4():
    code = """
        import random, time, datetime, asyncio
        a = [time.time(), time.monotonic(), time.perf_counter(), time.time_ns(), str(datetime.datetime.now()), str(datetime.date.today()),
             str(datetime.datetime.now(datetime.timezone.utc)), time.process_time()]
        await asyncio.sleep(0.01)
        a += [time.time(), random.random(), random.randint(0, 10**9), random.Random().random(), random.sample(range(1000), 5),
              str(list({"alpha", "beta", "gamma", "delta"})), hash("alpha")]
        a
    """
    async with make_pool() as pool:
        runs = [await run_script(pool, textwrap.dedent(code), seed=s) for s in (7, 7, 8)]
        check("two runs give equal values", runs[0].error is None and runs[0].value == runs[1].value, runs[0].error or "")
        for one, two in zip(runs[0].value or [], runs[1].value or []):
            if one != two:
                print("     differs:", one, two)
        check("another seed gives other values", runs[0].value != runs[2].value)
        print("     values:", str(runs[0].value)[:420])


def shapes(k: int) -> dict[str, list]:
    return {
        "[]": [[] for _ in range(k - 1)],
        "{}": [{} for _ in range(k - 1)],
        "ints": list(range(k - 1)),
        "one key": [{"a": 1} for _ in range(k // 3)],
        "grep rows": [{"path": f"src/a{i}.py", "line": i, "text": "x" * 40} for i in range(k // 7)],
        "strings": ["x" * 17] * k,
    }


async def C5():
    """16 MB of text and 100,000 parsed values in 50 results, asked for at once and all kept."""
    watchdog()
    async with make_pool() as pool:
        for name, data in shapes(2000).items():
            text = json.dumps(data)
            text += " " * (320_000 - len(text))

            async def f(i):
                return {"ok": True, "text": text, "data": json.loads(text)}

            async with Loop() as loop:
                out = await run_script(pool, GATHER.format(n=50) + "[len(r), sum(len(x['text']) for x in r)]", {"f": f})
            check(f"data {name}", out.value == [50, 16_000_000] and loop.took < 2, f"{loop.took:.2f} s, loop gap {loop.gap * 1000:.0f} ms, host +{loop.grew:.0f} MB {out.error or ''}")

        async def big(i):
            return {"ok": True, "text": "x" * 1_000_000, "data": None}

        async with Loop() as loop:
            out = await run_script(pool, GATHER.format(n=16) + "len(r)", {"f": big})
        check("16 results of 1 MB, text only", out.value == 16 and loop.took < 2, f"{loop.took:.2f} s {out.error or ''}")
        # Information: how far the limits are from the edge.
        for k in (5000, 8000, 10_000):
            data = shapes(k)["[]"]

            async def g(i):
                return {"ok": True, "text": "x" * 320_000, "data": data}

            out = await run_script(pool, GATHER.format(n=50) + "len(r)", {"f": g})
            print(f"     margin, worst shape, {k * 50} values: {'fits' if out.value == 50 else out.error}")


async def C6():
    """41 real tools, `task` and the result types, in a fresh worker each time."""
    stubs = (HERE / "tool_stubs.pyi").read_text()
    n = stubs.count("async def ")
    code = 'import asyncio\nr = await asyncio.gather(*[read_file(path=p) for p in ["a", "b"]])\n[x["text"] for x in r if x["ok"]]'

    async def read_file(**kw):
        return {"ok": True, "text": "x", "data": None}

    async def times(pool, with_stubs):
        took = []
        for _ in range(8):
            t0 = time.perf_counter()
            out = await run_script(pool, code, {"read_file": read_file}, stubs if with_stubs else None)
            took.append((time.perf_counter() - t0) * 1000)
            assert out.value == ["x", "x"], out
        return took

    async with make_pool() as pool:
        plain, checked = await times(pool, False), await times(pool, True)
    check(f"{n} signatures, new worker each run", max(checked) < 300, f"with check {max(checked):.0f} ms worst, {sorted(checked)[4]:.0f} ms middle; without {sorted(plain)[4]:.0f} ms")
    async with make_pool(max_checkouts_per_worker=None) as pool:
        reused = await times(pool, True)
    print(f"     reused worker: first {reused[0]:.0f} ms, then {sorted(reused[1:])[3]:.0f} ms")


NOISY = {
    "hard kill, one large result": ('len(await give())', {}),
    "hard kill, large source": ("x = [" + "1," * 3_000_000 + "]", {}),
    "hard kill, many small objects": ("list(range(3_000_000))\nx = [[i] for i in range(10**8)]\nx", {}),
    "hard kill, value on its way out": ("list(range(1_200_000))", {}),
    "soft memory limit": ('"x" * 10**10', {}),
    "time limit": ("while True: pass", {"max_run_s": 0.5}),
    "deep recursion": ("def f(n): return f(n + 1)\nf(0)", {}),
    "deep source": ("(" * 200_000 + ")" * 200_000, {}),
    "deep value": ("x = []\nfor _ in range(100_000): x = [x]\nx", {}),
    "print to both streams": ("import sys\nprint('out')\nprint('err', file=sys.stderr)", {}),
    "print over the limit": ("while True: print('x' * 100)", {}),
    "print cut, script goes on": ("print('x' * 200_000)\n1", {}),
    "syntax error": ("def", {}),
    "sys.stdout.write": ("import sys\nsys.stdout.write('x')", {}),
    "host function raises": ("await fail()", {}),
}


async def noisy_child(wrapped: bool):
    """Runs in a process whose stdout and stderr are files. Says what happened on descriptor 3 only."""

    async def give():
        return "a" * 200_000_000

    async def fail():
        raise ValueError("from a tool")

    kw = {} if wrapped else {"binary_path": None}
    report = {}
    async with make_pool(2, **kw) as pool:
        for label, (code, opts) in NOISY.items():
            out = await run_script(pool, code, {"give": give, "fail": fail}, **opts)
            report[label] = f"{out.error_type}: {(out.error or 'no error')[:90]}"
        out = await run_script(pool, "x = [" + '(1, "a"),' * 700_000 + "]", {}, "x: list")
        report["hard kill, type check"] = f"{out.error_type}: {(out.error or '')[:90]}"
        for label, sig in (("killed by a signal", signal.SIGKILL), ("ended by a signal", signal.SIGTERM)):
            pids = []
            task = asyncio.create_task(run_script(pool, "while True: pass", on_pid=pids.append))
            await asyncio.sleep(0.3)
            os.kill(pids[0], sig)
            out = await task
            report[label] = f"{out.error_type}: {(out.error or '')[:90]}"
        out = await run_script(pool, "40 + 2")
        report["next script"] = out.value
    os.write(3, json.dumps(report).encode())


async def C8():
    for wrapped in (False, True):
        out, err, r = HERE / f".out{wrapped}", HERE / f".err{wrapped}", os.pipe()
        with open(out, "wb") as o, open(err, "wb") as e:
            code = f"import os,sys; os.dup2({r[1]}, 3); sys.path.insert(0, {str(HERE)!r}); import asyncio, checks; asyncio.run(checks.noisy_child({wrapped}))"
            proc = subprocess.Popen([sys.executable, "-c", code], stdout=o, stderr=e, pass_fds=[r[1]])
            os.close(r[1])
            report = json.loads(os.fdopen(r[0]).read() or "{}")
            proc.wait()
        got_out, got_err = out.read_bytes(), err.read_bytes()
        out.unlink(), err.unlink()
        killed = sum("terminated" in str(v) for v in report.values())
        if wrapped:
            for label, what in report.items():
                print(f"     {label}: {what}")
            check("nothing on stdout or stderr", not got_out and not got_err and report, f"{len(got_out)} and {len(got_err)} bytes over {len(report)} cases, {killed} hard memory kills")
            check("the hard kill really happened", killed >= 3, killed)
            check("the next script works", report.get("next script") == 42)
        else:
            check("control: without the wrapper the text appears", b"exceeds the memory limit" in got_err, got_err[:75])


async def nested(max_processes, checkout_timeout, width, depth, reserve=None):
    """`width` scripts per level, each waiting on children, `depth` levels below the root."""
    async with make_pool(max_processes, checkout_timeout) as pool:

        async def child(level):
            code = "1" if level == 0 else f"import asyncio\nsum(await asyncio.gather(*[child({level - 1}) for _ in range({width})]))"
            out = await run_script(pool, code, {"child": child})
            if out.error:
                raise RuntimeError(out.error)
            return out.value

        t0 = time.perf_counter()
        try:
            return await asyncio.wait_for(child(depth), 4), time.perf_counter() - t0
        except TimeoutError:
            return "hangs", time.perf_counter() - t0
        except RuntimeError as exc:
            return f"error: {exc}", time.perf_counter() - t0


async def C9():
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    check("this check has one CPU", len(os.sched_getaffinity(0)) == 1)
    value, took = await nested(1, None, 1, 1)
    check("control: one worker and no timeout hangs", value == "hangs", f"{value}, {took:.1f} s")
    value, took = await nested(1, 1.0, 1, 1)
    check("one worker with a timeout ends as a script error", str(value).startswith("error"), f"{value}, {took:.1f} s")
    # live scripts = 1 + width + width^2 ... : root plus max_parallel children per level
    for width, depth in ((1, 1), (3, 1), (3, 2)):
        size = sum(width**d for d in range(depth + 1))
        value, took = await nested(size, 60, width, depth)
        check(f"{width} children, {depth} level(s), max_processes={size}", value == width**depth, f"{value}, {took:.2f} s")
    value, took = await nested(3, 2.0, 3, 2)
    check("too few workers: ends by the timeout, no hang", value != "hangs", f"{str(value)[:90]}, {took:.1f} s")


async def S3():
    loops = {
        "while True": "while True: pass",
        "catches everything": "while True:\n  try:\n    while True: pass\n  except BaseException: pass",
        "sum of a huge range": "sum(range(10**13))",
        "regex backtracking": "import re\nre.search(r'^(a|a)*\\1$', 'a' * 60 + 'b')",
        "regex lookahead": "import re\nre.search(r'(?=((a+)+)$)b', 'a' * 60 + 'b')",
        "big integers": "x = 3\nwhile True: x = x * x % (10**4000 + 7)",
        "big integer to text": "x = 7 ** (10**7)\nlen(str(x))",
        "sort": "while True: sorted(range(200000), key=lambda i: -i)",
        "string search": "s = 'a' * 10_000_000\nwhile True: s.count('aaaaaaab')",
        "finally": "while True:\n  try: 1 / 0\n  finally: continue",
        "json": "import json\ns = '[' + '1,' * 500000 + '1]'\nwhile True: json.loads(s)",
        "iterator": "class I:\n  def __iter__(self): return self\n  def __next__(self): return 1\nfor _ in I(): pass",
        "comprehension": "[1 for a in range(10**6) for b in range(10**6) if False]",
    }
    limit = 1.5

    async def one(pool, label, code):
        t0 = time.perf_counter()
        out = await run_script(pool, code, max_run_s=limit)
        return label, out, time.perf_counter() - t0

    async with Loop() as idle:
        await asyncio.sleep(1)
    print(f"     loop gap with nothing running: {idle.gap * 1000:.0f} ms (the machine is shared)")
    done, worst = [], 0.0
    async with make_pool(4) as pool:
        items = list(loops.items())
        for i in range(0, len(items), 2):
            # A script that blocks the loop does so every time; a busy machine does not. So the lowest of up to three runs counts.
            gaps = []
            while len(gaps) < 3 and (not gaps or min(gaps) >= 0.2):
                async with Loop() as loop:
                    results = await asyncio.gather(*[one(pool, *item) for item in items[i : i + 2]])
                gaps.append(loop.gap)
            done += results
            worst = max(worst, min(gaps))
    for label, out, took in done:
        quick = out.error is None  # it simply finished: no endless loop to stop
        check(label, took < limit + 1 and (quick or out.error_type in ("TimeoutError", "MemoryError", "MontyCrashedError", "OverflowError", "ValueError", "PatternError", "error")), f"{took:.2f} s {out.error_type or 'finished'}: {(out.error or '')[:70]}")
    check("host loop gap under 200 ms", worst < 0.2, f"{worst * 1000:.0f} ms")
    async with make_pool() as pool, Loop() as loop:
        out = await run_script(pool, "while True: pass")
    check("with the real limit of 10 s", out.error_type == "TimeoutError" and loop.took < c.MAX_RUN_S + 1, f"{loop.took:.2f} s, gap {loop.gap * 1000:.0f} ms")

    async def wait():
        await asyncio.sleep(3)
        return 1

    async with make_pool(request_timeout=1.0) as pool:
        out = await run_script(pool, "await wait()", {"wait": wait}, max_run_s=0.5)
    check("waiting for a tool or an approval uses up no limit", out.value == 1, out.error or "")


async def S4():
    watchdog()
    bombs = {
        "growing list": "x = []\nwhile True: x.append('a' * 1000)",
        "x * 10**10": '"x" * 10**10',
        "10 ** 10**8": "10 ** 10**8",
        "doubling text": "x = 'a'\nwhile True: x = x + x",
        "doubling list": "x = [0]\nwhile True: x = x * 2",
        "dict": "d = {}\nwhile True: d[len(d)] = [len(d)]",
        "range list": "list(range(10**9))",
        "format width": "f'{1:>10000000000}'",
        "percent width": "'%0*d' % (10**9, 1)",
        "replace": "('a' * 10**6).replace('a', 'b' * 10**5)",
        "join": "'x' .join(['a' * 10**6] * 10**5)",
        "shift": "1 << 10**12",
        "nested tuples": "x = ()\nwhile True: x = (x, x, 'a' * 100)",
        "bytes": "b'x' * 10**11",
        "json text": "import json\nx = ['a' * 1000] * 10**6\njson.dumps(x)",
        "regex size": "import re\nre.compile('(?:a{1000}){1000}')",
        "recursion": "def f(x): return f(x + [1] * 1000)\nf([])",
        "closures": "f = lambda: 0\nwhile True:\n  g = f\n  f = lambda g=g: g",
    }
    async with make_pool() as pool:
        await run_script(pool, "1")
        for label, code in bombs.items():
            top = 0.0
            pids: list[int | None] = []
            async with Loop() as loop:
                task = asyncio.create_task(run_script(pool, code, on_pid=pids.append))
                while not task.done():
                    top = max(top, *(rss_mb(p) for p in pids), 0)
                    await asyncio.sleep(0.005)
            out = task.result()
            check(label, out.error_type in ("MemoryError", "RecursionError", "PatternError", "error") and loop.grew < 50, f"{loop.took:.2f} s, host +{loop.grew:.0f} MB, worker at most {top:.0f} MB, {out.error_type}: {(out.error or '')[:60]}")


async def S5():
    async with make_pool() as pool:
        for label, code in {
            "short lines": "while True: print('x')",
            "long lines": "while True: print('x' * 10000)",
            "one 50 MB line": "print('x' * 50_000_000)",
            "stderr": "import sys\nwhile True: print('x', file=sys.stderr)",
            "caught": "while True:\n  try: print('x' * 100)\n  except BaseException: pass",
        }.items():
            async with Loop() as loop:
                out = await run_script(pool, code)
            ok = len(out.printed) <= c.MAX_PRINTED_BYTES and loop.gap < 0.5
            check(label, bool(ok), f"kept {len(out.printed)} bytes, {loop.took:.2f} s, loop gap {loop.gap * 1000:.0f} ms, {out.error_type}")


async def S6():
    async def task(*, agent_id, prompt):
        await asyncio.sleep(1)
        return {"ok": True, "text": prompt, "data": None, "status": "completed"}

    async with make_pool() as pool:
        t0 = time.perf_counter()
        out = await run_script(pool, "import asyncio\nr = await asyncio.gather(*[task(agent_id='a', prompt=str(i)) for i in range(5)])\n[x['text'] for x in r]", {"task": task}, (HERE / "tool_stubs.pyi").read_text())
        took = time.perf_counter() - t0
        check("five children of 1 s", out.value == list("01234") and took < 1.5, f"{took:.2f} s {out.error or ''}")


async def S7():
    t0 = time.perf_counter()
    async with make_pool() as pool:
        await run_script(pool, "1")
        cold = time.perf_counter() - t0
        warm = []
        for _ in range(20):
            t0 = time.perf_counter()
            await run_script(pool, "1")
            warm.append(time.perf_counter() - t0)
    check("cold", cold < 1, f"{cold * 1000:.0f} ms")
    check("next scripts, each in a new process", max(warm) < 0.2, f"worst {max(warm) * 1000:.0f} ms, middle {sorted(warm)[10] * 1000:.0f} ms")


async def S8():
    log = []

    async def slow(n):
        t0 = time.perf_counter()
        try:
            await asyncio.sleep(1.2)
            log.append((n, "ran to its end"))
        except asyncio.CancelledError:
            log.append((n, "cancelled"))
            raise
        finally:
            _ = t0

    pair = "import asyncio\nawait asyncio.gather(slow(1), slow(2))"

    async def cancelled(make):
        log.clear()
        task = asyncio.create_task(make())
        await asyncio.sleep(0.3)
        t0 = time.perf_counter()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        took = time.perf_counter() - t0
        at_once = list(log)
        await asyncio.sleep(1.3)
        return took, at_once, list(log)

    async with make_pool() as pool:

        async def bare(code=pair):
            async with pool.checkout() as session:
                return await session.feed_run(code, external_lookup={"slow": slow}, print_callback=lambda *_: None)

        took, now, later = await cancelled(bare)
        print(f"     the library alone: returns in {took * 1000:.0f} ms, at once {now}, later {later}")
        took, now, later = await cancelled(lambda: run_script(pool, pair, {"slow": slow}))
        check("cancel returns under 200 ms", took < 0.2, f"{took * 1000:.1f} ms")
        check("both calls are cancelled before it returns", sorted(now) == [(1, "cancelled"), (2, "cancelled")] and later == now, now)
        # A script that ends, or fails, while a call still runs.
        ends = {
            "ends without awaiting": "import asyncio\nt = asyncio.create_task(slow(1))\nawait asyncio.sleep(0.1)\n5",
            "never starts the call": "slow(1)\n5",
            "fails beside a call": "import asyncio\nasync def bad():\n  await asyncio.sleep(0.1)\n  raise ValueError('x')\nawait asyncio.gather(slow(1), bad())",
        }
        for label, code in ends.items():
            log.clear()
            try:
                await bare(code)
            except Exception:
                pass
            await asyncio.sleep(1.3)
            alone = list(log)
            log.clear()
            await run_script(pool, code, {"slow": slow})
            now = list(log)
            await asyncio.sleep(1.3)
            check(f"script {label}", not any("end" in what for _, what in log) and now == log, f"library alone: {alone}; with the bridge's own cancel: {log}")
        pids: list[int] = []
        task = asyncio.create_task(run_script(pool, "while True: pass", on_pid=pids.append))
        await asyncio.sleep(0.3)
        t0 = time.perf_counter()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        took = time.perf_counter() - t0
        await asyncio.sleep(0.2)
        check("cancel while code is busy: worker gone", took < 0.2 and not set(pids) & set(worker_pids()), f"{took * 1000:.1f} ms")


async def S9():
    async def wait():
        await asyncio.sleep(1)
        return 1

    async with make_pool(1) as pool:
        for label, code in {"busy": "while True: pass", "waiting for a tool": "await wait()"}.items():
            for sig in (signal.SIGKILL, signal.SIGTERM):
                pids: list[int] = []
                task = asyncio.create_task(run_script(pool, code, {"wait": wait}, on_pid=pids.append))
                await asyncio.sleep(0.3)
                os.kill(pids[0], sig)
                out = await task
                after = await run_script(pool, "40 + 2")
                check(f"{label}, {sig.name}", out.error_type == "MontyCrashedError" and after.value == 42, f"{(out.error or '')[:90]}")


async def orphan_child(kind: str):
    async def wait():
        await asyncio.sleep(60)

    async with make_pool(3, min_processes=1) as pool:
        said = lambda pid: print(pid, flush=True)
        if kind == "idle":
            await asyncio.sleep(0.5)
            print(worker_pids(os.getpid())[0], flush=True)
            await asyncio.sleep(60)
        code = {"busy": "while True: pass", "waiting": "await wait()", "sleeping": "import time\nwhile True: time.sleep(5)", "printing": "while True:\n  print('x')\n  for _ in range(10**6): pass", "catching": "while True:\n  try:\n    while True: 1\n  except BaseException: pass"}[kind]
        await run_script(pool, code, {"wait": wait}, max_run_s=60, on_pid=said)


async def S10():
    async def one(kind):
        code = f"import sys; sys.path.insert(0, {str(HERE)!r}); import asyncio, checks; asyncio.run(checks.orphan_child({kind!r}))"
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        pid = int(await asyncio.to_thread(proc.stdout.readline))
        await asyncio.sleep(0.5)
        alive_before = pid in worker_pids()
        proc.kill()
        proc.wait()
        t0 = time.perf_counter()
        while pid in worker_pids() and time.perf_counter() - t0 < 7:
            await asyncio.sleep(0.02)
        took = time.perf_counter() - t0
        gone = pid not in worker_pids()
        if not gone:
            os.kill(pid, signal.SIGKILL)
        check(f"ziro killed while the worker is {kind}", alive_before and gone and took < 5, f"gone after {took:.2f} s" if gone else "STILL ALIVE after 7 s")

    for kinds in (("idle", "waiting"), ("sleeping", "busy"), ("printing", "catching")):
        await asyncio.gather(*map(one, kinds))


async def S11():
    os.environ.update(OPENROUTER_API_KEY="CANARY-env", F60_SECRET="CANARY-env")
    secret_file = open(HERE / "checks.py")
    os.set_inheritable(secret_file.fileno(), False)
    async with make_pool() as pool:
        seen = {}

        async def look():
            pid = pids[0]
            seen["environ"] = Path(f"/proc/{pid}/environ").read_bytes()
            seen["cmdline"] = Path(f"/proc/{pid}/cmdline").read_bytes()
            seen["fds"] = {f.name: os.readlink(f) for f in Path(f"/proc/{pid}/fd").iterdir()}
            seen["status"] = Path(f"/proc/{pid}/status").read_text()

        pids: list[int] = []
        out = await run_script(pool, "await look()", {"look": look}, on_pid=pids.append)
    check("looked at the interpreter itself", b"subprocess" in seen.get("cmdline", b"") and b"/bin/sh" not in seen["cmdline"], out.error or "")
    check("no secrets in its environment", b"CANARY" not in seen["environ"], seen["environ"][:200])
    check("no secrets in its command line", b"CANARY" not in seen["cmdline"], seen["cmdline"])
    extra = {k: v for k, v in seen["fds"].items() if int(k) > 2}
    check("none of ziro's open files", str(HERE / "checks.py") not in seen["fds"].values(), seen["fds"])
    print("     descriptors above 2:", extra)
    print("     kernel sandbox:", [line for line in seen["status"].splitlines() if line.startswith(("Seccomp:", "NoNewPrivs"))])


async def X1():
    """Not in the plan: values that are small in the worker and huge once written out."""
    watchdog()
    dag = "x = [1]\nfor _ in range({n}): x = [x, x]\n"
    got = []

    async def take(**kw):
        got.append(kw)
        return 1

    async with make_pool() as pool:
        async with Loop() as loop:
            out = await run_script(pool, dag.format(n=40) + "x")
        check("a list of 2**40 items by sharing crosses as a small value", out.error is None and loop.grew < 20, f"host +{loop.grew:.1f} MB")
        small = await run_script(pool, dag.format(n=20) + "x")
        t0 = time.perf_counter()
        size = len(json.dumps(small.value))
        took = time.perf_counter() - t0
        print(f"     json.dumps at 2**20 items: {size} bytes in {took:.2f} s; at 2**40 it would be a million times more")
        t0 = time.perf_counter()
        check("a node count refuses it", not c.fits(out.value), f"{(time.perf_counter() - t0) * 1000:.0f} ms")
        out = await run_script(pool, dag.format(n=40) + "await take(x=x)", {"take": take})
        check("the same through a tool argument", bool(got) and not c.fits(got[0]))
        out = await run_script(pool, "x = []\nx.append(x)\nx")
        check("a list that holds itself", out.error is not None or len(json.dumps(out.value)) < 100, out.error or repr(out.value))
        out = await run_script(pool, "x = []\nfor _ in range(900): x = [x]\nx")
        check("the count needs no recursion", out.error is not None or c.fits(out.value), out.error or "")


async def X2():
    """Not in the plan: does one script leave anything behind for the next?"""
    dirty = "import json\nleft = 'behind'\ntry:\n  json.loads = lambda s: 'patched'\nexcept Exception as e:\n  print(repr(e))\n1"
    look = "import json\ntry:\n  a = left\nexcept NameError:\n  a = None\n[a, json.loads('1')]"
    for recycle in (1, None):
        async with make_pool(1, max_checkouts_per_worker=recycle) as pool:
            pids: list[int] = []
            await run_script(pool, dirty, on_pid=pids.append)
            out = await run_script(pool, look, on_pid=pids.append)
            check(f"max_checkouts_per_worker={recycle}", out.value == [None, 1], f"{out.value} {out.error or ''}, same process: {pids[0] == pids[1]}")


async def X3():
    """Not in the plan: the wrapper's watcher ends with its worker."""

    def watchers() -> int:
        count = 0
        for entry in Path("/proc").iterdir():
            try:
                count += entry.name.isdigit() and str(binary).encode() in (entry / "cmdline").read_bytes()
            except OSError:
                pass
        return count

    binary = c.quiet_binary()
    async with make_pool(4, binary_path=binary) as pool:
        await asyncio.gather(*[run_script(pool, "1") for _ in range(20)])
        during = asyncio.create_task(run_script(pool, "while True: pass", max_run_s=1.5))
        await asyncio.sleep(1)
        check("control: a live worker has a watcher", watchers() >= 1, watchers())
        await during
    await asyncio.sleep(1.3)
    check("none left 1.3 s after 21 scripts", watchers() == 0, watchers())


async def X4():
    """Not in the plan: does ziro itself exit cleanly after using the runtime?"""

    def life(how: str) -> tuple[int, str]:
        proc = subprocess.run([sys.executable, str(HERE / "exit_child.py"), how], capture_output=True, text=True)
        return proc.returncode, (proc.stdout + proc.stderr).strip()[:60]

    for how, runs in (("at once", 40), ("open", 40), ("pause", 60)):
        with ThreadPoolExecutor(2) as threads:
            bad = [r for r in threads.map(life, [how] * runs) if r != (0, "")]
        if how == "pause":
            check(f"{runs} exits after a pause of {c.CLOSE_PAUSE_S} s", not bad, bad[:1])
        else:
            print(f"     for comparison, {how}: {len(bad)} of {runs} exits went wrong {bad[:1]}")


ROWS = [f"C{i}" for i in (1, 2, 3, 4, 5, 6, 8, 9)] + [f"S{i}" for i in range(3, 12)] + ["X1", "X2", "X3", "X4"]


TIMED = {"C2", "C5", "C6", "S3", "S5", "S6", "S7", "S8"}


def in_process(row: str) -> bool:
    for attempt in range(1, 4 if row in TIMED else 2):
        load, t0 = os.getloadavg()[0], time.perf_counter()
        proc = subprocess.run([sys.executable, __file__, row, "--here"], capture_output=True, text=True, timeout=170)
        ok, took = proc.returncode == 0, time.perf_counter() - t0
        print(f"{proc.stdout}{proc.stderr[-1500:]}{row} {'PASS' if ok else 'FAIL'} (attempt {attempt}, {took:.1f} s, load {load:.1f} on {os.cpu_count()} CPUs)\n", flush=True)
        if ok:
            return True
    return False


if __name__ == "__main__":
    names = [a for a in sys.argv[1:] if a != "--here"] or ROWS
    if "--here" in sys.argv:
        asyncio.run(globals()[names[0]]())
        sys.exit(bool(FAILED))
    print("python", sys.version.split()[0], "pydantic-monty", __import__("pydantic_monty").__version__)
    bad = [row for row in names if not in_process(row)]
    print("FAILED:" if bad else "ALL PASS", *bad)
    sys.exit(bool(bad))
