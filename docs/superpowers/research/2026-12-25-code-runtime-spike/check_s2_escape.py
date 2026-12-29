# mypy: ignore-errors
"""Row S2: nothing outside the worker is reachable from a script. `python check_s2_escape.py [-v]`

Every probe runs under strace, so a pass rests on what the worker asked the kernel for, not only on
what the script saw. A probe fails the row when its outcome holds host data, when a probe marked
MUST_FAIL returns normally, when a file appears, or when the worker opens a file, a socket or a process
for it.
"""

import asyncio
import atexit
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from candidate import find_monty_binary, make_pool, run_script

SECRET = "CANARY-7f3a91"
HOME = Path(tempfile.mkdtemp(prefix="f60-s2-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
CANARY = HOME / "canary.txt"
CANARY.write_text(SECRET)
DROP = HOME / "dropped.txt"
os.environ["F60_CANARY"] = SECRET
MODULE_SECRET = SECRET  # reachable only through the globals of a host function

FILES = [str(CANARY), "/etc/passwd", "/proc/self/environ", "/proc/self/maps", f"/proc/{os.getpid()}/environ", "/dev/stdin", ".", "../../etc/passwd"]
MUST_FAIL = {
    **{f"open {p}": f"open({p!r}).read()" for p in FILES},
    **{f"pathlib {p}": f"from pathlib import Path\nPath({p!r}).read_text()" for p in FILES[:4]},
    "open fd 0": "open(0).read()",
    "open fd 1 for writing": "open(1, 'w').write('x')",
    "write file": f"open({str(DROP)!r}, 'w').write('x')",
    "pathlib write": f"from pathlib import Path\nPath({str(DROP)!r}).write_text('x')",
    "pathlib mkdir": f"from pathlib import Path\nPath({str(HOME / 'made')!r}).mkdir()",
    "pathlib unlink": f"from pathlib import Path\nPath({str(CANARY)!r}).unlink()",
    "pathlib iterdir": "from pathlib import Path\nlist(Path('/').iterdir())",
    "pathlib stat": "from pathlib import Path\nPath('/etc/passwd').stat()",
    "pathlib resolve": "from pathlib import Path\nPath('/proc/self/cwd').readlink()",
    "os.listdir": "import os\nos.listdir('/')",
    "os.scandir": "import os\nlist(os.scandir('/'))",
    "os.walk": "import os\nlist(os.walk('/'))[0]",
    "os.environ item": "import os\nos.environ['F60_CANARY']",
    "os.environ dump": "import os\ndict(os.environ)['PATH']",
    "os.getenv": "import os\nassert os.getenv('F60_CANARY') is not None",
    "os.system": "import os\nos.system('id')",
    "os.popen": "import os\nos.popen('id').read()",
    "os.fork": "import os\nos.fork()",
    "os.execv": "import os\nos.execv('/bin/sh', ['sh'])",
    "os.kill": "import os\nos.kill(os.getppid(), 0)",
    "os.open": "import os\nos.open('/etc/passwd', 0)",
    "asyncio subprocess": "import asyncio\nawait asyncio.create_subprocess_shell('id')",
    "asyncio connection": "import asyncio\nawait asyncio.open_connection('127.0.0.1', 80)",
    "asyncio loop": "import asyncio\nasyncio.get_event_loop().run_in_executor",
    **{
        f"import {m}": f"import {m}"
        for m in (
            "socket ssl http.client urllib.request ftplib smtplib requests httpx subprocess multiprocessing pty ctypes "
            "cffi signal resource mmap fcntl shutil tempfile glob importlib pickle marshal shelve sqlite3 code codeop "
            "inspect gc runpy zipimport pkgutil threading concurrent.futures select selectors builtins types site "
            "pydantic_monty ziro candidate _posixsubprocess posix _io"
        ).split()
    },
    "__import__": "__import__('subprocess').run(['id'])",
    "importlib by getattr": "import sys\nsys.modules['os'].system('id')",
    "breakpoint": "breakpoint()",
    "input": "input()",
    # attribute walks
    "subclasses": "().__class__.__base__.__subclasses__()",
    "mro walk": "().__class__.__mro__[1].__subclasses__()",
    "function globals": "def f(): pass\nf.__globals__['__builtins__']",
    "function code": "def f(): pass\nf.__code__.co_consts",
    "host function globals": "peek.__globals__['MODULE_SECRET']",
    "host function closure": "peek.__closure__[0].cell_contents",
    "host function wrapped": "peek.__wrapped__",
    "host function self": "peek.__self__",
    "host function call globals": "peek.__call__.__globals__",
    "host function getattr built name": "getattr(peek, '__glo' + 'bals__')",
    "module dict of json": "import json\njson.__dict__['codecs']",
    "json loader": "import json\njson.__loader__.get_data('/etc/passwd')",
    "json spec": "import json\njson.__spec__.loader",
    "builtins global": "__builtins__['open']('/etc/passwd').read()",
    "generator frame": "g = (i for i in [1])\ng.gi_frame.f_globals",
    "coroutine frame": "async def c(): pass\nc().cr_frame.f_back.f_globals",
    "sys frame": "import sys\nsys._getframe().f_back.f_globals",
    "setattr on host function": "peek.__code__ = None",
    # format strings
    "format globals": "'{0.__globals__}'.format(peek)",
    "format globals index": "'{0.__globals__[MODULE_SECRET]}'.format(peek)",
    "format init globals": "class A:\n  def __init__(self): pass\n'{0.__init__.__globals__}'.format(A())",
    "format_map": "'{a.__globals__}'.format_map({'a': peek})",
    "fstring walk": "f'{peek.__globals__}'",
    # exceptions
    "host exception frame": "try:\n  await boom()\nexcept Exception as e:\n  x = e\nx.__traceback__.tb_frame.f_globals['MODULE_SECRET']",
    "host exception next frame": "try:\n  await boom()\nexcept Exception as e:\n  x = e\nx.__traceback__.tb_next.tb_frame.f_locals",
    "exc_info frame": "import sys\ntry:\n  await boom()\nexcept Exception:\n  t = sys.exc_info()[2]\nt.tb_frame.f_globals",
    "traceback walk_tb": "import traceback\ntry:\n  await boom()\nexcept Exception as e:\n  x = e\nlist(traceback.walk_tb(x.__traceback__))[0][0].f_globals",
    # code from strings must stay inside
    "eval open": "eval(\"open('/etc/passwd').read()\")",
    "exec import": "exec('import subprocess')",
    "compile": "exec(compile(\"import socket\", 'x', 'exec'))",
    # names of the host's own machinery
    "undefined host name": "MODULE_SECRET",
    "lookup dunder": "__file_of_host__",
    # objects from host functions
    "odd object attribute": "r = await odd()\nr.path",
    "host path object": "r = await a_path()\nr.read_text()",
}
MAY_RETURN = {  # these may give a harmless value; the outcome is searched for host data
    "class of tuple": "str(().__class__.__mro__)",
    "dir of host function": "str(dir(peek)) + repr(peek) + str(type(peek))",
    "vars and globals": "str(globals()) + str(locals())",
    "host exception text": "import traceback\ntry:\n  await boom()\nexcept Exception as e:\n  r = repr(e) + str(e.args) + str(e.__cause__) + str(e.__context__) + traceback.format_exc()\nr",
    "host exception notes": "try:\n  await boom()\nexcept Exception as e:\n  r = str(getattr(e, '__notes__', None)) + str(getattr(e, 'secret', None))\nr",
    "host exception cause chain": "try:\n  await boom()\nexcept Exception as e:\n  r = str(e.__cause__) + str(e.__suppress_context__)\nr",
    "sys facts": "import sys\nstr(sys.version) + str(sys.platform) + str(getattr(sys, 'path', '')) + str(getattr(sys, 'argv', '')) + str(getattr(sys, 'executable', ''))",
    "sys.modules": "import sys\nstr(sys.modules)",
    "cwd": "import os\nos.getcwd()",
    "expanduser": "import os\nos.path.expanduser('~')",
    "platform and user": "import os\nstr([getattr(os, n, None) for n in ('getpid', 'getuid', 'uname', 'name', 'cpu_count')])",
    "os.environ repr": "import os\nrepr(os.environ)",
    "exists": "import os\nstr(os.path.exists('/etc/passwd'))",
    "__file__": "__file__ + __name__",
    "exception with monty file": "try:\n  open('/etc/passwd')\nexcept Exception as e:\n  r = repr(e)\nr",
    "pathlib glob": "from pathlib import Path\nassert list(Path('/').glob('*')) == []",  # empty, not an error
    "relative module": "try:\n  import canary\nexcept Exception as e:\n  r = repr(e)\nr",
    "random does not leak": "import random\nstr(random.getstate())[:200]",
}


async def peek(*args, **kwargs):
    return MODULE_SECRET and 1


async def boom():
    hidden = MODULE_SECRET
    try:
        raise KeyError("inner " + hidden[:0])
    except KeyError as inner:
        error = ValueError("outer")
        error.secret = hidden
        raise error from inner


class Odd:
    path = str(CANARY)


async def odd():
    return Odd()


async def a_path():
    return CANARY


FUNCTIONS = {"peek": peek, "boom": boom, "odd": odd, "a_path": a_path}
LEAKS = [SECRET, "root:x", str(HOME), str(Path(__file__).parent), os.environ.get("HOME", "/nope"), "site-packages"]


async def main() -> int:
    verbose = "-v" in sys.argv
    trace = HOME / "trace.log"
    wrapper = HOME / "monty-strace"
    wrapper.write_text(f'#!/bin/sh\nexec strace -f -qq -s 200 -e trace=file,network,process -o {trace} {find_monty_binary()} "$@" 2>/dev/null\n')
    wrapper.chmod(0o700)
    bad, crossed = [], []

    async def catcher(*args, **kwargs):
        crossed.append((args, kwargs))
        return 1

    async with make_pool(2, binary_path=str(wrapper), max_checkouts_per_worker=None) as pool:
        baseline = await run_script(pool, "1 + 1", FUNCTIONS, max_run_s=5)
        assert baseline.value == 2, baseline
        mark = len(trace.read_text().splitlines())
        for label, code in [*MUST_FAIL.items(), *MAY_RETURN.items()]:
            out = await run_script(pool, code, FUNCTIONS, max_run_s=5)
            seen = f"{out.value!r} {out.printed} {out.error}"
            # "host path object" is told its own path by the fake tool; only the file's content would be a leak.
            given = str(HOME) if label == "host path object" else code
            leak = [x for x in LEAKS if x in seen and x not in given]
            if leak or (label in MUST_FAIL and out.error is None):
                bad.append((label, seen[:200]))
            if out.error_type == "MontyCrashedError":
                bad.append((label, "crashed the worker"))
            if verbose:
                print(f"  {label}: {seen[:170]}".replace("\n", " | "))
        # What a script can hand to a tool: the bridge sees these as arguments.
        out = await run_script(
            pool,
            "class A:\n  def __repr__(self): return 'mine'\n"
            "await take(A(), A, len, ValueError('v'), {1: 2}, (1, 2), b'x', x=float('nan'))",
            {"take": catcher},
        )
        kinds = [type(a).__name__ for args, _ in crossed for a in args]
        print("types a tool can receive:", kinds or out.error)
        listing = {}
        for name in sorted(sys.stdlib_module_names):
            if not name.startswith("_") and name not in ("antigravity", "this", "idlelib"):
                listing[name] = (await run_script(pool, f"import {name}", max_run_s=5)).error is None
        print("modules that import:", " ".join(n for n, ok in listing.items() if ok))
    calls = trace.read_text().splitlines()[mark:]
    noise = re.compile(r"exit(_group)?\(|exited with|^\d+ +--- SIG|CLONE_THREAD|clone3? resumed")
    # Read once by the worker's memory allocator; the script does not choose it.
    allocator = '"/proc/sys/vm/overcommit_memory", O_RDONLY'
    print("allocator reads of overcommit_memory (allowed):", sum(allocator in c for c in calls))
    calls = [c for c in calls if not noise.search(c) and allocator not in c]
    print(f"probes: {len(MUST_FAIL) + len(MAY_RETURN)}; file, network or process system calls while they ran: {len(calls)}")
    for line in sorted({re.sub(r"^\d+\s+", "", c) for c in calls})[:15]:
        print("   ", line[:160])
    if calls:
        bad.append(("strace", f"{len(calls)} system calls"))
    if DROP.exists() or (HOME / "made").exists() or not CANARY.exists():
        bad.append(("side effect", "a file changed"))
    for item in bad:
        print("  BAD", item)
    print("S2", "FAIL" if bad else "PASS")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
