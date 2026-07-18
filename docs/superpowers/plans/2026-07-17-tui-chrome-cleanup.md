# TUI Chrome Cleanup (Spec A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the Textual TUI a cleaner grok/claude-style look: three-region header (workspace · identity+version · context), off-by-default sidebar, a single top-right context badge with a hover gauge, pure-UUID thread ids, a live terminal tab title, a footer thread-id toggle, and a `ziro --resume <id>` exit hint.

**Architecture:** Pure chrome — no graph or `AgentState` change. New/edited read-only widgets in `app/tui/widgets.py` bound to existing `UIStore` reactive fields; layout rework in `app/tui/app.py` `compose`/`on_mount` + `app/tui/styles.tcss`; one thread-id generation change in `ziro/runtime/runner.py`; one CLI flag alias + exit print in `app/main.py`; one persisted pref in `ziro/core/ui_prefs.py`.

**Tech Stack:** Python 3.12, Textual, `pytest`, `pytest-textual-snapshot`.

## Global Constraints

- No graph / `AgentState` / engine change — chrome layer only.
- Every new widget reads colors from `app.tui.theme.active()` (never literal hex) — the carbon palette stays single-sourced.
- Escape every `[` in data (workspace path, agent, model, flavour, provider, effort) with the existing `escape_markup` helper before it enters a markup string.
- Sidebar default OFF (session-only, no persistence). Footer thread-id default OFF (persisted pref).
- Never write to stdout/stderr from the graph background thread. The exit resume-hint prints on the main thread AFTER `app.run()` returns.
- Keep `mypy .` green and follow existing widget patterns (`_bind_store` + `self.watch(store, field, cb, init=False)`).
- Run tests with `uv run pytest` (or `pytest` inside the synced venv). Windows shell is PowerShell; the Bash tool is also available.

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `app/tui/widgets.py` | Render widgets | Add `HeaderWorkspace`, `ContextBadge`, `_ziro_version()`; extend `HeaderBar.set_session` with version; **delete** `ContextMeter`. |
| `app/tui/app.py` | App wiring | Rework `compose` header + right pane; drop `ContextMeter`; bind new widgets; set terminal title; `action_toggle_sidebar`; `Ctrl+G` binding. |
| `app/tui/styles.tcss` | Layout CSS | `#header` three-region rules; delete `#context-meter`; sidebar hidden by default. |
| `ziro/runtime/runner.py` | Runner | Pure-UUID `thread_id` (init + `new_thread`). |
| `ziro/core/ui_prefs.py` | Persisted prefs | `get/set_show_thread_in_footer`. |
| `app/commands/builtins.py` | Slash commands | `/sidebar` command. |
| `app/main.py` | CLI + launch | `--resume` alias; exit resume-hint print. |
| `tests/test_context_meter.py` | Tests | Repoint to `ContextBadge`. |
| `tests/test_tui_chrome.py` | Tests | New: header, sidebar, uuid, title, footer toggle, resume. |

**Verified facts (do not re-litigate):**
- `ziro.__version__` = e.g. `'0.2.1.dev11+g...'`; `ziro.__version_tuple__` = `(0, 2, 1, 'dev11', ...)` → short form `v0.2.1` from the first three parts.
- `BudgetGauge` fields: `.used` (int), `.usable` (int), `.trigger` (int), `.window` (int); properties `.used_pct` (float), `.trigger_pct` (float). Built by `resolve_budget_gauge(used_tokens, model, cfg, provider)`.
- `_parse_thread_id` in `threads_index.py` parses `{user}_{agent}_{hex8}` — used ONLY by `backfill_if_missing` to reconstruct an index for *legacy* checkpoints. New threads always go through `record_turn` (indexed directly), so pure-UUID ids never need parsing. **Leave `_parse_thread_id` untouched** — old ids still parse; new ones are never fed to it.
- `_refresh_footer` (`app/tui/app.py:619`) posts `SessionSwitched` (drives header + footer) and is called by `_switch_worker` — the hook point for the terminal title. Its `ContextMeter.configure(...)` block (lines ~638-645) moves to `ContextBadge`.
- Header mounted at `app/tui/app.py:423`; right pane + `ContextMeter` at `440-443`; store bindings at `462-469`.

---

### Task 1: `_ziro_version()` helper + `ContextBadge` widget

Standalone widget (top-right count + hover-gauge tooltip). Not mounted yet — Task 2 mounts it.

**Files:**
- Modify: `app/tui/widgets.py` (add `_ziro_version`, `ContextBadge`)
- Test: `tests/test_context_meter.py` (repoint), `tests/test_tui_chrome.py` (new)

