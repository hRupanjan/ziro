# Command Consolidation + AI Thread Titles — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Shrink the chat surface 19 → 15 commands (one `/thread` for switch/browse/resume/new; `/theme` and `/flavour` removed; grouped `/help`; retired-name hints) and give new threads concise LLM-generated titles with the truncated-first-message as permanent fallback.

**Architecture:** Command changes live in `app/commands/registry.py` (category field + `RETIRED_COMMANDS`), `app/commands/builtins.py` (merged handler, deletions, grouped help), and `app/tui/app.py` (collapsed branches, grouped help, retired hints). Titling: `threads_index` gains `title_source`/`set_title`; a new config-allowed module `app/core/thread_titles.py` calls the existing summary LLM; fire-and-forget tasks after turn completion on interactive paths only.

**Tech Stack:** Python 3.11, Textual, existing `get_summary_llm` adapter, pytest.

**Spec:** `docs/superpowers/specs/2026-07-04-command-consolidation-design.md`
**Branch:** `feature/first-run-onboarding` (user decision — ships with F28).

## Global Constraints

- Nothing in `app/onboarding/` may import `app.core.config` or torch — the LLM-calling titling code therefore lives in `app/core/thread_titles.py`, NOT in onboarding.
- `import app.main` / `import app.tui.app` stay torch-free (existing subprocess guards).
- Title generation must NEVER block or break a turn: fire-and-forget task, `try/except Exception` throughout, headless (`interactive=False`) paths generate nothing.
- An `"llm"` title is never overwritten; generation attempted only while `title_source == "fallback"`.
- Title sanitization: whitespace-collapsed, surrounding quotes stripped, ≤60 chars, empty ⇒ keep fallback.
- F22 flavour CORE stays: `apply_flavour`, `ChatSession.use_flavour`, `active_flavour`, `ziro init --flavour`. Only the `/flavour` chat command goes.
- TUI **Ctrl+L** (`action_clear`) unchanged. `--theme` flag, wizard theme step, `/settings → theme` unchanged.
- `RETIRED_COMMANDS = {"clear": "merged into /thread new", "theme": "moved into /settings", "flavour": "removed — capability bundles return in a future release"}` — exact strings.
- Help categories, exact assignment: session = agent, user, thread; config = model, think, settings; tools = mcp, skills, capability, voice, img; transcript = save; control = help, stop, quit. Section order: session, config, tools, transcript, control.
- Windows dev box: `uv run pytest …`, `uv run mypy app`.
- Commits: conventional prefix + trailer `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Task 1: Registry — `category` field + retired-command hints

**Files:**
- Modify: `app/commands/registry.py`
- Test: `tests/test_commands.py` (append)

**Interfaces:**
- Consumes: existing `Command`/`CommandRegistry`/`CommandResult`.
- Produces: `Command.category: str = "general"`; `HELP_CATEGORIES: tuple[str, ...] = ("session", "config", "tools", "transcript", "control")`; `RETIRED_COMMANDS: dict[str, str]` (exact strings above); `CommandRegistry.dispatch` handles a retired name by printing the hint to the console and returning `CommandResult(handled=True)`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_commands.py`):

```python
def test_retired_commands_hint_and_consume():
    """A retired name is handled (never reaches the model) and prints its hint."""
    from rich.console import Console

    from app.commands.registry import RETIRED_COMMANDS, CommandRegistry

    registry = CommandRegistry()
    console = Console(record=True, width=100)
    for name, hint in RETIRED_COMMANDS.items():
        res = registry.dispatch(f"/{name}", session=None, console=console)  # type: ignore[arg-type]
        assert res.handled and not res.quit
    out = console.export_text()
    assert "merged into /thread new" in out
    assert "moved into /settings" in out
    assert "capability bundles return" in out


def test_unknown_command_still_falls_through():
    from rich.console import Console

    from app.commands.registry import CommandRegistry

    res = CommandRegistry().dispatch("/nosuchcmd", session=None, console=Console())  # type: ignore[arg-type]
    assert res.handled is False


def test_command_category_default():
    from app.commands.registry import Command

    cmd = Command("x", "help", lambda s, a, c: None)  # type: ignore[arg-type]
    assert cmd.category == "general"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_commands.py -k "retired or category_default or falls_through" -v`
Expected: FAIL — `ImportError: cannot import name 'RETIRED_COMMANDS'`

- [ ] **Step 3: Implement** in `app/commands/registry.py`:

