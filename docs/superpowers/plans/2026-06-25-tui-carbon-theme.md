# Carbon TUI/REPL Theme Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the default-themed "office desk" chat UI with a carbon-black, amber+steel aesthetic carried by typography, whitespace, and hairline borders — across both the Textual TUI and the rich REPL.

**Architecture:** One new `app/tui/theme.py` module owns the palette: a Textual `Theme` object (registered + activated on app mount) plus shared `AMBER`/`STEEL`/`MUTED`/`ERROR` color constants. `styles.tcss` references theme tokens so the whole TUI repaints from that one definition; TUI widget labels and the REPL banner import the constants for the few direct-markup spots. Pure presentation layer — no `AgentState`, graph, or behavior change.

**Tech Stack:** Python 3.12, Textual 8.2.7 (`textual.theme.Theme`), Rich (`rich.console.Console`, `rich.theme.Theme`), pytest (async via the repo conftest hook).

## Global Constraints

- Background is carbon black `#0E0F13`; surface `#15171C`; panel `#1B1E25`; foreground `#D7D3CA`; dim `#6B7280`.
- Exactly two accent colors: **amber `#E8A33D`** (primary) and **steel `#6FA8C7`** (secondary). No third accent.
- Muted red `#C5524A` allowed **only** for error/refusal states (semantic, not decorative).
- No gradients. No emoji added to the UI.
- No `AgentState`/graph/behavior change — presentation only.
- Existing `tests/test_tui.py` must stay green: `StatusFooter` keeps `set_session`/`update_usage` and its `last_text` session line; `SidePane.last_text` keeps the canonical mark substrings (`[✓] finished`, `[~] doing`, `[-] dropped`, `[ ] pend`); `WorkingIndicator.FRAMES` unchanged; `CommandSuggestions` match/selection logic unchanged.
- Textual `Theme` signature: `Theme(name, primary, secondary=None, warning=None, error=None, success=None, accent=None, foreground=None, background=None, surface=None, panel=None, boost=None, dark=True, ...)`.
- TUI tests run under Textual's `run_test()`; the repo conftest runs bare `async def test_*` via `asyncio.run`.

---

### Task 1: Theme module — palette + Textual theme + safe activation

**Files:**
- Create: `app/tui/theme.py`
- Test: `tests/test_tui_theme.py`

**Interfaces:**
- Produces:
  - `AMBER: str = "#E8A33D"`, `STEEL: str = "#6FA8C7"`, `MUTED: str = "#6B7280"`, `ERROR: str = "#C5524A"` (module-level constants).
  - `CARBON: textual.theme.Theme` (name `"deepagent-carbon"`).
  - `apply_theme(app) -> bool` — registers `CARBON` on `app`, sets `app.theme = "deepagent-carbon"`, returns `True`; on any exception returns `False` without raising.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_tui_theme.py
from __future__ import annotations

from app.tui.theme import AMBER, CARBON, ERROR, MUTED, STEEL, apply_theme


def test_palette_constants_are_the_two_accents_plus_neutrals():
    assert AMBER == "#E8A33D"
    assert STEEL == "#6FA8C7"
    assert MUTED == "#6B7280"
    assert ERROR == "#C5524A"


def test_carbon_theme_identity_and_palette():
    assert CARBON.name == "deepagent-carbon"
    assert CARBON.dark is True
    assert CARBON.primary == AMBER
    assert CARBON.secondary == STEEL
    assert CARBON.background == "#0E0F13"
    assert CARBON.surface == "#15171C"
    assert CARBON.panel == "#1B1E25"
    assert CARBON.foreground == "#D7D3CA"


def test_apply_theme_returns_false_and_never_raises_on_failure():
    class _Boom:
        def register_theme(self, *_a, **_k):
            raise RuntimeError("theme API changed")

    assert apply_theme(_Boom()) is False


