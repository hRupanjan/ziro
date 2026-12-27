"""Data shapes for the Tool Permission System (F06).

The policy is *data* (Pydantic), evaluated by the pure ``evaluate`` function in
``policy.py``. Swapping policy = editing ``permissions.yaml``, not code — mirroring
the ``guardrails_policy.yaml`` / ``GuardrailBackend`` split.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Action = Literal["allow", "deny", "ask"]
Scope = Literal["once", "thread", "always"]


class PermissionRule(BaseModel):
    pattern: str  # glob over qualified name, e.g. "playwright:*", "*:browser_*"
    action: Action


CommandAction = Literal["allow", "sandbox", "ask_once", "ask", "deny"]
CommandCategory = Literal[
    "read", "write", "delete", "install", "network", "secrets", "system", "outside", "other"]


class CommandCategories(BaseModel):
    """What to do with each kind of shell command."""

    model_config = ConfigDict(extra="forbid")

    read: CommandAction = Field(default="allow", description="Known read-only commands (ls, cat, rg, git status).")
    write: CommandAction = Field(
        default="allow", description="Creates or changes files inside the project or the scratch folder.")
    delete: CommandAction = Field(default="ask", description="Deletes or truncates files, or overwrites one by a move.")
    install: CommandAction = Field(
        default="ask", description="Package managers that install or run packages (pip, npm, npx, uvx, brew).")
    network: CommandAction = Field(default="ask", description="Uses the network (curl, wget, ssh, git clone/fetch/pull/push).")
    secrets: CommandAction = Field(default="ask", description="Reads or prints credentials, key files or the environment.")
    system: CommandAction = Field(
        default="ask", description="Changes the machine: sudo, services, users, chmod, kill, registry, schedulers.")
    outside: CommandAction = Field(
        default="ask", description="Writes outside the project and the scratch folder, redirects included.")
    other: CommandAction = Field(
        default="sandbox", description="Everything not recognised, including inline code and scripts.")


class CommandRule(BaseModel):
    """One user rule for a shell command."""

    model_config = ConfigDict(extra="forbid")

    match: str = Field(
        min_length=1, description="Glob for ONE simple command, such as `npm run *`. It never covers a whole `a && b` line.")
    action: CommandAction = Field(description="What to do with a command that matches.")


class CommandRules(BaseModel):
    """Rules for the commands an agent runs in the shell. They only tighten the permission verdict."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="Turns the rules on. Off: a command is judged by the tool's permission only.")
    categories: CommandCategories = Field(
        default_factory=CommandCategories,
        description="Action per kind of command: allow, sandbox (run this call in the OS sandbox; "
                    "no_sandbox says what happens where none can start), ask_once (once per conversation), ask (every time) or deny.")
    no_sandbox: Literal["ask_once", "ask", "allow", "deny"] = Field(
        default="ask_once",
        description="What happens to a command whose action is sandbox where no sandbox can start: ask_once (once per "
                    "conversation; refused when nobody can answer), ask (every time), allow (run it on this machine "
                    "without asking, also when nobody is there) or deny.")
    rules: list[CommandRule] = Field(
        default=[], description="Your own rules, checked before the categories; the first match wins.")


class PermissionPolicy(BaseModel):
    """Per-agent permission policy loaded from ``permissions.yaml``.

    Defaults are intentionally backward-compatible: with no rules and no MCP/shell
    tools the net effect is "everything allowed" (today's behavior). The only
    teeth in the default policy is ``dangerous_default_deny=["shell:*"]`` — a
    precondition for plan 10 (Shell Execution).
    """

    version: str = "1"
    enabled: bool = True  # master flag: false → every tool allowed (today's behavior)
    default_action: Action = "allow"  # verdict when no rule and no grant matches
    deny: list[str] = []  # globs forced to deny (highest precedence)
    ask: list[str] = []  # globs requiring approval
    allow: list[str] = []  # globs explicitly allowed (lowest precedence)
    # always-deny unless explicitly allow-listed — even a remembered grant can't lift it
    dangerous_default_deny: list[str] = ["shell:*"]
    # MCP tools (third-party servers, untrusted per the threat model) default to
    # `ask` (HITL) instead of falling through to ``default_action`` — so a newly
    # connected server's tools can't run silently. An explicit ``allow`` glob still
    # allows a specific MCP tool; set false to restore old default_action behavior.
    mcp_default_ask: bool = True
    remember_default_scope: Scope = "thread"  # default remembered scope on approval
    commands: CommandRules = Field(
        default_factory=CommandRules, description="Rules for shell commands, by what the command does.")

    @field_validator("deny", "ask", "allow", "dangerous_default_deny")
    @classmethod
    def _nonempty(cls, v: list[str]) -> list[str]:
        return [g for g in v if g and g.strip()]


class PermissionDecision(BaseModel):
    action: Action
    reason: str = ""
    scope: Scope = "once"  # only meaningful for the ask→approved path
    matched_pattern: str = ""


class PermissionRequest(BaseModel):
    """Interrupt payload describing the tool awaiting human approval."""

    qualified_name: str
    namespace: str
    source: Literal["local", "mcp"]
    args_preview: dict  # redacted/truncated tool args for the human


class PermissionResume(BaseModel):
    """Resume payload produced by the HITL driver (plan 02)."""

    approved: bool
    scope: Scope = "once"
