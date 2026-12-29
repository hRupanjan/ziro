Run a Python script that calls your tools. Use it when a task needs several tool calls whose results you can filter, count or combine in code: loops over files, many reads or fetches at once, one child agent per item. Use a direct call for a single step, or when you must read a result yourself before you can choose the next step.

How it works
- Every function below is async and takes keyword arguments only: `await read_file(path="a.py")`. Run calls together with `await asyncio.gather(*[...])`.
- Every call returns `{"ok": bool, "text": str, "data": ...}`. A failed or refused call does not raise: check `r["ok"]`, the reason is in `r["text"]`. `data` is the parsed value when the result is JSON of moderate size, else `None`.
- The value of the last expression is the result you get back, so end the script with one. Return only what you need. `print` works too, up to 100 KB.
- The script is checked before it runs. A wrong function name, argument or result key is an error, and nothing has run.
- Limits: 50 tool calls, 10 seconds of computing (waiting for tools is free), 128 MB. Nothing is kept between scripts.
- The script itself has no files, network, environment or processes. `open`, `os.environ` and `subprocess` fail; use the functions.
- The clock stands still at the start of the script.

Python that does not work here
- `yield`, `del`, `async with`, `async for`, `except*`, `return` outside a function, inheriting from built-in classes (also your own exceptions), `super`, `@property`, `@staticmethod`, `@classmethod`.
- A method as a value: write `key=lambda s: s.lower()`, not `key=str.lower`; `key=lambda k: d[k]`, not `key=d.get`.
- `map`, `filter`, `getattr`, `hasattr`, `setattr`, `dir`, `vars`, `globals`, `format()`: use comprehensions and f-strings.
- From asyncio only `gather` (without `return_exceptions`), `sleep` and `run`. No `create_task`, `wait_for`, `Semaphore`, `TaskGroup`.
- `re.sub` with a function, `str.translate`, `OrderedDict`, `TypedDict`.
- Modules you can import: asyncio, base64, bisect, collections, copy, csv, dataclasses, datetime, decimal, fnmatch, functools, hashlib, itertools, json, math, pathlib (names only), random, re, statistics, time, tomllib, typing, unicodedata. No others.

Example
```python
import asyncio

found = await grep(pattern="TODO", path="src", output_mode="files")
files = [] if found["text"].startswith("[no matches") else found["text"].splitlines()
reads = await asyncio.gather(*[read_file(path=f) for f in files])
{f: r["text"].count("TODO") if r["ok"] else r["text"] for f, r in zip(files, reads)}
```

Functions
```python
{stubs}
```
