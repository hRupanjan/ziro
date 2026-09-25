# Multistep-Flow E2E Tests Plan

> ## ✅ STATUS: IMPLEMENTED — extends the shipped e2e harness from smoke turns to full agent flows
>
> Harness/conftest extended and the three flow files landed (feature, research, HITL).
> Collection + `mypy` green; live green run requires a configured machine (shell-use +
> langfuse creds + provider key), as designed — local-only, self-skipping.
>
> The existing e2e suite ([`tests/e2e/`](../../tests/e2e/)) drives a real ziro TUI
> over a PTY (shell-use) and asserts on langfuse traces — but every test
> **deliberately avoids writes and shell**, because both are ask-gated on the
> `default` agent and would block the headless PTY. This plan adds the missing
> layer: **entire multistep flows** whose artifacts land on disk — (1) creating a
> feature (write code + run shell), (2) producing a document after research,
> (3) the interactive HITL approval gate itself.
>
> **Design intent:** the artifact on disk is the source of truth; the screen
> proves the journey (tool lines, modals); langfuse proves the movement. All
> three assertion layers on every flow.
>
> Decisions below were locked in the 2026-08-17 planning session.

---

## Context

### What exists today

[`tests/e2e/harness.py`](../../tests/e2e/harness.py) ships the hard-won
machinery (read its docstring — the gotchas are load-bearing):

- `ZiroTUI` — one live TUI over a shell-use PTY, pinned to a unique `--thread`
  that doubles as the langfuse session id (`harness.py:91-131`).
- `CHILD_ENV` (`harness.py:50-54`) — the child runs from the **repo root** with
  every `.env`-owned key stripped, so `find_dotenv(usecwd=True)` makes the repo
  `.env` authoritative, exactly like a human terminal run.
- The **prompt-echo trap** rule (`harness.py:107-112`): never `wait text` on
  anything contained in the prompt — ziro echoes submissions.
- `fetch_observations` / `assert_movement` (`harness.py:134-188`) — langfuse
  read-back with the generation-count shortfall kept warn-only (the live-TUI
  `reset_langfuse` race).
- [`tests/e2e/conftest.py`](../../tests/e2e/conftest.py) — the whole directory is
  auto-marked `e2e` and hard-skipped under `CI`; the `ziro` fixture handles
  start/stop.

Current coverage: multiturn arithmetic memory, topic-switch recall, one
**read-only** tool-carry test (`read_file` is allow-listed — chosen precisely so
no approval prompt can appear), think-tag leak guard.

### Why the current suite cannot cover flows

A feature-creation or research-to-document flow needs `fs_write` and `shell`,
which on `default` are ask-gated
(`packages/ziro-core/src/ziro/agents/default/settings.yaml:335-359`) — the turn
would park on `ApprovalModal` forever. The suite needs three things it does not
have: an **autonomous agent**, a **keyboard contract for the modal**, and a
**throwaway workspace** so artifacts never pollute the repo.

### The three enabling findings (research, 2026-08-17)

1. **Autonomous agents ship.** `coder` (engineering flavour) has
   `default_action: allow`, `allow: [shell:*, fs_write:*]`, `ask: []`
   (`agents/coder/settings.yaml:102-112`) — writes + host shell, zero HITL, web
   disabled by the flavour overlay. `writer` (research flavour) has web tools in
   core + `fs_write` allow + `shell` hard-denied
   (`agents/writer/settings.yaml:74-82`). Both are `enabled: true` and
   selectable via `--flavour <F> --agent <A>`.
2. **The modal is keyboard-driveable.** `ApprovalModal` focuses the `allow`
   button on mount (`app/tui/modals.py:111-117`) — bare `Enter` approves, `Esc`
   denies (`modals.py:65-66,133-138`). It announces itself with
   `⏸  tool_permission: action required` and `Approve tool call: <qname>`
   (`modals.py:81-85`; `ziro/graph/interrupts.py:164-176`). Focus returns to the
   composer automatically after dismissal (`app/tui/app.py:2523-2527`). A deny
   renders `⎿ Tool '<qname>' was not approved (deny).`
   (`ziro/graph/nodes.py:716-723`).
