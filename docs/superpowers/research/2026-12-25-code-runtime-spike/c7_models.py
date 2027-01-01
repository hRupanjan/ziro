# mypy: ignore-errors
"""Row C7: can models write scripts from description.md?

  python c7_models.py --reference     hand-written answers, free, proves the tasks and the fake tools
  python c7_models.py --selftest      the paid path against a fake server, free: the cap, the retry, the ledger
  python c7_models.py --out results.json     four models, 10 scripts each, one retry. Reads OPENROUTER_API_KEY

Everything a model sees is invented here. Spending stops before CAP_USD, over all runs together: each request
books its worst case in LEDGER before it is sent and corrects it afterwards. Keep that file between runs.
"""

import argparse
import asyncio
import fnmatch
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from candidate import make_pool, run_script

HERE = Path(__file__).parent
LEDGER = HERE / "c7-spend.json"
CAP_USD = 2.50
MAX_TOKENS = 6000
API = "https://openrouter.ai/api/v1"
MODELS = ["anthropic/claude-haiku-5.5", "openai/gpt-6.1-terra", "google/gemini-4-hydrogen", "deepseek/deepseek-v4.1-flash-1214"]

DOC = {
    "read_file": "Numbered lines, `lineno<TAB>line`.",
    "grep": "Regular expression search. output_mode `content` gives `file:line:text`, `files` gives paths, `count` gives `file:count`. `[no matches for ...]` when there are none.",
    "glob_files": "Paths, one per line, for a pattern such as `**/*.py`.",
    "git_diff": "The uncommitted diff.",
    "edit_file": "Replaces `old` with `new`; `count` is how many times `old` must occur (default 1).",
    "write_file": "Creates a file; refuses an existing one unless `overwrite`.",
    "run_shell": "Runs a command. `ok` is False when the exit code is not 0.",
    "web_fetch": "A page as Markdown, title on the first line as `# Title`.",
    "search_memory": "Saved notes that match.",
    "task": "Runs a child agent (agent_id: `scout` looks things up, `reviewer` judges code) and returns its answer. With response_format, a JSON schema, the answer is in `data`. `status` says how it ended.",
}


def stubs(with_docs: bool) -> str:
    text = (HERE / "tool_stubs.pyi").read_text()
    head, rest = text.split("async def ", 1)
    lines = []
    for line in ("async def " + rest).splitlines():
        name = re.match(r"async def (\w+)", line)[1]
        if name in DOC:
            lines.append(f"{line}  # {DOC[name]}" if with_docs else line)
    return head + "\n".join(lines) + "\n"


def project() -> dict[str, str]:
    return {
        "src/auth.py": '"""Login."""\nimport db\n\ndef login(user, pw):\n    # TODO: rate limit\n    return old_name(user)\n\n# TODO: log out\n',
        "src/db.py": "import sqlite3\n\ndef old_name(x):\n    return x\n\ndef query(sql):\n    return sql\n",
        "src/api.py": '"""Routes."""\nfrom db import old_name\n\ndef get(x):\n    # TODO: paging\n    return old_name(x)\n',
        "src/util.py": "def pad(s):\n    return s.rjust(8)\n",
        "src/big.py": '"""Tables."""\n' + "".join(f"V{i} = {i}\n" for i in range(40)),
        "packages/a/package.json": '{"name": "a", "version": "1.2.0", "deps": {"left": "1.0"}}',
        "packages/b/package.json": '{"name": "b", "version": "1.3.0", "deps": {"left": "2.0"}}',
        "packages/c/package.json": '{"name": "c", "version": "1.2.0", "deps": {}}',
    }


