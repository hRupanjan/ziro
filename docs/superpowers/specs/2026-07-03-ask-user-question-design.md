# `ask_user_question` Tool

**Date:** 2026-07-03
**Status:** Approved design — ready for implementation plan

## Goal

Give the deepagent LLM a Claude-Code-style `ask_user_question` tool: when a
turn hits genuine ambiguity, the agent can pause, present 1-4 structured
clarifying questions (2-4 options each, optional multi-select, free-text
"Other"), and resume the turn with the user's answers folded back into
context — instead of guessing or asking a plain-text question that derails
the conversational flow.

Built by extending the existing F06/F07 interrupt system (`app/graph/interrupts.py`),
not by inventing a new pause/resume mechanism.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Question shape | Full Claude Code parity: 1-4 questions/call, 2-4 options each, optional `multi_select`, implicit free-text "Other" always available |
| Plumbing | Reuse `InterruptRequest`/`InterruptResponse`/`raise_interrupt` (`app/graph/interrupts.py`) — new `InterruptKind.ASK_USER_QUESTION`, not a new pause mechanism |
| Package | New `app/clarify/` (mirrors `app/webfetch/`, `app/handoff/`): `models.py` (`ClarifyConfig`), `tools.py` (`make_clarify_tools`) |
| Namespace / tool name | Registered under namespace `clarify`, qualified name `clarify:ask_user_question` |
| Core vs deferred | **Core tool** — added to `core_tools` in all three shipped agents (`default`, `researcher`, `researcher_docker`), mirroring `handoff:request_handoff` |
| Config gate | `app/agents/<id>/clarify_policy.yaml` → `ClarifyConfig(enabled: bool = True, non_interactive_default: Literal["first_option"] = "first_option", max_questions: int = 4, max_options: int = 4)`. Missing file → defaults (feature on). `enabled: false` → tool never registered (invisible to discovery), same as webfetch/handoff |
| Headless default (`chat_once`/queue, no human) | Auto-pick each question's first option; tool returns a synthesized `ToolMessage` prefixed `"No human responded — proceeding with recommended defaults:"`. No change needed to `render_non_interactive` — logic lives entirely in the tool function, mirroring `request_handoff`'s `__queue__` fallback |
| Subagents (F09) | **Denied — by omission, no code/config change.** `resolve_child_allowed` (`app/subagents/orchestrator.py:102-115`) is an intersection of the child's *requested* tools (from its own `.agent.md` frontmatter) and the parent's rights: a tool the child never requests is never inherited, regardless of parent rights. `clarify:ask_user_question` is simply never added to `scout.agent.md` / `reflector.agent.md` / `solver.agent.md`'s `tools:`/`namespaces:` lists, so it's excluded automatically and fails safe if a future subagent's namespace list is widened carelessly (unlike an allow/deny list, omission needs no maintenance). Rationale: `orchestrator.py` awaits `child_graph.ainvoke` directly, not through `TurnRunner`'s interrupt-resume loop, so a child's interrupt would not reach the real user cleanly — subagents fold back one compact result and have no live user channel by design |
| Answer format returned to the agent | Plain-text summary (e.g. `"- Auth method: OAuth"`), not JSON — becomes the `ToolMessage` content directly, same as `request_handoff` returning the human's reply verbatim |

## Architecture

### Data models (`app/clarify/models.py`)

```python
class QuestionOption(BaseModel):
    label: str
    description: str = ""

class Question(BaseModel):
    header: str                      # short chip label, e.g. "Auth method"
    question: str
    options: list[QuestionOption]    # 2-4, enforced at tool-schema level
    multi_select: bool = False

class ClarifyConfig(BaseModel):
    enabled: bool = True
    non_interactive_default: Literal["first_option"] = "first_option"
    max_questions: int = 4
    max_options: int = 4
```

`ClarifyConfig` follows the exact webfetch/handoff pattern: loaded via
`load_clarify_config()` in `app/core/config.py`, exposed as
`AgentProfile.load_clarify_config()` (mirrors `agent_profiles.py:182-185`),
per-file root fallback via `self._resolve("clarify_policy.yaml")`.

### Tool (`app/clarify/tools.py`)

```python
def make_clarify_tools(cfg: ClarifyConfig) -> list[Tool]:
    @tool
    def ask_user_question(questions: list[Question]) -> str:
        """Ask the user 1-4 clarifying questions with 2-4 options each
        when a task is ambiguous or underspecified. Use before proceeding
        on unclear requirements, not for questions you can answer yourself
        from context."""
        req = request_ask_user_question(questions, cfg)   # new builder in interrupts.py
        resp = req  # raise_interrupt already invoked inside the builder, returns InterruptResponse

        if not resp.action or resp.action == "__best_effort__":
            lines = [f"- {q.header}: {q.options[0].label}" for q in questions]
            return "No human responded — proceeding with recommended defaults:\n" + "\n".join(lines)

        answers = resp.payload.get("answers", {})
        lines = [f"- {q.header}: {_format_answer(answers.get(q.header))}" for q in questions]
        return "\n".join(lines)

    return [ask_user_question]
```