3. **Full isolation is two env vars.** `ZIRO_HOME` relocates the user root
   (`ziro/core/paths.py:79-82`) and, when set, the user data dir + models dir
   (`paths.py:259-276`); `ZIRO_WORKSPACE` pins the confinement anchor for fs /
   shell / RAG and puts `threads.json`/checkpoints under `<ws>/.ziro/data`
   (`paths.py:116-128`, `244-256`). Known leaks to the real home are read-only
   or globally cached (HF embeddings cache, `custom_providers.json`) —
   acceptable for tests.

### Design decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| 1 | Where flows run | **Throwaway tmp workspace** (`tmp_path`): cwd=workspace, `ZIRO_HOME` + `ZIRO_WORKSPACE` set. Artifacts never touch the repo; mirrors real usage (ziro run inside a user's project). |
| 2 | API keys from tmp cwd | **Re-inject explicitly.** From a tmp cwd the repo `.env` is undiscoverable (dev-checkout `.env` resolution walks up from the child's cwd), so the harness reads the repo `.env` at test time and injects `OPENROUTER_API_KEY`/`ZIRO_LLM_PROVIDER`/`OPENROUTER_MODEL` (+`LANGFUSE_*`) into the child env. The **inverse** of `CHILD_ENV`'s stripping — documented as such. |
| 3 | Agents per flow | Feature → `--flavour engineering --agent coder`. Research → `--flavour research --agent writer` (both variants). HITL → `--flavour chat --agent default`. Always pass the pair: an out-of-flavour `--agent` is **silently corrected** to the flavour default (`ziro/runtime/runner.py:95-110`). |
| 4 | Pickers/wizard | All skipped: `--user e2e --flavour <F> --agent <A> --thread <uuid>` + a resolvable key (`app/onboarding/flow.py:67-85`). |
| 5 | Completion signals | **Disk poll is primary** for artifact turns (immune to the echo trap — no token is ever named in its own prompt). Secondary: `⏺ <tool>(` lines (the `⏺` glyph never appears in the user echo) and spinner-disappear (`Ctrl+S to stop` → `--not`). The existing answer-not-in-prompt rule stays for pure-chat turns. |
| 6 | Assertion layers | **All three, every flow:** disk artifacts (hard), screen strings/tool lines (hard), langfuse movement (hard nodes + warn-only generation count, `ZIRO_E2E_STRICT=1` to harden). |
| 7 | Research source | **Both.** A committed deterministic variant over seeded local `sources/` files, plus a live `web_search` variant gated behind `ZIRO_E2E_LIVE=1` (DuckDuckGo keyless can rate-limit; backend outage → `pytest.skip`, never a red suite). |
| 8 | Marker/config churn | None. Reuse the `e2e` marker; `ZIRO_E2E_LIVE` documented in the test-file docstring. One new line in `AGENTS.md` Commands + one README index row. |

### Goals / non-goals

**Goals.** Prove end-to-end, on a real terminal with a real model, that ziro can
(1) build a small feature across multiple turns (write → test → run → iterate),
(2) turn gathered material into a document on disk, (3) drive the F06 ask-gate
through the TUI in both directions (approve lands the file; deny leaves no file
and a readable transcript). Keep every new test as deterministic as a real-model
test can be.

**Non-goals.** Unit/integration coverage (the main suite owns that); plan-mode /
`exit_plan_mode` flows (deferred — most model-dependent); rich-REPL or headless
`-p` flows; CI enablement (stays local-only by design); performance benchmarks.

---

## Key Abstractions

### `isolated_env(home, workspace, *, langfuse=True)` — the inverse env trick

`CHILD_ENV` exists so a repo-cwd child falls through to the repo `.env`. A
tmp-cwd child has no `.env` to fall through to, so the same keys must be put
**back** — explicitly, from the repo `.env` read at test time. One helper owns
this so no test assembles env by hand.

### Completion signals for artifact turns

- `poll_file(path, contains=[...], timeout_s)` — polls the workspace on disk.
  The file appearing with expected content *is* the turn-completion proof; it
  cannot false-pass on the prompt echo because the assertion is not on the
  screen at all.
- `assert_tool_ran(name)` — screen contains `⏺ <name>(` (rendered by
  `TranscriptLog.commit_tool_start`, `app/tui/widgets.py:324-330`).
- `wait_turn_done()` — `wait text "Ctrl+S to stop" --not`: the status spinner
  carries that suffix in every busy phase (`app/tui/app.py:2310`, `2422-2433`,
  `2494-2497`) and drops it at turn end.
- `approve_modal()` / `deny_modal()` — wait for
  `tool_permission: action required` (substring wait — the title has two spaces
  after `⏸`), then `press Enter` / `press Escape`.

### Shared `ZIRO_HOME` across the session

A session-scoped fixture hands every flow test the same tmp `ZIRO_HOME`, so the
OpenRouter model-catalog refetch (`data/model_catalog.json`, TTL 24h) and
`users.json` are paid once per run, not per test. Workspaces stay per-test.

---

## Architecture

```
pytest test ──► su(...) ──► shell-use daemon ──► PTY: ziro --user e2e
   │              (cwd=ws, env=isolated_env)        --flavour F --agent A
   │                                                 --thread e2e-<uuid>
   │                                                    │ tool calls
   │                                                    ▼
   ├─ poll_file / expect on disk ◄──────────── <ws>/ artifacts (confined)
   ├─ screen asserts: ⏺ tool lines, modal title, "was not approved"
   └─ langfuse: fetch_observations(thread) ──► assert_movement (hard nodes,
                                               warn-only gen count)
```

All launches keep the existing daemon-hygiene rule from `ZiroTUI.start`
(`harness.py:97-104`): `close` + `daemon stop` first, because a shell-use daemon
caches the env it started with.

---

## New / changed files

### `tests/e2e/harness.py` (changed)

```python
# su() gains cwd + env overrides (env defaults to CHILD_ENV — today's behavior):
def su(*args: str, check: bool = True,
       cwd: str | None = None,
       env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(
        ["shell-use", "--session", SES, *args],
        capture_output=True, encoding="utf-8", errors="replace",
        timeout=180, env=env if env is not None else CHILD_ENV, cwd=cwd)
    ...

# The inverse of CHILD_ENV (see "Key Abstractions"):
def isolated_env(home: Path, workspace: Path, *, langfuse: bool = True) -> dict[str, str]:
    env = dict(CHILD_ENV)
    dot = _dotenv()
    for k in ("OPENROUTER_API_KEY", "ZIRO_LLM_PROVIDER", "OPENROUTER_MODEL",
              "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if dot.get(k):
            env[k] = dot[k]
    if langfuse:
        for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
            if dot.get(k):
                env[k] = dot[k]
    env["ZIRO_HOME"] = str(home)
    env["ZIRO_WORKSPACE"] = str(workspace)
    return env

class ZiroTUI:
    def __init__(self, thread: str | None = None, *, user: str = "e2e",
                 agent: str | None = None, flavour: str | None = None,
                 cwd: Path | None = None,
                 env: dict[str, str] | None = None) -> None: ...

    def start(self) -> None:
        su("close", check=False)
        su("daemon", "stop", "--session", SES, check=False)
        args = ["run", "ziro", "--user", self.user, "--thread", self.thread]
        if self.flavour:
            args += ["--flavour", self.flavour]
        if self.agent:
            args += ["--agent", self.agent]
        su(*args, cwd=str(self.cwd) if self.cwd else None, env=self.env)
        su("wait", "text", "Enter to send", "--timeout", "30000")

    def turn(self, prompt: str, answer: str, timeout_ms: str = TURN_MS) -> None:
        ...  # per-turn timeout override (shell-heavy turns need ~240s)

    # New helpers:
    def wait_text(self, text: str, timeout_ms: str = TURN_MS, *, negate: bool = False)
    def press(self, *keys: str)
    def wait_turn_done(self, timeout_ms: str = TURN_MS)
        # su("wait", "text", "Ctrl+S to stop", "--not", "--timeout", timeout_ms)
    def approve_modal(self)   # wait_text("tool_permission: action required"); press("Enter")
    def deny_modal(self)      # same wait; press("Escape")
    def assert_tool_ran(self, name: str)  # f"⏺ {name}(" in screen()

def poll_file(path: Path, contains: Iterable[str] = (), *,
              timeout_s: float = 120.0, absent: bool = False) -> None:
    """Disk-poll completion signal. absent=True asserts the file never appears
    within a short window (the HITL deny path)."""
```

### `tests/e2e/conftest.py` (changed)

```python
@pytest.fixture(scope="session")
def e2e_home(tmp_path_factory) -> Path: ...        # shared ZIRO_HOME (catalog cache)

@pytest.fixture()
def ws(tmp_path) -> Path: ...                       # per-test throwaway workspace

@pytest.fixture()
def ziro_iso(ws, e2e_home):
    """Factory: ziro_iso(agent=..., flavour=...) -> started ZiroTUI in an
    isolated tmp workspace; torn down after the test."""
    def _make(*, agent: str, flavour: str) -> ZiroTUI:
        tui = ZiroTUI(agent=agent, flavour=flavour, cwd=ws,
                      env=isolated_env(e2e_home, ws))
        tui.start()
        return tui
    made: list[ZiroTUI] = []
    yield lambda **kw: made.append(_make(**kw))[-1]
    for t in made:
        t.stop()
```

(Existing `ziro` fixture unchanged — repo-cwd smoke tests keep working.)

### `tests/e2e/test_flow_feature_creation.py` (new)

`--flavour engineering --agent coder`. Seeded `calc.py` (add only).

```python
def test_feature_creation_flow(ziro_iso, ws):
    tui = ziro_iso(agent="coder", flavour="engineering")
    t1, t2 = uuid tokens
    # Turn 1: extend + test + run (one prompt, multi-tool turn).
    tui.submit(f"Add a subtract function to calc.py; its docstring must contain "
               f"the marker {t1}. Write test_calc.py using plain asserts, then "
               f"run it with: python test_calc.py")
    poll_file(ws / "calc.py", contains=[t1])          # write happened
    poll_file(ws / "test_calc.py")                    # tests exist
    tui.assert_tool_ran("run_shell")                  # tests ran
    tui.wait_turn_done(); tui.assert_clean()
    # Turn 2: iterate (edit path).
    tui.submit(f"Now add multiply and divide (divide raises ValueError on zero); "
               f"extend test_calc.py and rerun. Add the marker {t2} to the "
               f"multiply docstring.")
    poll_file(ws / "calc.py", contains=[t2])
    tui.wait_turn_done(); tui.assert_clean()
    # Layer 3: langfuse movement.
    tui.settle()
    obs = fetch_observations(tui.thread, want_generations=2)
    assert_movement(obs, tui.thread, turns=2)         # warn-only on shortfall
```

Prompts constrain the shell command to `python test_calc.py` — plain asserts, no
pytest dependency in the scrubbed shell env; bash-mode `run_shell` tokenizes it
identically on every OS.

### `tests/e2e/test_flow_research_doc.py` (new)

`--flavour research --agent writer` (web core, fs_write allow, shell denied).

```python
def test_local_sources_to_brief(ziro_iso, ws):
    """Deterministic. Seeded sources/{a,b,c}.md, each with a unique random
    token; brief.md must quote all three — the tokens on disk prove the reads."""
    toks = seed_sources(ws)                            # writes 3 files, returns tokens
    tui = ziro_iso(agent="writer", flavour="research")
    tui.submit("Read every file under sources/, then write brief.md summarizing "
               "them; quote each source's marker token verbatim.")
    poll_file(ws / "brief.md", contains=list(toks), timeout_s=240)
    tui.assert_tool_ran("read_file")
    tui.wait_turn_done(); tui.assert_clean()
    tui.settle()
    assert_movement(fetch_observations(tui.thread, 1), tui.thread, turns=1)

@pytest.mark.skipif(not os.getenv("ZIRO_E2E_LIVE"),
                    reason="live web research opt-in (ZIRO_E2E_LIVE=1)")
def test_web_research_to_doc(ziro_iso, ws):
    """Live DuckDuckGo search → research.md with Summary + Sources. If the
    backend errors on screen, skip — an outage is not a product bug."""
```

### `tests/e2e/test_flow_hitl_write_approval.py` (new)

`--flavour chat --agent default`. The e2e guard for the F06 interrupt → modal →
resume path (the `GraphBubbleUp` re-raise gotcha made visible).

```python
def test_write_approval_modal_approve_then_deny(ziro_iso, ws):
    tui = ziro_iso(agent="default", flavour="chat")
    t1, t2 = uuid tokens
    # Approve path: modal up → Enter (default focus is `allow`) → file lands.
    tui.submit(f"Create the file note.txt containing exactly {t1} and nothing else.")
    tui.wait_text("tool_permission: action required")
    tui.wait_text("Approve tool call: fs_write:write_file")
    tui.press("Enter")
    poll_file(ws / "note.txt", contains=[t1])
    tui.wait_turn_done(); tui.assert_clean()
    # Deny path: modal up → Esc → refusal line, no file, turn still completes.
    tui.submit(f"Create the file secret.txt containing exactly {t2}.")
    tui.wait_text("tool_permission: action required")
    tui.press("Escape")
    tui.wait_text("was not approved")
    poll_file(ws / "secret.txt", absent=True, timeout_s=10)
    tui.wait_turn_done(); tui.assert_clean()
    tui.settle()
    assert_movement(fetch_observations(tui.thread, 2), tui.thread, turns=2)
```

### `AGENTS.md` (one line, Commands section)

```
uv run pytest tests/e2e -m e2e     # local-only PTY e2e (shell-use + langfuse creds); ZIRO_E2E_LIVE=1 adds the live-web research flow
```

### `docs/planning/README.md` (one row in the Plans table)

`| 30 | [Multistep-Flow E2E Tests](30-multistep-flow-e2e-tests.md) | — (test infra) | — | — | M |`

---

## Integration points (exact file:line refs)

- Harness base: `tests/e2e/harness.py:50-54` (`CHILD_ENV`), `:78-88` (`su`),
  `:91-131` (`ZiroTUI`), `:134-188` (`fetch_observations`/`assert_movement`).
- Directory gating: `tests/e2e/conftest.py:16-22` (CI skip + `e2e` marker),
  `:25-33` (fixture pattern).
- Workspace/user roots: `packages/ziro-core/src/ziro/core/paths.py:79-82`
  (`ZIRO_HOME`), `:116-128` (`resolve_workspace_root` / `ZIRO_WORKSPACE`).
- Picker skips: `app/onboarding/flow.py:67-85`; flags `app/main.py:726-782`.
- Flavour/agent pairing correction: `packages/ziro-core/src/ziro/runtime/runner.py:95-110`.
- Modal contract: `app/tui/modals.py:52-149` (ApprovalModal), `:111-117` (focus
  `allow`), `:65-66`,`:133-138` (Esc=deny); strings
  `packages/ziro-core/src/ziro/graph/interrupts.py:164-176`; deny line
  `packages/ziro-core/src/ziro/graph/nodes.py:716-723`.
- Screen anchors: `app/tui/widgets.py:324-336` (`⏺`/`⎿` tool lines),
  `app/tui/app.py:472-477` (`Enter to send`), `:2310`,`:2422-2433`,`:2494-2497`
  (`Ctrl+S to stop` spinner), `:2523-2527` (focus returns to composer).
- Agent policies: `agents/coder/settings.yaml:102-112`,
  `agents/writer/settings.yaml:74-82`, `agents/default/settings.yaml:335-359`;
  research flavour overlay `flavours/research/flavour.yaml:23-26`.

## Dependencies

No new packages. Requires, as today: `shell-use` CLI on PATH (self-skips
otherwise), langfuse creds for the trace layer (self-skips otherwise), and a
resolvable provider key in the repo `.env`. Live-web test additionally needs
network + `ZIRO_E2E_LIVE=1`. Windows hosts need Git Bash or WSL for coder's
bash-mode shell (already a shipped requirement of F27).

## Risks & mitigations

| Risk | Mitigation |
|------|------------|
| Model doesn't call the expected tool | Prompts are prescriptive ("run it with: python test_calc.py"); completion keys on the **artifact**, not the transcript; retries land in the iterate turn. |
| Echo trap resurfaces via new waits | `poll_file` never touches the screen; `⏺ `-prefixed waits are echo-proof by glyph; the `turn()` assert (answer ⊄ prompt) is unchanged. |
| Model names a different filename | Prompts pin exact filenames; `poll_file` targets those paths. |
| Live search flakes (rate limit, no results) | `ZIRO_E2E_LIVE` opt-in; backend-error text on screen → `pytest.skip`. |
| langfuse under-tracing race | Generation count stays warn-only; `ZIRO_E2E_STRICT=1` hardens locally. |
| Long turns (multi-tool + shell) exceed 90s | Per-turn timeout override; flow turns pass ~240s. |
| Daemon env caching serves stale env | `start()` keeps the close + `daemon stop` prelude; `isolated_env` is passed per `su` call. |
| Wizard/pickers block launch | All four steps pre-resolved by flags + injected key; asserted implicitly by the `Enter to send` wait in `start()`. |
| `ZIRO_HOME` leaks to real home | Known leaks are read-only/global-cache (HF, custom providers) — documented, accepted. |

## Acceptance criteria

- `uv run pytest tests/e2e -m e2e` runs the two existing files **and** the three
  new flow files green on a configured machine; each new file also passes
  standalone.
- Feature flow: `calc.py`/`test_calc.py` on disk with both markers; `run_shell`
  line on screen; langfuse shows `input_guard` + `agent` nodes, no error spans.
- Research flow (deterministic): `brief.md` quotes all three seeded tokens;
  `read_file` line on screen. Live variant runs only under `ZIRO_E2E_LIVE=1` and
  skips cleanly on backend outage.
- HITL flow: approve lands `note.txt`; deny shows `was not approved` and leaves
  no `secret.txt`; both turns complete with clean transcripts (no think-tag
  leak).
- CI unchanged: the whole directory still auto-skips under `CI`; `-m "not e2e"`
  still excludes it; `mypy .` stays green.

## Testing

```bash
uv run pytest tests/e2e/test_flow_hitl_write_approval.py -v   # ~1-2 min
uv run pytest tests/e2e/test_flow_feature_creation.py -v      # ~3-4 min
uv run pytest tests/e2e/test_flow_research_doc.py -v          # ~1-2 min
ZIRO_E2E_LIVE=1 uv run pytest tests/e2e/test_flow_research_doc.py -v
uv run pytest tests/e2e -v                                    # full dir
mypy .
```

Real model turns on the `.env`-configured model — token cost is incurred per
run; these stay local-only and deliberately run.

## Phased task checklist

- **Phase 1 — harness:** `su()` cwd/env params; `isolated_env`; `ZiroTUI`
  constructor/flags/per-turn timeout; `wait_text`/`press`/`wait_turn_done`/
  `approve_modal`/`deny_modal`/`assert_tool_ran`; `poll_file`; conftest
  `e2e_home`/`ws`/`ziro_iso` fixtures.
- **Phase 2 — HITL flow** (smallest surface that exercises every new helper):
  write, run live, iterate on modal waits.
- **Phase 3 — feature flow:** write, run live, tune per-turn timeouts.
- **Phase 4 — research flows:** deterministic first, then live under
  `ZIRO_E2E_LIVE=1`.
- **Phase 5 — closeout:** full `tests/e2e` run, `mypy .`, the `AGENTS.md`
  command line + README index row.