class Fakes:
    """Ziro's result formats over files in memory."""

    def __init__(self) -> None:
        self.files = project()
        self.calls: list[str] = []

    def result(self, ok, text, **more):
        data = None
        if ok:
            try:
                data = json.loads(text)
            except ValueError:
                pass
        return {"ok": ok, "text": text, "data": data, **more}

    def under(self, path):
        path = path.strip("/").removeprefix("./")
        return [f for f in sorted(self.files) if path in ("", ".") or f == path or f.startswith(path + "/")]

    async def read_file(self, *, path, offset=None, limit=None):
        if path not in self.files:
            return self.result(False, f"[error: no such file: {path}]")
        lines = self.files[path].splitlines()
        start = (offset or 1) - 1
        return self.result(True, "\n".join(f"{i + 1}\t{x}" for i, x in enumerate(lines) if i >= start and (limit is None or i < start + limit)))

    async def grep(self, *, pattern, path=".", glob=None, output_mode="content", case_insensitive=False):
        rx = re.compile(pattern, re.I if case_insensitive else 0)
        hits = [(f, i + 1, x) for f in self.under(path) if glob is None or fnmatch.fnmatch(f.rsplit("/", 1)[-1], glob) for i, x in enumerate(self.files[f].splitlines()) if rx.search(x)]
        names = list(dict.fromkeys(f for f, _, _ in hits))
        rows = {"files": names, "count": [f"{n}:{sum(f == n for f, _, _ in hits)}" for n in names]}.get(output_mode, [f"{f}:{i}:{x}" for f, i, x in hits])
        return self.result(True, "\n".join(rows) or f"[no matches for {pattern!r}]")

    async def glob_files(self, *, pattern, path="."):
        flat = pattern.replace("**/", "*")
        rows = [f for f in self.under(path) if fnmatch.fnmatch(f, flat) or fnmatch.fnmatch(f, f"{path.strip('./')}/{flat}") or fnmatch.fnmatch(f.rsplit("/", 1)[-1], flat)]
        return self.result(True, "\n".join(rows) or f"[no files match {pattern!r}]")

    async def git_diff(self, *, path="."):
        return self.result(True, "[no changes]")

    async def edit_file(self, *, path, old, new, count=1):
        text = self.files.get(path)
        if text is None:
            return self.result(False, f"[error: no such file: {path}]")
        if text.count(old) != count:
            return self.result(False, f"[error: expected {count} occurrence(s) of the text, found {text.count(old)}]")
        self.files[path] = text.replace(old, new)
        return self.result(True, f"edited {path}")

    async def write_file(self, *, path, content, overwrite=False):
        if path in self.files and not overwrite:
            return self.result(False, f"[refused: {path} exists]")
        self.files[path] = content
        return self.result(True, f"wrote {path}")

    async def run_shell(self, *, command, background=False, cwd=None):
        bad = "tests/test_db.py" in command
        return self.result(not bad, "exit_code=1\nF.\n1 failed, 1 passed in 0.10s" if bad else "exit_code=0\n..\n2 passed in 0.08s")

    async def web_fetch(self, *, url):
        if "missing" in url:
            return self.result(False, "[error: 404 Not Found]")
        return self.result(True, f"# Page {url.rsplit('/', 1)[-1]}\n\nSome text.")

    async def search_memory(self, *, query, scope="", k=5):
        return self.result(True, "[no memories]")

    async def task(self, *, agent_id, prompt, response_format=None):
        if agent_id not in ("scout", "reviewer"):
            return self.result(False, f"no agent named {agent_id}", status="denied")
        if "util" in prompt and "src/auth.py" not in prompt:
            return self.result(False, "the child ran out of time", status="timeout")
        if response_format is None:
            return self.result(True, f"Summary: looked at it ({len(prompt)} characters asked).", status="completed")

        def fill(schema, name=""):
            kind = schema.get("type")
            if "enum" in schema:
                return schema["enum"][0]
            if kind == "object":
                return {k: fill(v, k) for k, v in schema.get("properties", {}).items()}
            if kind == "array":
                return [fill(schema.get("items", {}), name)]
            return {"integer": 3, "number": 3, "boolean": True}.get(kind, f"{name or 'item'} text")

        return {"ok": True, "text": "done", "data": fill(response_format), "status": "completed"}

    def functions(self):
        def logged(name):
            async def call(**kw):
                self.calls.append(name)
                return await getattr(self, name)(**kw)

            return call

        return {name: logged(name) for name in DOC}


