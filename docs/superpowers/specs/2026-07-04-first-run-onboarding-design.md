# F28 — First-Run Onboarding & Session Pickers

**Date:** 2026-07-04
**Status:** Approved design, pre-implementation
**Depends on:** F19a (three-root paths), F19b (trust + `ziro init`), F26 (instant TUI, late-bound runner)

## Problem

`pipx install ziro` gives you a `ziro` command that cannot actually be run by a
normal user: `--user` is mandatory, `OPENROUTER_API_KEY` must be exported (or a
trusted `.env` hand-written) or the first turn crashes, and there is no way to
see existing users or threads. The Claude-Code benchmark: install → type the
command → the app takes care of the rest, interactively, full-screen, with
every non-essential step skippable.

## Goal

`ziro` with no arguments and no configuration:

1. **First run** — a full-screen in-TUI setup wizard collects the OpenRouter
   API key (mandatory, live-validated) and optionally default model, theme,
   Langfuse keys, and `DATABASE_URL`. Everything but the key is skippable.
2. **Every run** — user resolves automatically (last-used); a thread picker
   offers "+ New thread" (default) plus resumable past threads; an agent picker
   appears only when it has a real choice to offer.
3. **In chat** — `/settings`, `/threads`, and `/user` reopen the same screens
   to change any of it mid-session.
4. **Headless and scripted use is untouched** — `-p`, `ziro-once`, and all
   existing flags behave exactly as before; flags skip their steps.

## Non-Goals

- Hot-swapping `DATABASE_URL` in a live session (store/checkpointer are
  process-lifetime context managers; the settings screen labels it
  "applies next launch").
- User accounts / authentication. "Users" remain local memory-scoping
  profiles, not identities.
- OS-keyring secret storage (plain `~/.ziro/.env`, `0600` on POSIX, is the
  chosen posture — same class as `~/.claude.json`).
- Wizard coverage for MCP servers, guardrails, or capability installs
  (existing surfaces: `/mcp`, `ziro init --flavour`, capability plane).
- Any change to `chat_once` interactivity (it stays fail-closed/non-interactive).

## UX Flows

### Launch decision tree (interactive TTY, Textual available)

```
ziro [flags]
  └─ ZiroTUI boots instantly (F26, torch-free, no engine)
       └─ OnboardingFlow computes needed steps, pushes screens in order:
            1. WizardScreen       iff no API key resolvable   (or `ziro setup`)
            2. UserPickerScreen   iff no --user AND no last_user (first run)
            3. ThreadPickerScreen iff no --thread AND user has ≥1 indexed thread
            4. AgentPickerScreen  iff new thread AND no --agent AND ≥2 enabled agents
       └─ flow complete → on_flow_complete(user, agent, thread)
            → background engine build starts (existing ziro-graph thread)
            → chat screen; typing during build queues (F26 unchanged)
```

When every step is skippable from flags/state (the common later-run case),
zero screens appear and launch is exactly today's instant-chat behavior.

### Wizard steps (inside one `WizardScreen`, step-dot progress strip)

| # | Step | Required | Behavior |
|---|------|----------|----------|
| 1 | API key | **yes** | Masked input. Enter → live validation (`GET https://openrouter.ai/api/v1/key`, Bearer). 200 → advance; 401 → inline error; network failure → "save anyway" escape hatch with warning. |
| 2 | Default model | no | Curated shortlist + free-text entry. Skip keeps `google/gemini-2.5-flash-lite`. |
| 3 | Theme | no | carbon / nord / gruvbox with live preview; persists via existing `ui_prefs`. Skip keeps carbon. |
| 4 | Advanced | no | Langfuse public/secret/host + `DATABASE_URL`. Skippable as a group. |

Esc skips the current optional step; a visible "skip all & start" finishes
early once the key is saved. Each completed step persists atomically on
completion, so quitting mid-wizard loses nothing already entered; if the key
was never saved the wizard reappears next launch.

### User step

- First run: input prefilled with the sanitized OS username
  (`getpass.getuser()`); Enter accepts. All user ids — prefilled or typed,
  here or in `/user` create — validate against `[A-Za-z0-9_-]{1,64}` (ids are
  embedded in thread ids and store namespaces).