Add to `Command` (after `interactive_only`):

```python
    category: str = "general"       # /help grouping (see HELP_CATEGORIES)
```

Add module-level constants (below `CommandResult`):

```python
# /help renders sections in this order; unknown categories sort last.
HELP_CATEGORIES: tuple[str, ...] = ("session", "config", "tools", "transcript", "control")

# Names retired by the 2026-07 consolidation: consumed with a one-line redirect
# hint instead of falling through as plain text. Removable in a later release.
RETIRED_COMMANDS: dict[str, str] = {
    "clear": "merged into /thread new",
    "theme": "moved into /settings",
    "flavour": "removed — capability bundles return in a future release",
}
```

In `dispatch`, replace the `if cmd is None:` body:

```python
        if cmd is None:
            hint = RETIRED_COMMANDS.get(name.strip().lower())
            if hint is not None:
                console.print(f"[dim]/{name.strip().lower()} was {hint}.[/dim]")
                return CommandResult(handled=True)
            return CommandResult(handled=False)  # caller decides: unknown vs. plain text
```

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_commands.py -v`
Expected: new tests PASS (pre-existing pinned-set test still green — no registrations changed yet).

- [ ] **Step 5: Commit**

```bash
git add app/commands/registry.py tests/test_commands.py
git commit -m "feat(commands): category field + retired-command hints"
```

---

### Task 2: Merged `/thread` + removals + grouped help (REPL face)

**Files:**
- Modify: `app/commands/builtins.py` — merge `_threads`→ the one thread handler, delete `_thread`/`_clear`/`_theme`/`_flavour`, grouped `_help`, updated registrations with categories
- Modify: `tests/test_commands.py` (pinned command set), `tests/test_theme_command.py` (inspect: delete command-dispatch tests, KEEP any that test `apply_theme`/persistence directly — move those to `tests/test_themes.py` if needed), `tests/test_flavours.py` (delete `/flavour`-command dispatch tests only; core apply tests stay)
- Test: `tests/test_onboarding_commands.py` (append)

**Interfaces:**
- Consumes: Task 1's `category` + `HELP_CATEGORIES`; existing `_resume_thread(session, thread_id, agent_id, console)` (Wave A added the console param — verify its current signature first and match it); `session.clear_thread()`; `session.switch_thread()`.
- Produces: ONE registration `Command("thread", "Browse / resume / start threads.", _thread, usage="/thread [n|id|new]", aliases=("threads", "resume"), category="session")`. The handler name is `_thread` (the old `_threads` body absorbed). All other registrations gain their category per the Global Constraints table. `/theme`, `/flavour`, `/clear` registrations and handlers deleted.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_onboarding_commands.py`):

```python
def test_thread_new_starts_fresh(iso):
    from rich.console import Console

    from app.commands.builtins import _thread

    s = _session()
    old = s.thread_id
    res = _thread(s, "new", Console())
    assert res.handled
    assert s.thread_id != old and s.thread_id.startswith("old_default_")


def test_thread_raw_id_fallback(iso):
    """An id not in the index still switches (old /thread <id> behavior)."""
    from rich.console import Console

    from app.commands.builtins import _thread

    s = _session()
    res = _thread(s, "some_unindexed_thread", Console())
    assert res.handled and s.thread_id == "some_unindexed_thread"


def test_thread_noarg_lists(iso):
    from rich.console import Console

    from app.commands.builtins import _thread
    from app.onboarding import threads_index as ti

    ti.record_turn("old_default_aaaa0001", "old", "default", "chat one")
    s = _session()
    console = Console(record=True, width=100)
    res = _thread(s, "", console)
    assert res.handled
    assert "chat one" in console.export_text()


def test_help_grouped(iso):
    from rich.console import Console

    from app.commands.builtins import _help, register_builtins
    from app.commands.registry import CommandRegistry

    s = _session()
    s.commands = CommandRegistry()
    register_builtins(s.commands)
    console = Console(record=True, width=100)
    _help(s, "", console)
    out = console.export_text()
    for section in ("session", "config", "tools", "transcript", "control"):
        assert out.count(section.capitalize()) == 1
    assert "/thread" in out and "/theme" not in out and "/flavour" not in out
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_commands.py -k "thread_new or raw_id or noarg or grouped" -v`
Expected: FAIL (`/thread new` today raw-switches to a thread literally named "new"; no grouped help)