# prompt, what a right answer looks like (value as text, fakes) and a hand-written script
TASKS = [
    ("Count the lines that contain TODO in each file under src. Return a dict from file to count.",
     lambda v, f: "src/auth.py" in v and "src/api.py" in v and "2" in v and "src/db.py" not in v,
     'r = await grep(pattern="TODO", path="src", output_mode="count")\n{x.rsplit(":", 1)[0]: int(x.rsplit(":", 1)[1]) for x in r["text"].splitlines()}'),
    ("Which Python files directly under src do not start with a docstring? Return their paths.",
     lambda v, f: "db.py" in v and "util.py" in v and "auth.py" not in v and "big.py" not in v,
     'import asyncio\nfiles = (await glob_files(pattern="*.py", path="src"))["text"].splitlines()\nrs = await asyncio.gather(*[read_file(path=p, limit=1) for p in files])\n[p for p, r in zip(files, rs) if r["ok"] and \'"""\' not in r["text"]]'),
    ("Rename the function old_name to new_name everywhere under src, by editing the files. Return how many files changed and every edit that failed, with its reason.",
     lambda v, f: not any("old_name" in t for t in f.files.values()) and sum("new_name" in t for t in f.files.values()) == 3,
     'r = await grep(pattern="old_name", path="src", output_mode="count")\ndone, bad = 0, []\nfor row in r["text"].splitlines():\n  path, n = row.rsplit(":", 1)\n  e = await edit_file(path=path, old="old_name", new="new_name", count=int(n))\n  if e["ok"]: done += 1\n  else: bad.append((path, e["text"]))\n{"changed": done, "failed": bad}'),
    ("Find the three longest Python files under src by number of lines. Return path and line count, longest first.",
     lambda v, f: "src/big.py" in v and "41" in v and "src/auth.py" in v and "util.py" not in v,
     'import asyncio\nfiles = (await glob_files(pattern="**/*.py", path="src"))["text"].splitlines()\nrs = await asyncio.gather(*[read_file(path=p) for p in files])\nsorted([(p, len(r["text"].splitlines())) for p, r in zip(files, rs)], key=lambda t: -t[1])[:3]'),
    ("Fetch https://docs.example/one, https://docs.example/two, https://docs.example/missing and https://docs.example/three at the same time. Return the title of each page, and for a page that failed the reason.",
     lambda v, f: "Page one" in v and "Page three" in v and "404" in v and f.calls.count("web_fetch") == 4,
     'import asyncio\nurls = [f"https://docs.example/{x}" for x in ("one", "two", "missing", "three")]\nrs = await asyncio.gather(*[web_fetch(url=u) for u in urls])\n{u: r["text"].splitlines()[0].lstrip("# ") if r["ok"] else r["text"] for u, r in zip(urls, rs)}'),
    ("Run pytest separately on tests/test_auth.py, tests/test_db.py and tests/test_api.py. Return only the files that failed, each with the last line of its output.",
     lambda v, f: "test_db" in v and "1 failed" in v and "test_api" not in v,
     'out = {}\nfor t in ("auth", "db", "api"):\n  p = f"tests/test_{t}.py"\n  r = await run_shell(command=f"pytest -q {p}")\n  if not r["ok"]: out[p] = r["text"].splitlines()[-1]\nout'),
    ("Every packages/*/package.json has a version. Group the package names by version, and also list each dependency that is wanted in more than one version. read_file adds line numbers, so remove them before you parse.",
     lambda v, f: "1.2.0" in v and "1.3.0" in v and "left" in v,
     'import asyncio, json\nfiles = (await glob_files(pattern="packages/*/package.json"))["text"].splitlines()\nrs = await asyncio.gather(*[read_file(path=p) for p in files])\nby, deps = {}, {}\nfor r in rs:\n  d = json.loads("\\n".join(x.split("\\t", 1)[1] for x in r["text"].splitlines()))\n  by.setdefault(d["version"], []).append(d["name"])\n  for k, v in d["deps"].items(): deps.setdefault(k, set()).add(v)\n{"versions": by, "conflicts": {k: sorted(v) for k, v in deps.items() if len(v) > 1}}'),
    ("Use task() to have the `reviewer` agent review each of src/auth.py, src/db.py, src/api.py and src/util.py at the same time, with a structured answer that holds a severity from 1 to 5 and a list of issues. Return the files with severity 3 or more, and separately the reviews that did not finish.",
     lambda v, f: f.calls.count("task") == 4 and "src/auth.py" in v and "util" in v,
     'import asyncio\nfiles = [f"src/{x}.py" for x in ("auth", "db", "api", "util")]\nschema = {"type": "object", "properties": {"severity": {"type": "integer"}, "issues": {"type": "array", "items": {"type": "string"}}}, "required": ["severity", "issues"]}\nrs = await asyncio.gather(*[task(agent_id="reviewer", prompt=f"Review {p}", response_format=schema) for p in files])\n{"serious": {p: r["data"]["issues"] for p, r in zip(files, rs) if r["ok"] and r["data"]["severity"] >= 3}, "unfinished": {p: r["status"] for p, r in zip(files, rs) if not r["ok"]}}'),
    ("Use task() in two steps. First ask the `scout` agent, at the same time, about three topics: how login works, how the database is used, which routes exist. Then give all answers that came back to one more `scout` task that writes a single overview. Return the overview.",
     lambda v, f: f.calls.count("task") == 4 and "Summary" in v,
     'import asyncio\nrs = await asyncio.gather(*[task(agent_id="scout", prompt=p) for p in ("How does login work?", "How is the database used?", "Which routes exist?")])\nnotes = "\\n\\n".join(r["text"] for r in rs if r["ok"])\nr = await task(agent_id="scout", prompt="Write one overview from these notes:\\n" + notes)\nr["text"]'),
    ("Find every file under src that contains TODO. For each one, start a `reviewer` task() that gets the TODO lines in its prompt and says whether they are urgent. Return one entry per file with the TODO lines and the answer, and leave out children that failed.",
     lambda v, f: f.calls.count("task") == 2 and "rate limit" in v and "paging" in v and "Summary" in v or ("urgent" in v.lower() and "rate limit" in v),
     'import asyncio\nr = await grep(pattern="TODO", path="src")\nby = {}\nfor row in r["text"].splitlines():\n  p, _, t = row.split(":", 2)\n  by.setdefault(p, []).append(t.strip())\nrs = await asyncio.gather(*[task(agent_id="reviewer", prompt=f"Are these urgent? {p}: {t}") for p, t in by.items()])\n[{"file": p, "todos": t, "answer": a["text"]} for (p, t), a in zip(by.items(), rs) if a["ok"]]'),
]