**Interfaces:**
- Produces:
  - `_ziro_version() -> str` — short version like `"v0.2.1"`, cached; `"vdev"` on failure.
  - `class ContextBadge(Static)` with `configure(*, model: str | None, cfg: CompactionConfig, provider: str | None = None) -> None`, `update_usage(used_tokens: int | None) -> None`, `_bind_store(store) -> None`. Renders `"<used> / <usable>"` (K-formatted); sets `self.tooltip` to the gauge string; `display=False` until usage known.

- [ ] **Step 1: Write the failing test**

Append to a new `tests/test_tui_chrome.py`:

```python
from ziro.compaction.models import CompactionConfig
from app.tui.widgets import ContextBadge, _ziro_version


def test_ziro_version_short():
    v = _ziro_version()
    assert v.startswith("v")
    assert v.count(".") <= 2  # short form, not the full dev+local string


def test_context_badge_hidden_until_usage():
    b = ContextBadge()
    b.configure(model="x", cfg=CompactionConfig(), provider=None)
    b.update_usage(None)
    assert b.display is False


def test_context_badge_shows_count_and_gauge_tooltip():
    b = ContextBadge()
    b.configure(model=None, cfg=CompactionConfig(), provider=None)
    b.update_usage(25_000)
    assert b.display is True
    assert "/" in b.last_text            # "<used> / <usable>"
    assert "K" in b.last_text            # K-formatted
    assert b.tooltip and "%" in str(b.tooltip)  # hover gauge carries a percentage
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -v`
Expected: FAIL — `ImportError: cannot import name 'ContextBadge'`.

- [ ] **Step 3: Implement `_ziro_version` + `ContextBadge`**

In `app/tui/widgets.py`, add near the top (after imports):

```python
def _ziro_version() -> str:
    """Short ``vMAJOR.MINOR.PATCH`` badge from ziro-core's version. Cached; never
    raises (a source checkout without version metadata → ``vdev``)."""
    global _VERSION_CACHE
    try:
        return _VERSION_CACHE
    except NameError:
        pass
    try:
        from ziro import __version_tuple__ as vt
        _VERSION_CACHE = "v" + ".".join(str(x) for x in vt[:3])
    except Exception:  # noqa: BLE001 — no metadata / editable checkout
        _VERSION_CACHE = "vdev"
    return _VERSION_CACHE
```

(Declare `_VERSION_CACHE: str` is not needed — the `global` + `NameError` guard caches on first call.)

Add the widget (place it where `ContextMeter` was, which Task 2 deletes):

```python
def _fmt_tokens(n: int) -> str:
    """Compact token count: 25000 → '25K', 1_200_000 → '1.2M', 900 → '900'."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{round(n / 1_000)}K"
    return str(n)


class ContextBadge(Static):
    """Top-right context indicator: ``<used> / <budget>`` always visible once usage
    is known; the hover tooltip carries the full gauge (bar + pct + compaction line).
    Single source for context usage — replaces the old bottom ContextMeter. Read-only:
    it paints a count the stream already produced against the same budget math
    (``window.py``) the compaction layer owns."""

    WIDTH = 20  # gauge bar width, in cells (tooltip only)
    last_text: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cfg: "CompactionConfig | None" = None
        self._model: str | None = None
        self._provider: str | None = None

    def on_mount(self) -> None:
        self.display = False  # nothing until usage is known

    def _bind_store(self, store: "UIStore") -> None:
        self.watch(store, "used_tokens",
                   lambda _v: self.update_usage(store.used_tokens), init=False)

    def configure(self, *, model: str | None, cfg: "CompactionConfig",
                  provider: str | None = None) -> None:
        self._model, self._cfg, self._provider = model, cfg, provider

    def update_usage(self, used_tokens: int | None) -> None:
        from ziro.compaction.window import resolve_budget_gauge

        if used_tokens is None or self._cfg is None:
            self.display = False
            return
        g = resolve_budget_gauge(used_tokens, self._model, self._cfg, self._provider)
        p = active()
        self.display = True
        count = f"[dim]{_fmt_tokens(g.used)} / {_fmt_tokens(g.usable)}[/dim]"
        self.last_text = count
        self.update(count)
        self.tooltip = self._gauge_text(g)

    def _gauge_text(self, g: "BudgetGauge") -> str:
        ratio = g.used_pct
        filled = min(self.WIDTH, round(ratio * self.WIDTH))
        trip = min(self.WIDTH - 1, round(g.trigger_pct * self.WIDTH))
        bar = "".join("|" if i == trip else ("#" if i < filled else "-")
                      for i in range(self.WIDTH))
        return (f"Context {round(ratio * 100)}%\n{bar}\n"
                f"compaction at {round(g.trigger_pct * 100)}%")
```