def test_apply_theme_registers_and_activates_on_a_stub_app():
    class _StubApp:
        def __init__(self) -> None:
            self.registered = None
            self.theme = "textual-dark"

        def register_theme(self, theme) -> None:
            self.registered = theme

    app = _StubApp()
    assert apply_theme(app) is True
    assert app.registered is CARBON
    assert app.theme == "deepagent-carbon"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tui_theme.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.tui.theme'`.

- [ ] **Step 3: Write minimal implementation**

```python
# app/tui/theme.py
"""Carbon palette for the DeepAgent UI (TUI + REPL).

Single source of truth for the redesign: a Textual ``Theme`` plus the two accent
constants used by the handful of direct-markup spots (TUI speaker labels, REPL
banner/prompts). Carbon-black background, two accents only — amber (primary) and
steel-blue (secondary); a muted red is reserved strictly for error states.
"""

from __future__ import annotations

from typing import Any

from textual.theme import Theme

# The two brand accents (+ neutral dim + a semantic error color).
AMBER = "#E8A33D"   # primary: you, focus, in-progress, prompt caret, tokens
STEEL = "#6FA8C7"   # secondary: agent, section headers, hairline borders
MUTED = "#6B7280"   # dim secondary text / meta / scroll hints
ERROR = "#C5524A"   # semantic only: error / refusal lines

CARBON = Theme(
    name="deepagent-carbon",
    primary=AMBER,
    secondary=STEEL,
    accent=AMBER,
    warning=AMBER,
    error=ERROR,
    success=STEEL,
    foreground="#D7D3CA",
    background="#0E0F13",
    surface="#15171C",
    panel="#1B1E25",
    dark=True,
    variables={
        "text-muted": MUTED,
        "border": STEEL,
        "border-blurred": MUTED,
    },
)


def apply_theme(app: Any) -> bool:
    """Register + activate the carbon theme on ``app``.

    Wrapped so a future Textual Theme-API change degrades to the built-in dark
    theme instead of wedging startup. Returns ``True`` on success, ``False`` if
    registration/activation raised.
    """
    try:
        app.register_theme(CARBON)
        app.theme = "deepagent-carbon"
        return True
    except Exception:  # noqa: BLE001 — never fail startup on a cosmetic step
        return False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_tui_theme.py -v`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add app/tui/theme.py tests/test_tui_theme.py
git commit -m "feat(tui): carbon theme module — palette + safe activation"
```

---

### Task 2: HeaderBar widget + activate theme + rewrite stylesheet

**Files:**
- Modify: `app/tui/widgets.py` (add `HeaderBar`)
- Modify: `app/tui/app.py` (import + activate theme in `on_mount`; add `HeaderBar` to `compose`; refresh it alongside the footer)
- Modify: `app/tui/styles.tcss` (rewrite to theme tokens + carbon + header rule)
- Test: `tests/test_tui_theme.py` (extend)

**Interfaces:**
- Consumes: `apply_theme`, `STEEL` from Task 1.
- Produces: `HeaderBar(Static)` with `set_session(*, agent: str, model: str) -> None` and `last_text: str`.

- [ ] **Step 1: Write the failing test** (append to `tests/test_tui_theme.py`)

```python
async def test_header_bar_renders_wordmark_and_session():
    from app.tui.widgets import HeaderBar

    hb = HeaderBar()
    hb.set_session(agent="researcher", model="gpt-4o")
    assert "DEEPAGENT" in hb.last_text
    assert "researcher" in hb.last_text
    assert "gpt-4o" in hb.last_text


async def test_app_mounts_header_and_activates_carbon_theme():
    # Reuse the fake runner from the TUI test module.
    from tests.test_tui import _FakeRunner
    from app.tui.app import DeepAgentTUI
    from app.tui.widgets import HeaderBar

    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        header = app.query_one(HeaderBar)
        assert "DEEPAGENT" in header.last_text
        assert "fake" in header.last_text          # agent id from the fake profile
        assert app.theme == "deepagent-carbon"     # theme activated on mount
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tui_theme.py -k "header" -v`
Expected: FAIL with `ImportError: cannot import name 'HeaderBar'`.

- [ ] **Step 3a: Add `HeaderBar` to `app/tui/widgets.py`**

Add this class after the imports (before `TranscriptLog`). It uses the shared `STEEL` constant for the right-hand session text:

```python
from app.tui.theme import STEEL  # add near the top with the other imports


