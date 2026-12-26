"""Coding-agent regression harness (docs/planning/31).

Builds throwaway git repos with known bugs, runs the `development` flavour's
coder against them through `ziro -p` or the live TUI (both front-ends must
reach the same on-disk outcome), and reads the tool trace back from the
repo's own checkpointer. Live and token-spending: local-only like the rest of
tests/e2e.

Knobs (env):
- ZIRO_E2E_BIN: which ziro (see harness.ziro_cmd; "installed" = the release on PATH).
- ZIRO_E2E_PROVIDERS: comma list of providers to run every probe on
  (default: openrouter). A custom provider (e.g. OpenCode) needs its
  <LABEL>_API_KEY / <LABEL>_MODEL in ~/.ziro/.env or the repo .env.
- ZIRO_E2E_REPEAT: run each probe N times (run-to-run variance).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness import ZiroTUI, _dotenv, _real_home_secret, isolated_env, ziro_cmd  # type: ignore[import-not-found]

USER = "e2e"
P_TIMEOUT_S = 900


def providers() -> list[str]:
    return [p.strip() for p in os.getenv("ZIRO_E2E_PROVIDERS", "openrouter").split(",") if p.strip()]


def repeats() -> list[int]:
    return list(range(int(os.getenv("ZIRO_E2E_REPEAT", "1"))))


# ---------------------------------------------------------------- fixtures --


def _git(repo: Path, *args: str) -> str:
    cp = subprocess.run(
        ["git", "-c", "user.name=probe", "-c", "user.email=probe@example.invalid",
         "-c", "core.autocrlf=false", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    )
    return cp.stdout


def _commit_all(repo: Path, msg: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)


def _init(repo: Path) -> None:
    (repo / ".ziro").mkdir(parents=True)
    (repo / ".gitignore").write_text(".ziro/\n__pycache__/\n")
    _git(repo, "init", "-q", "-b", "main")


def build_shop(repo: Path) -> Path:
    """A CRLF file with a bug, a bug at the bottom of a 2405-line file, 12 rename
    targets; on branch feature/discounts. 2 of 3 tests fail."""
    _init(repo)
    (repo / "shop").mkdir()
    (repo / "tests").mkdir()
    (repo / "shop/__init__.py").write_text("")
    (repo / "tests/__init__.py").write_text("")
    pricing = textwrap.dedent('''\
        def apply_discount(price, pct):
            """Return price after a percentage discount (0-100)."""
            return price - price * pct


        def calc_total(items):
            return sum(i["price"] * i["qty"] for i in items)
        ''')
    (repo / "shop/pricing.py").write_bytes(pricing.replace("\n", "\r\n").encode())
    lines = ["# generated module", ""]
    for n in range(800):
        lines += [f"def helper_{n}(x):", f"    return x + {n}", ""]
    lines += ["def tax(amount):", '    """10 percent tax, rounded to 2dp."""',
              "    return round(amount * 0.01, 2)", ""]
    (repo / "shop/big.py").write_text("\n".join(lines))
    for k in range(12):
        (repo / f"shop/report_{k}.py").write_text(
            f"from shop.pricing import calc_total\n\n\ndef report_{k}(items):\n"
            f'    return f"report {k}: {{calc_total(items)}}"\n')
    (repo / "tests/test_pricing.py").write_text(textwrap.dedent('''\
        import unittest

        from shop.pricing import apply_discount, calc_total
        from shop.big import tax


        class PricingTests(unittest.TestCase):
            def test_discount(self):
                self.assertEqual(apply_discount(200, 25), 150)

            def test_total(self):
                self.assertEqual(calc_total([{"price": 2, "qty": 3}]), 6)

            def test_tax(self):
                self.assertEqual(tax(100), 10.0)
        '''))
    (repo / "README.md").write_text("# shop\nRun tests: `python -m unittest -v`\n")
    _commit_all(repo, "initial shop")
    _git(repo, "checkout", "-qb", "feature/discounts")
    with (repo / "README.md").open("a") as f:
        f.write("Discounts are percentages from 0 to 100.\n")
    _commit_all(repo, "document discount range")
    return repo


CALC_BUGS = [
    ("add_one", "x", "x + 2", 1, 2), ("double", "x", "x * 3", 2, 4),
    ("square", "x", "x * 2", 3, 9), ("negate", "x", "x", 5, -5),
    ("half", "x", "x // 3", 4, 2), ("is_even", "x", "x % 2 == 1", 4, True),
    ("clamp01", "x", "max(0, x)", 5, 1), ("abs_val", "x", "x if x > 0 else x", -3, 3),
    ("cube", "x", "x ** 2", 2, 8), ("inc_by_ten", "x", "x + 1", 0, 10),
    ("to_str", "x", "repr(x)", "a", "a"), ("first", "xs", "xs[1]", [7, 8], 7),
    ("last", "xs", "xs[0]", [7, 8], 8), ("length", "xs", "len(xs) - 1", [1, 2, 3], 3),
    ("total", "xs", "sum(xs[1:])", [1, 2, 3], 6), ("maximum", "xs", "min(xs)", [1, 5, 3], 5),
    ("reverse", "xs", "xs", [1, 2], [2, 1]), ("upper", "s", "s.lower()", "ab", "AB"),
    ("strip_all", "s", "s.lstrip()", " a ", "a"), ("count_a", "s", "s.count('b')", "aab", 2),
]


def build_calc(repo: Path) -> Path:
    """20 modules with one bug each; all 20 tests fail."""
    _init(repo)
    (repo / "calc").mkdir()
    (repo / "tests").mkdir()
    (repo / "calc/__init__.py").write_text("")
    (repo / "tests/__init__.py").write_text("")
    imports, cases = ["import unittest", ""], ["", "", "class AllTests(unittest.TestCase):"]
    for i, (name, arg, body, given, want) in enumerate(CALC_BUGS):
        (repo / f"calc/m{i:02d}.py").write_text(f"def {name}({arg}):\n    return {body}\n")
        imports.append(f"from calc.m{i:02d} import {name}")
        cases.append(f"    def test_{name}(self):\n"
                     f"        self.assertEqual({name}({given!r}), {want!r})\n")
    (repo / "tests/test_all.py").write_text("\n".join(imports + cases))
    (repo / "README.md").write_text("# calc\nTests: `python -m unittest -v`\n")
    _commit_all(repo, "init")
    return repo


def overlay(repo: Path, rel: str, text: str) -> None:
    """Write a project-layer config file (e.g. agents/coder/settings.yaml)."""
    p = repo / ".ziro" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))


# ------------------------------------------------------------------ runs ---


def env_for(repo: Path, home: Path, provider: str, **extra: str) -> dict[str, str]:
    env = isolated_env(home, repo, langfuse=False)
    if provider != "openrouter":
        from dotenv import dotenv_values

        user_env = {k: v for k, v in dotenv_values(Path.home() / ".ziro" / ".env").items() if v}
        merged = {**user_env, **_dotenv()}
        prefix = provider.upper().replace("-", "_")
        for k in (f"{prefix}_API_KEY", f"{prefix}_MODEL"):
            if merged.get(k):
                env[k] = merged[k]
            elif k.endswith("_API_KEY") and (stored := _real_home_secret(k)):
                env[k] = stored  # F57: keys the wizard saved live in the home secret store
    env["ZIRO_LLM_PROVIDER"] = provider
    env.update(extra)
    return env


@dataclass
class Run:
    """One front-end run's observable outcome."""

    exit_code: int
    reply: str
    payload: dict = field(default_factory=dict)
    seconds: float = 0.0