- [ ] **Step 3: Implement** in `app/commands/builtins.py`:

Replace `_thread`, `_threads`, `_clear`, `_theme`, `_flavour` with ONE handler (keep `_resume_thread` as-is):

```python
def _thread(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/thread [n|id|new] — the one thread command: no arg lists, `new` starts
    fresh (absorbs the old /clear), a digit or indexed id resumes, and an
    UNindexed id falls back to a raw switch (the old /thread behavior)."""
    from app.onboarding.threads_index import threads_for

    if arg == "new":
        session.clear_thread()
        console.print(f"[dim]Started a fresh thread: {session.thread_id}[/dim]")
        return CommandResult()
    rows = threads_for(session.user_id)
    if not arg:
        if not rows:
            console.print("[dim]No indexed threads yet. /thread new starts one.[/dim]")
            return CommandResult()
        console.print("[bold]Threads:[/bold]")
        for i, (tid, e) in enumerate(rows, start=1):
            console.print(f"  {i}. {e.get('title') or tid}  ·  {e.get('agent', '?')}")
        console.print("[dim]/thread <n|id> resumes one; /thread new starts fresh.[/dim]")
        return CommandResult()
    tid, agent = None, None
    if arg.isdigit() and 1 <= int(arg) <= len(rows):
        tid, entry = rows[int(arg) - 1]
        agent = entry.get("agent")
    else:
        for t, e in rows:
            if t == arg:
                tid, agent = t, e.get("agent")
                break
    if tid is None:
        # Unindexed id → raw switch (pre-consolidation /thread <id> behavior).
        session.switch_thread(arg)
        console.print(f"[green]Resumed thread '{arg}'.[/green]")
        return CommandResult()
    session.pending_coro = _resume_thread(session, tid, agent, console)
    console.print(f"[dim]thread → {tid}[/dim]")
    return CommandResult(handled=True)
```

(Adapt the `_resume_thread(...)` call to its REAL current signature — Wave A added a console param; read it first.)

Replace `_help` with the grouped renderer:

```python
def _help(session: ChatSession, arg: str, console: Console) -> CommandResult:
    from app.commands.registry import HELP_CATEGORIES

    registry = session.commands
    cmds = registry.all() if registry is not None else []
    order = {c: i for i, c in enumerate(HELP_CATEGORIES)}
    by_cat: dict[str, list] = {}
    for cmd in cmds:
        by_cat.setdefault(cmd.category, []).append(cmd)
    for cat in sorted(by_cat, key=lambda c: order.get(c, len(order))):
        console.print(f"[bold]{cat.capitalize()}[/bold]")
        for cmd in by_cat[cat]:
            usage = cmd.usage or f"/{cmd.name}"
            alias = f" ({', '.join(cmd.aliases)})" if cmd.aliases else ""
            console.print(f"  [cyan]{usage:<22}[/cyan] {cmd.help}[dim]{alias}[/dim]")
    return CommandResult()
```

Rewrite `register_builtins`: delete the `theme`/`flavour`/`clear`/`threads` registrations; the single thread registration is shown in Interfaces above; every surviving registration gains its `category=` per the Global Constraints table (`help/stop/quit` → control, `save` → transcript, `mcp/skills/capability/voice/img` → tools, `model/think/settings` → config, `agent/user/thread` → session). Delete the now-unused imports the removed handlers held (check `apply_flavour`-related imports).

Update `tests/test_commands.py`'s pinned command-name set (remove `theme`, `flavour`, `clear`, `threads` as canonical names — `threads` remains reachable as an alias; check how the pinned test counts aliases). Inspect `tests/test_theme_command.py` and `tests/test_flavours.py` per the Files note.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_onboarding_commands.py tests/test_commands.py tests/test_flavours.py tests/test_themes.py -v`
Expected: all PASS (theme-command test file deleted or trimmed).

- [ ] **Step 5: Commit**

```bash
git add app/commands/builtins.py tests/
git commit -m "feat(commands): one /thread command; drop /theme /flavour /clear; grouped /help"
```

---

### Task 3: TUI face — collapsed branches, retired hints, grouped help

**Files:**
- Modify: `app/tui/app.py` — `_handle_command` (one `thread` branch for `thread|threads|resume` incl. `new`; delete `clear` + `theme` branches; retired-hint check in the unknown tail), `compose`'s `arg_providers` (remove `"theme"`), `_show_help` (grouped), `_switch_theme` (delete if now unreferenced — grep first)
- Test: `tests/test_tui.py` or `tests/test_onboarding_launch.py` (append — follow where existing `_handle_command` tests live; read both first)