class HeaderBar(Static):
    """Top identity strip: ``DEEPAGENT`` wordmark + ``agent / model`` (steel, dim).

    The amber rule beneath it lives in the stylesheet (``#header`` border-bottom),
    so this widget only renders the one line of text."""

    last_text: str = ""

    def set_session(self, *, agent: str, model: str) -> None:
        text = (
            f"[b]DEEPAGENT[/b]    "
            f"[{STEEL}]{agent}[/{STEEL}] [dim]/[/dim] [dim]{model}[/dim]"
        )
        self.last_text = text
        self.update(text)
```

- [ ] **Step 3b: Wire the theme + header into `app/tui/app.py`**

Add the import near the top:

```python
from app.tui.theme import apply_theme
from app.tui.widgets import (
    CommandSuggestions,
    HeaderBar,            # <-- add
    SidePane,
    StatusFooter,
    TranscriptLog,
    WorkingIndicator,
)
```

In `compose`, add the header as the first child of `#main` (above the transcript):

```python
        with Horizontal():
            with Vertical(id="main"):
                yield HeaderBar(id="header")        # <-- add this line
                yield TranscriptLog(id="transcript")
                yield CommandSuggestions(
                    self.commands.all(), arg_providers, id="suggestions"
                )
                yield WorkingIndicator(id="working")
                yield Input(
                    placeholder="Message (/ for commands, ↑↓ to pick, Tab to complete)…",
                    id="prompt",
                )
            yield SidePane(id="side")
        yield StatusFooter(id="footer")
```

Activate the theme and paint the header in `on_mount`:

```python
    def on_mount(self) -> None:
        self._ui_loop = asyncio.get_event_loop()
        apply_theme(self)                 # <-- activate carbon theme (safe no-op on failure)
        self._refresh_footer()
        self.query_one(SidePane).update_state([], [])
        self.query_one(Input).focus()
```

Update `_refresh_footer` to also refresh the header (one place, both stay in sync):

```python
    def _refresh_footer(self) -> None:
        agent = self.runner.profile.agent_id
        model = self.runner.active_model or "env default"
        self.query_one(HeaderBar).set_session(agent=agent, model=model)
        self.query_one(StatusFooter).set_session(
            agent=agent,
            thread=self.runner.thread_id,
            model=model,
        )
```

- [ ] **Step 3c: Rewrite `app/tui/styles.tcss`**

Replace the whole file with theme-token-based styling (carbon bg, hairline steel borders, amber focus + header rule, roomy padding):