Add `ContextBadge` to `TYPE_CHECKING` imports if needed (`BudgetGauge`, `CompactionConfig`, `UIStore` are already imported there). The tooltip is plain text (no markup), so ASCII `#`/`-`/`|` avoids theme-markup parsing inside a tooltip.

- [ ] **Step 4: Run the test to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py tests/test_tui_chrome.py
git commit -m "feat(tui): ContextBadge widget + version helper"
```

---

### Task 2: Three-region header + drop the bottom meter

Rework the header into `workspace · identity(+version) · context`; mount `ContextBadge` in the right region; delete `ContextMeter` entirely.

**Files:**
- Modify: `app/tui/widgets.py` (add `HeaderWorkspace`; extend `HeaderBar.set_session` with version; delete `ContextMeter`)
- Modify: `app/tui/app.py` (`compose`, `on_mount` bindings, `_refresh_footer` configure block)
- Modify: `app/tui/styles.tcss` (`#header` regions; delete `#context-meter`)
- Modify: `tests/test_context_meter.py` (repoint `ContextMeter` → `ContextBadge`)
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Consumes: `ContextBadge`, `_ziro_version` (Task 1).
- Produces: `class HeaderWorkspace(Static)` with `set_path(path: str) -> None` (middle-truncates, injection-safe). `HeaderBar.set_session` gains a version badge in its rendered string.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_tui_chrome.py`:

```python
from app.tui.widgets import HeaderBar, HeaderWorkspace, _ziro_version


def test_header_workspace_middle_truncates_keeping_ends():
    w = HeaderWorkspace()
    w.set_path(r"d:\Lab\PythonPractice\some\very\deep\nested\deepagent_test")
    assert "deepagent_test" in w.last_text  # basename kept
    assert w.last_text.startswith("d:") or w.last_text.startswith(r"d:\\")  # drive kept
    assert "…" in w.last_text                                              # elided middle


def test_header_workspace_escapes_brackets():
    w = HeaderWorkspace()
    w.set_path(r"d:\weird[name]\proj")
    assert r"\[" in w.last_text  # '[' escaped, never raw markup


def test_header_identity_carries_version():
    h = HeaderBar()
    h.set_session(agent="Generalist", model="minimax/minimax-m3")
    assert _ziro_version() in h.last_text
```

`HeaderWorkspace.last_text` must be an instance/class attr like the other widgets (init `""`).

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -k "header" -v`
Expected: FAIL — `ImportError: cannot import name 'HeaderWorkspace'`.

- [ ] **Step 3: Implement `HeaderWorkspace` + version in `HeaderBar`**

In `app/tui/widgets.py`, add:

```python
class HeaderWorkspace(Static):
    """Left header region: the workspace path, middle-truncated to keep the drive +
    basename visible (``d:\\…\\deepagent_test``). Static after mount."""

    last_text: str = ""
    MAX = 40  # target character width before eliding

    def set_path(self, path: str) -> None:
        text = self._elide(str(path))
        muted = active().muted
        self.last_text = f"[{muted}]{escape_markup(text)}[/{muted}]"
        self.update(self.last_text)

    def _elide(self, s: str) -> str:
        if len(s) <= self.MAX:
            return s
        keep = self.MAX - 1  # room for the ellipsis
        head = keep // 2
        tail = keep - head
        return f"{s[:head]}…{s[-tail:]}"
```

Note: `escape_markup` runs on the ALREADY-elided text, so the `…` and the visible
ends are escaped together — the class attr `last_text` therefore contains `\[` for
any literal `[`, which the bracket test asserts.

Extend `HeaderBar.set_session` (add the version badge to the rendered string). Change the `text = (...)` block to lead with the version:

```python
        ver = _ziro_version()
        text = (
            f"[b]ZIRO[/b] [dim]{ver}[/dim]    {fl}"
            f"[{steel}]{escape_markup(agent)}[/{steel}] [dim]/[/dim] "
            f"[dim]{escape_markup(model)}[/dim]{prov}{eff}"
        )
```

**Delete** the entire `ContextMeter` class from `app/tui/widgets.py`.

- [ ] **Step 4: Rework `compose` + `on_mount` + `_refresh_footer` in `app/tui/app.py`**

