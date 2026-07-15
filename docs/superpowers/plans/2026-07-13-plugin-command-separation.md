# Plugin-Command Separation (`#`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Split core commands (`/`) from plugin commands (`#`) into two palettes, group the plugin sheet by plugin, and smooth the plugin-macro flow (single-Enter labeled run).

**Architecture:** Tag each `Command` with a `source` (`"builtin"` | `"plugin"`). The one central `CommandRegistry.dispatch` enforces trigger↔source (`/`→builtin, `#`→plugin; cross → redirect hint). The TUI `CommandSuggestions` widget renders a `/` core palette and a grouped `#` plugin palette from the same tagged list, and the TUI dispatch routes `#` lines, runs plugin macros with a clean `▶ plugin · …` label, and fixes the two-Enter quirk. No graph / `AgentState` change; the REPL gets `#` parity for free through the shared `dispatch`.

**Tech Stack:** Python 3.12, `dataclasses`, Textual (TUI), pytest (async tests run via the repo's conftest `asyncio.run` hook).

## Global Constraints

- Package layout: engine in `packages/ziro-core` (import `ziro`), frontends in `app/`. All files touched here live under `app/` — import `app.commands.*` and `app.tui.*`.
- Exact-match-or-text is preserved: an unknown `/…` or `#…` token (or a message that merely starts with `#`, e.g. `#1 priority`) falls through as plain text to the agent — never an error-that-blocks for `#`.
- Redirect hint copy is fixed (tests assert substrings):
  - `/name` that is a plugin command → `/{name} is a plugin command — use #{name}.`
  - `#name` that is a core command → `#{name} is a core command — use /{name}.`
- Plugin command names are always `<plugin>:<cmd>` (namespaced, contain a `:`); core command names never contain `:`.
- `mypy .` must stay clean. Follow existing file patterns; no unrelated refactors.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `app/commands/registry.py` | `Command` model, filtered views, `group_plugin_commands`, `dispatch` trigger/source rule | Modify |
| `app/commands/prompt_macros.py` | Stamp `source="plugin"` on macro commands | Modify |
| `app/commands/builtins.py` | `_help` lists core only + plugin-sheet hint | Modify |
| `app/tui/screens/info_modals.py` | `HelpModal` shows core only + hint line | Modify |
| `app/tui/widgets.py` | `CommandSuggestions`: `/` core palette, `#` grouped plugin palette | Modify |
| `app/tui/app.py` | `#` dispatch, single-Enter fix, labeled plugin run | Modify |
| `tests/test_commands.py` | Registry split + dispatch tests | Modify |
| `tests/test_prompt_macros.py` | `source="plugin"` test | Modify |
| `tests/test_tui.py` | Palette split, `#` run, single-Enter, redirect | Modify |

---

## Task 1: Registry — `source` field, filtered views, `group_plugin_commands`, trigger↔source dispatch

**Files:**
- Modify: `app/commands/registry.py`
- Test: `tests/test_commands.py`

**Interfaces:**
- Produces:
  - `Command.source: str = "builtin"` (dataclass field).
  - `CommandRegistry.core_commands() -> list[Command]` (de-duped, `source == "builtin"`, sorted by name).
  - `CommandRegistry.plugin_commands() -> list[Command]` (de-duped, `source == "plugin"`, sorted by name).
  - `group_plugin_commands(commands: Iterable[Command]) -> list[tuple[str, list[Command]]]` — group by the segment before the first `:`, plugin ids sorted, order stable within a plugin.
  - `CommandRegistry.dispatch` accepts a leading `/` **or** `#` and enforces trigger↔source (redirect hint on the cross case).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_commands.py` (after `test_command_category_default`):

```python
def test_command_source_default_is_builtin():
    from app.commands.registry import Command

    cmd = Command("x", "h", lambda s, a, c: None)  # type: ignore[arg-type]
    assert cmd.source == "builtin"


def test_core_and_plugin_views_partition_by_source():
    from app.commands.registry import Command, CommandRegistry

    r = CommandRegistry()
    r.register(Command("help", "h", _noop, source="builtin"))
    r.register(Command("mp:greet", "h", _noop, source="plugin"))
    r.register(Command("mp:bye", "h", _noop, source="plugin"))
    assert [c.name for c in r.core_commands()] == ["help"]
    assert [c.name for c in r.plugin_commands()] == ["mp:bye", "mp:greet"]


def test_group_plugin_commands_groups_by_plugin_id():
    from app.commands.registry import Command, group_plugin_commands

    def _pc(name: str) -> Command:
        return Command(name, f"help {name}", _noop, source="plugin")

    cmds = [_pc("ralph-loop:ralph-loop"), _pc("caveman:cs-caveman"),
            _pc("ralph-loop:cancel-ralph")]
    grouped = group_plugin_commands(cmds)
    assert [pid for pid, _ in grouped] == ["caveman", "ralph-loop"]  # ids sorted
    by = dict(grouped)
    # order stable within a plugin (registration order preserved)
    assert [c.name for c in by["ralph-loop"]] == [
        "ralph-loop:ralph-loop", "ralph-loop:cancel-ralph"]


def test_dispatch_runs_plugin_command_under_hash():
    from app.commands.registry import Command, CommandRegistry

    fired: dict[str, str] = {}

    def handler(session, arg, console):
        fired["arg"] = arg
        return CommandResult()

    r = CommandRegistry()
    r.register(Command("mp:greet", "h", handler, source="plugin"))
    res = r.dispatch("#mp:greet there", None, FakeConsole())  # type: ignore[arg-type]
    assert res.handled is True
    assert fired["arg"] == "there"


def test_dispatch_redirects_slash_plugin_to_hash():
    from app.commands.registry import Command, CommandRegistry

    r = CommandRegistry()
    r.register(Command("mp:greet", "h", _noop, source="plugin"))
    con = FakeConsole()
    res = r.dispatch("/mp:greet", None, con)  # type: ignore[arg-type]
    assert res.handled is True
    assert "use #mp:greet" in con.text


def test_dispatch_redirects_hash_core_to_slash():
    r = CommandRegistry()
    register_builtins(r)
    con = FakeConsole()
    res = r.dispatch("#help", None, con)  # type: ignore[arg-type]
    assert res.handled is True
    assert "use /help" in con.text


def test_dispatch_unknown_hash_falls_through_as_text():
    r = CommandRegistry()
    register_builtins(r)
    res = r.dispatch("#1 priority is speed", None, FakeConsole())  # type: ignore[arg-type]
    assert res.handled is False  # plain text → goes to the agent
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_commands.py -k "source or plugin_command or group_plugin or redirect or unknown_hash" -v`
Expected: FAIL — `Command` has no `source`, `core_commands`/`plugin_commands`/`group_plugin_commands` undefined, `dispatch` rejects `#`.

- [ ] **Step 3: Add the `source` field and filtered views**

In `app/commands/registry.py`, add the field to `Command` (after `category`):

```python
@dataclass
class Command:
    name: str
    help: str
    handler: CommandHandler
    usage: str = ""
    aliases: tuple[str, ...] = ()
    interactive_only: bool = False
    category: str = "general"
    source: str = "builtin"   # "builtin" (core, via /) | "plugin" (macro, via #)
```

Add two views on `CommandRegistry` (next to `all`):

```python
    def core_commands(self) -> list[Command]:
        """De-duped builtin commands (source == "builtin"), sorted by name —
        the set the `/` palette and `/help` render."""
        return [c for c in self.all() if c.source == "builtin"]

    def plugin_commands(self) -> list[Command]:
        """De-duped plugin commands (source == "plugin"), sorted by name —
        the set the `#` palette renders."""
        return [c for c in self.all() if c.source == "plugin"]
```

- [ ] **Step 4: Add `group_plugin_commands`**

In `app/commands/registry.py`, add below `group_commands_by_category`:

```python
def group_plugin_commands(
    commands: "Iterable[Command]",
) -> list[tuple[str, list[Command]]]:
    """Group plugin commands under their owning plugin id — the segment before
    the first ':' in the command name (``ralph-loop`` from
    ``ralph-loop:cancel-ralph``). Plugin ids are sorted; commands keep their
    given order within a plugin. The ONE grouping the `#` plugin sheet renders
    (mirrors ``group_commands_by_category``)."""
    by_plugin: dict[str, list[Command]] = {}
    for cmd in commands:
        pid = cmd.name.split(":", 1)[0]
        by_plugin.setdefault(pid, []).append(cmd)
    return [(pid, by_plugin[pid]) for pid in sorted(by_plugin)]
```

- [ ] **Step 5: Rewrite `dispatch` for `/` + `#` with trigger↔source enforcement**

Replace the body of `CommandRegistry.dispatch`:

```python
    def dispatch(
        self, line: str, session: "ChatSession", console: "Console"
    ) -> CommandResult:
        """Parse ``/name args`` (core) or ``#name args`` (plugin) and run it.

        - A line not starting with '/' or '#' => handled=False (plain text).
        - '/' runs only builtin commands; '#' runs only plugin commands. The
          cross case (e.g. ``/mp:greet`` or ``#help``) prints a one-line
          redirect hint instead of running — handled=True, no fall-through.
        - An unknown token under either trigger => handled=False (exact-match-
          or-text: a message that merely starts with '#' or '/' is preserved).
        """
        if not line or line[0] not in ("/", "#"):
            return CommandResult(handled=False)
        trigger = line[0]
        name, _, arg = line[1:].partition(" ")
        key = name.strip().lower()
        cmd = self.get(key)
        if cmd is None:
            if trigger == "/":
                hint = RETIRED_COMMANDS.get(key)
                if hint is not None:
                    console.print(f"[dim]/{key} was {hint}.[/dim]")
                    return CommandResult(handled=True)
            return CommandResult(handled=False)
        if trigger == "/" and cmd.source == "plugin":
            console.print(f"[dim]/{key} is a plugin command — use #{key}.[/dim]")
            return CommandResult(handled=True)
        if trigger == "#" and cmd.source == "builtin":
            console.print(f"[dim]#{key} is a core command — use /{key}.[/dim]")
            return CommandResult(handled=True)
        return cmd.handler(session, arg.strip(), console)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_commands.py -v`
Expected: PASS (all, including the pre-existing `test_retired_commands_hint_and_consume`, `test_unknown_command_still_falls_through`, `test_dispatch_*`).

- [ ] **Step 7: Commit**

```bash
git add app/commands/registry.py tests/test_commands.py
git commit -m "feat(commands): tag command source + # trigger dispatch with redirect"
```

---

## Task 2: prompt_macros — stamp `source="plugin"`

**Files:**
- Modify: `app/commands/prompt_macros.py:81-100` (`make_prompt_command`)
- Test: `tests/test_prompt_macros.py`

**Interfaces:**
- Consumes: `Command.source` (Task 1).
- Produces: every command from `make_prompt_command` / `register_plugin_prompt_commands` carries `source="plugin"`.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_prompt_macros.py` (after `test_make_prompt_command_metadata`):

```python
def test_make_prompt_command_tagged_as_plugin_source():
    cmd = make_prompt_command("mp:greet", "t", "d")
    assert cmd.source == "plugin"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_prompt_macros.py::test_make_prompt_command_tagged_as_plugin_source -v`
Expected: FAIL — `source` defaults to `"builtin"`.

- [ ] **Step 3: Set `source="plugin"` in the builder**

In `app/commands/prompt_macros.py`, in `make_prompt_command`, add `source="plugin"` to the returned `Command`:

```python
    return Command(
        name=name,
        help=help_text,
        handler=_handler,
        usage=f"/{name} [args]",
        category="tools",
        source="plugin",
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_prompt_macros.py -v`
Expected: PASS (all, including the existing registry-wiring tests).

- [ ] **Step 5: Commit**

```bash
git add app/commands/prompt_macros.py tests/test_prompt_macros.py
git commit -m "feat(commands): tag plugin prompt-macros with source=plugin"
```

---

## Task 3: `/help` lists core commands only + a plugin-sheet hint

**Files:**
- Modify: `app/commands/builtins.py:26-40` (`_help`)
- Modify: `app/tui/screens/info_modals.py:45-70` (`HelpModal`)
- Modify: `app/tui/app.py:1865` (`_show_help` passes core commands)
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: `CommandRegistry.core_commands()`, `plugin_commands()` (Task 1).
- Produces: `/help` (REPL + TUI) shows only core commands and a hint line pointing at `#`.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_commands.py` (near `test_help_lists_all_commands_no_llm`):

```python
def test_help_lists_core_only_and_hints_plugin_sheet():
    from app.commands.registry import Command

    s = make_session()
    s.commands.register(Command("mp:greet", "greet macro", _noop, source="plugin"))
    con = FakeConsole()
    s.commands.get("help").handler(s, "", con)
    # core commands present; plugin macro absent from /help
    assert "/help" in con.text
    assert "mp:greet" not in con.text
    # a hint points users at the # plugin sheet
    assert "#" in con.text
    assert "plugin" in con.text.lower()
```

Note: the pre-existing `test_help_lists_all_commands_no_llm` iterates `s.commands.all()` — since `make_session` registers only builtins, `all()` == core there, so it still passes unchanged.

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_commands.py::test_help_lists_core_only_and_hints_plugin_sheet -v`
Expected: FAIL — `_help` renders `registry.all()`, so `mp:greet` appears and no hint is printed.

- [ ] **Step 3: Update `_help` (REPL)**

In `app/commands/builtins.py`, replace the body of `_help`:

```python
def _help(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/help: list CORE commands grouped under HELP_CATEGORIES sections, then a
    one-line hint pointing at the `#` plugin sheet. The grouping is the shared
    ``group_commands_by_category`` (also consumed by the TUI HelpModal)."""
    from app.commands.registry import group_commands_by_category

    registry = session.commands
    cmds = registry.core_commands() if registry is not None else []
    for cat, cat_cmds in group_commands_by_category(cmds):
        console.print(f"[bold]{cat.capitalize()}[/bold]")
        for cmd in cat_cmds:
            usage = cmd.usage or f"/{cmd.name}"
            alias = f" ({', '.join(cmd.aliases)})" if cmd.aliases else ""
            console.print(f"  [cyan]{usage:<22}[/cyan] {cmd.help}[dim]{alias}[/dim]")
    n_plugin = len(registry.plugin_commands()) if registry is not None else 0
    if n_plugin:
        console.print(
            f"[dim]Plugin commands: press # to browse ({n_plugin} available).[/dim]"
        )
    else:
        console.print(
            "[dim]Plugin commands: none (enable one with /plugins).[/dim]"
        )
    return CommandResult()
```

- [ ] **Step 4: Update `HelpModal` (TUI) to take core commands + show the hint**

In `app/tui/app.py`, change `_show_help` (line ~1865) to pass core commands:

```python
        self.push_screen(
            HelpModal(
                self.commands.core_commands() if self.commands else [],
                n_plugin=len(self.commands.plugin_commands()) if self.commands else 0,
            )
        )
```

In `app/tui/screens/info_modals.py`, update `HelpModal.__init__` and add the hint line in `compose`:

```python
    def __init__(self, commands: "list[Command]", n_plugin: int = 0) -> None:
        super().__init__()
        self._commands = commands
        self._n_plugin = n_plugin
```

In `compose`, add the hint `Static` right after the `VerticalScroll` help list (before the `modal-hint` line):

```python
            hint = (
                f"Plugin commands: press # to browse ({self._n_plugin} available)."
                if self._n_plugin
                else "Plugin commands: none (enable one with /plugins)."
            )
            yield Static(hint, classes="help-category")
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_commands.py -k help -v`
Expected: PASS (`test_help_lists_core_only_and_hints_plugin_sheet` and `test_help_lists_all_commands_no_llm`).

- [ ] **Step 6: Sanity-check the TUI help modal still mounts**

Run: `python -m pytest tests/test_tui.py -k help -v`
Expected: PASS (no help-modal test asserts plugin rows; if none exists, this is a no-op selection — proceed).

- [ ] **Step 7: Commit**

```bash
git add app/commands/builtins.py app/tui/screens/info_modals.py app/tui/app.py tests/test_commands.py
git commit -m "feat(commands): /help lists core commands only + # plugin-sheet hint"
```

---

## Task 4: `CommandSuggestions` — `/` core palette, `#` grouped plugin palette

**Files:**
- Modify: `app/tui/widgets.py:413-538` (`CommandSuggestions`)
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `Command.source`, `group_plugin_commands` (Task 1).
- Produces: `update_for("/…")` suggests only builtin commands; `update_for("#…")` suggests only plugin commands, grouped under plugin-id headers in the painted text; `selected_insert` for a plugin row is `#<plugin>:<cmd> `.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_tui.py` (after `test_slash_suggestions_show_and_tab_completes`):

```python
async def test_hash_palette_shows_plugin_commands_grouped():
    from app.commands.registry import Command

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from app.tui.widgets import CommandSuggestions

        assert app.commands is not None
        app.commands.register(
            Command("ralph-loop:cancel-ralph", "Cancel active Ralph Loop",
                    lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        app.commands.register(
            Command("ralph-loop:ralph-loop", "Start Ralph Loop",
                    lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())

        # '#' → plugin commands only, as #-prefixed inserts
        sug.update_for("#")
        assert sug.display is True
        assert "#ralph-loop:cancel-ralph " in sug.matches
        assert "#ralph-loop:ralph-loop " in sug.matches
        # a dim plugin-id header is painted
        assert "ralph-loop" in sug.last_text
        # NO core command leaks into the # palette
        assert not any(m.startswith("#help") for m in sug.matches)


async def test_slash_palette_excludes_plugin_commands():
    from app.commands.registry import Command

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from app.tui.widgets import CommandSuggestions

        assert app.commands is not None
        app.commands.register(
            Command("mp:greet", "greet", lambda s, a, c: None, source="plugin"))  # type: ignore[arg-type]
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())

        sug.update_for("/")
        names = {m.strip().lstrip("/") for m in sug.matches}
        assert "help" in names            # core still present
        assert "mp:greet" not in names    # plugin excluded from /
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_tui.py -k "hash_palette or slash_palette_excludes" -v`
Expected: FAIL — `update_for("#")` returns nothing (only `/` handled), and `/` includes plugin commands.

- [ ] **Step 3: Add the grouped flag to `__init__`**

In `app/tui/widgets.py`, in `CommandSuggestions.__init__`, add after `self._win_start`:

```python
        # True while the '#' (plugin) palette is showing — drives grouped
        # rendering (plugin-id headers) in ``_paint``.
        self._grouped: bool = False
```

- [ ] **Step 4: Branch `_compute` on the trigger char**

In `app/tui/widgets.py`, replace `CommandSuggestions._compute`:

```python
    def _compute(self, value: str) -> list[tuple[str, str]]:
        if not value or value[0] not in ("/", "#"):
            self._grouped = False
            return []
        if value[0] == "#":
            self._grouped = True
            return self._compute_plugin(value[1:])
        self._grouped = False
        body = value[1:]
        if " " not in body:
            # command-name mode — CORE commands only ('/' never lists plugins).
            prefix = body.lower()
            out: list[tuple[str, str]] = []
            for cmd in self._commands:
                if cmd.source != "builtin":
                    continue
                if cmd.name.startswith(prefix):
                    usage = cmd.usage or f"/{cmd.name}"
                    out.append((f"{usage:<18} {cmd.help}", f"/{cmd.name} "))
            return out
        # argument mode: /<cmd> <prefix…> — unchanged (plugin commands have no
        # arg providers, so this stays core-only in practice).
        cmd_name, _, rest = body.partition(" ")
        provider = self._arg_providers.get(cmd_name.lower())
        if provider is None:
            return []
        needle = rest.strip().lower()
        results: list[tuple[str, str]] = []
        for item in provider():
            display, val = item if isinstance(item, tuple) else (item, item)
            if needle in display.lower() or needle in val.lower():
                results.append((display, f"/{cmd_name} {val}"))
        return results

    def _compute_plugin(self, body: str) -> list[tuple[str, str]]:
        """The '#' plugin palette: plugin commands only, ordered by plugin id
        then name so ``_paint`` can inject group headers. A row's display is the
        command part (after ':'); its insert is ``#<plugin>:<cmd> ``. Filter
        matches the plugin id OR the command part by prefix."""
        from app.commands.registry import group_plugin_commands

        prefix = body.strip().lower()
        plugins = [c for c in self._commands if c.source == "plugin"]

        def _match(cmd: "Command") -> bool:
            if not prefix:
                return True
            short = cmd.name.split(":", 1)[1] if ":" in cmd.name else cmd.name
            return cmd.name.lower().startswith(prefix) or short.lower().startswith(prefix)

        matched = sorted((c for c in plugins if _match(c)), key=lambda c: c.name)
        items: list[tuple[str, str]] = []
        for _pid, cmds in group_plugin_commands(matched):
            for cmd in cmds:
                short = cmd.name.split(":", 1)[1] if ":" in cmd.name else cmd.name
                items.append((f"{short:<20} {cmd.help}", f"#{cmd.name} "))
        return items
```

- [ ] **Step 5: Inject plugin-id headers in `_paint`**

In `app/tui/widgets.py`, in `CommandSuggestions._paint`, replace the row-rendering loop (the `for n in range(self._win_start, end):` block) with a header-aware version:

```python
        prev_pid: str | None = None
        for n in range(self._win_start, end):
            disp, insert = self._items[n]
            if self._grouped:
                # insert is "#<plugin>:<cmd> " → derive the plugin id for headers.
                pid = insert[1:].split(":", 1)[0]
                if pid != prev_pid:
                    lines.append(f"[dim]{pid}[/dim]")
                    prev_pid = pid
            if n == self.selected:
                lines.append(f"[reverse {p.primary}]› {disp}[/reverse {p.primary}]")
            else:
                lines.append(f"[{p.secondary}]  {disp}[/{p.secondary}]")
```

- [ ] **Step 6: Reset the grouped flag in `_hide`**

In `app/tui/widgets.py`, in `CommandSuggestions._hide`, add `self._grouped = False` alongside the other resets:

```python
    def _hide(self) -> list[str]:
        self._items = []
        self.matches = []
        self.selected = 0
        self._win_start = 0
        self._grouped = False
        self.last_text = ""
        self.display = False
        return []
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `python -m pytest tests/test_tui.py -k "hash_palette or slash_palette_excludes or slash_suggestions or suggestions_arg_mode or agent_suggestions" -v`
Expected: PASS — new palette tests pass; existing `/` suggestion + arg-mode tests still pass (core unaffected).

- [ ] **Step 8: Commit**

```bash
git add app/tui/widgets.py tests/test_tui.py
git commit -m "feat(tui): split / core palette from grouped # plugin palette"
```

---

## Task 5: TUI dispatch — `#` routing, single-Enter fix, labeled plugin run

**Files:**
- Modify: `app/tui/app.py` — `on_chat_input_submitted` (~907-964), `_dispatch_line` (~978-991), `_handle_command` (~1003-1417), `_run_registry_command` (~1419-1462)
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `Command.source` (Task 1), plugin-tagged macros (Task 2), `#` palette (Task 4).
- Produces: submitting `#plugin:cmd [args]` runs the macro as a turn labeled `▶ plugin · <name>`; a fully-typed command fires on the first Enter; `/plugin:cmd` shows the redirect hint; `#builtin` shows its redirect hint; `#unknown` falls through to the agent as text.

- [ ] **Step 1: Write the failing tests**

In `tests/test_tui.py`, REPLACE the existing `test_prompt_macro_command_expands_and_runs_turn` body's invocation to use `#`, and add new tests. First, update that test:

```python
async def test_prompt_macro_command_expands_and_runs_turn():
    """A plugin prompt-macro runs under '#': it expands its template into a user
    message and drives a normal turn (via runner.pending_human)."""
    from app.commands.prompt_macros import make_prompt_command

    runner = _FakeRunner(reply="macro reply")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:greet", "Hi $ARGUMENTS", "greeter"))

        from app.tui.widgets import ChatInput

        inp = app.query_one(ChatInput)
        inp.value = "#mp:greet there"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 1
        assert runner.runs[0].content == "Hi there"  # expanded template
        assert runner.pending_human is None  # consumed
```

Then add:

```python
async def test_plugin_command_single_enter_and_labeled():
    """A fully-typed '#' plugin command fires on the FIRST Enter (even with the
    suggestion popup open) and is labeled in the transcript, not dumped raw."""
    from app.commands.prompt_macros import make_prompt_command

    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:go", "DO IT", "go"))
        from app.tui.widgets import ChatInput, CommandSuggestions, TranscriptLog

        inp = app.query_one(ChatInput)
        sug = app.query_one(CommandSuggestions)
        sug.set_commands(app.commands.all())
        inp.value = "#mp:go"
        sug.update_for("#mp:go")           # popup open, row highlighted
        assert sug.display is True
        await pilot.press("enter")          # ONE enter
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 1        # fired on first Enter
        assert runner.runs[0].content == "DO IT"
        transcript = app.query_one(TranscriptLog)
        # labeled, not the raw expanded template shown as a user line
        text = " ".join(str(line) for line in transcript.lines)
        assert "plugin" in text.lower()


async def test_slash_plugin_command_redirects_in_tui():
    from app.commands.prompt_macros import make_prompt_command

    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands is not None
        app.commands.register(make_prompt_command("mp:greet", "Hi", "greeter"))
        from app.tui.widgets import ChatInput, TranscriptLog

        inp = app.query_one(ChatInput)
        inp.value = "/mp:greet"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(runner.runs) == 0  # did NOT run a turn
        transcript = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "use #mp:greet" in transcript
```

Note: `" ".join(str(line) for line in log.lines)` is the established way to read
`TranscriptLog` content in these tests (see `tests/test_tui_streaming.py`) — no custom
helper is needed. Ensure `TranscriptLog` is imported in the test's `from app.tui.widgets
import …` line (it already is at module top).

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_tui.py -k "prompt_macro_command_expands or plugin_command_single_enter or slash_plugin_command_redirects" -v`
Expected: FAIL — `#`-prefixed lines are not routed to `_handle_command` (they go to the agent as text), so no run/label/redirect happens.

- [ ] **Step 3: Route `#` lines and add the single-Enter fix in `on_chat_input_submitted`**

In `app/tui/app.py`, in `on_chat_input_submitted`, replace the highlighted-suggestion block (the `if sug.display and sug.selected_insert is not None:` block) with the single-Enter-aware version:

```python
        # If a suggestion is highlighted, Enter selects it — UNLESS the highlighted
        # completion already equals what's typed (name fully typed), in which case
        # fall through and submit on this first Enter (fixes the two-Enter quirk).
        if sug.display and sug.selected_insert is not None:
            insert = sug.selected_insert
            if insert.rstrip() != raw.strip():
                event.input.value = insert  # setter moves the cursor to the end
                if insert.endswith(" "):
                    # A command NAME was chosen — keep editing for its args.
                    sug.update_for(insert)
                    return
                # An argument VALUE was chosen (e.g. "/model <id>") → execute now.
                raw = insert
```

- [ ] **Step 4: Route `#` through `_dispatch_line`**

In `app/tui/app.py`, in `_dispatch_line`, change the command guard from `/`-only to `/` or `#`:

```python
        if text[:1] in ("/", "#") and await self._handle_command(text):
            return  # command consumed it; no model turn
```

- [ ] **Step 5: Handle the trigger in `_handle_command`**

In `app/tui/app.py`, at the top of `_handle_command`, capture the trigger and branch `#` off before the builtin chain. Replace the opening lines:

```python
    async def _handle_command(self, text: str) -> bool:
        """Execute a slash/hash command in the TUI. Returns True if handled (no
        model turn). Returns False to fall through to a normal turn (e.g. /img, or
        an unknown '#…' line that is really a message)."""
        trigger = text[0]
        name, _, arg = text[1:].partition(" ")
        name = name.strip().lower()
        arg = arg.strip()
        log = self.query_one(TranscriptLog)

        if trigger == "#":
            return self._handle_plugin_command(name, arg, log)

        if name in ("quit", "exit", "q"):
            self.exit()
            return True
```

(The rest of the existing `/` chain below is unchanged.)

- [ ] **Step 6: Add `_handle_plugin_command` and redirect a `/plugin` in the registry fall-through**

In `app/tui/app.py`, add a new method (place it right before `_run_registry_command`):

```python
    def _handle_plugin_command(self, name: str, arg: str, log: TranscriptLog) -> bool:
        """Run a '#' plugin command. A name that isn't a plugin command falls
        through (return False) so a message that merely starts with '#' reaches
        the agent as text; a core command typed under '#' gets a redirect hint."""
        cmd = self.commands.get(name) if self.commands else None
        if cmd is None:
            return False  # '#…' that isn't a command → normal turn (agent text)
        if cmd.source != "plugin":
            log.write(f"[dim]#{name} is a core command — use /{name}.[/dim]")
            return True
        self._run_registry_command(cmd, arg, log)
        return True
```

Then, in the `/` registry fall-through (the `cmd = self.commands.get(name)` block near the end of `_handle_command`), redirect a plugin command reached via `/`. Replace:

```python
        cmd = self.commands.get(name) if self.commands else None
        if cmd is not None:
            self._run_registry_command(cmd, arg, log)
            return True
```

with:

```python
        cmd = self.commands.get(name) if self.commands else None
        if cmd is not None:
            if cmd.source == "plugin":
                log.write(f"[dim]/{name} is a plugin command — use #{name}.[/dim]")
                return True
            self._run_registry_command(cmd, arg, log)
            return True
```

- [ ] **Step 7: Label the plugin turn in `_run_registry_command`**

In `app/tui/app.py`, in `_run_registry_command`, replace the pending-human echo block at the end:

```python
        # A prompt-macro command queues its expanded turn on pending_human — show a
        # clean plugin label (not the raw expanded blob), then drive it as a turn.
        human = self.runner.pending_human
        if human is not None:
            self.runner.pending_human = None
            if cmd.source == "plugin":
                label = f"▶ plugin · {cmd.name}" + (f" — {arg}" if arg else "")
                log.write(f"[dim]{label}[/dim]")
            else:
                log.add_user(f"/{cmd.name} {arg}".strip())
            self._start_turn(human)
```

- [ ] **Step 8: Run the new + related TUI tests to verify they pass**

Run: `python -m pytest tests/test_tui.py -k "prompt_macro_command_expands or plugin_command_single_enter or slash_plugin_command_redirects or submitting_input or queued_input" -v`
Expected: PASS — plugin macro runs under `#`, single Enter fires, `/plugin` redirects, and normal-turn/queue tests still pass.

- [ ] **Step 9: Run the full command + TUI suites to catch regressions**

Run: `python -m pytest tests/test_commands.py tests/test_prompt_macros.py tests/test_tui.py -q`
Expected: PASS (all).

- [ ] **Step 10: Commit**

```bash
git add app/tui/app.py tests/test_tui.py
git commit -m "feat(tui): route # plugin commands, single-Enter run, labeled turn"
```

---

## Task 6: Regenerate TUI snapshot baselines + typecheck

**Files:**
- Modify: `tests/__snapshots__/` (regenerated), if the palette/help changes shift any snapshotted frame.

**Interfaces:**
- Consumes: all prior tasks.
- Produces: green snapshot suite + clean mypy.

- [ ] **Step 1: Run the snapshot suite to see if any baseline shifted**

Run: `python -m pytest tests/test_tui_snapshots.py -q`
Expected: PASS, OR failures that are purely the intended `/help`/palette visual change.

- [ ] **Step 2: If (and only if) failures are the intended visual change, regenerate baselines**

Run: `python -m pytest tests/test_tui_snapshots.py --snapshot-update`
Then re-run `python -m pytest tests/test_tui_snapshots.py -q`
Expected: PASS.

- [ ] **Step 3: Typecheck**

Run: `mypy .`
Expected: no new errors from the touched files.

- [ ] **Step 4: Full suite**

Run: `python -m pytest tests/test_commands.py tests/test_prompt_macros.py tests/test_tui.py tests/test_tui_snapshots.py -q`
Expected: PASS.

- [ ] **Step 5: Commit (only if snapshots changed)**

```bash
git add tests/__snapshots__
git commit -m "test(tui): refresh snapshots for command palette split"
```

---

## Self-review

**Spec coverage:**
- G1 (split `/` core vs `#` plugin, redirect) → Task 1 (`dispatch` rule, views), Task 4 (`/` excludes plugins, `#` shows plugins), Task 5 (`#` routing, `/plugin` redirect). ✓
- G2 (grouped plugin sheet) → Task 1 (`group_plugin_commands`), Task 4 (`_compute_plugin` + header injection in `_paint`). ✓
- G3 (single-Enter labeled run, `$ARGUMENTS` attach) → Task 5 (single-Enter fix, `▶ plugin · …` label; `$ARGUMENTS` handled by the unchanged `expand_template`). ✓
- `/help` core-only + hint → Task 3. ✓
- REPL parity (`#` dispatch, `#`-unknown-as-text) → falls out of Task 1's shared `dispatch`; verified by `test_dispatch_runs_plugin_command_under_hash` / `test_dispatch_unknown_hash_falls_through_as_text`. No `app/main.py` change needed (it already calls `commands.dispatch` and gates its unknown-`/` message on `/` only, so `#`-unknown falls through to the agent as intended). ✓
- Non-goal: `/plugins` management stays a core command (source defaults to `"builtin"`) — untouched. ✓

**Placeholder scan:** No TBD/TODO; every code step shows complete code; every test step shows the assertion body and the exact run command with expected outcome. ✓

**Type consistency:** `source` is `str` everywhere; `core_commands()`/`plugin_commands()`/`group_plugin_commands()` names match across tasks; `HelpModal(commands, n_plugin=…)` signature matches its `_show_help` call site; `_handle_plugin_command(name, arg, log) -> bool` matches its call in `_handle_command`; `_run_registry_command(cmd, arg, log)` unchanged signature, checks `cmd.source`. ✓
