# Portable, Switchable Themes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the UI theme switchable at runtime via `/theme` and portable — anyone can drop a YAML theme file in and use it.

**Architecture:** A theme becomes data: a YAML palette of eight semantic slots. `app/tui/theme.py` grows a `Palette` dataclass, a loader, a three-root discovery scan, Textual+Rich theme converters, and a module-level *active palette* pointer that widgets read at render time (so a switch recolors everything). `/theme` switches live (Textual `app.theme` / Rich `console.push_theme`) and persists the choice to `./data/ui_prefs.json`; a `--theme` flag overrides at launch.

**Tech Stack:** Python 3.12, PyYAML (`yaml`, already a dep), Textual 8.2.7 (`textual.theme.Theme`), Rich (`rich.theme.Theme`, `Console.push_theme`), pytest.

## Global Constraints

- Themes are **YAML** files with eight slots: `background`, `surface`, `panel`, `foreground`, `primary`, `secondary`, `muted`, `error`, plus `name` + `label`.
- Discovery roots in precedence order (later overrides earlier by `name`): `app/tui/themes/` (bundled) → `./themes/` (project) → `~/.deepagent/themes/` (personal).
- The chosen theme **persists** in `./data/ui_prefs.json` (`{"theme": "<name>"}`); startup precedence: `--theme` flag > persisted pref > `"carbon"`.
- Carbon is synthesized in code (`BUILTIN_CARBON`) so the app is never themeless.
- Textual themes are named `f"deepagent-{palette.name}"`; the TUI changes theme **only** via `apply_theme(app, name)` (never sets `app.theme` directly).
- No `AgentState`/graph change — presentation + a tiny prefs file only.
- **Back-compat (existing tests must stay green):** `app/tui/theme.py` keeps the constants `AMBER="#E8A33D"`, `STEEL="#6FA8C7"`, `MUTED="#6B7280"`, `ERROR="#C5524A"`, and a `CARBON` Textual `Theme` whose `.name == "deepagent-carbon"`, `.primary == AMBER`, `.secondary == STEEL`, `.background == "#0E0F13"`, `.surface == "#15171C"`, `.panel == "#1B1E25"`, `.foreground == "#D7D3CA"`. `apply_theme(stub_app)` with no name registers exactly the `CARBON` object and sets `stub_app.theme == "deepagent-carbon"`.
- `Palette` color slot values are validated present at load; a missing slot raises `ValueError`.

---

### Task 1: `Palette` dataclass, carbon built-in, YAML loader, theme converters

**Files:**
- Modify: `app/tui/theme.py`
- Create: `app/tui/themes/carbon.yaml`, `app/tui/themes/nord.yaml`, `app/tui/themes/gruvbox.yaml`
- Test: `tests/test_themes.py`

**Interfaces:**
- Produces:
  - `Palette` — frozen dataclass: `name: str`, `label: str`, `background/surface/panel/foreground/primary/secondary/muted/error: str`.
  - `BUILTIN_CARBON: Palette` (name `"carbon"`, label `"Carbon"`, the shipped hexes).
  - `load_palette(path: Path) -> Palette` — parse one YAML file; `ValueError` on a missing slot.
  - `to_textual_theme(p: Palette) -> textual.theme.Theme` — named `f"deepagent-{p.name}"`; cached per palette name (carbon → the `CARBON` object).
  - `to_rich_theme(p: Palette) -> rich.theme.Theme` — styles `you`/`agent`/`meta`/`wordmark`/`rule.line`.
  - Constants `AMBER`/`STEEL`/`MUTED`/`ERROR` and `CARBON` (back-compat) retained.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_themes.py
from __future__ import annotations

from pathlib import Path

import pytest

from app.tui.theme import (
    AMBER,
    BUILTIN_CARBON,
    CARBON,
    STEEL,
    Palette,
    load_palette,
    to_rich_theme,
    to_textual_theme,
)


def test_builtin_carbon_matches_the_shipped_palette():
    assert BUILTIN_CARBON.name == "carbon"
    assert BUILTIN_CARBON.primary == AMBER
    assert BUILTIN_CARBON.secondary == STEEL
    assert BUILTIN_CARBON.background == "#0E0F13"


def test_carbon_textual_theme_backcompat():
    # The legacy CARBON object is preserved and is what to_textual_theme returns.
    assert CARBON.name == "deepagent-carbon"
    assert CARBON.primary == AMBER
    assert to_textual_theme(BUILTIN_CARBON) is CARBON