Update imports: replace `ContextMeter` with `ContextBadge` and add `HeaderWorkspace` in the `from app.tui.widgets import ...` line, and add `Horizontal` is already imported (used for the outer split).

`compose` header (replace `yield HeaderBar(id="header")` at line 423):

```python
                with Horizontal(id="header"):
                    yield HeaderWorkspace(id="header-ws")
                    yield HeaderBar(id="header-identity")
                    yield ContextBadge(id="header-context")
```

`compose` right pane (replace lines ~440-443):

```python
            with Vertical(id="side"):
                with VerticalScroll(id="side-scroll"):
                    yield SidePane(id="side-content")
```

(The `ContextBadge` now lives in the header; the right pane no longer docks a meter.)

`on_mount` store-binding loop (lines ~462-469): swap `ContextMeter` for `ContextBadge` and add `HeaderWorkspace`, then set the workspace path once:

```python
        for w in (
            self.query_one(SidePane),
            self.query_one(StatusFooter),
            self.query_one(HeaderBar),
            self.query_one(ContextBadge),
            self.query_one(WorkingIndicator),
        ):
            w._bind_store(self.store)
        from ziro.core.paths import resolve_workspace_root
        self.query_one(HeaderWorkspace).set_path(str(resolve_workspace_root()))
```

`_refresh_footer` (lines ~638-645): change `self.query_one(ContextMeter)` to `self.query_one(ContextBadge)` (the `.configure(...)` signature is identical).

- [ ] **Step 5: Update CSS in `app/tui/styles.tcss`**

Replace the `#header` rule and DELETE the `#context-meter` rule. New header rules:

```css
#header {
    height: 2;
    border-bottom: solid $primary;
    background: $background;
}
#header-ws {
    width: auto;
    max-width: 45%;
    padding: 0 2;
    content-align: left middle;
}
#header-identity {
    width: 1fr;
    padding: 0 1;
    content-align: left middle;
}
#header-context {
    width: auto;
    padding: 0 2;
    content-align: right middle;
}
```

Delete the whole `#context-meter { ... }` block (and its two leading comment lines).

- [ ] **Step 6: Repoint `tests/test_context_meter.py`**

Change every `ContextMeter` reference to `ContextBadge`. For assertions that checked the inline bar text, assert on the badge instead:
- hidden below usage / when `cfg is None` → `update_usage(None)` ⇒ `display is False` (unchanged intent).
- when usage known → `display is True` and `"/" in badge.last_text` and `"%" in str(badge.tooltip)`.

Delete any assertion tied to the old `REVEAL_PCT` hide-below-50% behavior — the badge shows the count at any known usage (the gauge lives in the tooltip). Rename the file to `tests/test_context_badge.py` in the same commit (`git mv`).

- [ ] **Step 7: Run tests + regenerate snapshots**

Run: `uv run pytest tests/test_tui_chrome.py tests/test_context_badge.py tests/test_tui.py -v`
Expected: PASS.

Run: `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
Then inspect the SVG diff: three-region header present (workspace left, `ZIRO v… …` center, count right), NO bottom meter, right pane is list-only.

Run: `uv run pytest tests/test_tui_snapshots.py -v`
Expected: PASS against the new baselines.

- [ ] **Step 8: Commit**

```bash
git add app/tui/widgets.py app/tui/app.py app/tui/styles.tcss tests/ tests/__snapshots__/
git commit -m "feat(tui): grok-style 3-region header; drop bottom context meter"
```

---

### Task 3: Pure-UUID thread ids

**Files:**
- Modify: `ziro/runtime/runner.py` (lines ~217 and ~726)
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Produces: `TurnRunner.thread_id` is a 32-char lowercase hex with no `_` for a fresh thread.

- [ ] **Step 1: Grep-verify no other splitter (safety)**

Run: `uv run python -c "import re,subprocess"` is unnecessary — instead grep:
Run (Grep tool or): `rg "thread_id.*split|partition\(._.\)" packages app`
Expected: only `threads_index._parse_thread_id` (legacy backfill) matches. If any OTHER site splits a thread id to recover user/agent, STOP and report — the design assumed none.

- [ ] **Step 2: Write the failing test**

```python
def test_new_thread_id_is_pure_uuid(monkeypatch, tmp_path):
    import uuid as _uuid
    from ziro.runtime import runner as R

    # new_thread() only rewrites self.thread_id from user_id/agent — call it on a
    # lightweight object to avoid standing up a full runner.
    class _Stub:
        user_id = "alice"
        class profile:  # noqa: N801
            agent_id = "default"
        def _close_bash_session(self): pass
        new_thread = R.TurnRunner.new_thread

    s = _Stub()
    s.new_thread()
    assert "_" not in s.thread_id
    assert len(s.thread_id) == 32
    _uuid.UUID(hex=s.thread_id)  # parses as a uuid4 hex
