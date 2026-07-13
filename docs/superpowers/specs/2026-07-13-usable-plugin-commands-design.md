# Usable plugin commands — compact display + coherent surfacing

**Date:** 2026-07-13
**Status:** Design — approved for planning
**Scope:** `app/commands/{prompt_macros,builtins}.py`, `app/tui/app.py`, `packages/ziro-core/src/ziro/plugins/discovery.py`. No graph / `AgentState` / checkpoint-schema change (only a message `additional_kwargs` tag).

## Problem

Two things make plugin commands confusing rather than Claude-Code-clean:

1. **Resuming a thread dumps the full expanded template.** A plugin macro sends the
   whole `commands/*.md` body to the model as the `HumanMessage`, and that full text
   is what the checkpoint stores. Running it **live** shows a clean
   `▶ plugin · caveman:cs-caveman — <args>` chip (`_run_registry_command`), but
   **replay** (`_replay_history`, `app.py:674`; REPL `_print_resume_history`,
   `builtins.py:353`) renders every `HumanMessage` as `add_user(m.content)` — so a
   resumed thread shows walls of raw caveman/ralph-loop markdown. The live and replay
   paths disagree because nothing marks the message as a plugin invocation.

2. **A prior filter left ralph-loop incoherent.** `enabled_plugin_command_specs`
   (`discovery.py:251`) *skips* any command carrying a `shell_exec` grant, and a recent
   fix taught the importer to flag ralph-loop's fenced ` ```! ` block — so
   `ralph-loop:ralph-loop` (start) vanished while `cancel-ralph`/`help` stayed. You can
   now cancel/get-help for a loop you can't start. ralph-loop's real loop (a Stop hook)
   can't run in ziro anyway, but the *partial* command set is worse than either extreme.

## Goals

- **G1 — Compact display everywhere.** A plugin-command turn renders as the same
  `▶ plugin · <name> — <args>` chip in the live turn **and** on resume/replay (TUI +
  REPL) — never the raw template. The model still receives the full expansion.
- **G2 — Coherent, honest surfacing.** ralph-loop is whole again (start + cancel +
  help). Shell-driven commands surface with their un-runnable `!bash` blocks **stripped**
  from what the model sees (clean prose, not hollow shell text). User args still flow.
- **G3 — ziro-context note.** ~~A short note is prepended to every plugin-command turn so
  the agent knows the text is a Claude-Code plugin command running in ziro and adapts —
  instead of parroting Claude-Code-only mechanics (hooks, `.claude/` state files,
  `/slash` commands) as if they worked here.~~
  **REVERTED (2026-07-13):** the note overcorrected — the model wrote long defensive
  "this command is a no-op / I won't fabricate" essays and bled meta-commentary into
  commands that worked fine (caveman). It is also non-standard (Claude Code injects no
  such note; the command prompt speaks for itself). The expanded template is now the
  prompt verbatim; `ZIRO_PLUGIN_NOTE` and its prepend are removed. G1 (compact chip) and
  G2 (shell-strip) stand.

## Non-goals

- Not implementing ralph-loop's actual autonomous loop (needs a Stop-hook mechanism;
  larger + riskier). It runs as a best-effort prompt, like caveman's soft mode.
- No graph/state/checkpoint-schema change. The display tag is message metadata.
- No change to plugin install/trust/consent. The importer's `shell_exec` grant
  detection (fenced + inline) stays — it is now **informational** (consent/`/plugins
  info`), no longer a `#`-surfacing gate.

## Design

### G1 — Compact display (tag the message, render a chip)

**Tag at creation.** `make_prompt_command._handler` (`prompt_macros.py`) builds the
`HumanMessage` with the G3 note prepended to the expanded template, plus metadata
identifying the invocation:

```python
expanded = expand_template(template, arg)
session.pending_human = HumanMessage(
    content=f"{ZIRO_PLUGIN_NOTE}\n\n{expanded}",
    additional_kwargs={"ziro_plugin_command": name, "ziro_plugin_args": arg},
)
```

