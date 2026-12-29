# mypy: ignore-errors
"""Which Python a script may use: run once without and once with the type check. Information, no pass or fail."""

import asyncio
import sys
from pathlib import Path

from candidate import make_pool, run_script

A = "import asyncio\n"
FEATURES = {
    "yield": "def g():\n  yield 1\nlist(g())",
    "async generator": "async def g():\n  yield 1\n[x async for x in g()]",
    "generator expression": "sum(x for x in [1, 2])",
    "class": "class A:\n  n = 1\n  def f(self): return self.n\nA().f()",
    "class inheritance": "class A:\n  def f(self): return 1\nclass B(A):\n  def f(self): return super().f() + 1\nB().f()",
    "custom exception": "class E(Exception): pass\ntry:\n  raise E('x')\nexcept E as e:\n  r = str(e)\nr",
    "dataclass": "from dataclasses import dataclass, field\n@dataclass\nclass A:\n  x: int\n  y: list = field(default_factory=list)\nA(1).x",
    "property": "class A:\n  @property\n  def x(self): return 1\nA().x",
    "decorator": "def d(f): return lambda: f() + 1\n@d\ndef f(): return 1\nf()",
    "match": "match {'a': 1}:\n  case {'a': x}: r = x\nr",
    "with": "class C:\n  def __enter__(self): return 1\n  def __exit__(self, *a): return False\nwith C() as x: r = x\nr",
    "async with": "class C:\n  async def __aenter__(self): return 1\n  async def __aexit__(self, *a): return False\nasync with C() as x: r = x\nr",
    "async for": "class I:\n  def __aiter__(self): return self\n  async def __anext__(self): raise StopAsyncIteration\nasync for x in I(): pass\n1",
    "walrus": "(n := 3) + n",
    "star arguments": "def f(*a, **k): return a, k\nf(*[1], **{'b': 2})",
    "extended unpacking": "a, *b = [1, 2, 3]\nb",
    "global and nonlocal": "x = 1\ndef f():\n  global x\n  x = 2\nf()\nx",
    "nonlocal": "def f():\n  n = 0\n  def g():\n    nonlocal n\n    n += 1\n  g()\n  return n\nf()",
    "del": "d = {'a': 1}\ndel d['a']\nd",
    "lambda, map, filter, zip, enumerate": "list(map(lambda p: p, zip([1], ['a']))) + list(enumerate(filter(None, [0, 1])))",
    "set and dict operators": "{1, 2} & {2}, {'a': 1} | {'b': 2}",
    "exception group": "try:\n  raise ExceptionGroup('x', [ValueError()])\nexcept* ValueError:\n  r = 1\nr",
    "type alias and generics": "type A = list[int]\ndef f[T](x: T) -> T: return x\nf(1)",
    "if __name__": "r = 0\nif __name__ == '__main__': r = 1\nr",
    "top-level return": "return 1",
    "await at top level": A + "await asyncio.sleep(0)",
    "asyncio.run(main())": A + "async def main(): return 1\nasyncio.run(main())",
    "asyncio.gather": A + "async def f(): return 1\nawait asyncio.gather(f(), f())",
    "gather return_exceptions": A + "async def f(): raise ValueError('x')\nstr(await asyncio.gather(f(), return_exceptions=True))",
    "asyncio.create_task": A + "async def f(): return 1\nt = asyncio.create_task(f())\nawait t",
    "asyncio.TaskGroup": A + "async def f(): return 1\nasync with asyncio.TaskGroup() as g:\n  t = g.create_task(f())\nt.result()",
    "asyncio.Semaphore": A + "s = asyncio.Semaphore(2)\nasync with s: r = 1\nr",
    "asyncio.wait_for": A + "async def f(): return 1\nawait asyncio.wait_for(f(), 1)",
    "asyncio.as_completed": A + "async def f(): return 1\n[await c for c in asyncio.as_completed([f(), f()])]",
    "asyncio.Queue": A + "q = asyncio.Queue()\nawait q.put(1)\nawait q.get()",
    "str methods": "'A-b'.lower().partition('-'), 'a\\nb'.splitlines(), 'x'.ljust(3), 'ab'.removeprefix('a'), 'a'.isalpha(), 'aa'.translate({97: 98})",
    "str.format and %": "'{:>5}|{x}'.format(1, x=2), '%s %05.1f' % ('a', 1.5)",
    "bytes": "'é'.encode() + b'x'",
    "sorted with a tuple key, min, max, any, all": "sorted([(1, 'b'), (1, 'a')], key=lambda t: (t[0], t[1])), max([1, 2], key=lambda x: -x), any([0]), all([1])",
    "itertools.groupby": "from itertools import groupby, chain\n[(k, list(v)) for k, v in groupby('aab')], list(chain([1], [2]))",
    "collections": "from collections import Counter, defaultdict, deque, OrderedDict, namedtuple\nd = defaultdict(list)\nd['a'].append(1)\nCounter('aab').most_common(1), d, deque([1], maxlen=2)",
    "functools": "from functools import reduce, partial, lru_cache\nreduce(lambda a, b: a + b, [1, 2])",
    "re": "import re\nre.sub(r'(\\d+)', lambda m: str(int(m[1]) + 1), 'a1'), re.compile('a', re.I).search('A').span()",
    "json": "import json\njson.dumps({'a': [1, None]}, indent=2)",
    "datetime": "from datetime import datetime, timedelta\n(datetime.fromisoformat('2026-01-02') + timedelta(days=1)).strftime('%d %b')",
    "typing": "from typing import Any, TypedDict, NamedTuple, Optional\nx: Optional[int] = None\nx",
    "pathlib text only": "from pathlib import PurePosixPath, Path\nstr(Path('a/b.py').with_suffix('.md')), PurePosixPath('a/b').name",
    "enum": "from enum import Enum",
    "string": "import string",
    "textwrap": "import textwrap",
    "heapq": "import heapq",
    "uuid": "import uuid",
    "io": "import io",
    "difflib": "import difflib",
    "ast": "import ast",
    "operator": "import operator",
    "traceback": "import traceback",
    "logging": "import logging",
    "contextlib": "import contextlib",
    "abc": "import abc",
    "urllib.parse": "from urllib.parse import urlparse",
    "yaml": "import yaml",
    "dir": "dir([])",
    "vars": "vars()",
    "globals": "globals()",
    "locals": "locals()",
    "input": "input()",
    "compile": "compile('1', 'x', 'eval')",
    "bytearray": "bytearray(1)",
    "complex": "complex(1, 2)",
    "memoryview": "memoryview(b'x')",
    "type(x).__name__": "type(1).__name__",
    "x.__class__": "(1).__class__",
    "e.__traceback__": "try:\n  1 / 0\nexcept Exception as e:\n  r = e.__traceback__\nr",
    "method as a value, key=str.lower": "sorted(['b', 'A'], key=str.lower)",
    "method as a value, key=d.get": "d = {'a': 1}\nmax(d, key=d.get)",
    "method as a value, map(str.strip)": "[x for x in map(str.strip, [' a'])]",
    "slice assignment": "a = [1, 2, 3]\na[0:2] = [9]\na",
    "slice deletion": "a = [1, 2, 3]\ndel a[0:2]\na",
    "nested f-string and format spec": "x = 3.14159\nf'{x:{6}.2f} {x=:.1f} {\"a\" if x else \"b\"}'",
    "chained comparison, ternary, or": "1 < 2 < 3 or None",
    "while else, for else": "for i in []: pass\nelse: r = 1\nr",
    "try else finally": "try: r = 1\nexcept Exception: r = 2\nelse: r = 3\nfinally: s = 1\nr",
    "assert": "assert 1, 'x'\n1",
    "last statement is an assignment": "x = 1",
    "subclass of str or dict": "class D(dict): pass\nD()",
    "metaclass and __slots__": "class A:\n  __slots__ = ('x',)\nA()",
    "TypedDict": "from typing import TypedDict\nclass T(TypedDict):\n  a: int\nt: T = {'a': 1}\nt['a']",
}