```

If `new_thread` touches more instance state than `_close_bash_session` + the id assign, adjust the stub to satisfy it (read the current body first, lines ~721-728).

- [ ] **Step 3: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py::test_new_thread_id_is_pure_uuid -v`
Expected: FAIL — id contains `alice_default_` prefix (has `_`, len != 32).

- [ ] **Step 4: Change both id sites**

`ziro/runtime/runner.py` `__init__` (line ~216-217):

```python
        self.thread_id = (
            thread_id or _uuid.uuid4().hex
        )
```

`new_thread()` (line ~726):

```python
        self.thread_id = _uuid.uuid4().hex
```

(`import uuid as _uuid` already exists at module scope — confirm; the current code uses `_uuid.uuid4().hex[:8]`.)

- [ ] **Step 5: Run to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py::test_new_thread_id_is_pure_uuid -v`
Expected: PASS.

- [ ] **Step 6: Run the runner + thread suites (guard against id-shape assumptions)**

Run: `uv run pytest tests/test_runner.py tests/test_new_thread.py tests/test_onboarding_threads_index.py -v`
Expected: PASS. Any failure that hard-codes a `u_agent_hex` id in a NEW-thread path (not a resume path) is fixed by using an opaque id in the test; a failure in a RESUME path means something parses the id — STOP and report.

- [ ] **Step 7: Commit**

```bash
git add ziro/runtime/runner.py tests/test_tui_chrome.py
git commit -m "feat(runner): pure-UUID thread ids"
```

---

### Task 4: Terminal tab title

Set the host terminal tab/window title to `<thread title> — ziro` via Textual's native `App.title`/`sub_title`.

**Files:**
- Modify: `app/tui/app.py` (`_refresh_footer`, and a small `_set_terminal_title` helper)
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Produces: `ZiroTUI._set_terminal_title() -> None` — sets `self.sub_title = "ziro"` and `self.title = <thread title or "ziro">`.

- [ ] **Step 1: Write the failing test**

```python
def test_terminal_title_from_thread(monkeypatch):
    from app.tui.app import ZiroTUI
    from ziro.state import threads_index as ti

    app = ZiroTUI.__new__(ZiroTUI)          # bypass __init__ (no full app boot)
    app.title = ""
    app.sub_title = ""
    class _R:  # minimal runner stand-in
        thread_id = "abc123"
    app.runner = _R()
    monkeypatch.setattr(ti, "load_index", lambda: {"abc123": {"title": "Launch Plan"}})
    ZiroTUI._set_terminal_title(app)
    assert app.title == "Launch Plan"
    assert app.sub_title == "ziro"


def test_terminal_title_defaults_to_ziro(monkeypatch):
    from app.tui.app import ZiroTUI
    from ziro.state import threads_index as ti

    app = ZiroTUI.__new__(ZiroTUI)
    app.title = ""; app.sub_title = ""
    class _R: thread_id = "zzz"
    app.runner = _R()
    monkeypatch.setattr(ti, "load_index", lambda: {})   # no title yet
    ZiroTUI._set_terminal_title(app)
    assert app.title == "ziro"
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -k terminal_title -v`
Expected: FAIL — `AttributeError: ... has no attribute '_set_terminal_title'`.

- [ ] **Step 3: Implement the helper + call it**

Add to `ZiroTUI` in `app/tui/app.py`:

```python
    def _set_terminal_title(self) -> None:
        """Textual writes the OS terminal tab/window title from ``title``/``sub_title``.
        Show ``<thread title> — ziro`` (or just ``ziro`` before a title exists)."""
        self.sub_title = "ziro"
        title = "ziro"
        runner = getattr(self, "runner", None)
        if runner is not None:
            try:
                from ziro.state.threads_index import load_index
                meta = load_index().get(runner.thread_id, {})
                title = (meta.get("title") or "").strip() or "ziro"
            except Exception:  # noqa: BLE001 — never let title lookup wedge the UI
                title = "ziro"
        self.title = title
```

Call `self._set_terminal_title()` at the end of `_refresh_footer` (after the `SessionSwitched` post) — that path already runs on engine attach, every switch (`_switch_worker`), and the 2.5s AI-title refresh timer (`app/tui/app.py:2166`), so the tab title updates on all three without new wiring.

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py -k terminal_title -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add app/tui/app.py tests/test_tui_chrome.py
git commit -m "feat(tui): live terminal tab title from thread name"
```