**Interfaces:**
- Consumes: Task 1 `RETIRED_COMMANDS`/`HELP_CATEGORIES`; Task 2's registrations; existing `ThreadPickerScreen`, `_replay_history`, `runner.new_thread()`, `action_clear`.
- Produces: `/thread` (+aliases) in the TUI = no-arg → push `ThreadPickerScreen`; `new` → the old `clear` branch body (new_thread + log.clear + refresh + notice); `<n|id>` → delegate to the shared registry handler via `_run_registry_command` (it queues `pending_coro`, which `_run_registry_command` already drives) OR keep the existing picker-callback resume shape — read the current `threads` branch and keep its `_go()` semantics for the picker path, adding an arg path that mirrors the REPL resolution incl. raw fallback + `_replay_history`.

- [ ] **Step 1: Write the failing tests.** First READ how existing tests drive `_handle_command` (grep `_handle_command` in tests/ — tests/test_tui.py has the pattern: build `ZiroTUI` with a stub runner, `run_test()`, then `await app._handle_command("/x")` or dispatch via input). Reuse that file's stub-runner fixture, extending the stub with a call-recording `new_thread()` and a `user_id` attribute. Then write ONE async test `test_tui_thread_new_and_retired_hints` asserting exactly:
  1. `await app._handle_command("/thread new")` returns True, the stub's `new_thread` was called once, and the transcript text contains "fresh thread";
  2. `await app._handle_command("/clear")` returns True, `new_thread` was NOT called again, transcript contains "merged into /thread new";
  3. `/theme` → transcript contains "moved into /settings";
  4. `/flavour` → transcript contains "capability bundles return".
  Reading transcript text: reuse however the Wave-A replay tests asserted transcript content (grep `TranscriptLog` assertions in tests/test_tui.py and copy that mechanism).

- [ ] **Step 2: Run to verify failure** — the retired names today fall through to "Unknown command"; `/thread new` raw-switches.

- [ ] **Step 3: Implement.** In `_handle_command`: the `if name == "clear":` branch becomes part of the thread branch (`if arg == "new":` → same body); `if name == "thread":`/`if name in ("threads", "resume"):` collapse to `if name in ("thread", "threads", "resume"):` — no arg → push picker (current behavior); `arg == "new"` → old clear body; else → resolve like the REPL (indexed n/id → `_go()`-style switch with agent rebuild + `_replay_history`; unindexed → `runner.switch_thread(arg)` + clear + replay). Delete the `theme` branch and the `"theme"` arg-provider entry. In the unknown tail (before `log.write("[yellow]Unknown command...")`), add:

```python
        from app.commands.registry import RETIRED_COMMANDS

        hint = RETIRED_COMMANDS.get(name)
        if hint is not None:
            log.write(f"[dim]/{name} was {hint}.[/dim]")
            return True
```

`_show_help`: mirror Task 2's grouped renderer (same categories/order, TranscriptLog `write` instead of console). Grep `_switch_theme` — if the `/theme` branch was its last caller, delete the method; if `/settings` still uses it, keep.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_tui.py tests/test_onboarding_launch.py tests/test_onboarding_screens.py -v` and `uv run mypy app/tui`
Expected: all PASS, mypy clean.

- [ ] **Step 5: Commit**

```bash
git add app/tui/app.py tests/
git commit -m "feat(tui): merged /thread branch, retired hints, grouped help"
```

---

### Task 4: `threads_index` — `title_source` + `set_title`

**Files:**
- Modify: `app/onboarding/threads_index.py`
- Test: `tests/test_onboarding_threads_index.py` (append)

**Interfaces:**
- Consumes: existing `load_index`/`atomic_write_json`/`record_turn`.
- Produces: `record_turn` stamps `title_source: "fallback"` whenever it sets a title (and backfill entries get `title_source: "fallback"` too); `set_title(thread_id: str, title: str, *, source: str = "llm") -> bool` — sanitizes (whitespace-collapse, strip surrounding `'"` quotes, cap 60), returns False (no write) when: entry missing, sanitized title empty, or existing `title_source == "llm"`; on success writes title + `title_source=source` atomically and returns True.

- [ ] **Step 1: Failing tests** (append):