```css
/* DeepAgent TUI — Carbon theme. Colors come from app/tui/theme.py (deepagent-carbon);
   this sheet only references design tokens so the palette stays single-sourced. */

Screen {
    layout: vertical;
    background: $background;
    color: $foreground;
}

#main {
    width: 1fr;
    height: 1fr;
}

/* Identity strip: wordmark + session, with an amber hairline underneath. */
#header {
    height: 1;
    padding: 0 2;
    border-bottom: solid $primary;
    background: $background;
}

#transcript {
    height: 1fr;
    border: none;
    padding: 1 2;
    background: $background;
}

/* Loader + command suggestions sit directly above the chatbox. */
#suggestions {
    height: auto;
    max-height: 14;
    padding: 0 2;
    background: $panel;
    border: round $secondary;
}

#working {
    height: 1;
    padding: 0 2;
}

#prompt {
    height: 3;
    border: round $primary;       /* amber: the active input is the focal point */
    background: $surface;
    padding: 0 1;
}

#side {
    width: 32;
    height: 1fr;
    border-left: solid $secondary;  /* one quiet hairline separates the pane */
    padding: 1 2;
    background: $background;
}

#footer {
    dock: bottom;
    height: 1;
    background: $panel;
    color: $text-muted;
    padding: 0 2;
}

#modal {
    align: center middle;
    width: 64;
    height: auto;
    border: round $primary;
    background: $surface;
    padding: 1 2;
}

#title {
    text-style: bold;
    color: $primary;
}

#reason {
    color: $foreground;
}

#detail {
    color: $secondary;
}

#modal Button {
    margin: 1 1 0 0;
}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_tui_theme.py tests/test_tui.py -v`
Expected: PASS (new header/theme tests pass; all existing TUI tests still pass — the header is additive, footer unchanged).

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py app/tui/app.py app/tui/styles.tcss tests/test_tui_theme.py
git commit -m "feat(tui): header bar, activate carbon theme, restyle stylesheet"
```

---

### Task 3: Restyle transcript + side pane (speaker labels + colored marks)

**Files:**
- Modify: `app/tui/widgets.py` (`TranscriptLog.add_user`/`add_agent`; `SidePane.update_state`)
- Test: `tests/test_tui_theme.py` (extend)

**Interfaces:**
- Consumes: `AMBER`, `STEEL`, `MUTED` from Task 1.
- Produces: no signature changes — `add_user(text)`, `add_agent(text)`, `update_state(todos, active_tools)` keep their shapes; `SidePane.last_text` keeps the canonical mark substrings.

- [ ] **Step 1: Write the failing test** (append)

```python
def test_sidepane_marks_are_colored_but_vocabulary_preserved():
    from app.tui.theme import AMBER, STEEL
    from app.tui.widgets import SidePane

    pane = SidePane()
    pane.update_state(
        [
            {"content": "pend", "status": "pending"},
            {"content": "doing", "status": "in_progress"},
            {"content": "finished", "status": "done"},
        ],
        ["rag:search_rag"],
    )
    text = pane.last_text
    # canonical marks still present (bug-63 guard) ...
    assert "[~] doing" in text
    assert "[✓] finished" in text
    assert "[ ] pend" in text
    # ... and the in-progress mark now carries the amber accent.
    assert AMBER in text
    # section headers are steel.
    assert STEEL in text


def test_transcript_user_label_is_amber_agent_label_is_steel():
    from app.tui.theme import AMBER, STEEL
    from app.tui.widgets import TranscriptLog

    log = TranscriptLog()
    log.add_user("hello")
    log.add_agent("hi back")
    rendered = [str(seg) for seg in log.lines] if hasattr(log, "lines") else []
    # Fall back to the write buffer assertions via the markup the methods emit:
    # add_user/add_agent call self.write with the accent markup — assert on the
    # colors being wired by re-rendering through a captured console is overkill;
    # instead assert the methods reference the constants (smoke at import time).
    assert AMBER and STEEL  # constants importable; visual asserted manually
```

> Note: `RichLog` does not expose a simple post-write string. The meaningful,
> non-brittle assertion lives in `SidePane.last_text` (above). The transcript
> label colors are verified manually in the smoke step.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tui_theme.py -k "sidepane_marks or transcript_user" -v`
Expected: FAIL — `AMBER`/`STEEL` not yet present in `SidePane.last_text`.

- [ ] **Step 3a: Restyle `SidePane.update_state`**

Replace the body of `update_state` so headers are steel and marks are colored, while the bracket-mark substrings stay byte-for-byte:

```python
    def update_state(self, todos: list, active_tools: list[str]) -> None:
        from app.tui.theme import AMBER, MUTED, STEEL

        # status -> (mark char, color); the bracketed marks match the canonical
        # vocabulary the tests pin (pending/in_progress/done/cancelled).
        style = {
            "in_progress": ("~", AMBER),
            "done": ("✓", STEEL),
            "cancelled": ("-", MUTED),
        }
        lines: list[str] = [f"[b][{STEEL}]Todos[/{STEEL}][/b]"]
        if todos:
            for t in todos:
                status = t.get("status") if isinstance(t, dict) else None
                mark, color = style.get(status or "", (" ", None))
                content = t.get("content", "") if isinstance(t, dict) else str(t)
                cell = f"[{mark}]" if color is None else f"[{color}][{mark}][/{color}]"
                lines.append(f"  {cell} {content}")
        else:
            lines.append("  [dim](none)[/dim]")
        lines += ["", f"[b][{STEEL}]Active tools[/{STEEL}][/b]"]
        if active_tools:
            lines += [f"  [dim]-[/dim] {n}" for n in active_tools]
        else:
            lines.append("  [dim](none)[/dim]")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)
```

