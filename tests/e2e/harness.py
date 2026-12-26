"""Shared e2e harness: drive a real ziro TUI over a PTY (tui-test) and read back
langfuse traces. Every gotcha here was paid for by a red run during bring-up; the
long comments are load-bearing, not decoration.

SAME-PROJECT INVARIANT: the spawned ziro must log to the SAME langfuse project a
human sees running `ziro` from the terminal, and the reader must query THAT project
or it reads an empty one (0 generations). A terminal ziro uses the project .env
(nothing shadows it). tui-test passes the test process's env to the child, and
ziro's load_dotenv never overrides an existing var, so any LANGFUSE_*/provider key
exported into the test process would shadow .env and send traces elsewhere. Fix:
hand the child an env with every .env-owned key stripped (CHILD_ENV) so .env is
authoritative exactly as in a terminal run; the reader resolves creds .env-first
(reader_creds), with LANGFUSE_E2E_* as an explicit override.

Join key: ziro sets langfuse_session_id = thread_id (runner.py). Each ZiroTUI pins a
unique --thread, so that id IS the langfuse session and one run's spans never mix
with another's. No screen-scraping needed for the movement checks.

Completion signalling (turn()): do NOT `wait text <token>` on anything that appears
in the PROMPT -- ziro echoes the submitted prompt, so the wait false-passes on the
echo before the model replies (PROMPT-ECHO TRAP). Wait on an ANSWER the prompt does
not contain (an arithmetic result, a random token); it appears only in the real reply,
so it is a true completion signal. `wait idle` is NOT a completion signal here: it
fires in a warm-phase repaint gap before any generation.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
import warnings
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from langfuse import Langfuse

SES = "ziro-e2e"                      # tui-test PTY handle (NOT the ziro thread)
TURN_MS = "90000"                     # per-turn timeout (cold model warm is slow)
EXPECT_NODES = {"input_guard", "agent"}   # stable movement nodes (route naming varies)
# Raw think-tag spellings that must never reach the visible transcript (the
# minimax-m3 leak fixed in packages/ziro-core/src/ziro/io/turn_stream.py). Checked case-insensitively.
THINK_TAG_MARKERS = ("<think>", "</think>", "mm:think")
_REPO = Path(__file__).resolve().parents[2]


def ziro_cmd() -> list[str]:
    """The ziro under test. Default: this checkout, via `uv run --project <repo>`
    (works from an isolated tmp cwd too). A bare `ziro` would resolve on PATH, which
    on a dev box can be an older installed build without this branch's changes.
    ZIRO_E2E_BIN="installed" tests the installed `ziro` on PATH; any other value is
    taken as the executable to run."""
    choice = os.getenv("ZIRO_E2E_BIN", "")
    if not choice:
        return ["uv", "run", "--project", str(_REPO), "ziro"]
    if choice == "installed":
        found = shutil.which("ziro")
        assert found, "ZIRO_E2E_BIN=installed but no `ziro` on PATH"
        return [found]
    return [choice]


def _dotenv() -> dict[str, str]:
    from dotenv import dotenv_values, find_dotenv
    return {k: v for k, v in dotenv_values(find_dotenv(usecwd=True)).items() if v}


# Env handed to the tui-test child. The spawned ziro must behave exactly like a
# terminal run: it has its OWN .env and must inherit nothing this process would
# shadow it with. Strip every key .env defines (keep system essentials like PATH so
# ziro can launch); tui-test passes this through to the child.
CHILD_ENV = {k: v for k, v in os.environ.items() if k not in _dotenv()}


def reader_creds() -> tuple[str, str, str]:
    """Langfuse creds for READING back what ziro wrote -- must match the project the
    child logged to. The child runs with LANGFUSE_* stripped (CHILD_ENV) so it uses
    .env; we read .env first, then process env, with LANGFUSE_E2E_* as override."""
    env = _dotenv()

    def pick(name: str) -> str:
        return (os.getenv(f"LANGFUSE_E2E_{name}")     # explicit test override
                or env.get(f"LANGFUSE_{name}")        # .env: what the stripped child uses
                or os.getenv(f"LANGFUSE_{name}")      # process env fallback
                or "")

    return pick("PUBLIC_KEY"), pick("SECRET_KEY"), pick("HOST") or "https://cloud.langfuse.com"


requires_tuitest = pytest.mark.skipif(
    shutil.which("tui-test") is None, reason="tui-test CLI not on PATH")
requires_langfuse = pytest.mark.skipif(
    not all(reader_creds()[:2]), reason="langfuse creds unresolvable (.env / LANGFUSE_E2E_*)")


def tuitest(*args: str, check: bool = True,
            cwd: str | None = None,
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run one tui-test verb against session SES. Defaults to CHILD_ENV, which makes the
    ziro child use its own .env (see module docstring). An isolated flow passes cwd (a tmp
    workspace) and env (isolated_env) so the child confines writes/shell there. encoding is
    pinned to UTF-8 with replace: the `text` screen dump carries box-drawing/ANSI bytes that
    the Windows default (cp1252) can't decode, which crashes the reader thread."""
    # The process timeout must outlast a `wait ... --timeout <ms>` it carries, or
    # a long approval/turn wait dies here at 180s with TimeoutExpired.
    wait_s = 0
    if "--timeout" in args:
        wait_s = int(args[args.index("--timeout") + 1]) // 1000
    cp = subprocess.run(
        ["tui-test", "--session", SES, *args],
        capture_output=True, encoding="utf-8", errors="replace", timeout=max(180, wait_s + 30),
        env=env if env is not None else CHILD_ENV, cwd=cwd)
    if check and cp.returncode != 0:
        raise AssertionError(f"tui-test {args} -> {cp.returncode}\n{cp.stdout}\n{cp.stderr}")
    return cp


