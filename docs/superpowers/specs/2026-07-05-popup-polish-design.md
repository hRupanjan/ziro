# Popup Polish — Center Legacy Modals, Popup Command Output, Wizard Escape Hatch

**Date:** 2026-07-05
**Status:** Approved design (user-selected scope), fast-mode combined spec+plan
**Depends on:** instant-popups (ModalScreen family, `_defer_or_run`)

## User findings

1. `/skills` (and the other pre-existing modals) render off-center — their CSS
   centers content inside an inner box but never centers the box on screen.
2. The mandatory API-key wizard section has NO exit: ModalScreen excludes the
   App's non-priority bindings, so `Ctrl+C → quit` died in the conversion
   (regression), and Esc is deliberately blocked while no key is saved.
3. Several commands dump text into the transcript; user wants popups.

## Design

### A. Center the legacy modal family
`SkillsModal`, `ApprovalModal`, `QuestionModal`, `McpPanel`, `OAuthPromptModal`
get screen-level `align: center middle` (same idiom as the six converted
screens). Their CSS lives in `app/tui/styles.tcss` (`#modal`, `#mcp-panel`, …)
and/or per-class `DEFAULT_CSS` — add the screen-class rule, do not disturb the
inner-box layout. Snapshot/visual verification via existing baselines (regen
any affected) + a Pilot centering assertion where cheap.

### B. Wizard escape hatch (bug fix)
- `ZiroTUI`'s `ctrl+c` quit binding becomes `Binding("ctrl+c", "quit", "Quit",
  priority=True)` — reaches quit from ANY modal (matches the ctrl+s precedent).
- `WizardScreen` key section, no key saved: first Esc shows
  "API key required — press Esc again to quit ziro"; a second consecutive Esc
  calls `self.app.exit()`. Any other keypress resets the armed state. When a
  key IS saved (e.g. `/settings` → key), Esc keeps today's skip behavior.

### C. Command output → popups (TUI only; REPL keeps text)
- `/help` → `HelpModal` (new): grouped command list (same category renderer),
  scrollable, Esc closes. `_show_help` pushes it.
- `/agent` (no arg) → push the existing `AgentPickerScreen`; pick → switch via
  the existing `_defer_or_run` machinery (mid-turn safe); with arg unchanged.
- `/capability` (no arg) → `CapabilityListModal` (new): rows of capability id,
  summary, on/off state (enumerate via the same source the REPL handler uses —
  read `_capability` in builtins.py); Esc closes. `add/remove <id>` args keep
  today's registry-handler path.
- `/model` (no arg) → `ModelPickerModal` (new): `Input` filter over
  `list_model_ids()` (OptionList, markup=False), Enter on row or free-text id
  → `switch_model` via `_defer_or_run`; Esc closes. With arg unchanged.
- New modals live in `app/tui/screens/info_modals.py`, same visual family
  (centered box, dim backdrop via ModalScreen default, Esc binding).
- All four are already in `SAFE_WHILE_BUSY_COMMANDS` or output-only — verify
  `/agent`, `/model`, `/capability` join the safe set (opening is read-only;
  mutations go through `_defer_or_run`).

## Non-Goals
REPL rendering; ApprovalModal/QuestionModal behavior (centering only); model
catalog fetching changes (list_model_ids' disk cache is torch-free — verify
import cost stays off the shell path: import function-locally).

## Testing
Pilot: ctrl+c quits from the key section; double-Esc quits (armed state resets
on other keys); each of the four commands opens its modal (busy AND idle);
model/agent pick mid-turn defers; help/capability content assertions;
centering assertion for SkillsModal (offset/region check or snapshot). Regen
affected baselines, stable ×2. Full sweep + `mypy app` green.

## Tasks (one implementer batch, TDD, commits per letter)
1. **B first (bug):** priority ctrl+c + wizard double-Esc quit + tests.
2. **A:** legacy modal centering + baseline regen + tests.
3. **C:** the three new modals + `/help`/`/agent`/`/capability`/`/model`
   wiring + safe-set additions + tests.