```python
def test_set_title_upgrades_fallback_only(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u_default_aaaa0001", "u", "default", "raw first message text")
    assert ti.load_index()["u_default_aaaa0001"]["title_source"] == "fallback"
    assert ti.set_title("u_default_aaaa0001", '  "Plan the  launch"  ')
    entry = ti.load_index()["u_default_aaaa0001"]
    assert entry["title"] == "Plan the launch" and entry["title_source"] == "llm"
    assert not ti.set_title("u_default_aaaa0001", "Another Title")  # llm never overwritten
    assert ti.load_index()["u_default_aaaa0001"]["title"] == "Plan the launch"


def test_set_title_rejects_empty_and_missing(ws):
    from app.onboarding import threads_index as ti

    assert not ti.set_title("nope", "Title")
    ti.record_turn("u_default_bbbb0002", "u", "default", "hello")
    assert not ti.set_title("u_default_bbbb0002", '  ""  ')
    assert ti.load_index()["u_default_bbbb0002"]["title_source"] == "fallback"


def test_set_title_caps_sixty(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u_default_cccc0003", "u", "default", "hi")
    assert ti.set_title("u_default_cccc0003", "x" * 100)
    assert len(ti.load_index()["u_default_cccc0003"]["title"]) == 60
```

- [ ] **Step 2: Run to verify failure** — `AttributeError: set_title`.

- [ ] **Step 3: Implement.** In `record_turn`, extend the `setdefault` default dict with `"title_source": "fallback"` and set `entry["title_source"] = "fallback"` in the same branch that sets a title from content; backfill's entry dict gains `"title_source": "fallback"`. Add:

```python
def set_title(thread_id: str, title: str, *, source: str = "llm") -> bool:
    """Upgrade a fallback title (LLM-generated names, spec §6). Never overwrites
    an existing "llm" title; empty/unknown → no write. Returns True if applied."""
    clean = " ".join(title.split()).strip("'\"").strip()[:_TITLE_MAX]
    if not clean:
        return False
    idx = load_index()
    entry = idx.get(thread_id)
    if not isinstance(entry, dict) or entry.get("title_source") == "llm":
        return False
    entry["title"] = clean
    entry["title_source"] = source
    atomic_write_json(index_path(), idx)
    return True
```

- [ ] **Step 4: Run:** `uv run pytest tests/test_onboarding_threads_index.py -v` — all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/threads_index.py tests/test_onboarding_threads_index.py
git commit -m "feat(onboarding): title_source + set_title upgrade path for thread titles"
```

---

### Task 5: `app/core/thread_titles.py` — LLM title generation

**Files:**
- Create: `app/core/thread_titles.py`
- Test: `tests/test_thread_titles.py`

**Interfaces:**
- Consumes: `app.core.config.get_summary_llm(cfg, model=...)` (adapter with `.ainvoke`), `profile.load_compaction_config()`/`profile.model`, `threads_index.load_index`/`set_title`.
- Produces: `async maybe_title_thread(thread_id: str, profile, human_text: str, reply_text: str) -> None` — no-ops unless the entry exists with `title_source == "fallback"`; builds the prompt, calls the summary LLM, `set_title(...)`; every failure swallowed (`except Exception`). `TITLE_PROMPT` module constant. `_llm_factory` seam: module-level `_get_llm = None`-style indirection is NOT needed — tests monkeypatch `app.core.thread_titles.get_summary_llm`.

- [ ] **Step 1: Failing tests:**

```python
# tests/test_thread_titles.py
"""LLM thread-title generation (spec §6) — stubbed adapter, no network."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


class _FakeAdapter:
    def __init__(self, text):
        self._text = text
        self.calls = 0

    async def ainvoke(self, _prompt):
        self.calls += 1
        if isinstance(self._text, Exception):
            raise self._text
        from langchain_core.messages import AIMessage

        return AIMessage(content=self._text)


class _P:
    model = None

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig

        return CompactionConfig()


def _seed(tid="u_default_aaaa0001"):
    from app.onboarding import threads_index as ti

    ti.record_turn(tid, "u", "default", "please help me plan my product launch week")
    return tid


def test_titles_a_fallback_thread(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    fake = _FakeAdapter(' "Product Launch Planning" ')
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None: fake)
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "please help me plan", "sure, here is"))
    entry = ti.load_index()[tid]
    assert entry["title"] == "Product Launch Planning"
    assert entry["title_source"] == "llm" and fake.calls == 1


def test_skips_llm_titled_and_missing(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    fake = _FakeAdapter("New Name")
    monkeypatch.setattr(tt, "get_summary_llm", lambda cfg, model=None: fake)
    tid = _seed()
    ti.set_title(tid, "Fixed Title")
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))
    asyncio.run(tt.maybe_title_thread("missing_thread", _P(), "h", "r"))
    assert fake.calls == 0
    assert ti.load_index()[tid]["title"] == "Fixed Title"


def test_llm_failure_keeps_fallback(ws, monkeypatch):
    from app.core import thread_titles as tt
    from app.onboarding import threads_index as ti

    monkeypatch.setattr(tt, "get_summary_llm",
                        lambda cfg, model=None: _FakeAdapter(RuntimeError("boom")))
    tid = _seed()
    asyncio.run(tt.maybe_title_thread(tid, _P(), "h", "r"))  # must not raise
    assert ti.load_index()[tid]["title_source"] == "fallback"
```

(If `CompactionConfig()` requires args, construct it the way `tests/test_tui_snapshots.py::_FakeProfile.load_compaction_config` does — copy that call.)

- [ ] **Step 2: Run to verify failure** — module missing.

- [ ] **Step 3: Implement:**

```python
# app/core/thread_titles.py
"""LLM-generated thread titles (command-consolidation spec §6).