`questions` is capped at `cfg.max_questions`/`cfg.max_options` by the tool's
own Pydantic validation (raises a `ToolMessage`-visible validation error if
exceeded, no silent truncation).

### Interrupt plumbing (`app/graph/interrupts.py`)

- New enum member: `InterruptKind.ASK_USER_QUESTION`.
- New builder, mirrors `request_handoff` (`:95-105`):
  ```python
  def request_ask_user_question(questions: list[Question], cfg: ClarifyConfig) -> InterruptResponse:
      req = InterruptRequest(
          kind=InterruptKind.ASK_USER_QUESTION,
          reason="Agent needs clarification",
          payload={"questions": [q.model_dump() for q in questions]},
          options=[],
          default_action="__best_effort__",
      )
      return raise_interrupt(req)
  ```
- Resume value shape: `InterruptResponse.payload = {"answers": {header: [selected labels] | "Other: <free text>"}}`. Multi-select answers are a list of labels; single-select is a one-element list; free text is the string `"Other: <text>"`.

### Front-end rendering — 3 places, one new branch each

**TUI** — new `QuestionModal` in `app/tui/modals.py`, pushed from `_approve`
(`app/tui/app.py:1049-1070`) exactly like `ApprovalModal` is today, keyed off
`req.kind == InterruptKind.ASK_USER_QUESTION`. Per question: a Textual
`RadioSet` (single-select) or a set of `Checkbox`es (multi-select), plus a
free-text `Input` for "Other" (toggled by selecting an implicit "Other"
option). A submit button collects all questions' answers into
`payload["answers"]` and dismisses with
`InterruptResponse(action="answered", payload={"answers": {...}})`. Esc
cancels → dismisses with `default_action` semantics (same safe-default
pattern as `ApprovalModal.action_cancel`, `:116-121`).

**REPL** — new branch in `render_interactive` (`interrupts.py:110-131`),
keyed off `req.kind`. Prints each question with numbered options; accepts
comma-separated numbers (multi-select) or a typed free-text line per
question. Blank input on a question falls through to that question's first
option (per-question default), consistent with the existing blank-input
behavior for `TOOL_PERMISSION`.

**`chat_once` / queue worker** — **no changes** to `render_non_interactive`
(`interrupts.py:134-146`). The `__best_effort__` sentinel is generic and
kind-agnostic already; all the "what does best-effort mean for this kind"
logic lives in the tool function itself, exactly as `request_handoff`
resolves its own `__queue__` fallback without any renderer changes.

### Registration (`app/tools/bootstrap.py`)

```python
ccfg = profile.load_clarify_config() if profile is not None else load_clarify_config()
if ccfg.enabled:
    for t in make_clarify_tools(ccfg):
        registry.register(t, "clarify")
```

Added to `core_tools` in `app/agents/default/tool_policy.yaml`,
`app/agents/researcher/tool_policy.yaml`, `app/agents/researcher_docker/tool_policy.yaml`.

### Subagent exclusion

No file changes needed. `clarify:ask_user_question` is simply never added to
any `.subagents/*.agent.md`'s `tools:`/`namespaces:` frontmatter, so
`resolve_child_allowed`'s intersection (child-requested ∩ parent-rights) never
includes it for `scout`, `reflector`, or `solver` — confirmed by inspecting
all three files, none use a namespace wildcard that would pull it in
implicitly.

## Testing

- **Unit** (`app/clarify/`): `ClarifyConfig` defaults/validation; tool-level
  headless best-effort formatting; answer-formatting for single-select,
  multi-select, and free-text "Other"; `max_questions`/`max_options`
  enforcement.
- **Interrupt round-trip**: a `raise_interrupt` → `Command(resume=...)` test
  mirroring existing F06/F07 interrupt tests, asserting the resume payload
  reaches the tool's return value unchanged.
- **TUI**: `QuestionModal` renders N questions with correct widget per
  `multi_select`, submit produces the expected `InterruptResponse.payload`
  shape (existing TUI test harness pattern, if one exists for `ApprovalModal`
  — reuse it).
- **REPL**: `render_interactive` new branch — numbered-option parsing,
  comma-separated multi-select parsing, blank-input default.
- **Registration**: `enabled: false` → tool absent from `ToolRegistry`
  (mirrors existing webfetch/handoff registration tests).
- **Subagent exclusion (regression)**: a test asserting
  `resolve_child_allowed(registry, get_subagent_profile("scout").load_tool_policy(), parent_rights)`
  excludes `clarify:ask_user_question` even when `parent_rights` includes it
  (i.e. the child's own policy must never gain it without an explicit,
  reviewed frontmatter change).

## Out of scope

- No changes to `render_non_interactive`'s signature or the shared
  `TurnRunner`/REPL/queue resume loops — they are kind-agnostic already and
  need no modification.
- No support for nested/conditional questions (a question whose options
  depend on a previous answer) — matches Claude Code's flat batch shape.
- No persistence of past answers across turns/threads beyond what already
  lands in message history via the `ToolMessage`.
