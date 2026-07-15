# Usable Plugin Commands Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plugin commands render as a compact `▶ plugin · name — args` chip everywhere (live + resume), shell-driven commands surface with their un-runnable `!bash` stripped, and a short ziro-context note keeps the agent from parroting Claude-Code-only mechanics.

**Architecture:** Tag the plugin-command `HumanMessage` (`additional_kwargs`) + prepend a context note at creation; render a shared chip from the tag in the live path and both resume paths (TUI + REPL); un-filter shell commands in `enabled_plugin_command_specs`, stripping `!bash` forms (preserving `$ARGUMENTS`). No graph/state change — the tag is message metadata the model never sees.

**Tech Stack:** Python 3.12, LangChain messages (`additional_kwargs`), Textual (TUI), pytest (offline).

## Global Constraints

- The tag keys are exactly `"ziro_plugin_command"` (the `<plugin>:<cmd>` name) and `"ziro_plugin_args"` (the raw arg string).
- The chip text is produced only by `plugin_command_label(name, args)` → `"▶ plugin · {name}"` + (`" — {args}"` if args) — live and both replay paths must use it (no inline duplicates).
- The context note is prepended to the message **content** (model sees it) but never shown in the transcript (the chip renders from the tag, not the content).
- `_strip_shell_blocks` removes ` ```! … ``` ` (DOTALL) and inline `` !`…` `` forms; a removed block that contained `$ARGUMENTS` is replaced by `$ARGUMENTS` (so user args still interpolate), otherwise removed outright. Templates with no `!` form are returned unchanged.
- Engine in `packages/ziro-core/src/ziro/…` (import `ziro.*`); frontends in `app/…`.
- `additional_kwargs` is not sent to the model as content (verified: no adapter reads it). `mypy .` stays clean on touched files. Offline tests only.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `app/commands/prompt_macros.py` | `ZIRO_PLUGIN_NOTE`, `plugin_command_label`, tag+note in `make_prompt_command` | Modify |
| `packages/ziro-core/src/ziro/plugins/discovery.py` | `_strip_shell_blocks`; un-filter + strip in `enabled_plugin_command_specs` | Modify |
| `app/tui/app.py` | `_run_registry_command` uses the helper; `_replay_history` renders the chip for tagged messages | Modify |
| `app/commands/builtins.py` | `_print_resume_history` renders the chip for tagged messages | Modify |
| `tests/test_prompt_macros.py`, `tests/test_plugins_discovery.py`, `tests/test_tui.py`, `tests/test_commands.py` | Tests | Modify |

---

## Task 1: prompt_macros — context note, tag, and chip-label helper