Upgrades a thread's fallback (truncated-first-message) title to a concise
human-readable name after its first completed interactive turn — like
Claude/ChatGPT conversation names. Fire-and-forget: callers spawn this as a
background task; every failure is swallowed and the fallback title stands.

Lives in app/core (NOT app/onboarding) because it calls the summary LLM —
onboarding must stay config-free."""
from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.config import get_summary_llm

if TYPE_CHECKING:
    from app.core.agent_profiles import AgentProfile

TITLE_PROMPT = (
    "Give this conversation a short title (3-6 words, no quotes, no trailing "
    "punctuation). Reply with the title only.\n\nUser: {human}\n\nAssistant: {reply}"
)
_SNIPPET_MAX = 500


async def maybe_title_thread(
    thread_id: str, profile: "AgentProfile", human_text: str, reply_text: str
) -> None:
    """Best-effort, never raises. No-op unless the index entry exists and is
    still fallback-titled (an "llm" title is final; a failed attempt retries
    on the thread's next turn because the source stays "fallback")."""
    try:
        from app.onboarding.threads_index import load_index, set_title

        entry = load_index().get(thread_id)
        if not isinstance(entry, dict) or entry.get("title_source") != "fallback":
            return
        prompt = TITLE_PROMPT.format(
            human=(human_text or "")[:_SNIPPET_MAX],
            reply=(reply_text or "")[:_SNIPPET_MAX],
        )
        llm = get_summary_llm(profile.load_compaction_config(), model=profile.model)
        result = await llm.ainvoke(prompt)
        from app.graph.state import extract_text

        set_title(thread_id, extract_text(result.content))
    except Exception:  # noqa: BLE001 — titling must never surface anywhere
        return
```

- [ ] **Step 4: Run:** `uv run pytest tests/test_thread_titles.py -v` — PASS; `uv run mypy app/core/thread_titles.py` clean.

- [ ] **Step 5: Commit**

```bash
git add app/core/thread_titles.py tests/test_thread_titles.py
git commit -m "feat(core): LLM thread-title generation with fallback safety"
```

---

### Task 6: Wire fire-and-forget titling into both interactive paths

**Files:**
- Modify: `app/cli/runner.py` (`run_turn`, right after the existing F28 `record_turn` block), `app/main.py` (`chat`'s `_process`, after its `record_turn` block)
- Test: `tests/test_thread_titles.py` (append)

**Interfaces:**
- Consumes: Task 5 `maybe_title_thread`; `self.interactive` (TurnRunner); `human.content` + `reply` already in scope at both sites; `threads_index.title_from_content` for the human text.
- Produces: after each interactive turn, a background task calls `maybe_title_thread(thread_id, profile, human_text, reply_text)`. Task refs are held (`_TITLE_TASKS: set` module-level in each file, `add` + `add_done_callback(discard)`) so they aren't GC'd. Headless (`interactive=False` / `-p`) spawns nothing.

- [ ] **Step 1: Failing test** (append to `tests/test_thread_titles.py`):

```python
def test_run_turn_spawns_titling_interactive_only(ws, monkeypatch):
    """Interactive run_turn schedules titling; headless doesn't."""
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage

    from app.cli import runner as runner_mod
    from app.cli.runner import TurnRunner
    from app.graph.interrupts import InterruptResponse
    from tests.test_tui_snapshots import _FakeProfile

    spawned: list[str] = []

    async def fake_title(thread_id, profile, human_text, reply_text):
        spawned.append(thread_id)

    monkeypatch.setattr(runner_mod, "maybe_title_thread", fake_title, raising=False)

    async def fake_invoke(self, _input, _sink):
        return {"messages": [AIMessage(content="hi")]}

    monkeypatch.setattr(TurnRunner, "_invoke", fake_invoke, raising=True)

    async def drive(interactive):
        r = TurnRunner.__new__(TurnRunner)
        r.user_id, r.thread_id = "u1", "u1_default_deadbeef"
        r.profile = _FakeProfile(agent_id="default")
        r.interactive = interactive
        r._config = {}
        await r.run_turn(HumanMessage(content="hello"),
                         renderer=lambda req: InterruptResponse(action="deny", source="auto"))
        await asyncio.sleep(0)  # let the fire-and-forget task run

    asyncio.run(drive(True))
    assert spawned == ["u1_default_deadbeef"]
    spawned.clear()
    asyncio.run(drive(False))
    assert spawned == []
```

(The seam works because Step 3 imports `maybe_title_thread` at `runner.py` MODULE top — runner.py already imports `app.core.config` at module scope, so this adds no new import-time weight and the monkeypatch on `runner_mod` binds.)

- [ ] **Step 2: Run to verify failure.**

- [ ] **Step 3: Implement.** In `runner.py`: add `from app.core.thread_titles import maybe_title_thread` to the MODULE-top imports (runner.py already imports `app.core.config` at module scope — no new import-time weight, and the test's monkeypatch seam binds) and a module-level `_TITLE_TASKS: set = set()`. In `run_turn`, after the existing F28 `record_turn` block AND after `reply` is computed (read the function — the record_turn block currently sits before the `return TurnResult(...)`, where `reply` already exists), add:

```python
        # Consolidation §6: upgrade the fallback title to an LLM name in the
        # background — never blocks the turn, never raises (see thread_titles).
        if self.interactive:
            try:
                from app.onboarding.threads_index import title_from_content

                task = asyncio.get_running_loop().create_task(maybe_title_thread(
                    self.thread_id, self.profile, title_from_content(human.content), reply,
                ))
                _TITLE_TASKS.add(task)
                task.add_done_callback(_TITLE_TASKS.discard)
            except Exception:  # noqa: BLE001 — titling must never break a turn
                pass
```

(`asyncio` is already imported in runner.py — verify; if not, import it at top.) Mirror in `app/main.py::_process` after its record_turn block (REPL is always interactive), using `reply_text`, `session.profile`, `session.thread_id` — but in main.py keep the `maybe_title_thread` import LAZY (function-local) so `import app.main` stays config-free.

- [ ] **Step 4: Run:** `uv run pytest tests/test_thread_titles.py tests/test_runner.py tests/test_onboarding_threads_index.py -v` — PASS; subprocess torch-free guards still green (`uv run pytest tests/test_instant_tui.py -v` — `app.core.thread_titles` is only imported inside the turn path, never at module import of app.main).

- [ ] **Step 5: Commit**

```bash
git add app/cli/runner.py app/main.py tests/test_thread_titles.py
git commit -m "feat(chat): background LLM titling after interactive turns"
```

---

### Task 7: Docs + full verification

**Files:**
- Modify: `CLAUDE.md` (F28 subsection: command list updated — `/thread [n|id|new]`, no `/theme`//`/flavour`//`/clear`; a sentence on LLM thread titles), `README.md` if it names removed commands (grep first)
- Test: full suite

- [ ] **Step 1:** Update docs; grep `CLAUDE.md`/`README.md` for `theme`, `flavour`, `clear`, `threads` command references and reconcile with the new surface.
- [ ] **Step 2:** `uv run pytest -q` — expect green apart from the two KNOWN pre-existing issues (`test_launch_sync.py::test_real_launch_json_is_in_sync` — revert its `.vscode/launch.json` mutation; the `pageup` Pilot flake passes standalone). `uv run mypy app` — clean.
- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md README.md
git commit -m "docs: consolidated command surface + LLM thread titles"
```