- Later runs: skipped; `last_user` applies silently. Switching users is
  `/user` in chat (or `--user` flag).

### Thread step

- "+ New thread" is the highlighted default (one Enter → fresh thread,
  Claude-Code-like).
- Below: the user's threads, most-recent first — `title · agent · relative age`.
- Picking an existing thread resumes it **and** auto-resolves its agent from
  the index (agent step skipped).

### Agent step

- Shown only for a new thread with a real choice (≥2 enabled agents, no
  `--agent`). Lists name, description, model per agent from
  `list_agent_profiles()` (torch-free). Replaces the current pre-TUI console
  prompt for the TUI path; `select_profile(interactive=True)`'s console picker
  remains for the REPL path.

### `ziro setup`

New subcommand beside `init` / `agents`: opens the TUI directly into the
wizard with current values prefilled (key shown masked as `····last4`;
keep or replace). Re-runnable anytime.

## Architecture

### New package: `app/onboarding/` (pure logic, torch-free, no Textual imports)

| Module | Responsibility |
|--------|----------------|
| `env_store.py` | Read/merge env layers; write/update `~/.ziro/.env` (atomic tempfile + `os.replace`, `chmod 0600` best-effort — no-op on Windows). Owns the layered load used by both onboarding and `config._load_env`. |
| `users.py` | `~/.ziro/users.json` registry: load/save/create/touch (`last_used_at`), `last_user`. Corrupt file → treated as empty, rewritten with a logged warning. |
| `threads_index.py` | Workspace `DATA_DIR/threads.json`: load/save/upsert; `title` set once from the first human message (~60 chars, whitespace collapsed); one-time backfill. |
| `flow.py` | `compute_steps(flags, env_ready, registry_state, thread_count, agent_count) → [Step]` — the pure decision function. Re-evaluated after each completed step (thread count depends on the resolved user). |

### Env layering & the config-freeze constraint

Precedence (highest first): **real environment variables → trusted project
`.env` → `~/.ziro/.env`**; dev checkout keeps loading the repo `.env` first,
unchanged. `load_dotenv` never overrides existing vars, so load order equals
precedence. `config._load_env` gains the `~/.ziro/.env` layer by delegating to
`env_store`.

**Hard constraint:** `app/core/config.py` freezes env into module constants at
import. Therefore:

- The onboarding path must **never import `app.core.config`** before the flow
  completes (`env_store` does its own layered read).
- The wizard writes the env file **and** sets `os.environ` in-process; the
  engine build (bg thread) imports config afterward and sees correct values.
- A regression test asserts `app.core.config` ∉ `sys.modules` at
  flow-completion time on the TUI path.

### Persistence formats

`~/.ziro/users.json`:
```json
{
  "last_user": "ribhu",
  "users": {
    "ribhu": {"created_at": "2026-07-04T10:00:00Z", "last_used_at": "2026-07-04T10:00:00Z"}
  }
}
```

`<DATA_DIR>/threads.json` (per workspace, next to `checkpoints.db`; metadata
only — checkpoints remain the source of truth for content):
```json
{
  "ribhu_default_a3f9c2d1": {
    "user": "ribhu", "agent": "default",
    "title": "Plan my week around the launch",
    "created_at": "2026-07-04T10:00:00Z", "last_at": "2026-07-04T10:12:00Z"
  }
}
```

- Written at turn completion in the shared turn paths (TurnRunner; the REPL
  loop if it drives turns itself). Headless `-p` turns index too (cheap, keeps
  the picker complete).
- **Backfill:** if `threads.json` is absent but a checkpoint DB exists, run
  `SELECT DISTINCT thread_id FROM checkpoints` (sqlite dev; best-effort same
  query on Postgres), parse `{user}_{agent}_{8hex}` ids, skip namespaced ids
  (`::` — subagent/job threads), create untitled entries.
- All JSON writes: atomic replace; concurrent instances degrade to
  last-write-wins on metadata only.

### TUI screens: `app/tui/screens/`

`WizardScreen`, `UserPickerScreen`, `ThreadPickerScreen`, `AgentPickerScreen` —
plain `Screen[Result]` classes, `OptionList`-based, themed by the existing
palette system, ZIRO wordmark + step-progress dots for the wizard. Pushed with
result callbacks so the same screens serve launch flow and in-chat commands.