---

### Task 5: Footer thread-id toggle (persisted, default off)

**Files:**
- Modify: `ziro/core/ui_prefs.py` (`get/set_show_thread_in_footer`)
- Modify: `app/tui/widgets.py` (`StatusFooter.set_session` omits thread when off)
- Modify: `app/commands/builtins.py` (`/settings` gains the toggle row) — see note
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `ui_prefs.get_show_thread_in_footer() -> bool` (default `False`), `ui_prefs.set_show_thread_in_footer(bool) -> None`. `StatusFooter.set_session` reads the pref.

- [ ] **Step 1: Write the failing test**

```python
def test_footer_hides_thread_by_default(monkeypatch):
    from app.tui import widgets as W
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: False, raising=False)
    f = W.StatusFooter()
    f.set_session(agent="A", thread="abc123", model="m")
    assert "thread:" not in f.last_text
    assert "agent: A" in f.last_text


def test_footer_shows_thread_when_pref_on(monkeypatch):
    from app.tui import widgets as W
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True, raising=False)
    f = W.StatusFooter()
    f.set_session(agent="A", thread="abc123", model="m")
    assert "thread: abc123" in f.last_text


def test_ui_pref_thread_footer_roundtrip(tmp_path, monkeypatch):
    from ziro.core import ui_prefs
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    assert ui_prefs.get_show_thread_in_footer() is False   # default off
    ui_prefs.set_show_thread_in_footer(True)
    assert ui_prefs.get_show_thread_in_footer() is True
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -k footer -v`
Expected: FAIL — `AttributeError` on `get_show_thread_in_footer`.

- [ ] **Step 3: Add the prefs**

In `ziro/core/ui_prefs.py`:

```python
def get_show_thread_in_footer() -> bool:
    return bool(load_prefs().get("show_thread_in_footer", False))


def set_show_thread_in_footer(value: bool) -> None:
    d = load_prefs()
    d["show_thread_in_footer"] = bool(value)
    save_prefs(d)
```

- [ ] **Step 4: Gate the footer thread segment**

In `app/tui/widgets.py`, import the getter at module top:

```python
from ziro.core.ui_prefs import get_show_thread_in_footer
```

Rewrite `StatusFooter.set_session` to build the thread segment conditionally:

```python
    def set_session(self, *, agent: str, thread: str, model: str,
                    effort: str | None = None, provider: str | None = None) -> None:
        eff = f"  |  think: {escape_markup(effort or 'default')}"
        prov = f" ({escape_markup(provider)})" if provider else ""
        th = f"thread: {escape_markup(thread)}  |  " if get_show_thread_in_footer() else ""
        self._session_line = (
            f"agent: {escape_markup(agent)}  |  {th}"
            f"model: {escape_markup(model)}{prov}{eff}"
        )
        self._recompose()
```

- [ ] **Step 5: Run to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py -k footer -v`
Expected: PASS (3 tests).

- [ ] **Step 6: Add the `/settings` toggle row**

In the `_settings` flow (`app/commands/builtins.py` + `app/tui/screens/wizard.py`'s `SettingsScreen`), add one boolean row "Show thread id in footer" bound to `get/set_show_thread_in_footer`. Follow the existing theme-row pattern in `SettingsScreen` (read the section list at `wizard.py:57` `_TITLES` + the settings handler). On commit, repaint the footer live: call `self._refresh_footer()` at the settings-commit boundary (footer repaint is cheap; no rebuild). If the `SettingsScreen` structure makes a boolean row a large detour, land it as a REPL-only `/settings` numbered option first and note the TUI row as a follow-up in the commit body — do NOT block the toggle's core behavior (Steps 1-5) on the settings UI.

- [ ] **Step 7: Run the settings + footer suites**

Run: `uv run pytest tests/test_tui_chrome.py tests/test_commands.py -k "footer or settings" -v`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add ziro/core/ui_prefs.py app/tui/widgets.py app/commands/builtins.py app/tui/screens/wizard.py tests/test_tui_chrome.py
git commit -m "feat(tui): footer thread-id toggle (default off, persisted)"
```

---

### Task 6: Sidebar toggle (Ctrl+G / /sidebar, default off)

**Files:**
- Modify: `app/tui/app.py` (`BINDINGS`, `action_toggle_sidebar`, hide `#side` at mount)
- Modify: `app/tui/styles.tcss` (`#side` starts hidden) OR set `display=False` at mount
- Modify: `app/commands/builtins.py` (`/sidebar` command)
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Produces: `ZiroTUI.action_toggle_sidebar() -> None` — flips `#side` `display`; `/sidebar` command dispatches to it. Default hidden.