`additional_kwargs` is standard LangChain message metadata: preserved through the graph
and serialized in the checkpoint, and NOT sent to the model as content — so it survives
resume and never leaks into the prompt. The user never sees the note or the expanded
body: the transcript shows only the G1 chip, keyed off the tag (not the content).

**One shared label helper** in `prompt_macros.py`, the single source of the chip text:

```python
def plugin_command_label(name: str, args: str = "") -> str:
    """The compact transcript chip for a plugin-command turn."""
    return f"▶ plugin · {name}" + (f" — {args}" if args else "")
```

**Live** — `_run_registry_command`'s plugin branch (`app.py`) uses the helper (replacing
its inline f-string) so live and replay can't drift.

**Replay (TUI)** — `_replay_history` renders a tagged `HumanMessage` as the chip:

```python
if isinstance(m, HumanMessage):
    pname = m.additional_kwargs.get("ziro_plugin_command")
    if pname:
        log.write(f"[dim]{plugin_command_label(pname, m.additional_kwargs.get('ziro_plugin_args', ''))}[/dim]")
    else:
        log.add_user(extract_text(m.content))
```

**Replay (REPL)** — `_print_resume_history` (`builtins.py`) does the same: a tagged
human message prints the chip line instead of `You: <full template>`.

### G2 — Coherent surfacing (un-filter + strip shell)

**`enabled_plugin_command_specs` (`discovery.py`)** stops skipping shell commands and
strips their shell blocks instead:

```python
for comp in p.components:
    if comp.kind != "command":
        continue
    template = _strip_shell_blocks(str(comp.payload.get("template", "")))
    description = str(comp.payload.get("description", ""))
    out.append((f"{ns}:{comp.name.lower()}", template, description))
```

(The `if any(g.kind == "shell_exec" ...): continue` line is removed.)

**`_strip_shell_blocks(text)`** (new, module-level in `discovery.py`) removes the two
Claude-Code shell-execution forms ziro never runs, but preserves user-arg flow:

```python
_FENCED_BANG = re.compile(r"```!.*?```", re.DOTALL)   # ```! … ``` execution block
_INLINE_BANG = re.compile(r"!`[^`]*`")                # inline !`command`

def _strip_shell_blocks(text: str) -> str:
    """Drop shell-execution blocks (ziro doesn't run them). A block that carried
    ``$ARGUMENTS`` is replaced by ``$ARGUMENTS`` so the user's args still interpolate
    where the shell step was (e.g. ralph-loop's task); others are removed outright."""
    def _repl(m: "re.Match[str]") -> str:
        return "$ARGUMENTS" if "$ARGUMENTS" in m.group(0) else ""
    return _INLINE_BANG.sub(_repl, _FENCED_BANG.sub(_repl, text))
```

Result: `ralph-loop:ralph-loop` surfaces again (whole plugin), its
`setup-ralph-loop.sh` block replaced by `$ARGUMENTS` — so `#ralph-loop:ralph-loop <task>`
sends clean loop-intent prose with `<task>` in place, and the model no longer sees the
un-runnable shell. `cancel-ralph`/`help` (no `!` blocks) are unchanged.

### G3 — ziro-context note

A module-level constant in `prompt_macros.py`, prepended to every plugin-command turn
(see the G1 handler code):

```python
ZIRO_PLUGIN_NOTE = (
    "[Context: the command below is from a Claude-Code plugin running inside ziro. "
    "It may reference Claude-Code-only features — hooks, `.claude/` state files, "
    "`/slash` commands — that do not exist here. Follow the command's intent and adapt "
    "to ziro; do not describe or rely on Claude-Code-only mechanisms as if they work.]"
)
```

Always prepended (chosen over conditional detection): ~50 tokens, one-time per
invocation, harmless for provider-neutral commands (`code-review`, `feature-dev`), and it
stops the `ralph-loop`-style parroting your trace showed without per-plugin rewriting.
It lives in the message content (so the model sees it) but never in the transcript (the
chip renders from the tag, not the content).

## Components & boundaries

| Unit | Responsibility | Change |
|---|---|---|
| `prompt_macros.make_prompt_command` | Prepend `ZIRO_PLUGIN_NOTE`; tag the `HumanMessage` with `ziro_plugin_command`/`ziro_plugin_args` | Modify |
| `prompt_macros.ZIRO_PLUGIN_NOTE` | The one-line ziro-context preamble | New |
| `prompt_macros.plugin_command_label` | The single chip-text source | New |
| `discovery.enabled_plugin_command_specs` | Surface all commands, shell-stripped | Modify |
| `discovery._strip_shell_blocks` | Drop `!bash` forms, keep `$ARGUMENTS` | New |
| `app.py _replay_history` + `_run_registry_command` | Render the chip for tagged messages; use the shared helper | Modify |
| `builtins._print_resume_history` | REPL chip for tagged messages | Modify |

## Error handling / edge cases

- **Old checkpoints (pre-tag)** — a plugin-command message saved before this change has
  no tag → replay falls back to `add_user(content)` (today's behavior). No migration;
  new turns get the chip.
- **Message with the tag but empty args** — chip omits the ` — <args>` tail.
- **A command that is *only* a shell block** — after stripping, the template may be
  near-empty; the macro still sends the description + any residual prose (acceptable; no
  crash). `$ARGUMENTS` preservation keeps a user task from vanishing.
- **`additional_kwargs` untrusted keys** — ignored by the LLM adapters (content-only);
  purely display metadata.
- **Non-plugin commands** — unaffected (`source != "plugin"`, no tag).

## Testing

- **Tag + note** — `make_prompt_command("mp:x", ...).handler(session, "the arg", None)`
  sets `session.pending_human.additional_kwargs == {"ziro_plugin_command": "mp:x",
  "ziro_plugin_args": "the arg"}`; content **starts with `ZIRO_PLUGIN_NOTE`** and then
  contains the expanded template.
- **Label helper** — `plugin_command_label("caveman:cs-caveman", "hi") == "▶ plugin ·
  caveman:cs-caveman — hi"`; empty args omits the tail.
- **Replay (TUI)** — `_replay_history` over a fake state with a tagged `HumanMessage`
  writes the chip, NOT the template body; an untagged human message still shows its text.
- **Replay (REPL)** — `_print_resume_history` prints the chip line for a tagged message.
- **Strip** — `_strip_shell_blocks` removes ` ```! … ``` ` and `` !`…` `` forms; a block
  containing `$ARGUMENTS` becomes `$ARGUMENTS`; plain prose is untouched.
- **Surfacing** — with the fix, `enabled_plugin_command_specs` includes
  `ralph-loop:ralph-loop`, and its returned template contains no ` ```! ` block (and no
  `setup-ralph-loop.sh`), but does contain `$ARGUMENTS`.
- Existing tests updated for the two contract changes: `test_prompt_macros.py`'s
  `test_make_prompt_command_sets_pending_human` (content now *ends with* the expanded
  text, prefixed by `ZIRO_PLUGIN_NOTE`, rather than equalling it), and
  `test_plugins_discovery.py`'s `test_enabled_plugin_command_specs_skips_shell_macro`
  (now "surfaced, shell-stripped" rather than skipped). Other plugin/command/TUI tests
  stay green; TUI snapshots refreshed if shifted.

## Rollout / compatibility

- Behavioral: shell-driven plugin commands now surface (shell-stripped) instead of being
  hidden; resumed threads show chips instead of template dumps. No config/state migration.
- The importer's `shell_exec` grant detection is retained as honest metadata (consent /
  `/plugins info`), decoupled from `#` surfacing.