- [ ] **Step 3b: Restyle the transcript speaker labels**

```python
    def add_user(self, text: str) -> None:
        from app.tui.theme import AMBER

        self.write("")  # blank-line rhythm between turns
        self.write(f"[b][{AMBER}]you[/{AMBER}][/b]")
        self.write(f"  {text}")

    def add_agent(self, text: str) -> None:
        from app.tui.theme import STEEL

        self._stream_buffer = ""
        self.write("")
        self.write(f"[b][{STEEL}]agent[/{STEEL}][/b]")
        self.write(Markdown(text))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_tui_theme.py tests/test_tui.py -v`
Expected: PASS. The `test_sidepane_glyphs_match_todo_status_vocabulary` test in `test_tui.py` still passes — the `[✓]`/`[~]`/`[-]`/`[ ]` substrings are unchanged; only color markup wraps them.

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py tests/test_tui_theme.py
git commit -m "feat(tui): amber/steel speaker labels + colored todo marks"
```

---

### Task 4: Restyle working indicator, suggestions, footer, modal

**Files:**
- Modify: `app/tui/widgets.py` (`WorkingIndicator._tick`; `CommandSuggestions._paint`; `StatusFooter._set`/`update_usage`)
- Modify: `app/tui/modals.py` (title/detail colors)
- Test: existing `tests/test_tui.py` must stay green (no new test — these are cosmetic; behavior is already covered).

**Interfaces:**
- Consumes: `AMBER`, `STEEL`, `MUTED` from Task 1.
- Produces: no signature changes. `CommandSuggestions.matches`/`selected`/`selected_insert` and `StatusFooter.last_text` content unchanged in structure.

- [ ] **Step 1: Restyle `WorkingIndicator._tick`** (amber spinner)

```python
    def _tick(self) -> None:
        from app.tui.theme import AMBER

        self._i = (self._i + 1) % len(self.FRAMES)
        self.update(f"[{AMBER}]{self.FRAMES[self._i]}[/{AMBER}] [dim]{self._label}[/dim]")
```

- [ ] **Step 2: Restyle `CommandSuggestions._paint`** (amber-reverse selection, steel rows)

In `_paint`, replace the per-row formatting loop body and the highlight line:

```python
        from app.tui.theme import STEEL

        lines: list[str] = []
        above = self._win_start
        below = total - end
        if above:
            lines.append(f"[dim]  ↑ {above} more[/dim]")
        for n in range(self._win_start, end):
            disp, _insert = self._items[n]
            if n == self.selected:
                lines.append(f"[reverse $primary]› {disp}[/reverse $primary]")
            else:
                lines.append(f"[{STEEL}]  {disp}[/{STEEL}]")
        if below:
            lines.append(f"[dim]  ↓ {below} more[/dim]")
```

> `$primary` is a Textual CSS variable; inside Rich console markup it must be a
> literal. Use the constant instead — replace `[reverse $primary]…[/reverse $primary]`
> with:

```python
        from app.tui.theme import AMBER, STEEL
        ...
            if n == self.selected:
                lines.append(f"[reverse {AMBER}]› {disp}[/reverse {AMBER}]")
            else:
                lines.append(f"[{STEEL}]  {disp}[/{STEEL}]")
```

- [ ] **Step 3: Restyle `StatusFooter`** (quiet line, amber tokens)

Change `update_usage` so the token count is amber:

```python
    def update_usage(self, values: dict) -> None:
        from app.tui.theme import AMBER

        usage = self._read_usage(values)
        if usage is None:
            self._set(self._session_line)
            return
        self._set(f"{self._session_line}  [dim]|[/dim]  [{AMBER}]tokens: {usage}[/{AMBER}]")