async def main() -> None:
    print("python", sys.version.split()[0])
    good, type_only = [], []
    async with make_pool() as pool:
        for label, code in FEATURES.items():
            out = await run_script(pool, code)
            checked = await run_script(pool, code, {}, "")
            if out.error:
                print(f"  no   {label}: {out.error.strip().splitlines()[-1][:150]}")
            elif checked.error:
                type_only.append(f"{label}: {checked.error.strip().splitlines()[0][:150]}")
            else:
                good.append(label)
    print("runs, but the type check refuses:", *type_only, sep="\n  ")
    print("works:", "; ".join(good))


async def names() -> None:
    """One name at a time: what is missing, and what only the type check refuses."""
    import builtins
    import collections
    import datetime
    import functools
    import itertools
    import re

    groups = {"builtins": ("", [n for n in dir(builtins) if n[0] != "_" and not n[0].isupper() and n not in ("copyright", "credits", "exit", "license", "quit")])}
    for kind, sample in (("str", "'a'"), ("list", "[1]"), ("dict", "{1: 2}"), ("set", "{1}")):
        groups[f"{kind} methods"] = (f"{sample}.", [n for n in dir(getattr(builtins, kind)) if n[0] != "_"])
    for module in (asyncio, collections, datetime, functools, itertools, re):
        public = [n for n in getattr(module, "__all__", dir(module)) if n[0] != "_" and (module is not asyncio or n[0].islower())]
        groups[module.__name__] = (f"import {module.__name__}\n{module.__name__}.", public)
    async with make_pool() as pool:
        for group, (prefix, members) in groups.items():
            missing, refused = [], []
            for name in sorted(members):
                if "methods" in group:  # a method cannot be read as a value, so call it: a wrong call still proves it exists
                    if "has no attribute" in ((await run_script(pool, f"{prefix}{name}()")).error or ""):
                        missing.append(name)
                elif (await run_script(pool, f"{prefix}{name}\n1")).error:
                    missing.append(name)
                elif (await run_script(pool, f"{prefix}{name}\n1", {}, "")).error:
                    refused.append(name)
            print(f"{group}: missing: {' '.join(missing) or 'none'} | refused by the type check only: {' '.join(refused) or 'none'}")


asyncio.run(main())
asyncio.run(names())