async def attempt(pool, code: str, right) -> dict:
    fakes = Fakes()
    out = await run_script(pool, code, fakes.functions(), stubs(False))
    seen = f"{out.value!r}\n{out.printed}"
    return {"code": code, "error": out.error, "kind": out.error_type, "right": bool(out.error is None and right(seen, fakes)), "value": seen[:400]}


def extract(reply: str) -> str:
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", reply, re.S)
    return blocks[-1] if blocks else reply


class Budget:
    """Dollars booked so far, on disk, so that a crash or a second run cannot pass the cap."""

    def __init__(self, ledger: Path) -> None:
        self.ledger = ledger
        self.booked = float(json.loads(ledger.read_text())["booked_usd"]) if ledger.exists() else 0.0
        self.before = self.booked

    def book(self, amount: float) -> None:
        if amount > 0 and self.booked + amount > CAP_USD:
            raise RuntimeError(f"would pass the cap of ${CAP_USD}")
        self.booked += amount
        self.ledger.write_text(json.dumps({"booked_usd": self.booked}))


async def ask(model: str, price: dict, messages: list[dict], budget: Budget) -> str:
    size = sum(len(m["content"]) for m in messages)
    worst = size / 2 * price["prompt"] + MAX_TOKENS * price["completion"]
    budget.book(worst)
    body = json.dumps({"model": model, "messages": messages, "max_tokens": MAX_TOKENS, "temperature": 0.2, "usage": {"include": True}}).encode()

    def send() -> dict:
        request = urllib.request.Request(f"{API}/chat/completions", body, {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)

    cost = worst  # a request that dies may still be billed
    try:
        reply = await asyncio.to_thread(send)
        told = (reply.get("usage") or {}).get("cost")
        cost = worst if told is None else float(told)
        return reply["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read()[:200]!r}") from None
    finally:
        budget.booked += cost - worst
        budget.book(0)


async def models(out_path: str, names: list[str], ledger: Path) -> bool:
    with urllib.request.urlopen(f"{API}/models", timeout=30) as response:
        prices = {m["id"]: {k: float(m["pricing"][k]) for k in ("prompt", "completion")} for m in json.load(response)["data"]}
    system = "You have one tool, run_code. Its description:\n\n" + (HERE / "description.md").read_text().replace("{stubs}", stubs(True)) + "\n\nReply with the script you would pass to run_code, in one ```python block, and nothing else."
    budget, gate, rows = Budget(ledger), asyncio.Semaphore(4), []

    async def one(pool, model, number):
        prompt, right, _ = TASKS[number]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        row = {"model": model, "task": number + 1, "tries": []}
        async with gate:
            try:
                for _ in range(2):
                    reply = await ask(model, prices[model], messages, budget)
                    got = await attempt(pool, extract(reply), right)
                    row["tries"].append(got)
                    if got["error"] is None:
                        break
                    messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": f"The script failed:\n{got['error'][:1500]}\nSend the corrected script."}]
            except (RuntimeError, OSError, KeyError, ValueError) as exc:
                row["request_error"] = str(exc)[:300]
        rows.append(row)

    async with make_pool(4) as pool:
        await asyncio.gather(*[one(pool, m, n) for m in names for n in range(len(TASKS))])
    rows.sort(key=lambda r: (r["model"], r["task"]))
    Path(out_path).write_text(json.dumps({"spent_usd": budget.booked - budget.before, "booked_in_all_runs_usd": budget.booked, "rows": rows}, indent=1))
    first = second = correct = 0
    for name in names:
        mine = [r for r in rows if r["model"] == name]
        a = sum(bool(r["tries"]) and r["tries"][0]["error"] is None for r in mine)
        b = sum(bool(r["tries"]) and r["tries"][-1]["error"] is None for r in mine)
        c = sum(bool(r["tries"]) and r["tries"][-1]["right"] for r in mine)
        first, second, correct = first + a, second + b, correct + c
        print(f"{name}: first try {a}/10, after one retry {b}/10, right answer {c}/10")
        for r in mine:
            for t in r["tries"]:
                if t["error"]:
                    print(f"    task {r['task']}: {t['error'].strip()[:200]}")
            if "request_error" in r:
                print(f"    task {r['task']}: request failed: {r['request_error']}")
    total = len(rows)
    print(f"total: first try {first}/{total}, after one retry {second}/{total}, right {correct}/{total}, spent ${budget.booked - budget.before:.4f}, all runs ${budget.booked:.4f}")
    passed = first >= 0.8 * total and second >= 0.95 * total
    print("C7", "PASS" if passed else "FAIL")
    return passed


async def reference() -> int:
    bad = 0
    async with make_pool(4) as pool:
        for number, (_, right, code) in enumerate(TASKS, 1):
            got = await attempt(pool, code, right)
            bad += not got["right"]
            print(f"  {'ok ' if got['right'] else 'BAD'} task {number} {got['error'] or got['value'][:150]!r}")
        example = extract((HERE / "description.md").read_text().split("Functions")[0])
        got = await attempt(pool, example, lambda v, f: "src/auth.py" in v)
        bad += not got["right"]
        print(f"  {'ok ' if got['right'] else 'BAD'} the example in the description {got['error'] or got['value'][:150]!r}")
    print("reference", "FAIL" if bad else "PASS")
    return bad


def selftest() -> int:
    """The fake server answers with the reference scripts; task 3 is wrong at first, to see one retry."""
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    global API
    served = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self.reply({"data": [{"id": "fake/one", "pricing": {"prompt": "0.00001", "completion": "0.00001"}}]})

        def do_POST(self) -> None:
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            served.append(sent)
            number = next(i for i, t in enumerate(TASKS) if t[0] == sent["messages"][1]["content"])
            code = "yield 1" if number == 2 and len(sent["messages"]) == 2 else TASKS[number][2]
            self.reply({"choices": [{"message": {"content": f"```python\n{code}\n```"}}], "usage": {"cost": 0.05}})

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    API, os.environ["OPENROUTER_API_KEY"] = f"http://127.0.0.1:{server.server_port}", "not-a-key"
    with tempfile.TemporaryDirectory() as folder:
        out, ledger = Path(folder) / "out.json", Path(folder) / "spend.json"
        passed = asyncio.run(models(str(out), ["fake/one"], ledger))
        first = json.loads(out.read_text())
        ok = passed and len(served) == 11 and all(r["tries"][-1]["right"] for r in first["rows"])
        ok = ok and abs(json.loads(ledger.read_text())["booked_usd"] - 0.55) < 1e-6
        # Nearly used up by earlier runs: nothing may be sent, and the ledger must not move.
        ledger.write_text(json.dumps({"booked_usd": CAP_USD - 0.01}))
        asyncio.run(models(str(out), ["fake/one"], ledger))
        ok = ok and len(served) == 11 and json.loads(ledger.read_text())["booked_usd"] == CAP_USD - 0.01
    server.shutdown()
    print("selftest", "PASS" if ok else "FAIL")
    return not ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--out", default="c7-results.json")
    parser.add_argument("--models", nargs="*", default=MODELS)
    args = parser.parse_args()
    if args.reference:
        sys.exit(bool(asyncio.run(reference())))
    if args.selftest:
        sys.exit(selftest())
    if not os.environ.get("OPENROUTER_API_KEY"):
        sys.exit("OPENROUTER_API_KEY is not set")
    sys.exit(not asyncio.run(models(args.out, args.models, LEDGER)))