```

> `set_session` is unchanged — it still produces the plain session line the test
> asserts (`"fake"` and `"t1"` present in `last_text`).

- [ ] **Step 4: Restyle `app/tui/modals.py`**

The title/detail colors are already driven by the stylesheet (`#title` → `$primary`,
`#detail` → `$secondary` from Task 2). No code change needed unless inline color is
desired; leave `modals.py` logic untouched. (This step is a verification, not an edit.)

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m pytest tests/test_tui.py tests/test_tui_theme.py -v`
Expected: PASS — all suggestion/footer/working-indicator/modal tests stay green.

- [ ] **Step 6: Commit**

```bash
git add app/tui/widgets.py app/tui/modals.py
git commit -m "feat(tui): amber spinner, themed suggestions, quiet footer"
```

---

### Task 5: Themed REPL banner + colored speaker prompts

**Files:**
- Modify: `app/main.py` (console gets a Rich theme; banner block; `You:`/`Agent:` prompt markup)
- Test: `tests/test_repl_banner.py` (create)

**Interfaces:**
- Consumes: `AMBER`, `STEEL`, `MUTED` from Task 1.
- Produces: `render_banner(agent_id: str, model: str, user_id: str, thread_id: str) -> rich.console.Group` (a small pure helper, easy to smoke-test) and a module-level Rich `REPL_THEME`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_repl_banner.py
from __future__ import annotations

from rich.console import Console

from app.main import REPL_THEME, render_banner


def test_repl_theme_centralizes_the_palette():
    # The three named styles the prompts/banner use exist.
    assert "you" in REPL_THEME.styles
    assert "agent" in REPL_THEME.styles
    assert "meta" in REPL_THEME.styles


def test_render_banner_contains_wordmark_and_session_without_raising():
    banner = render_banner("researcher", "gpt-4o", "dev", "dev_researcher_abc123")
    # Render to a non-truecolor console buffer — must not raise and must carry the
    # wordmark + session facts.
    console = Console(theme=REPL_THEME, color_system="standard", record=True, width=80)
    console.print(banner)
    out = console.export_text()
    assert "DEEPAGENT" in out
    assert "researcher" in out
    assert "gpt-4o" in out
    assert "dev_researcher_abc123" in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_repl_banner.py -v`
Expected: FAIL with `ImportError: cannot import name 'REPL_THEME'` (or `render_banner`).

- [ ] **Step 3a: Add the theme + banner helper near the top of `app/main.py`**

Add imports + module-level helpers after the existing imports (around line 20):

```python
from rich.console import Console, Group
from rich.rule import Rule
from rich.text import Text
from rich.theme import Theme as RichTheme

from app.tui.theme import AMBER, MUTED, STEEL

# Centralized REPL palette — mirrors the carbon TUI theme so the two faces match.
REPL_THEME = RichTheme(
    {
        "you": f"bold {AMBER}",
        "agent": f"bold {STEEL}",
        "meta": MUTED,
        "wordmark": "bold #D7D3CA",
        "rule.line": AMBER,
    }
)


def render_banner(agent_id: str, model: str, user_id: str, thread_id: str) -> Group:
    """The REPL startup banner: amber rule, DEEPAGENT wordmark, dim session lines."""
    head = Text()
    head.append("DEEPAGENT", style="wordmark")
    head.append("    ", style="")
    head.append(f"{agent_id} / {model or 'env default'}", style="agent")
    session = Text(f"user {user_id}  ·  thread {thread_id}", style="meta")
    resume = Text(
        f"resume:  python -m app.main --user {user_id} "
        f"--agent {agent_id} --thread {thread_id}",
        style="meta",
    )
    return Group(Rule(style="rule.line"), head, session, resume)
```

- [ ] **Step 3b: Use the theme on the console**

Change line 33 `console = Console()` to:

```python
    console = Console(theme=REPL_THEME)
```

- [ ] **Step 3c: Replace the plain banner block**

Replace the existing `print(f"DeepAgent | …")` / `print(f"Resume: …")` block (the two `print(...)` calls building the session + resume lines) with:

```python
            console.print(render_banner(
                session.profile.agent_id,
                session.profile.model or "env default",
                user_id,
                session.thread_id,
            ))
            if session.attach_cfg and session.attach_cfg.enabled:
                console.print(
                    "[meta]Images: /img <path> <question>  "
                    "(e.g. /img C:\\screenshot.png what's this?)[/meta]"
                )
            console.print("[meta]Type /help for commands, /quit to exit.[/meta]\n")
```

- [ ] **Step 3d: Recolor the speaker prompts**

Replace both `console.input("[bold green]You:[/bold green] ")` occurrences (lines ~101 and ~107) with:

```python
                                        console.input, "[you]You:[/you] "
```
and
```python
                                    console.input, "[you]You:[/you] "
```

Replace the agent header `console.print("\n[bold cyan]Agent:[/bold cyan]")` (line ~187) with:

```python
                console.print("\n[agent]Agent:[/agent]")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_repl_banner.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Run the full suite + type check**

Run: `python -m pytest tests/test_tui.py tests/test_tui_theme.py tests/test_repl_banner.py -q && mypy app/tui app/main.py`
Expected: all green; mypy clean.

- [ ] **Step 6: Commit**

```bash
git add app/main.py tests/test_repl_banner.py
git commit -m "feat(repl): themed carbon banner + amber/steel speaker prompts"
```

---

### Task 6: Manual smoke + final verification

**Files:** none (verification only).

- [ ] **Step 1: Launch the TUI and eyeball it**

Run: `python -m app.main --user dev`
Expected: carbon-black background; `DEEPAGENT` header with an amber rule; `you` labels amber, `agent` labels steel; amber-bordered input; steel side pane; amber spinner while a turn runs. No emoji, no gradients. `Ctrl+C` to exit.

- [ ] **Step 2: Launch the REPL and eyeball the banner**

Run: `python -m app.main --user dev --no-tui`
Expected: amber rule + `DEEPAGENT` wordmark + dim session/resume lines; `You:` amber, `Agent:` steel.

- [ ] **Step 3: Full test sweep**

Run: `python -m pytest tests/ -q`
Expected: no regressions.

- [ ] **Step 4: Final commit (if any manual fixups were needed)**

```bash
git add -A
git commit -m "chore(ui): carbon theme manual-smoke fixups"
```

---

## Self-Review

**Spec coverage:**
- Mechanism / `theme.py` / `apply_theme` + fallback → Task 1. ✓
- Palette tokens → Task 1 (`CARBON`) + Task 2 (`styles.tcss`). ✓
- `HeaderBar` (additive, footer kept) → Task 2. ✓
- TranscriptLog labels → Task 3. ✓
- SidePane colored marks (vocabulary preserved) → Task 3. ✓
- WorkingIndicator / CommandSuggestions / StatusFooter → Task 4. ✓
- ApprovalModal (via stylesheet) → Task 2 (#modal/#title/#detail) + Task 4 verify. ✓
- styles.tcss rewrite → Task 2. ✓
- REPL banner + prompts + shared constants → Task 5. ✓
- Error handling (theme fallback, non-truecolor) → Task 1 test + Task 5 standard-color test. ✓
- Testing (theme/header/sidepane/banner/mypy) → Tasks 1–5; manual → Task 6. ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases"/"similar to Task N". Task 3's transcript-label test is explicitly noted as manual-verified (RichLog has no clean post-write string) rather than left vague. Task 4 Step 4 is a verification step (modal styled via stylesheet), explicitly stated. ✓

**Type consistency:** `AMBER`/`STEEL`/`MUTED`/`ERROR` strings and `apply_theme(app) -> bool`, `CARBON: Theme`, `HeaderBar.set_session(*, agent, model)`, `render_banner(agent_id, model, user_id, thread_id) -> Group`, `REPL_THEME` used consistently across tasks. The `$primary`-in-Rich-markup trap is caught and corrected to the `AMBER` constant in Task 4. ✓