**Files:**
- Modify: `app/commands/prompt_macros.py` (`make_prompt_command` ~81-101; add module constants)
- Test: `tests/test_prompt_macros.py`, `tests/test_tui.py` (one assertion — the note prepend changes this message's content)

**Interfaces:**
- Produces: `ZIRO_PLUGIN_NOTE: str`; `plugin_command_label(name: str, args: str = "") -> str`; `make_prompt_command`'s handler sets `pending_human` to a `HumanMessage` whose content is `f"{ZIRO_PLUGIN_NOTE}\n\n{expanded}"` and whose `additional_kwargs == {"ziro_plugin_command": name, "ziro_plugin_args": arg}`.

- [ ] **Step 1: Write the failing tests**

Update the existing `test_make_prompt_command_sets_pending_human` in `tests/test_prompt_macros.py`:

```python
def test_make_prompt_command_sets_pending_human():
    cmd = make_prompt_command("mp:greet", "Hi $ARGUMENTS", "greeter")
    session = SimpleNamespace(pending_human=None)
    res = cmd.handler(session, "there", console=None)  # type: ignore[arg-type]
    assert isinstance(res, CommandResult)
    assert res.handled is True and res.quit is False
    assert session.pending_human is not None
    # content now = ziro-context note + blank line + expanded template
    from app.commands.prompt_macros import ZIRO_PLUGIN_NOTE
    assert session.pending_human.content.startswith(ZIRO_PLUGIN_NOTE)
    assert session.pending_human.content.endswith("Hi there")
    # tagged for compact display + resume replay
    assert session.pending_human.additional_kwargs == {
        "ziro_plugin_command": "mp:greet", "ziro_plugin_args": "there",
    }
```

Add:

```python
def test_plugin_command_label():
    from app.commands.prompt_macros import plugin_command_label

    assert plugin_command_label("caveman:cs-caveman", "hi") == "▶ plugin · caveman:cs-caveman — hi"
    assert plugin_command_label("mp:x", "") == "▶ plugin · mp:x"
    assert plugin_command_label("mp:x") == "▶ plugin · mp:x"
```

Also update the one assertion in `tests/test_tui.py`'s
`test_prompt_macro_command_expands_and_runs_turn` — the message content now carries the
prepended note, so an exact `==` no longer holds. Replace:

```python
        assert runner.runs[0].content == "Hi there"  # expanded template
```

with:

```python
        assert runner.runs[0].content.endswith("Hi there")  # note prepended, expansion at the end
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_prompt_macros.py -k "sets_pending_human or plugin_command_label" -v`
Expected: FAIL — `ZIRO_PLUGIN_NOTE`/`plugin_command_label` undefined; content lacks the note; `additional_kwargs` is empty.

- [ ] **Step 3: Add the note constant + label helper**

In `app/commands/prompt_macros.py`, add near the top (after the imports / `_FILE_TOKEN`):

```python
ZIRO_PLUGIN_NOTE = (
    "[Context: the command below is from a Claude-Code plugin running inside ziro. "
    "It may reference Claude-Code-only features — hooks, `.claude/` state files, "
    "`/slash` commands — that do not exist here. Follow the command's intent and adapt "
    "to ziro; do not describe or rely on Claude-Code-only mechanisms as if they work.]"
)


def plugin_command_label(name: str, args: str = "") -> str:
    """The compact transcript chip for a plugin-command turn — the single source used
    by the live path and both resume-replay paths so they can never drift."""
    return f"▶ plugin · {name}" + (f" — {args}" if args else "")
```

- [ ] **Step 4: Prepend the note + tag the message in the handler**

In `app/commands/prompt_macros.py`, replace the `_handler` body:

```python
    def _handler(session: "ChatSession", arg: str, console: "Console") -> CommandResult:
        from langchain_core.messages import HumanMessage

        expanded = expand_template(template, arg)
        session.pending_human = HumanMessage(
            content=f"{ZIRO_PLUGIN_NOTE}\n\n{expanded}",
            additional_kwargs={"ziro_plugin_command": name, "ziro_plugin_args": arg},
        )
        return CommandResult()
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_prompt_macros.py tests/test_tui.py -k "prompt_macro or make_prompt_command or plugin_command_label" -q`
Expected: PASS (incl. the updated `test_prompt_macro_command_expands_and_runs_turn` and the unaffected `test_make_prompt_command_metadata`).

- [ ] **Step 6: Commit**

```bash
git add app/commands/prompt_macros.py tests/test_prompt_macros.py tests/test_tui.py
git commit -m "feat(plugins): tag plugin-command messages + prepend ziro-context note"
```

---

## Task 2: discovery — surface shell commands with `!bash` stripped

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_command_specs` ~234-256; add `_strip_shell_blocks` + regexes; ensure `import re`)
- Test: `tests/test_plugins_discovery.py`

**Interfaces:**
- Produces: `_strip_shell_blocks(text: str) -> str`; `enabled_plugin_command_specs` no longer skips `shell_exec` commands and returns each template shell-stripped.

- [ ] **Step 1: Write the failing tests**

Rewrite `test_enabled_plugin_command_specs_skips_shell_macro` in `tests/test_plugins_discovery.py` to the new contract, and add a strip unit test:

```python
def test_enabled_plugin_command_specs_surfaces_shell_macro_stripped(tmp_path: Path, monkeypatch):
    """A shell-driven command now SURFACES (coherent plugin), but its un-runnable
    !bash forms are stripped from the template ziro sends the model."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "danger", "Current dir: !`pwd`")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    specs = discovery.enabled_plugin_command_specs()
    assert [sid for sid, _, _ in specs] == ["mp:danger"]   # surfaced, not skipped
    template = specs[0][1]
    assert "!`" not in template and "pwd" not in template   # shell stripped


def test_strip_shell_blocks_removes_forms_and_keeps_arguments():
    from ziro.plugins.discovery import _strip_shell_blocks

    # fenced ```! block carrying $ARGUMENTS → replaced by $ARGUMENTS (args still flow)
    fenced = 'Run:\n\n```!\n./setup.sh $ARGUMENTS\n```\n\nThen work.'
    out = _strip_shell_blocks(fenced)
    assert "```!" not in out and "setup.sh" not in out
    assert "$ARGUMENTS" in out and "Then work." in out
    # fenced block without $ARGUMENTS → removed outright
    assert "```!" not in _strip_shell_blocks("a\n```!\necho hi\n```\nb")
    # inline !`cmd` removed
    assert _strip_shell_blocks("dir: !`pwd` end").replace("  ", " ").strip() == "dir:  end".replace("  ", " ").strip()
    # plain prose unchanged
    assert _strip_shell_blocks("just prose") == "just prose"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_plugins_discovery.py -k "surfaces_shell_macro_stripped or strip_shell_blocks" -v`
Expected: FAIL — `_strip_shell_blocks` undefined; the shell command is still skipped (returns `[]`).

- [ ] **Step 3: Add `_strip_shell_blocks` + its regexes**

In `packages/ziro-core/src/ziro/plugins/discovery.py`, ensure `import re` is present at the top (add it if missing), then add (place it just above `enabled_plugin_command_specs`):

```python
_FENCED_BANG = re.compile(r"```!.*?```", re.DOTALL)   # a ```! … ``` execution block
_INLINE_BANG = re.compile(r"!`[^`]*`")                # inline !`command`


def _strip_shell_blocks(text: str) -> str:
    """Drop the two Claude-Code shell-execution forms — ziro never runs them, so
    leaving them in would send hollow shell text to the model. A removed block that
    carried ``$ARGUMENTS`` is replaced by ``$ARGUMENTS`` so the user's args still
    interpolate where the shell step was (e.g. ralph-loop's task); others are removed."""
    def _repl(m: "re.Match[str]") -> str:
        return "$ARGUMENTS" if "$ARGUMENTS" in m.group(0) else ""
    return _INLINE_BANG.sub(_repl, _FENCED_BANG.sub(_repl, text))
```

- [ ] **Step 4: Un-filter + strip in `enabled_plugin_command_specs`**

In `packages/ziro-core/src/ziro/plugins/discovery.py`, in `enabled_plugin_command_specs`, replace the per-command loop body:

```python
        for comp in p.components:
            if comp.kind != "command":
                continue
            if any(g.kind == "shell_exec" for g in comp.grants):
                continue  # inert until trust exists (F33.4/F34)
            template = str(comp.payload.get("template", ""))
            description = str(comp.payload.get("description", ""))
            out.append((f"{ns}:{comp.name.lower()}", template, description))
```

with:

```python
        for comp in p.components:
            if comp.kind != "command":
                continue
            # Surface every command (coherent plugins), but strip the un-runnable
            # !bash forms so the model gets clean prose, not hollow shell text. The
            # shell_exec grant stays as honest metadata for consent / `/plugins info`.
            template = _strip_shell_blocks(str(comp.payload.get("template", "")))
            description = str(comp.payload.get("description", ""))
            out.append((f"{ns}:{comp.name.lower()}", template, description))
```

Also update the docstring's stale "A command carrying a ``shell_exec`` grant … is skipped" sentence to note that shell commands now surface with `!bash` stripped.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_plugins_discovery.py -q`
Expected: PASS (all — including `test_enabled_plugin_command_specs_namespaced`, whose no-shell template is unchanged by `_strip_shell_blocks`).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py tests/test_plugins_discovery.py
git commit -m "feat(plugins): surface shell-driven commands with !bash stripped"
```

---

## Task 3: replay chips — TUI + REPL render the chip, not the template

**Files:**
- Modify: `app/tui/app.py` (`_run_registry_command` ~1529-1531; `_replay_history` ~673-680)
- Modify: `app/commands/builtins.py` (`_print_resume_history` ~344-370)
- Test: `tests/test_tui.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: Task 1's `plugin_command_label` + the tag keys.
- Produces: a tagged `HumanMessage` renders as the chip in the live turn and on resume (TUI + REPL); untagged human messages render normally.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_tui.py`:

```python
async def test_replay_renders_plugin_chip_not_template():
    from langchain_core.messages import AIMessage, HumanMessage

    from app.tui.widgets import TranscriptLog

    tagged = HumanMessage(
        content="[Context...]\n\nHUGE TEMPLATE BODY that must not be dumped",
        additional_kwargs={"ziro_plugin_command": "caveman:cs-caveman",
                           "ziro_plugin_args": "hi"})
    plain = HumanMessage(content="just a normal message")
    runner = _HistoryRunner(history=[tagged, AIMessage(content="ok"), plain])
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._replay_history()
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "▶ plugin · caveman:cs-caveman — hi" in text  # the chip
        assert "HUGE TEMPLATE BODY" not in text              # not the template dump
        assert "just a normal message" in text               # plain human still shown
```

Add to `tests/test_commands.py`:

```python
def test_repl_resume_renders_plugin_chip(monkeypatch):
    from langchain_core.messages import HumanMessage

    from app.commands.builtins import _print_resume_history

    s = make_session()
    tagged = HumanMessage(
        content="[Context...]\n\nBIG TEMPLATE that must not print",
        additional_kwargs={"ziro_plugin_command": "mp:go", "ziro_plugin_args": "x"})

    async def _fake_msgs():
        return [tagged]

    s.get_state_messages = _fake_msgs  # type: ignore[method-assign]
    con = FakeConsole()
    asyncio.run(_print_resume_history(s, con))
    assert "▶ plugin · mp:go — x" in con.text
    assert "BIG TEMPLATE" not in con.text
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_tui.py -k replay_renders_plugin_chip -v` and
`python -m pytest tests/test_commands.py -k repl_resume_renders_plugin_chip -v`
Expected: FAIL — both replay paths dump the template content instead of the chip.

- [ ] **Step 3: Live path uses the shared helper**

In `app/tui/app.py`, in `_run_registry_command`, replace the plugin-label line:

```python
            if cmd.source == "plugin":
                label = f"▶ plugin · {cmd.name}" + (f" — {arg}" if arg else "")
                log.write(f"[dim]{label}[/dim]")
```

with:

```python
            if cmd.source == "plugin":
                from app.commands.prompt_macros import plugin_command_label

                log.write(f"[dim]{plugin_command_label(cmd.name, arg)}[/dim]")
```

- [ ] **Step 4: TUI replay renders the chip for tagged messages**

In `app/tui/app.py`, in `_replay_history`, replace the `HumanMessage` branch:

```python
        for m in capped:
            if isinstance(m, HumanMessage):
                log.add_user(extract_text(m.content))
```

with:

```python
        from app.commands.prompt_macros import plugin_command_label

        for m in capped:
            if isinstance(m, HumanMessage):
                pname = m.additional_kwargs.get("ziro_plugin_command")
                if pname:
                    log.write(
                        f"[dim]{plugin_command_label(pname, m.additional_kwargs.get('ziro_plugin_args', ''))}[/dim]"
                    )
                else:
                    log.add_user(extract_text(m.content))
```

- [ ] **Step 5: REPL replay renders the chip for tagged messages**

In `app/commands/builtins.py`, in `_print_resume_history`, replace the message-collecting loop:

```python
    lines: list[tuple[str, str]] = []
    for m in msgs:
        if isinstance(m, HumanMessage):
            role = "You"
        elif isinstance(m, AIMessage):
            role = "Agent"
        else:
            continue  # skip ToolMessage / SystemMessage / etc.
        text = extract_text(m.content)
        if text:
            lines.append((role, text))
```

with:

```python
    from app.commands.prompt_macros import plugin_command_label

    lines: list[tuple[str, str]] = []
    for m in msgs:
        if isinstance(m, HumanMessage):
            pname = m.additional_kwargs.get("ziro_plugin_command")
            if pname:
                lines.append(("plugin", plugin_command_label(
                    pname, m.additional_kwargs.get("ziro_plugin_args", ""))))
                continue
            role = "You"
        elif isinstance(m, AIMessage):
            role = "Agent"
        else:
            continue  # skip ToolMessage / SystemMessage / etc.
        text = extract_text(m.content)
        if text:
            lines.append((role, text))
```

And replace the print loop at the end of `_print_resume_history`:

```python
    for role, text in tail:
        console.print(f"[dim]{role}:[/dim] {text}")
```

with:

```python
    for role, text in tail:
        if role == "plugin":
            console.print(f"[dim]{text}[/dim]")   # `text` is already the full chip
        else:
            console.print(f"[dim]{role}:[/dim] {text}")
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_tui.py -k "replay_renders_plugin_chip or prompt_macro_command_expands" -v` and
`python -m pytest tests/test_commands.py -k "repl_resume_renders_plugin_chip" -v`
Expected: PASS. (`test_prompt_macro_command_expands_and_runs_turn` was already adjusted in Task 1 for the note prepend.)

- [ ] **Step 7: Full command + TUI suites**

Run: `python -m pytest tests/test_commands.py tests/test_prompt_macros.py tests/test_tui.py -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add app/tui/app.py app/commands/builtins.py tests/test_tui.py tests/test_commands.py
git commit -m "feat(plugins): render the compact plugin chip on resume (TUI + REPL)"
```

---

## Task 4: Snapshots + mypy + full verification (controller-run)

**Files:**
- Modify: `tests/__snapshots__/` (regenerated only if a baseline shifts — unlikely; no default-view change).

**Interfaces:**
- Consumes: all prior tasks.

- [ ] **Step 1: Snapshot suites**

Run: `python -m pytest tests/test_tui_snapshots.py -q`
Expected: PASS (no default-frame change), OR regenerate with `--snapshot-update` only if a shift is the intended chip rendering.

- [ ] **Step 2: Typecheck touched files**

Run: `mypy app/commands/prompt_macros.py packages/ziro-core/src/ziro/plugins/discovery.py app/tui/app.py app/commands/builtins.py`
Expected: no new errors.

- [ ] **Step 3: Full relevant suite**

Run: `python -m pytest tests/test_prompt_macros.py tests/test_plugins_discovery.py tests/test_plugins_import.py tests/test_commands.py tests/test_tui.py tests/test_tui_snapshots.py -q`
Expected: PASS.

- [ ] **Step 4: End-to-end sanity (controller)**

Run this to confirm `ralph-loop:ralph-loop` is surfaced again, shell-stripped:

```bash
python -c "from ziro.plugins import discovery; discovery.reload_registry(); s=discovery.enabled_plugin_command_specs(); d=dict((n,t) for n,t,_ in s); print('ralph-loop:ralph-loop' in d, '\`\`\`!' not in d.get('ralph-loop:ralph-loop','X'), 'setup-ralph-loop.sh' not in d.get('ralph-loop:ralph-loop','X'))"
```
Expected: `True True True`.

- [ ] **Step 5: Commit (only if snapshots changed)**

```bash
git add tests/__snapshots__
git commit -m "test(tui): refresh snapshots for plugin chip"
```

---

## Self-review

**Spec coverage:**
- G1 (compact display) → Task 1 (tag + helper), Task 3 (live uses helper; TUI + REPL replay render the chip). ✓
- G2 (coherent surfacing + strip) → Task 2 (`_strip_shell_blocks` + un-filter). ✓
- G3 (ziro-context note) → Task 1 (`ZIRO_PLUGIN_NOTE` prepended). ✓
- Contract-change tests updated: `test_make_prompt_command_sets_pending_human` (Task 1), `test_enabled_plugin_command_specs_skips_shell_macro`→`…_surfaces_shell_macro_stripped` (Task 2). ✓
- Non-goals honored: no loop implementation; importer grant detection untouched; no graph/state change. ✓

**Placeholder scan:** No TBD/TODO; every code step shows complete before/after; every test step gives assertions + exact command + expected outcome. ✓

**Type consistency:** `ZIRO_PLUGIN_NOTE: str` and `plugin_command_label(name, args="") -> str` defined in Task 1, imported/used in Task 3 (live + TUI + REPL). Tag keys `"ziro_plugin_command"`/`"ziro_plugin_args"` identical across Task 1 (set), Task 3 (read), and all tests. `_strip_shell_blocks(text) -> str` defined + used in Task 2. ✓