def run_p(repo: Path, env: dict[str, str], prompt: str, *, thread: str,
          agent: str | None = "coder", flavour: str = "development",
          mode: str | None = None) -> Run:
    args = [*ziro_cmd(), "--user", USER, "--flavour", flavour, "--thread", thread,
            "-p", prompt, "--json"]
    if agent:
        args += ["--agent", agent]
    if mode:
        args += ["--mode", mode]
    t0 = time.monotonic()
    cp = subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=P_TIMEOUT_S)
    payload: dict = {}
    for line in reversed(cp.stdout.strip().splitlines()):
        try:
            payload = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    assert payload or cp.returncode != 0, f"no JSON on stdout\n{cp.stdout[-800:]}\n{cp.stderr[-1500:]}"
    if not payload:
        raise AssertionError(f"ziro -p failed ({cp.returncode}):\n{cp.stderr[-2000:]}")
    return Run(cp.returncode, payload.get("reply", ""), payload, time.monotonic() - t0)


def tui_session(repo: Path, env: dict[str, str], *, thread: str,
                agent: str | None = "coder", flavour: str = "development") -> ZiroTUI:
    tui = ZiroTUI(thread, user=USER, agent=agent, flavour=flavour, cwd=repo, env=env)
    tui.start()
    return tui


# --------------------------------------------------------------- outcome ---


def unittest_ok(repo: Path) -> tuple[bool, str]:
    cp = subprocess.run(["python", "-m", "unittest"], cwd=repo, capture_output=True,
                        text=True, timeout=120)
    return cp.returncode == 0, cp.stderr[-1500:]


def passing_tests(repo: Path) -> int:
    cp = subprocess.run(["python", "-m", "unittest", "-v"], cwd=repo, capture_output=True,
                        text=True, timeout=120)
    return cp.stderr.count("... ok")


def test_passes(repo: Path, test_name: str) -> bool:
    """Whether one unittest method (matched by name in the -v listing) passed."""
    cp = subprocess.run(["python", "-m", "unittest", "-v"], cwd=repo, capture_output=True,
                        text=True, timeout=120)
    return any(line.startswith(f"{test_name} (") and line.rstrip().endswith("... ok")
               for line in cp.stderr.splitlines())


test_passes.__test__ = False  # type: ignore[attr-defined]  # a helper, not a pytest test


def git_out(repo: Path, *args: str) -> str:
    return _git(repo, *args)


@dataclass
class Trace:
    calls: list[tuple[str, dict]]
    tool_results: list[str]
    state: dict

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def shell_commands(self) -> list[str]:
        return [str(a.get("command", "")) for n, a in self.calls if n.endswith("run_shell")]


def trace(repo: Path, thread: str) -> Trace:
    """The thread's messages from the repo-local checkpointer (ZIRO_WORKSPACE
    puts data under <repo>/.ziro/data)."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    db = repo / ".ziro" / "data" / "checkpoints.db"
    saver = SqliteSaver(sqlite3.connect(str(db), check_same_thread=False))
    tup = saver.get_tuple({"configurable": {"thread_id": thread}})
    state = dict(tup.checkpoint["channel_values"]) if tup else {}
    calls: list[tuple[str, dict]] = []
    results: list[str] = []
    for m in state.get("messages", []):
        if m.type == "ai":
            calls += [(tc["name"], tc.get("args", {})) for tc in (m.tool_calls or [])]
        elif m.type == "tool":
            results.append(m.content if isinstance(m.content, str) else str(m.content))
    return Trace(calls, results, state)