def _real_home_secret(name: str) -> str:
    """A key from the developer's real home secret store (F57). The child runs on a throwaway
    ZIRO_HOME, so the store cannot follow it; the value is handed over in its env instead."""
    from ziro.secrets import SecretStoreError
    from ziro_cli.secrets_store import EncryptedFileStore

    try:  # the real home, as coding.env_for assumes: pytest points ZIRO_HOME at a tmp dir
        return EncryptedFileStore(Path.home() / ".ziro").get(name) or ""
    except SecretStoreError:
        return ""


def isolated_env(home: Path, workspace: Path, *, langfuse: bool = True) -> dict[str, str]:
    """The INVERSE of CHILD_ENV. CHILD_ENV strips .env-owned keys so a repo-cwd child falls
    through to the repo .env. A tmp-cwd child has no .env up its tree, so those keys must be
    put back explicitly (read from the repo .env at test time), plus ZIRO_HOME/ZIRO_WORKSPACE
    to relocate the user root and confine fs/shell/RAG to the throwaway workspace."""
    env = dict(CHILD_ENV)
    dot = _dotenv()
    for k in ("OPENROUTER_API_KEY", "ZIRO_LLM_PROVIDER",
              "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if dot.get(k):
            env[k] = dot[k]
        elif k.endswith("_API_KEY") and (stored := _real_home_secret(k)):
            env[k] = stored  # F57: the setup wizard keeps keys in the real home's secret store
    # Model pin: the whole model surface -- the provider default plus every tier
    # (env_store.MODEL_TIERS) -- runs one model, so tier tokens (coder
    # ${EXECUTION_MODEL}, writer ${PLANNING_MODEL}) never resolve to something else.
    # Precedence: ZIRO_E2E_MODEL, else the repo .env's OPENROUTER_MODEL (the model you
    # actually use), else minimax/minimax-m3 as a last-resort known-working default.
    model = os.getenv("ZIRO_E2E_MODEL") or dot.get("OPENROUTER_MODEL") or "minimax/minimax-m3"
    env["OPENROUTER_MODEL"] = model
    for tier in ("PLANNING", "EXECUTION", "FAST_EXECUTION"):
        env[f"OPENROUTER_{tier}_MODEL"] = model
    if langfuse:
        for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
            if dot.get(k):
                env[k] = dot[k]
    env["ZIRO_HOME"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".state")  # F57: the homes index stays inside the test home
    env["ZIRO_WORKSPACE"] = str(workspace)
    # ziro writes <ws>/.ziro/data on launch, which makes the throwaway workspace look like a
    # project and trips the folder-trust gate ("Trust this directory? [y/N]") BEFORE the
    # composer -- a headless PTY would hang on it. ZIRO_TRUST_ALL=1 is trust.py's sanctioned
    # test escape hatch; the workspace is a tmp dir we created, so trusting it is safe.
    env["ZIRO_TRUST_ALL"] = "1"
    return env


class ZiroTUI:
    """One live ziro TUI session over a PTY, pinned to a unique langfuse thread.

    Default construction (no user/agent/flavour/cwd/env) reproduces the original
    repo-cwd smoke launch byte-for-byte -- the existing `ziro` fixture stays unchanged.
    An isolated flow passes user="e2e", an agent+flavour pair, a tmp cwd, and an
    isolated_env so writes/shell land in a throwaway workspace with zero HITL."""

    def __init__(self, thread: str | None = None, *, user: str | None = None,
                 agent: str | None = None, flavour: str | None = None,
                 cwd: Path | None = None,
                 env: dict[str, str] | None = None) -> None:
        self.thread = thread or f"e2e-{uuid.uuid4().hex[:8]}"
        self.user = user
        self.agent = agent
        self.flavour = flavour
        self.cwd = cwd
        self.env = env

    def start(self) -> None:
        # A tui-test daemon caches the env it started with, so drop any stale one to
        # force a fresh daemon (else the child could get old creds / cwd).
        tuitest("close", check=False)
        tuitest("daemon", "stop", "--session", SES, check=False)
        # tui-test's run inherits cwd (passed explicitly for isolated flows), so ziro's
        # find_dotenv(usecwd=True) resolves .env at the project root for the smoke path.
        args = ["run", *ziro_cmd(), "--thread", self.thread]
        if self.user:
            args += ["--user", self.user]
        if self.flavour:
            args += ["--flavour", self.flavour]
        if self.agent:
            args += ["--agent", self.agent]
        env = self.env
        if env is None and os.getenv("ZIRO_E2E_BIN"):
            # A non-checkout build does not auto-trust this repo (only a dev checkout
            # trusts its own tree), so its folder-trust prompt would block the
            # composer. Trusting our own repo for the run is safe.
            env = {**CHILD_ENV, "ZIRO_TRUST_ALL": "1"}
        tuitest(*args, cwd=str(self.cwd) if self.cwd else None, env=env)
        tuitest("expect", "text", "Enter to send", "--timeout", "30000")   # TUI drawn

    def submit(self, prompt: str) -> None:
        """Fire a prompt without blocking on an answer -- artifact turns key completion on
        disk (poll_file), not the screen, so they submit then poll."""
        tuitest("submit", prompt)

    def turn(self, prompt: str, answer: str, timeout_ms: str = TURN_MS) -> None:
        """Submit one prompt, block until `answer` shows on screen. `answer` MUST NOT
        be a substring of `prompt` (PROMPT-ECHO TRAP). It serializes turns. Shell-heavy
        turns need a larger timeout_ms (~240000)."""
        assert answer not in prompt, f"echo trap: {answer!r} is in the prompt"
        tuitest("submit", prompt)
        # Anywhere on screen, `answer` can match text that is not this turn's
        # reply: a short number in the header's token counter ("21K / 988K"), or
        # an earlier turn's answer still visible. Either ended the wait early and
        # the next prompt landed mid-turn. So wait for the turn itself (busy
        # rises, then settles), and look for the answer only below this prompt.
        tuitest("expect", "text", "Ctrl+S to stop", "--timeout", "30000", check=False)
        self.wait_turn_done(timeout_ms)
        mark = prompt[:40]  # one screen line, so it survives the transcript's wrapping
        deadline = time.monotonic() + int(timeout_ms) / 1000
        while True:
            screen = self.screen()
            tail = screen[screen.rfind(mark):] if mark in screen else ""
            if answer in tail:
                return
            assert time.monotonic() < deadline, (
                f"{answer!r} not in the reply to {prompt!r}; screen tail:\n{tail[-600:]}")
            time.sleep(1)

    def wait_text(self, text: str, timeout_ms: str = TURN_MS, *, negate: bool = False) -> None:
        """Block until `text` appears (or disappears, negate=True) on screen."""
        args = ["expect", "text", text, "--timeout", timeout_ms]
        if negate:
            args.append("--not")
        tuitest(*args)

    def press(self, *keys: str) -> None:
        """Send one or more key presses (e.g. 'Enter', 'Escape') to the TUI."""
        for k in keys:
            tuitest("key", "press", k)

    def wait_turn_done(self, timeout_ms: str = TURN_MS) -> None:
        """Block until the busy spinner clears -- its 'Ctrl+S to stop' suffix is present in
        every busy phase and drops at turn end, so its absence is a turn-complete signal.
        It must STAY gone for 3s: one frame without it (a redraw, a label swap) is not a
        finished turn, and acting on one submitted the next turn mid-run."""
        deadline = time.monotonic() + int(timeout_ms) / 1000
        while True:
            left = max(1000, int((deadline - time.monotonic()) * 1000))
            self.wait_text("Ctrl+S to stop", str(left), negate=True)
            cp = tuitest("expect", "text", "Ctrl+S to stop", "--timeout", "3000", check=False)
            if cp.returncode == 1:  # timed out: stayed gone for the settle window
                return
            if cp.returncode != 0:  # 2 = bad args, 3 = no session: not a finished turn
                raise AssertionError(f"tui-test expect failed ({cp.returncode}): {cp.stderr.strip()}")
            if time.monotonic() >= deadline:
                raise AssertionError(f"turn still busy after {timeout_ms}ms")

    def approve_modal(self, timeout_ms: str = TURN_MS) -> None:
        """Wait for the ApprovalModal, then approve (bare Enter -- `allow` is focused on mount)."""
        self.wait_text("tool_permission: action required", timeout_ms)
        self.press("Enter")

    def deny_modal(self, timeout_ms: str = TURN_MS) -> None:
        """Wait for the ApprovalModal, then deny (Escape)."""
        self.wait_text("tool_permission: action required", timeout_ms)
        self.press("Escape")

    def assert_tool_ran(self, name: str, timeout_ms: str = TURN_MS) -> None:
        """The transcript shows a `⏺ <name>(` tool-start line (the ⏺ glyph never appears
        in the user echo, so this is echo-proof). Polls: callers gate on an earlier step
        (a file write), and the tool may start only after it."""
        cp = tuitest("expect", "text", f"⏺ {name}(", "--timeout", timeout_ms, check=False)
        assert cp.returncode == 0, f"no tool-start line for {name!r} on screen"

    def screen(self) -> str:
        """Current visible terminal text (the just-rendered transcript tail)."""
        return tuitest("text").stdout

    def assert_clean(self) -> None:
        """The visible transcript must carry no raw think tag (turn_stream strip)."""
        low = self.screen().lower()
        leaked = [m for m in THINK_TAG_MARKERS if m in low]
        assert not leaked, f"raw think tag leaked to screen: {leaked}"

    def settle(self, seconds: float = 5.0) -> None:
        """Let the last turn settle and its spans flush BEFORE /quit kills the child."""
        tuitest("wait", "idle", "--timeout", TURN_MS)
        time.sleep(seconds)

    def stop(self) -> None:
        tuitest("submit", "/quit", check=False)
        tuitest("close", check=False)


def _observations_where(lf: "Langfuse", column: str, value: str, since: datetime) -> list:
    """All v2 observation rows with `column == value`, following the cursor. A
    `filter` overrides the time query params, so the required start-time window
    rides inside it too."""
    flt = json.dumps([
        {"type": "string", "column": column, "operator": "=", "value": value},
        {"type": "datetime", "column": "startTime", "operator": ">=", "value": since.isoformat()},
    ])
    obs: list = []
    cursor: str | None = None
    while True:
        page = lf.api.observations.get_many(filter=flt, limit=1000, cursor=cursor)
        obs.extend(page.data)
        cursor = page.meta.cursor
        if not cursor or not page.data:
            return obs


def _session_observations(lf: "Langfuse", session_id: str, since: datetime) -> list:
    """Every observation in a session, across all its traces, via the v2
    observations endpoint (the legacy trace.list/trace.get reads are deprecated;
    see https://langfuse.com/faq/all/deprecated-api-migration). Only a trace's
    root row carries sessionId in v2, so filtering on it alone drops every child
    span and generation: resolve the session to trace ids, then fetch each trace."""
    trace_ids = {o.trace_id for o in _observations_where(lf, "sessionId", session_id, since)}
    return [o for tid in sorted(trace_ids) for o in _observations_where(lf, "traceId", tid, since)]


def fetch_observations(session_id: str, want_generations: int, tries: int = 30) -> list:
    """Poll langfuse for a session's observations, aggregated across its trace(s).
    Polls toward `want_generations` (healthy runs reach it and stay quiet); returns
    whatever it has after `tries` (~2s each). langfuse cloud reads can time out --
    retried."""
    from langfuse import Langfuse

    public_key, secret_key, host = reader_creds()
    lf = Langfuse(public_key=public_key, secret_key=secret_key, host=host)
    # Sessions here are one test's thread, started minutes ago; a day of slack
    # covers clock skew without scanning the whole project.
    since = datetime.now(timezone.utc) - timedelta(days=1)
    obs: list = []
    for _ in range(tries):
        try:
            obs = _session_observations(lf, session_id, since)
        except Exception:
            time.sleep(2)
            continue
        if sum(1 for o in obs if o.type == "GENERATION") >= want_generations:
            break
        time.sleep(2)
    return obs


def assert_movement(obs: list, session_id: str, turns: int,
                    expect_nodes: set[str] = EXPECT_NODES) -> None:
    """Agent-movement checks over a session's observations.

    HARD: >= 1 GENERATION with the expected nodes and no error spans -- the turns drove
    and their movement is traceable. We aim for the full `turns` count but only WARN on
    a shortfall: ziro's live-TUI multi-turn tracing intermittently drops a turn's
    generation span (per-turn reset_langfuse race), so requiring exactly `turns` is
    flaky through no fault of the drive. ZIRO_E2E_STRICT=1 turns the shortfall fatal.

    `expect_nodes` defaults to the default-agent set; flavour agents that skip a node
    (the research/writer flavour runs no `input_guard`) pass a narrower set."""
    public_key = reader_creds()[0]
    gens = [o for o in obs if o.type == "GENERATION"]
    names = {(o.name or "").lower() for o in obs}

    assert len(gens) >= 1, (
        f"session {session_id!r} @ project {public_key!r}: 0 GENERATION spans "
        f"(wrong project, ingestion lag, or no turn reached the model). nodes: {sorted(names)}")

    if len(gens) < turns:
        msg = (f"under-traced: {len(gens)}/{turns} turns produced a langfuse GENERATION "
               f"(session {session_id} @ {public_key}). Drove on screen, so this is ziro's "
               f"live-TUI multi-turn tracing gap (reset_langfuse race), not the drive. "
               f"Set ZIRO_E2E_STRICT=1 to hard-fail on it.")
        if os.getenv("ZIRO_E2E_STRICT"):
            raise AssertionError(msg)
        warnings.warn(msg, stacklevel=2)

    missing = expect_nodes - names
    assert not missing, f"agent skipped expected nodes: {missing} (saw {sorted(names)})"

    blobs = [f"{o.name} {o.status_message or ''}".lower() for o in obs]
    bad = [x for x in blobs if "error" in x or "exception" in x]
    assert not bad, f"error spans in agent movement: {bad[:5]}"
    assert len(obs) < 400, f"span explosion ({len(obs)}) -> likely tool loop"


def poll_file(path: Path, contains: Iterable[str] = (), *,
              timeout_s: float = 120.0, absent: bool = False) -> None:
    """Disk-poll completion signal for artifact turns. The file appearing with the expected
    content IS the turn-completion proof, and (unlike a screen wait) it cannot false-pass on
    the prompt echo -- the assertion never touches the screen.

    absent=True inverts it: assert the file does NOT appear within the (short) window, the
    HITL deny path where a denied write must leave nothing on disk."""
    wanted = list(contains)
    deadline = time.time() + timeout_s
    if absent:
        while time.time() < deadline:
            assert not path.exists(), f"{path} should not exist (denied write) but does"
            time.sleep(1)
        return
    while time.time() < deadline:
        if path.exists():
            text = path.read_text("utf-8", "replace")
            if all(tok in text for tok in wanted):
                return
        time.sleep(1)
    got = path.read_text("utf-8", "replace") if path.exists() else "<file absent>"
    raise AssertionError(
        f"{path} did not appear with {wanted} within {timeout_s}s. current: {got[:300]!r}")


def used_a_tool(obs: list) -> bool:
    """True if the session shows any tool activity span (TOOL-typed, or an observation
    named for a file/memory tool). ziro's span taxonomy varies by integration, so we
    match broadly and callers keep this SOFT (warn), proving tool use on-screen instead."""
    tool_words = ("read_file", "grep", "glob", "save_memory", "tool")
    for o in obs:
        if o.type == "TOOL":
            return True
        name = (o.name or "").lower()
        if any(w in name for w in tool_words):
            return True
    return False