def test_to_textual_theme_names_and_colors_a_palette():
    p = Palette(
        name="nord", label="Nord", background="#2E3440", surface="#3B4252",
        panel="#434C5E", foreground="#ECEFF4", primary="#88C0D0",
        secondary="#81A1C1", muted="#6B7280", error="#BF616A",
    )
    t = to_textual_theme(p)
    assert t.name == "deepagent-nord"
    assert t.primary == "#88C0D0"
    assert t.background == "#2E3440"


def test_to_rich_theme_has_speaker_styles():
    rt = to_rich_theme(BUILTIN_CARBON)
    assert "you" in rt.styles
    assert "agent" in rt.styles
    assert "meta" in rt.styles


def test_load_palette_reads_a_yaml(tmp_path: Path):
    f = tmp_path / "dracula.yaml"
    f.write_text(
        "name: dracula\nlabel: Dracula\nbackground: '#282A36'\n"
        "surface: '#1E1F29'\npanel: '#21222C'\nforeground: '#F8F8F2'\n"
        "primary: '#FF79C6'\nsecondary: '#8BE9FD'\nmuted: '#6272A4'\n"
        "error: '#FF5555'\n",
        encoding="utf-8",
    )
    p = load_palette(f)
    assert p.name == "dracula"
    assert p.primary == "#FF79C6"