### Engine build ordering (`_launch_tui` change)

Today: console agent prompt → spawn bg build thread → `app.run()`.
New: `app.run()` first; ZiroTUI mounts → runs OnboardingFlow → invokes an
`on_flow_complete(user, agent, thread)` callback provided by `main.py`, which
spawns the `ziro-graph` thread with the resolved trio. `attach_runner`,
`boot_failed`, input queueing, and startup footer ticks are unchanged.

### REPL / non-TTY fallback

`--no-tui`, `--voice`, missing Textual, or non-TTY interactive: the same
`compute_steps` output renders as rich numbered prompts (masked key via
`getpass`) **before** `chat()` builds the session — mirroring the existing
TUI-modal / REPL-prompt twin pattern used by HITL interrupts.

## In-Chat Surfaces

| Command | Screen | Semantics |
|---------|--------|-----------|
| `/settings` | Wizard step forms as a settings menu | Persists to `~/.ziro/.env` + `os.environ`. Live effect: API key + Langfuse (via `reset_langfuse_handler` / rebuild); theme already live. Default-model change rebinds the running session only when the current agent has no per-agent `model` override. `DATABASE_URL` labeled "applies next launch". |
| `/threads` (alias `/resume`) | ThreadPickerScreen | Switch to the picked thread; if its agent differs, `rebuild_for_agent` first, then `switch_thread`. |
| `/user` | UserPickerScreen (+ create) | Updates `last_user`; rebuilds the session under the new user's memory scope via a new `ChatSession.rebuild_for_user`; always starts a **fresh thread** (never implicitly resumes another user's thread). |

REPL equivalents: numbered-prompt versions of all three.

## Headless & Back-Compat

- `-p` / `ziro-once`: never interactive. User = `--user` → else `last_user` →
  else stderr error `run 'ziro' once interactively or pass --user`. Missing
  API key → clean stderr error, exit 1, no wizard. JSON contract unchanged.
- `--user` becomes optional in argparse; when given it skips the user step and
  touches the registry. `--agent` / `--thread` skip their steps as before.
- `python -m app.main` stays equivalent to `ziro`. `ziro init` / `ziro agents`
  untouched.

## Edge Cases

- **Corrupt registry/index JSON** → empty + rewrite, warning logged.
- **Unindexed `--thread`** → honored as a raw resume (today's behavior);
  indexed on its next turn.
- **Offline key validation** → save-anyway path (warned, not blocked).
- **Mid-wizard quit** → completed steps persisted; wizard returns while key
  is missing.
- **Terminal too small / no Textual** → REPL prompt fallback covers the
  entire flow.
- **`ZIRO_HOME` / `ZIRO_WORKSPACE` overrides** → all three files follow the
  overridden roots (they resolve through `app/core/paths.py` functions, not
  import-time constants).

## Testing

- **Unit (the bulk):** `env_store` precedence + atomic write + `0600`;
  users registry lifecycle; threads index upsert/title-once/backfill parsing
  (incl. `::` filtering); `compute_steps` decision matrix
  (flags × key-present × first-run × thread-count × agent-count).
- **TUI:** SVG snapshot baselines for each new screen
  (`pytest-textual-snapshot`); Pilot interaction tests — type key → stubbed
  validation (httpx `MockTransport`) → advance; Esc skips; pickers return
  selections; flow-complete callback fires with the right trio.
- **Guards:** subprocess torch-free-import tests extended to
  `app.onboarding.*` and the screens; `app.core.config` not imported before
  flow completion; headless `-p` error-contract tests (no user, no key).

## Implementation Phases

1. **Foundations** — `app/onboarding/` (env_store, users, threads_index,
   flow) + unit tests; `config._load_env` user layer; index writes at turn
   completion + backfill.
2. **Launch flow** — TUI screens + `_launch_tui` reordering + REPL fallback;
   `--user` optional; `ziro setup`.
3. **In-chat** — `/settings`, `/threads`, `/user` + `rebuild_for_user`;
   REPL equivalents; snapshot baselines.