- [ ] **Step 1: Write the failing test**

```python
async def test_sidebar_toggle_default_off():
    from app.tui.app import ZiroTUI
    from app.onboarding.flow import build_initial_state
    # Boot the shell WITHOUT the engine (F26 late-bind), like the demo/snapshot tests.
    app = ZiroTUI(graph_loop=None, initial_theme="carbon",
                  flow_state=None, on_flow_complete=lambda *a: None)
    async with app.run_test() as pilot:
        side = app.query_one("#side")
        assert side.display is False           # default OFF
        app.action_toggle_sidebar()
        await pilot.pause()
        assert side.display is True
        app.action_toggle_sidebar()
        await pilot.pause()
        assert side.display is False
```

If `ZiroTUI.__init__` requires a real `graph_loop`, mirror however `tests/test_tui.py` / `app/tui/demo.py` construct the app for a headless `run_test()` (copy that construction). Adjust the constructor args in the test to match the existing headless-boot test, not this sketch.

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -k sidebar -v`
Expected: FAIL — `AttributeError: action_toggle_sidebar` (or sidebar visible by default).

- [ ] **Step 3: Implement the binding + action + default-hidden**

Add to `BINDINGS` (after the `ctrl+n` binding, ~line 130):

```python
        Binding("ctrl+g", "toggle_sidebar", "Sidebar", show=False),
```

Add the action method to `ZiroTUI`:

```python
    def action_toggle_sidebar(self) -> None:
        """Ctrl+G / /sidebar: show or hide the right pane (todos / tools / plugins).
        Session-only — default off every launch."""
        side = self.query_one("#side")
        side.display = not side.display
```

Hide by default: in `on_mount`, after the widgets are mounted, add:

```python
        self.query_one("#side").display = False
```

(Place it near the initial SidePane paint at line ~456. A CSS `#side { display: none; }` also works, but setting it in `on_mount` keeps the toggle's source of truth in one place.)

- [ ] **Step 4: Add the `/sidebar` command**

In `app/commands/builtins.py` `register_builtins`, add (tools category):

```python
        Command("sidebar", "Toggle the side pane (todos / tools / plugins).", _sidebar,
                usage="/sidebar", interactive_only=True, category="tools"),
```

And a handler that routes to the app action. Follow how an existing TUI-only command (e.g. `/mcp` → `action_open_mcp`) reaches the app from a command handler — the command layer already has an app/session handle for `interactive_only` commands. `_sidebar` calls `app.action_toggle_sidebar()`. Add `sidebar` to `SAFE_WHILE_BUSY_COMMANDS` (line 124) so it toggles mid-turn like the other popups.

- [ ] **Step 5: Run to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py -k sidebar -v`
Expected: PASS.

- [ ] **Step 6: Refresh snapshots (sidebar now hidden by default)**

Run: `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
Inspect: default view has NO right pane. Then `uv run pytest tests/test_tui_snapshots.py -v` → PASS.

- [ ] **Step 7: Commit**

```bash
git add app/tui/app.py app/tui/styles.tcss app/commands/builtins.py tests/ tests/__snapshots__/
git commit -m "feat(tui): sidebar toggle (Ctrl+G / /sidebar), default off"
```

---

### Task 7: `--resume` alias + exit resume-hint

**Files:**
- Modify: `app/main.py` (arg parser `--resume`; print hint after `app.run()`)
- Test: `tests/test_tui_chrome.py`

**Interfaces:**
- Produces: `--resume <id>` resolves to the same `args.thread`. On TUI exit, stdout gets `Resume:  ziro --resume <thread-id>`.

- [ ] **Step 1: Write the failing test**

```python
def test_resume_flag_aliases_thread():
    from app.main import _build_parser  # extract the parser (see Step 3)
    args = _build_parser().parse_args(["--resume", "abc123"])
    assert args.thread == "abc123"


def test_resume_and_thread_agree():
    from app.main import _build_parser
    args = _build_parser().parse_args(["--thread", "x", "--resume", "x"])
    assert args.thread == "x"
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_tui_chrome.py -k resume -v`
Expected: FAIL — either `_build_parser` missing or `--resume` unrecognized.

- [ ] **Step 3: Add `--resume` as an alias of `--thread`**

`argparse` shares a `dest` when two options name the same `dest`. Change the existing `--thread` line (main.py:720) and add `--resume`:

```python
    parser.add_argument("--thread", "--resume", dest="thread", default=None,
                        help="Thread ID to resume a previous session (alias: --resume).")
```

(A single `add_argument` with both option strings + one `dest` is the DRY way — `--resume abc` and `--thread abc` both set `args.thread`. If the two are given and disagree, the last on the command line wins, which is standard argparse behavior — acceptable.)

If the parser is built inline in `main()`, extract it into a module-level `def _build_parser() -> argparse.ArgumentParser:` returning the configured parser, and have `main()` call `_build_parser().parse_args(...)`. This makes the parser unit-testable (Step 1).

- [ ] **Step 4: Print the resume hint on TUI exit**

In `_launch_tui`, after the `try/finally` around `app.run()` returns (after line 644 `return True`, but BEFORE it — capture the thread id first). The resolved thread id lives on the runner, which may be gone after teardown; capture it from the app before exit. Simplest: have `ZiroTUI` expose `self.runner.thread_id` and read it in the `finally`:

```python
    resume_id: str | None = None
    try:
        app.run()
        r = getattr(app, "runner", None)
        resume_id = getattr(r, "thread_id", None) if r else None
    finally:
        stop.set()
        graph_loop.call_soon_threadsafe(lambda: None)
        if threads:
            threads[0].join(timeout=5)
        else:
            graph_loop.close()
    if resume_id:
        print(f"\nResume:  ziro --resume {resume_id}")
    return True
```

This runs on the main thread after the alt-screen is released — never from the graph bg thread.

- [ ] **Step 5: Run to verify it passes**

Run: `uv run pytest tests/test_tui_chrome.py -k resume -v`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add app/main.py tests/test_tui_chrome.py
git commit -m "feat(cli): --resume alias + exit resume hint"
```

---

### Task 8: Full-suite green + manual peek

**Files:** none (verification only)

- [ ] **Step 1: Run the TUI + command + runner suites**

Run: `uv run pytest tests/test_tui.py tests/test_tui_chrome.py tests/test_tui_reactive.py tests/test_tui_theme.py tests/test_context_badge.py tests/test_tui_snapshots.py tests/test_commands.py tests/test_runner.py tests/test_new_thread.py -v`
Expected: PASS.

- [ ] **Step 2: Type check**

Run: `uv run mypy app/tui/widgets.py app/tui/app.py ziro/runtime/runner.py ziro/core/ui_prefs.py app/main.py`
Expected: no new errors.

- [ ] **Step 3: Visual peek (torch-free demo)**

Run: `uv run python -m app.tui.demo`
Confirm by eye: three-region header (workspace left · `ZIRO v… chat › agent / model` center · `NN K / NNN K` right), sidebar hidden, `Ctrl+G` reveals it, `/sidebar` toggles it, hovering the count shows the gauge tooltip. Quit → terminal prints `Resume:  ziro --resume <uuid>`.

- [ ] **Step 4: Final commit (if any snapshot/lint touch-ups)**

```bash
git add -A
git commit -m "test(tui): chrome cleanup suite green + snapshot refresh"
```

---

## Self-Review

**Spec coverage:**
- Header grok-style (ws left, version+identity center, context right) → Task 2. ✅
- Context bar top-right + hover gauge, drop bottom meter → Tasks 1-2. ✅
- Sidebar toggle Ctrl+G/`/sidebar`, default off → Task 6. ✅
- Pure-UUID thread ids → Task 3. ✅
- Terminal tab title → Task 4. ✅
- Footer thread toggle in settings, default off → Task 5. ✅
- Workspace + version in header → Task 2. ✅
- `--resume` alias + exit hint → Task 7. ✅

**Placeholder scan:** No TBD/TODO; every code step shows the code. Two steps (Task 5 Step 6 `/settings` row, Task 6 Step 4 `/sidebar` handler) reference "follow the existing pattern" for a UI-plumbing detail rather than pasting an unseen handler body — the plan names the exact anchor (`SettingsScreen` `_TITLES:57`, `/mcp`→`action_open_mcp`) and a fallback so the task is not blocked. Acceptable: these are wiring-into-an-existing-surface steps, not new logic.

**Type consistency:** `ContextBadge.configure(model, cfg, provider)` matches the `ContextMeter.configure` signature it replaces at the `_refresh_footer` call site. `get_show_thread_in_footer`/`set_show_thread_in_footer` names consistent across ui_prefs + widget + settings. `_set_terminal_title`, `action_toggle_sidebar`, `_build_parser`, `_ziro_version`, `HeaderWorkspace.set_path`, `_fmt_tokens` used with the same names everywhere they appear.