def test_load_palette_rejects_missing_slot(tmp_path: Path):
    f = tmp_path / "bad.yaml"
    f.write_text("name: bad\nlabel: Bad\nprimary: '#fff'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_palette(f)


def test_bundled_theme_files_load():
    from app.core.paths import APP_DIR

    for name in ("carbon", "nord", "gruvbox"):
        p = load_palette(APP_DIR / "tui" / "themes" / f"{name}.yaml")
        assert p.name == name
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_themes.py -q`
Expected: FAIL — `ImportError: cannot import name 'Palette'`.

- [ ] **Step 3a: Rewrite `app/tui/theme.py` core**

Replace the module body (keeping the module docstring) with:

```python
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from loguru import logger
from rich.theme import Theme as RichTheme
from textual.theme import Theme

# Back-compat carbon literals (some tests + the carbon palette reference these).
AMBER = "#E8A33D"
STEEL = "#6FA8C7"
MUTED = "#6B7280"
ERROR = "#C5524A"

_SLOTS = (
    "background", "surface", "panel", "foreground",
    "primary", "secondary", "muted", "error",
)


@dataclass(frozen=True)
class Palette:
    """A named set of UI color slots. Roles, not literal color names, so any
    palette maps cleanly onto the same widgets."""

    name: str
    label: str
    background: str
    surface: str
    panel: str
    foreground: str
    primary: str
    secondary: str
    muted: str
    error: str


BUILTIN_CARBON = Palette(
    name="carbon", label="Carbon",
    background="#0E0F13", surface="#15171C", panel="#1B1E25",
    foreground="#D7D3CA", primary=AMBER, secondary=STEEL, muted=MUTED, error=ERROR,
)


def load_palette(path: Path) -> Palette:
    """Parse one theme YAML file into a Palette. Raises ValueError on a missing slot."""
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    missing = [s for s in _SLOTS if not data.get(s)]
    if missing:
        raise ValueError(f"theme {path.name} missing slots: {', '.join(missing)}")
    name = str(data.get("name") or path.stem)
    return Palette(
        name=name,
        label=str(data.get("label") or name.title()),
        background=data["background"], surface=data["surface"], panel=data["panel"],
        foreground=data["foreground"], primary=data["primary"],
        secondary=data["secondary"], muted=data["muted"], error=data["error"],
    )


# Per-name Textual Theme cache so a palette maps to a stable object (and carbon
# maps to the legacy CARBON instance the back-compat tests pin).
_THEME_CACHE: dict[str, Theme] = {}


def to_textual_theme(p: Palette) -> Theme:
    cached = _THEME_CACHE.get(p.name)
    if cached is not None:
        return cached
    theme = Theme(
        name=f"deepagent-{p.name}",
        primary=p.primary, secondary=p.secondary, accent=p.primary,
        warning=p.primary, error=p.error, success=p.secondary,
        foreground=p.foreground, background=p.background,
        surface=p.surface, panel=p.panel, dark=True,
        variables={"text-muted": p.muted, "border": p.secondary,
                   "border-blurred": p.muted},
    )
    _THEME_CACHE[p.name] = theme
    return theme


def to_rich_theme(p: Palette) -> RichTheme:
    return RichTheme({
        "you": f"bold {p.primary}",
        "agent": f"bold {p.secondary}",
        "meta": p.muted,
        "wordmark": f"bold {p.foreground}",
        "rule.line": p.primary,
    })


# The legacy carbon Textual Theme — seed the cache so to_textual_theme(carbon) is it.
CARBON = to_textual_theme(BUILTIN_CARBON)
```

- [ ] **Step 3b: Write the three bundled theme files**

`app/tui/themes/carbon.yaml`:
```yaml
name: carbon
label: Carbon
background: "#0E0F13"
surface: "#15171C"
panel: "#1B1E25"
foreground: "#D7D3CA"
primary: "#E8A33D"
secondary: "#6FA8C7"
muted: "#6B7280"
error: "#C5524A"
```

`app/tui/themes/nord.yaml`:
```yaml
name: nord
label: Nord
background: "#2E3440"
surface: "#3B4252"
panel: "#434C5E"
foreground: "#ECEFF4"
primary: "#88C0D0"
secondary: "#81A1C1"
muted: "#616E88"
error: "#BF616A"
```

`app/tui/themes/gruvbox.yaml`:
```yaml
name: gruvbox
label: Gruvbox
background: "#1D2021"
surface: "#282828"
panel: "#3C3836"
foreground: "#EBDBB2"
primary: "#FABD2F"
secondary: "#83A598"
muted: "#928374"
error: "#FB4934"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_themes.py -q`
Expected: PASS (7 passed) — note `apply_theme`/`active`/`discover` not yet imported by these tests.

- [ ] **Step 5: Commit**

```bash
git add app/tui/theme.py app/tui/themes/ tests/test_themes.py
git commit -m "feat(themes): Palette dataclass, YAML loader, Textual/Rich converters + 3 bundled themes"
```

---

### Task 2: Discovery scan + active-palette pointer + `apply_theme`

**Files:**
- Modify: `app/tui/theme.py`
- Test: `tests/test_themes.py` (extend)

**Interfaces:**
- Consumes: `Palette`, `load_palette`, `BUILTIN_CARBON`, `to_textual_theme` (Task 1).
- Produces:
  - `discover_palettes() -> dict[str, Palette]` — three roots, later overrides earlier; always includes carbon; skips malformed files.
  - `active() -> Palette` / `set_active(name_or_palette: str | Palette) -> Palette` — module state; `set_active("x")` resolves via discovery, `KeyError` on unknown.
  - `apply_theme(app: Any, name: str | None = None) -> bool` — register + activate the palette's Textual theme on `app`; updates active; returns False on failure.

- [ ] **Step 1: Write the failing test** (append to `tests/test_themes.py`)

```python
def test_discover_includes_bundled_and_skips_malformed(tmp_path, monkeypatch):
    import app.tui.theme as theme_mod

    # Point the project root at a temp dir with a good override + a broken file.
    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "mine.yaml").write_text(
        "name: mine\nlabel: Mine\nbackground: '#000'\nsurface: '#111'\n"
        "panel: '#222'\nforeground: '#fff'\nprimary: '#f0f'\nsecondary: '#0ff'\n"
        "muted: '#888'\nerror: '#f00'\n", encoding="utf-8")
    (tmp_path / "themes" / "broken.yaml").write_text("name: broken\n", encoding="utf-8")
    monkeypatch.setattr(theme_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(theme_mod, "HOME_THEMES", tmp_path / "nohome")

    palettes = theme_mod.discover_palettes()
    assert "carbon" in palettes            # bundled always present
    assert "nord" in palettes              # bundled
    assert "mine" in palettes              # project ./themes/
    assert "broken" not in palettes        # malformed skipped


def test_project_theme_overrides_bundled_by_name(tmp_path, monkeypatch):
    import app.tui.theme as theme_mod

    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "carbon.yaml").write_text(
        "name: carbon\nlabel: Carbon X\nbackground: '#010101'\nsurface: '#111'\n"
        "panel: '#222'\nforeground: '#fff'\nprimary: '#abcdef'\nsecondary: '#0ff'\n"
        "muted: '#888'\nerror: '#f00'\n", encoding="utf-8")
    monkeypatch.setattr(theme_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(theme_mod, "HOME_THEMES", tmp_path / "nohome")

    palettes = theme_mod.discover_palettes()
    assert palettes["carbon"].primary == "#abcdef"  # project file shadowed bundled


def test_set_active_switches_and_unknown_raises():
    import app.tui.theme as theme_mod

    theme_mod.set_active("nord")
    assert theme_mod.active().name == "nord"
    assert theme_mod.active().primary == "#88C0D0"
    with pytest.raises(KeyError):
        theme_mod.set_active("does-not-exist")
    theme_mod.set_active("carbon")  # restore default for other tests


def test_apply_theme_backcompat_registers_carbon():
    import app.tui.theme as theme_mod

    class _StubApp:
        def __init__(self):
            self.registered = None
            self.theme = "textual-dark"

        def register_theme(self, t):
            self.registered = t

    theme_mod.set_active("carbon")
    app = _StubApp()
    assert theme_mod.apply_theme(app) is True
    assert app.registered is theme_mod.CARBON
    assert app.theme == "deepagent-carbon"


def test_apply_theme_named_switches_active():
    import app.tui.theme as theme_mod

    class _StubApp:
        def __init__(self):
            self.theme = ""

        def register_theme(self, t):
            pass

    app = _StubApp()
    assert theme_mod.apply_theme(app, "gruvbox") is True
    assert app.theme == "deepagent-gruvbox"
    assert theme_mod.active().name == "gruvbox"
    theme_mod.set_active("carbon")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_themes.py -k "discover or override or set_active or apply_theme" -q`
Expected: FAIL — `AttributeError: module 'app.tui.theme' has no attribute 'discover_palettes'`.

- [ ] **Step 3: Append discovery + active + apply_theme to `app/tui/theme.py`**

```python
from app.core.paths import APP_DIR, PROJECT_ROOT  # add near the top imports

# Discovery roots (module-level so tests can monkeypatch them).
BUNDLED_THEMES = APP_DIR / "tui" / "themes"
HOME_THEMES = Path.home() / ".deepagent" / "themes"


def _scan(root: Path, out: dict[str, Palette]) -> None:
    if not root.is_dir():
        return
    for f in sorted(root.glob("*.yaml")):
        try:
            p = load_palette(f)
        except Exception as exc:  # noqa: BLE001 — one bad file must not break discovery
            logger.warning("skipping theme {}: {}", f.name, exc)
            continue
        out[p.name] = p  # later roots override earlier by name


def discover_palettes() -> dict[str, Palette]:
    """All themes by name, across the three roots (later overrides earlier).
    Carbon is always present even if no file defines it."""
    out: dict[str, Palette] = {"carbon": BUILTIN_CARBON}
    _scan(BUNDLED_THEMES, out)
    _scan(PROJECT_ROOT / "themes", out)
    _scan(HOME_THEMES, out)
    return out


_ACTIVE: Palette = BUILTIN_CARBON


def active() -> Palette:
    return _ACTIVE


def set_active(name_or_palette: "str | Palette") -> Palette:
    """Set the active palette. A str is resolved via discovery (KeyError if unknown)."""
    global _ACTIVE
    if isinstance(name_or_palette, Palette):
        _ACTIVE = name_or_palette
    else:
        _ACTIVE = discover_palettes()[name_or_palette]
    return _ACTIVE


def apply_theme(app: Any, name: str | None = None) -> bool:
    """Register + activate a palette's Textual theme on ``app`` and set it active.

    ``name`` None ⇒ use the current active palette. Wrapped: failure returns False
    and the app keeps its built-in theme."""
    try:
        p = set_active(name) if name else active()
        theme = to_textual_theme(p)
        app.register_theme(theme)
        app.theme = theme.name
        return True
    except Exception:  # noqa: BLE001 — never fail startup on a cosmetic step
        return False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_themes.py tests/test_tui_theme.py -q`
Expected: PASS — new discovery/active/apply tests pass AND the legacy `test_tui_theme.py` carbon/apply tests still pass (CARBON preserved, `apply_theme(stub)` registers it).

- [ ] **Step 5: Commit**

```bash
git add app/tui/theme.py tests/test_themes.py
git commit -m "feat(themes): three-root discovery, active-palette pointer, apply_theme(name)"
```

---

### Task 3: Theme preference persistence (`ui_prefs.py`)

**Files:**
- Create: `app/core/ui_prefs.py`
- Test: `tests/test_ui_prefs.py`

**Interfaces:**
- Produces: `load_prefs() -> dict`, `save_prefs(d: dict) -> None`, `get_theme_pref() -> str | None`, `set_theme_pref(name: str) -> None`. File: `./data/ui_prefs.json`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_ui_prefs.py
from __future__ import annotations

import app.core.ui_prefs as ui_prefs


def test_theme_pref_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    assert ui_prefs.get_theme_pref() is None       # missing file → None
    ui_prefs.set_theme_pref("nord")
    assert ui_prefs.get_theme_pref() == "nord"


def test_corrupt_prefs_file_reads_as_empty(tmp_path, monkeypatch):
    p = tmp_path / "ui_prefs.json"
    p.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", p)
    assert ui_prefs.load_prefs() == {}
    assert ui_prefs.get_theme_pref() is None
    # saving over a corrupt file still works
    ui_prefs.set_theme_pref("gruvbox")
    assert ui_prefs.get_theme_pref() == "gruvbox"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ui_prefs.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.core.ui_prefs'`.

- [ ] **Step 3: Write `app/core/ui_prefs.py`**

```python
"""Tiny persisted UI preferences (currently just the chosen theme).

A single JSON file under ./data; tolerant of a missing or corrupt file so a bad
write can never crash startup."""

from __future__ import annotations

import json
from typing import Any

from app.core.paths import DATA_DIR

PREFS_PATH = DATA_DIR / "ui_prefs.json"


def load_prefs() -> dict[str, Any]:
    try:
        return json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}


def save_prefs(d: dict[str, Any]) -> None:
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PREFS_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def get_theme_pref() -> str | None:
    v = load_prefs().get("theme")
    return v if isinstance(v, str) else None


def set_theme_pref(name: str) -> None:
    d = load_prefs()
    d["theme"] = name
    save_prefs(d)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_ui_prefs.py -q`
Expected: PASS (2 passed).

- [ ] **Step 5: Commit**

```bash
git add app/core/ui_prefs.py tests/test_ui_prefs.py
git commit -m "feat(themes): persist the chosen theme in ./data/ui_prefs.json"
```

---

### Task 4: Widgets read the active palette

**Files:**
- Modify: `app/tui/widgets.py`
- Test: `tests/test_themes.py` (extend) + existing `tests/test_tui_theme.py` stays green.

**Interfaces:**
- Consumes: `active()` (Task 2). Replaces the module-constant reads from the carbon work.

- [ ] **Step 1: Write the failing test** (append to `tests/test_themes.py`)

```python
def test_sidepane_recolors_on_theme_switch():
    import app.tui.theme as theme_mod
    from app.tui.widgets import SidePane

    theme_mod.set_active("nord")
    try:
        pane = SidePane()
        pane.update_state([{"content": "doing", "status": "in_progress"}], [])
        assert "#88C0D0" in pane.last_text   # nord primary on the in-progress row
        assert "[~] doing" in pane.last_text  # vocabulary preserved
    finally:
        theme_mod.set_active("carbon")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_themes.py -k recolors -q`
Expected: FAIL — the side pane still emits the hardcoded carbon `#E8A33D`, not nord `#88C0D0`.

- [ ] **Step 3a: Update `HeaderBar`** — replace the top-of-file import and the method

Change the import `from app.tui.theme import STEEL` to `from app.tui.theme import active`, and:

```python
    def set_session(self, *, agent: str, model: str) -> None:
        steel = active().secondary
        text = (
            f"[b]DEEPAGENT[/b]    "
            f"[{steel}]{agent}[/{steel}] [dim]/[/dim] [dim]{model}[/dim]"
        )
        self.last_text = text
        self.update(text)
```

- [ ] **Step 3b: Update `TranscriptLog` labels**

```python
    def add_user(self, text: str) -> None:
        from app.tui.theme import active

        self.write("")
        amber = active().primary
        self.write(f"[b][{amber}]you[/{amber}][/b]")
        self.write(f"  {text}")

    def add_agent(self, text: str) -> None:
        from app.tui.theme import active

        self._stream_buffer = ""
        self.write("")
        steel = active().secondary
        self.write(f"[b][{steel}]agent[/{steel}][/b]")
        self.write(Markdown(text))
```

- [ ] **Step 3c: Update `SidePane.update_state`** — read the active palette

```python
    def update_state(self, todos: list, active_tools: list[str]) -> None:
        from app.tui.theme import active

        p = active()
        style = {
            "in_progress": ("~", p.primary),
            "done": ("✓", p.secondary),
            "cancelled": ("-", p.muted),
        }
        lines: list[str] = [f"[b][{p.secondary}]Todos[/{p.secondary}][/b]"]
        if todos:
            for t in todos:
                status = t.get("status") if isinstance(t, dict) else None
                mark, color = style.get(status or "", (" ", None))
                content = t.get("content", "") if isinstance(t, dict) else str(t)
                row = f"[{mark}] {content}"
                lines.append(f"  {row}" if color is None else f"  [{color}]{row}[/{color}]")
        else:
            lines.append("  [dim](none)[/dim]")
        lines += ["", f"[b][{p.secondary}]Active tools[/{p.secondary}][/b]"]
        if active_tools:
            lines += [f"  [dim]-[/dim] {n}" for n in active_tools]
        else:
            lines.append("  [dim](none)[/dim]")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)
```

- [ ] **Step 3d: Update `WorkingIndicator._tick`**

```python
    def _tick(self) -> None:
        from app.tui.theme import active

        self._i = (self._i + 1) % len(self.FRAMES)
        amber = active().primary
        self.update(f"[{amber}]{self.FRAMES[self._i]}[/{amber}] [dim]{self._label}[/dim]")
```

- [ ] **Step 3e: Update `CommandSuggestions._paint`**

Replace the `from app.tui.theme import AMBER, STEEL` line and the highlight/rows lines:

```python
        from app.tui.theme import active

        p = active()
        ...
            if n == self.selected:
                lines.append(f"[reverse {p.primary}]› {disp}[/reverse {p.primary}]")
            else:
                lines.append(f"[{p.secondary}]  {disp}[/{p.secondary}]")
```

- [ ] **Step 3f: Update `StatusFooter.update_usage`**

```python
    def update_usage(self, values: dict) -> None:
        from app.tui.theme import active

        usage = self._read_usage(values)
        if usage is None:
            self._set(self._session_line)
            return
        amber = active().primary
        self._set(f"{self._session_line}  [dim]|[/dim]  [{amber}]tokens: {usage}[/{amber}]")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_themes.py tests/test_tui.py tests/test_tui_theme.py -q`
Expected: PASS. The carbon-default tests in `test_tui_theme.py` still pass because the active palette defaults to carbon (`active().primary == AMBER`).

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py tests/test_themes.py
git commit -m "feat(themes): widgets read the active palette so a switch recolors live"
```

---

### Task 5: TUI `/theme` command + apply selected theme on mount

**Files:**
- Modify: `app/tui/app.py`
- Test: `tests/test_tui_theme.py` (extend)

**Interfaces:**
- Consumes: `apply_theme`, `discover_palettes`, `active` (theme); `get_theme_pref`, `set_theme_pref` (ui_prefs).
- Produces: `DeepAgentTUI(runner, graph_loop=None, initial_theme: str | None = None)`; `/theme` in `_handle_command`; arg-provider `"theme"`.

- [ ] **Step 1: Write the failing test** (append to `tests/test_tui_theme.py`)

```python
async def test_tui_theme_command_switches_and_persists(monkeypatch):
    import app.core.ui_prefs as ui_prefs
    import app.tui.theme as theme_mod
    from app.tui.app import DeepAgentTUI
    from tests.test_tui import _FakeRunner

    saved: dict = {}
    monkeypatch.setattr(ui_prefs, "set_theme_pref", lambda n: saved.update(theme=n))

    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/theme nord")
        assert handled is True
        await pilot.pause()
        assert app.theme == "deepagent-nord"
        assert theme_mod.active().name == "nord"
        assert saved.get("theme") == "nord"
        # unknown theme: lists, no switch
        await app._handle_command("/theme bogus")
        assert app.theme == "deepagent-nord"
    theme_mod.set_active("carbon")


async def test_tui_initial_theme_applied_on_mount():
    from app.tui.app import DeepAgentTUI
    from tests.test_tui import _FakeRunner
    import app.tui.theme as theme_mod

    app = DeepAgentTUI(_FakeRunner(), initial_theme="gruvbox")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "deepagent-gruvbox"
    theme_mod.set_active("carbon")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tui_theme.py -k "theme_command or initial_theme" -q`
Expected: FAIL — `__init__` has no `initial_theme`; `/theme` falls into the "Unknown command" branch.

- [ ] **Step 3a: Add `initial_theme` to `DeepAgentTUI.__init__`**

In `app/tui/app.py`, change the signature + store it:

```python
    def __init__(self, runner: TurnRunner, graph_loop: Any = None,
                 initial_theme: str | None = None) -> None:
        super().__init__()
        self.runner = runner
        self._initial_theme = initial_theme
        self._busy = False
        ...
```

- [ ] **Step 3b: Apply the initial theme in `on_mount`**

```python
    def on_mount(self) -> None:
        self._ui_loop = asyncio.get_event_loop()
        apply_theme(self, self._initial_theme)  # named ⇒ that palette; None ⇒ active (carbon)
        self._refresh_footer()
        self.query_one(SidePane).update_state([], [])
        self.query_one(Input).focus()
```

- [ ] **Step 3c: Add the `theme` arg-provider** in `compose`

```python
        arg_providers = {
            "agent": lambda: self._agent_ids,
            "model": self._model_ids,
            "theme": lambda: sorted(self._theme_names()),
        }
```

and a helper method:

```python
    @staticmethod
    def _theme_names() -> list[str]:
        from app.tui.theme import discover_palettes

        try:
            return list(discover_palettes().keys())
        except Exception:  # noqa: BLE001
            return ["carbon"]
```

- [ ] **Step 3d: Handle `/theme` in `_handle_command`**

Insert before the final "unknown command" return:

```python
        if name == "theme":
            from app.core.ui_prefs import set_theme_pref
            from app.tui.theme import apply_theme as _apply, discover_palettes

            palettes = discover_palettes()
            if not arg:
                log.write("[bold]Themes:[/bold]")
                for n, p in sorted(palettes.items()):
                    mark = "→" if self.runner and n == _current_theme_name(self) else " "
                    log.write(f"  {mark} [cyan]{n}[/cyan] — {p.label}")
                return True
            if arg not in palettes:
                log.write(f"[yellow]Unknown theme: {arg}. Type /theme to list.[/yellow]")
                return True
            if _apply(self, arg):
                self._refresh_footer()
                self.query_one(SidePane).update_state([], [])
                set_theme_pref(arg)
                log.write(f"[green]theme → {arg}[/green]")
            else:
                log.write(f"[red]could not apply theme {arg}[/red]")
            return True
```

and a tiny module-level helper at the bottom of `app/tui/app.py`:

```python
def _current_theme_name(app: DeepAgentTUI) -> str:
    from app.tui.theme import active

    return active().name
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_tui_theme.py tests/test_tui.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/tui/app.py tests/test_tui_theme.py
git commit -m "feat(themes): TUI /theme command, suggestions, apply selected theme on mount"
```

---

### Task 6: REPL `/theme` command + `--theme` flag + REPL theme from active palette

**Files:**
- Modify: `app/commands/builtins.py`, `app/main.py`
- Test: `tests/test_repl_banner.py` (extend) + a command test

**Interfaces:**
- Consumes: `to_rich_theme`, `active`, `set_active`, `discover_palettes` (theme); `get_theme_pref`, `set_theme_pref` (ui_prefs).
- Produces: `Command("theme", …, _theme)`; `chat(..., theme: str | None = None)`; `--theme` flag.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_theme_command.py
from __future__ import annotations

from rich.console import Console

import app.tui.theme as theme_mod
from app.commands.registry import CommandRegistry
from app.commands.builtins import register_builtins


def test_theme_command_registered():
    reg = CommandRegistry()
    register_builtins(reg)
    names = {c.name for c in reg.all()}
    assert "theme" in names


def test_theme_command_switches_active(monkeypatch):
    import app.core.ui_prefs as ui_prefs
    monkeypatch.setattr(ui_prefs, "set_theme_pref", lambda n: None)

    reg = CommandRegistry()
    register_builtins(reg)
    console = Console(record=True)

    class _Sess:  # minimal stand-in for ChatSession
        pass

    res = reg.dispatch("/theme nord", _Sess(), console)
    assert res.handled is True
    assert theme_mod.active().name == "nord"
    theme_mod.set_active("carbon")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_theme_command.py -q`
Expected: FAIL — `theme` not registered.

- [ ] **Step 3a: Add `_theme` to `app/commands/builtins.py`**

```python
def _theme(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/theme [name]: switch the UI theme live (and persist the choice)."""
    from app.core.ui_prefs import set_theme_pref
    from app.tui.theme import active, discover_palettes, set_active, to_rich_theme

    palettes = discover_palettes()
    if not arg:
        console.print("[bold]Themes:[/bold]")
        for n, p in sorted(palettes.items()):
            mark = "→" if n == active().name else " "
            console.print(f"  {mark} [cyan]{n}[/cyan] — {p.label}")
        return CommandResult()
    name = arg.strip()
    if name not in palettes:
        console.print(f"[yellow]Unknown theme: {name}. Type /theme to list.[/yellow]")
        return CommandResult()
    set_active(name)
    console.push_theme(to_rich_theme(active()))
    set_theme_pref(name)
    console.print(f"[green]theme → {name}[/green]")
    return CommandResult()
```

and register it (with the others):

```python
    registry.register(
        Command("theme", "Switch the UI theme (live + persisted).", _theme,
                usage="/theme [name]")
    )
```

- [ ] **Step 3b: `--theme` flag + initial resolution in `app/main.py`**

Add the argparse flag (next to `--no-tui`):

```python
    parser.add_argument(
        "--theme", default=None,
        help="UI theme name (overrides the saved preference for this launch).",
    )
```

Add a resolver helper near `render_banner`:

```python
def _resolve_initial_theme(flag: str | None) -> str:
    """flag > saved pref > 'carbon'."""
    from app.core.ui_prefs import get_theme_pref
    return flag or get_theme_pref() or "carbon"
```

In `chat()`, set the active palette before building the console:

```python
    from app.tui.theme import set_active, to_rich_theme
    try:
        set_active(_resolve_initial_theme(theme))
    except Exception:  # noqa: BLE001 — unknown saved/flagged theme → carbon
        set_active("carbon")
    _make_console_encoding_safe()
    console = Console(theme=to_rich_theme(__import__("app.tui.theme", fromlist=["active"]).active()))
```

> Cleaner: add `from app.tui.theme import active` at the top of `chat` imports and use
> `Console(theme=to_rich_theme(active()))`.

Change `chat()`'s signature to accept the theme:

```python
async def chat(
    user_id: str,
    thread_id: str | None = None,
    agent: str | None = None,
    attach: list[str] | None = None,
    voice: bool = False,
    theme: str | None = None,
) -> None:
```

Thread it from `main()`:

```python
        asyncio.run(
            chat(
                user_id=args.user,
                thread_id=args.thread,
                agent=args.agent,
                attach=args.attach,
                voice=args.voice,
                theme=args.theme,
            )
```

- [ ] **Step 3c: Pass the initial theme into the TUI launcher**

In `_launch_tui(args)`, resolve + pass it:

```python
    app = DeepAgentTUI(
        runner, graph_loop=graph_loop,
        initial_theme=_resolve_initial_theme(getattr(args, "theme", None)),
    )
```

- [ ] **Step 3d: Make `REPL_THEME` / `render_banner` palette-aware**

`REPL_THEME` is now only the *fallback* (module import time = carbon). The live console is themed from `active()` in `chat()`. Update `render_banner` to read the active foreground/accents — but it uses Rich *style names* (`wordmark`, `agent`, `meta`) resolved by the console's theme, so it already follows whatever theme the console carries. **No change needed** to `render_banner`; leave `REPL_THEME` as the carbon fallback for the banner smoke test.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_theme_command.py tests/test_repl_banner.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/commands/builtins.py app/main.py tests/test_theme_command.py
git commit -m "feat(themes): REPL /theme command, --theme flag, console themed from active palette"
```

---

### Task 7: Verification — full sweep, mypy, manual smoke

**Files:** none (verification only).

- [ ] **Step 1: Full test sweep**

Run: `python -m pytest tests/ -q`
Expected: only the pre-existing unrelated failure `tests/test_nodes.py::test_agent_node_no_custom_prompt_uses_base_system` (confirmed on master); everything else green.

- [ ] **Step 2: Type check**

Run: `python -m mypy app/tui app/main.py app/core/ui_prefs.py app/commands/builtins.py`
Expected: clean.

- [ ] **Step 3: TUI smoke — headless screenshot in two themes**

Render the TUI under nord and gruvbox via a short script (reuse `tests/test_tui` fake runner), saving `tui_nord.svg` / `tui_gruvbox.svg`; eyeball that the palettes differ and labels recolor. Delete the SVGs after.

- [ ] **Step 4: Manual switch + persistence**

Run: `python -m app.main --user dev` → `/theme nord` (UI recolors) → `/quit`; relaunch `python -m app.main --user dev` and confirm it starts in nord (persisted). Then `python -m app.main --user dev --theme gruvbox --no-tui` and confirm the REPL banner is gruvbox.

- [ ] **Step 5: Final commit (if smoke fixups were needed)**

```bash
git add -A
git commit -m "chore(themes): smoke fixups"
```

---

## Self-Review

**Spec coverage:**
- YAML theme model + slots → Task 1 (`Palette`, `load_palette`, bundled files). ✓
- Carbon as data + 2 examples → Task 1 (`carbon/nord/gruvbox.yaml`). ✓
- Three-root discovery + precedence + skip malformed → Task 2 (`discover_palettes`). ✓
- Converters (Textual + Rich) → Task 1. ✓
- Active-palette pointer → Task 2 (`active`/`set_active`). ✓
- `apply_theme(app, name)` + `deepagent-` naming + back-compat → Task 2. ✓
- Persistence (`ui_prefs.json`) → Task 3. ✓
- Widgets read active palette → Task 4. ✓
- TUI `/theme` + on-mount apply + suggestion provider → Task 5. ✓
- REPL `/theme` + `--theme` flag + console from active → Task 6. ✓
- Error handling (unknown theme lists; malformed skipped; corrupt prefs; carbon fallback) → Tasks 2/3/5/6 tests. ✓
- Testing + mypy + manual smoke → Tasks 1–7. ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases". Task 6 Step 3d is an explicit "no change needed, here's why" verification, not a placeholder. The `__import__` line in 6.3b is flagged with a cleaner alternative right beneath it — implementer uses the `from app.tui.theme import active` form. ✓

**Type consistency:** `Palette` slots, `load_palette(path)->Palette`, `discover_palettes()->dict[str,Palette]`, `active()->Palette`, `set_active(str|Palette)->Palette`, `apply_theme(app, name=None)->bool`, `to_rich_theme(p)->RichTheme`, `to_textual_theme(p)->Theme` (named `deepagent-<name>`), `get_theme_pref()->str|None`, `set_theme_pref(name)`, `DeepAgentTUI(runner, graph_loop, initial_theme)` — all consistent across tasks. The carbon back-compat (`CARBON`, `AMBER`/`STEEL`) is preserved in Task 1 and asserted in Task 2's `test_apply_theme_backcompat_registers_carbon`. ✓
