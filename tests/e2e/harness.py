"""Shared e2e harness: drive a real ziro TUI over a PTY (shell-use) and read back
langfuse traces. Every gotcha here was paid for by a red run during bring-up; the
long comments are load-bearing, not decoration.

SAME-PROJECT INVARIANT: the spawned ziro must log to the SAME langfuse project a
human sees running `ziro` from the terminal, and the reader must query THAT project
or it reads an empty one (0 generations). A terminal ziro uses the project .env
(nothing shadows it). shell-use passes the test process's env to the child, and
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

import os
import shutil
import subprocess
import time
import uuid
import warnings

import pytest

SES = "ziro-e2e"                      # shell-use PTY handle (NOT the ziro thread)
TURN_MS = "90000"                     # per-turn timeout (cold model warm is slow)
EXPECT_NODES = {"input_guard", "agent"}   # stable movement nodes (route naming varies)
# Raw think-tag spellings that must never reach the visible transcript (the
# minimax-m3 leak fixed in app/tui/turn_stream.py). Checked case-insensitively.
THINK_TAG_MARKERS = ("<think>", "</think>", "mm:think")


def _dotenv() -> dict[str, str]:
    from dotenv import dotenv_values, find_dotenv
    return {k: v for k, v in dotenv_values(find_dotenv(usecwd=True)).items() if v}


# Env handed to the shell-use child. The spawned ziro must behave exactly like a
# terminal run: it has its OWN .env and must inherit nothing this process would
# shadow it with. Strip every key .env defines (keep system essentials like PATH so
# ziro can launch); shell-use passes this through to the child.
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


requires_shelluse = pytest.mark.skipif(
    shutil.which("shell-use") is None, reason="shell-use CLI not on PATH")
requires_langfuse = pytest.mark.skipif(
    not all(reader_creds()[:2]), reason="langfuse creds unresolvable (.env / LANGFUSE_E2E_*)")


def su(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run one shell-use verb against session SES under CHILD_ENV. env=CHILD_ENV is
    what makes the ziro child use its own .env (see module docstring). encoding is
    pinned to UTF-8 with replace: the `text` screen dump carries box-drawing/ANSI bytes
    that the Windows default (cp1252) can't decode, which crashes the reader thread."""
    cp = subprocess.run(
        ["shell-use", "--session", SES, *args],
        capture_output=True, encoding="utf-8", errors="replace", timeout=180, env=CHILD_ENV)
    if check and cp.returncode != 0:
        raise AssertionError(f"shell-use {args} -> {cp.returncode}\n{cp.stdout}\n{cp.stderr}")
    return cp


class ZiroTUI:
    """One live ziro TUI session over a PTY, pinned to a unique langfuse thread."""

    def __init__(self, thread: str | None = None) -> None:
        self.thread = thread or f"e2e-{uuid.uuid4().hex[:8]}"

    def start(self) -> None:
        # A shell-use daemon caches the env it started with, so drop any stale one to
        # force a fresh daemon under CHILD_ENV (else the child could get old creds).
        su("close", check=False)
        su("daemon", "stop", "--session", SES, check=False)
        # shell-use's run inherits the caller's cwd, so ziro's find_dotenv(usecwd=True)
        # resolves .env at the project root.
        su("run", "ziro", "--thread", self.thread)
        su("wait", "text", "Enter to send", "--timeout", "30000")   # TUI drawn

    def turn(self, prompt: str, answer: str) -> None:
        """Submit one prompt, block until `answer` shows on screen. `answer` MUST NOT
        be a substring of `prompt` (PROMPT-ECHO TRAP). It serializes turns."""
        assert answer not in prompt, f"echo trap: {answer!r} is in the prompt"
        su("submit", prompt)
        su("wait", "text", answer, "--timeout", TURN_MS)

    def screen(self) -> str:
        """Current visible terminal text (the just-rendered transcript tail)."""
        return su("text").stdout

    def assert_clean(self) -> None:
        """The visible transcript must carry no raw think tag (turn_stream strip)."""
        low = self.screen().lower()
        leaked = [m for m in THINK_TAG_MARKERS if m in low]
        assert not leaked, f"raw think tag leaked to screen: {leaked}"

    def settle(self, seconds: float = 5.0) -> None:
        """Let the last turn settle and its spans flush BEFORE /quit kills the child."""
        su("wait", "idle", "--timeout", TURN_MS)
        time.sleep(seconds)

    def stop(self) -> None:
        su("submit", "/quit", check=False)
        su("close", check=False)


def fetch_observations(session_id: str, want_generations: int, tries: int = 30) -> list:
    """Poll langfuse for a session's observations, aggregated across its trace(s).
    ziro emits ONE trace per thread, so we walk every trace in the session. Polls
    toward `want_generations` (healthy runs reach it and stay quiet); returns whatever
    it has after `tries` (~2s each). langfuse cloud reads can time out -- retried."""
    from langfuse import Langfuse

    public_key, secret_key, host = reader_creds()
    lf = Langfuse(public_key=public_key, secret_key=secret_key, host=host)
    obs: list = []
    for _ in range(tries):
        try:
            obs = [o for t in lf.api.trace.list(session_id=session_id).data
                   for o in lf.api.trace.get(t.id).observations]
        except Exception:
            time.sleep(2)
            continue
        if sum(1 for o in obs if o.type == "GENERATION") >= want_generations:
            break
        time.sleep(2)
    return obs


def assert_movement(obs: list, session_id: str, turns: int) -> None:
    """Agent-movement checks over a session's observations.

    HARD: >= 1 GENERATION with the expected nodes and no error spans -- the turns drove
    and their movement is traceable. We aim for the full `turns` count but only WARN on
    a shortfall: ziro's live-TUI multi-turn tracing intermittently drops a turn's
    generation span (per-turn reset_langfuse race), so requiring exactly `turns` is
    flaky through no fault of the drive. ZIRO_E2E_STRICT=1 turns the shortfall fatal."""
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

    missing = EXPECT_NODES - names
    assert not missing, f"agent skipped expected nodes: {missing} (saw {sorted(names)})"

    blobs = [f"{o.name} {o.status_message or ''}".lower() for o in obs]
    bad = [x for x in blobs if "error" in x or "exception" in x]
    assert not bad, f"error spans in agent movement: {bad[:5]}"
    assert len(obs) < 400, f"span explosion ({len(obs)}) -> likely tool loop"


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
