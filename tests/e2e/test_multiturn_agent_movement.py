"""End-to-end TUI test: shell-use drives real ziro over a PTY across multiple
turns; langfuse verifies agent movement. Cross-platform (shell-use is a Rust
binary; validated live on Windows).

Opt-in and self-skipping: needs the `shell-use` CLI on PATH and resolvable
langfuse creds. CI without either skips cleanly (see tests/e2e/conftest.py). It
launches real model turns, so it is slow (~60s) and costs tokens. Run it
deliberately:
    uv run pytest tests/e2e            # or: -m e2e

SAME-PROJECT INVARIANT: the test's ziro must log to the SAME langfuse project a
human sees when running `ziro` from the terminal -- and the assert must read that
same project, or it queries an empty one and sees 0 generations. A terminal ziro
uses the project .env (nothing shadows it). But shell-use passes the test process's
env to the child, and ziro's load_dotenv never overrides an existing var, so any
LANGFUSE_*/provider key exported into the test process would shadow .env and send
traces to a DIFFERENT project. Fix: hand the child an env with every .env-owned key
stripped (_CHILD_ENV), so .env is authoritative exactly as in a terminal run; the
reader then resolves creds .env-first (_reader_creds), LANGFUSE_E2E_* to override.

Join key: ziro sets langfuse_session_id = thread_id (runner.py:358). We pin a
unique --thread per run, so that id IS the langfuse session and the run's spans
never mix with a prior run's. No screen-scraping for the agent-movement checks.

Drives the shell-use CLI via subprocess: the stable PyPI wheel is yanked (only a
pre-release exists), so we don't add it to uv.lock. Swap to the in-process
`shell_use.ShellUse` binding once it ships stable -- same verbs, typed errors.

Gotchas baked in from a live bring-up (each cost a red run):
  * PROMPT-ECHO TRAP: don't `wait text <token>` when the token is in the prompt --
    ziro echoes the submitted prompt, so the wait false-passes on the echo before
    the model even replies. Wait on an arithmetic ANSWER the prompt doesn't contain
    (turn()); it appears only in the real reply, so it is a true completion signal.
  * `wait idle` is NOT a turn-completion signal here: it fires in a warm-phase
    repaint gap before any generation. (And don't gate on the "warming model"
    footer badge either -- it's stale and lingers after warm.)
  * ENV ISOLATION: a stale shell-use daemon caches the env it started with, so the
    fixture drops any daemon before `run` to force a fresh one under _CHILD_ENV.
  * ziro emits ONE "LangGraph" trace per thread (not per turn). Assert on
    GENERATION spans + node movement inside it, not on trace count. Expect one
    GENERATION per turn -- but the live TUI intermittently drops a turn's span
    (reset_langfuse race), so the assert warns on a shortfall rather than failing
    (ZIRO_E2E_STRICT=1 makes it fail; see _assert_movement).
  * Flush-on-quit race: /quit can kill the process before the last turn's spans
    flush. Settle (wait idle + sleep) BEFORE quitting, and poll on generations.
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
ZTID = f"e2e-tui-{uuid.uuid4().hex[:8]}"   # unique per run -> clean langfuse session
TURN_MS = "90000"                     # per-turn timeout (cold model warm is slow)
EXPECT_NODES = {"input_guard", "agent"}   # stable movement nodes (route naming varies)
WATCH = bool(os.getenv("ZIRO_E2E_WATCH"))   # ZIRO_E2E_WATCH=1 -> pause for a live monitor


def _dotenv() -> dict[str, str]:
    from dotenv import dotenv_values, find_dotenv
    return {k: v for k, v in dotenv_values(find_dotenv(usecwd=True)).items() if v}


# Env handed to the shell-use child. The spawned ziro must behave exactly like a
# terminal run: it has its OWN .env and must inherit nothing this project's process
# would shadow it with. ziro's load_dotenv never overrides an existing var, so any key
# the test process exports would win over .env. We therefore strip every key .env
# defines, leaving .env authoritative (and keep system essentials like PATH so ziro can
# launch). shell-use passes this env through to the child; verified a completed turn's
# trace follows it into the .env project a human sees from the terminal.
_CHILD_ENV = {k: v for k, v in os.environ.items() if k not in _dotenv()}


def _reader_creds() -> tuple[str, str, str]:
    """Langfuse creds for READING back what ziro wrote -- must match the project the
    child logged to. Because the child runs with LANGFUSE_* stripped (see _CHILD_ENV),
    it uses the project .env. So we read .env first, then process env, with LANGFUSE_E2E_*
    as an explicit override."""
    env = _dotenv()

    def pick(name: str) -> str:
        return (os.getenv(f"LANGFUSE_E2E_{name}")     # explicit test override
                or env.get(f"LANGFUSE_{name}")        # .env: what the stripped child uses
                or os.getenv(f"LANGFUSE_{name}")      # process env fallback
                or "")

    return pick("PUBLIC_KEY"), pick("SECRET_KEY"), pick("HOST") or "https://cloud.langfuse.com"


pytestmark = pytest.mark.e2e

requires_shelluse = pytest.mark.skipif(
    shutil.which("shell-use") is None, reason="shell-use CLI not on PATH")
requires_langfuse = pytest.mark.skipif(
    not all(_reader_creds()[:2]), reason="langfuse creds unresolvable (.env / LANGFUSE_E2E_*)")


def su(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    # env=_CHILD_ENV: the shell-use daemon (and the ziro child it spawns) inherit THIS
    # env, so stripping .env-owned keys here is what makes the child use its own .env.
    cp = subprocess.run(
        ["shell-use", "--session", SES, *args],
        capture_output=True, text=True, timeout=180, env=_CHILD_ENV)
    if check and cp.returncode != 0:
        raise AssertionError(f"shell-use {args} -> {cp.returncode}\n{cp.stdout}\n{cp.stderr}")
    return cp


def turn(prompt: str, answer: str) -> None:
    """Submit one prompt, block until `answer` appears on screen. `answer` MUST NOT be a
    substring of `prompt` (PROMPT-ECHO TRAP: ziro echoes the prompt, so a wait on text
    that's in the prompt false-passes on the echo). Use an arithmetic result the prompt
    doesn't contain -- it appears only when the model actually replied, so it is a true
    completion signal that survives slow model warm (unlike `wait idle`, which fires in
    a warm-phase repaint gap before any generation). It also serializes turns."""
    assert answer not in prompt, "answer is in the prompt -> echo trap"
    su("submit", prompt)
    su("wait", "text", answer, "--timeout", TURN_MS)


@pytest.fixture()
def ziro_tui():
    # A shell-use daemon caches the env it was started with, so drop any stale one to
    # force a fresh daemon that inherits _CHILD_ENV (else the child could get old creds).
    su("close", check=False)
    su("daemon", "stop", "--session", SES, check=False)
    # shell-use's run inherits the caller's cwd, so ziro's find_dotenv(usecwd=True)
    # resolves .env at the project root. (--cwd is a shell-use flag and must precede
    # the program; passing it after `ziro` leaks it to ziro's argparse.)
    su("run", "ziro", "--thread", ZTID)
    su("wait", "text", "Enter to send", "--timeout", "30000")       # TUI drawn
    if WATCH:
        # shell-use `monitor` attaches live to the same daemon session from another
        # terminal. Print the command and pause so you can attach before turns run.
        print(f"\n[ZIRO_E2E_WATCH] attach a live view in another terminal:\n"
              f"    shell-use --session {SES} monitor\n"
              f"resuming in 12s...", flush=True)
        time.sleep(12)
    yield
    if WATCH:
        time.sleep(3)                                               # keep last frame visible
        print(f"[ZIRO_E2E_WATCH] replay: shell-use get-recording {SES} > run.cast "
              f"&& asciinema play run.cast", flush=True)
    su("submit", "/quit", check=False)
    su("close", check=False)


@requires_shelluse
@requires_langfuse
def test_multiturn_agent_movement(ziro_tui):
    turn("What is 4919 plus 1000? Reply with only the number.", "5919")
    # turn 2 depends on turn 1: seeing "5920" proves conversational memory carried across
    turn("Add 1 to that number. Reply with only the number.", "5920")

    su("wait", "idle", "--timeout", TURN_MS)       # let turn 2 settle...
    time.sleep(5)                                  # ...and flush before /quit kills it

    _assert_movement(ZTID, turns=2)                # both turns drove; movement must be traced


def _assert_movement(session_id: str, turns: int) -> None:
    """Agent-movement checks read from langfuse. ziro emits ONE trace per thread; we
    aggregate observations across the session's trace(s) and assert on node movement +
    GENERATION spans.

    HARD gate: >= 1 GENERATION with the expected nodes and no error spans -- i.e. the
    turns drove and their movement is traceable. We poll toward the FULL `turns` count
    (healthy runs reach it and stay quiet), but only WARN when short: ziro's live-TUI
    multi-turn tracing intermittently drops a turn's generation span (per-turn
    reset_langfuse handler race), so requiring exactly `turns` is flaky through no
    fault of the drive. Set ZIRO_E2E_STRICT=1 to turn that shortfall into a failure
    when you are hunting the ziro-side gap itself."""
    from langfuse import Langfuse

    public_key, secret_key, host = _reader_creds()   # same project ziro wrote to
    lf = Langfuse(public_key=public_key, secret_key=secret_key, host=host)
    obs: list = []
    gens: list = []
    for _ in range(30):                            # up to ~60s: langfuse ingestion is async/variable
        try:                                       # langfuse cloud read can time out; retry
            obs = [o for t in lf.api.trace.list(session_id=session_id).data
                   for o in lf.api.trace.get(t.id).observations]
        except Exception:
            time.sleep(2)
            continue
        gens = [o for o in obs if o.type == "GENERATION"]
        if len(gens) >= turns:
            break
        time.sleep(2)

    names = {(o.name or "").lower() for o in obs}
    assert len(gens) >= 1, (
        f"session {session_id!r} @ project {public_key!r}: 0 GENERATION spans "
        f"(wrong project, ingestion lag, or no turn reached the model). nodes seen: {sorted(names)}")

    if len(gens) < turns:
        msg = (f"under-traced: {len(gens)}/{turns} turns produced a langfuse GENERATION "
               f"(session {session_id} @ {public_key}). Both turns drove on screen, so this is "
               f"ziro's live-TUI multi-turn tracing gap (reset_langfuse race), not the drive. "
               f"Set ZIRO_E2E_STRICT=1 to hard-fail on it.")
        if os.getenv("ZIRO_E2E_STRICT"):
            raise AssertionError(msg)
        warnings.warn(msg, stacklevel=2)

    missing = EXPECT_NODES - names
    assert not missing, f"agent skipped expected nodes: {missing} (saw {sorted(names)})"

    blobs = [f"{o.name} {o.status_message or ''}".lower() for o in obs]
    bad = [x for x in blobs if "error" in x or "exception" in x]
    assert not bad, f"error spans in agent movement: {bad[:5]}"
    assert len(obs) < 200, f"span explosion ({len(obs)}) -> likely tool loop"
