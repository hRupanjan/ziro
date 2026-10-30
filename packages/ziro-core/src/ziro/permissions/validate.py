"""Config-load security invariants (advisory R1/R2/R4).

Checked once at graph build (``build_graph``), not on the hot path. Two postures:

- **warn** (default): a violation is logged loudly via loguru but the build
  proceeds — so the shipped ``researcher`` (deliberate allow-only shell for
  non-interactive trusted-dev use) still runs.
- **strict** (``ZIRO_STRICT_SECURITY=1`` or ``strict=True``): a hard violation
  raises ``InsecureAgentConfig`` and refuses to build.

The invariants:

- **R1** — if ``shell:run_shell`` is registered and the permission policy resolves
  it to ``allow`` (not ``ask``/``deny``), a prompt-injected instruction becomes
  arbitrary host command execution with no human in the loop.
- **R2/R4** — an agent that ingests untrusted content (web_fetch / RAG / MCP) while
  filesystem confinement is off, or while writes resolve to ``allow`` (not gated by
  ``ask``), lets an injection read/write outside the intended boundary.
"""

from __future__ import annotations

import os

from ziro.permissions.policy import evaluate

# Tool namespaces that fold untrusted third-party text into the context window.
_UNTRUSTED_NS = {"webfetch", "rag"}
# Local namespaces that are trusted-by-construction; anything else registered is
# treated as an MCP server (untrusted third-party per the threat model).
_TRUSTED_LOCAL_NS = {
    "rag",
    "memory",
    "tasks",
    "fs",
    "fs_write",
    "handoff",
    "clarify",
    "shell",
    "webfetch",
    "subagent",
    "system",
}


class InsecureAgentConfig(ValueError):
    """Raised (strict mode only) when an agent config violates a security invariant."""


def _strict_default() -> bool:
    return os.environ.get("ZIRO_STRICT_SECURITY", "").strip().lower() in {"1", "true", "yes", "on"}


def _has_untrusted_content(namespaces: set[str]) -> bool:
    """True when the registry exposes any tool that folds untrusted text into
    context: web_fetch, RAG, or ANY MCP server (a namespace outside the trusted
    local set)."""
    if _UNTRUSTED_NS & namespaces:
        return True
    return bool(namespaces - _TRUSTED_LOCAL_NS)  # any MCP namespace


def validate_agent_security(profile, registry, *, strict: bool | None = None) -> list[str]:
    """Check the R1/R2/R4 invariants for a built agent. Returns the list of
    violation messages (also logged). In strict mode the first hard violation
    (R1, or confine-off-with-untrusted) raises ``InsecureAgentConfig``."""
    from loguru import logger

    if strict is None:
        strict = _strict_default()

    ns = set(registry.namespaces()) if registry is not None else set()
    agent_id = getattr(profile, "agent_id", "?")
    policy = profile.load_permissions()
    fs = profile.load_fs_config()
    untrusted = _has_untrusted_content(ns)

    violations: list[str] = []
    hard: list[str] = []

    # R1 — shell registered but resolves to allow (no HITL).
    if "shell" in ns:
        d = evaluate(policy, "shell:run_shell", "local", set(), set())
        if d.action == "allow":
            msg = (
                f"[R1] agent '{agent_id}': shell:run_shell resolves to 'allow' "
                f"(reason: {d.reason}), so a prompt injection becomes host command "
                f"execution with no human approval. Add 'shell:run_shell' to "
                f"permissions.yaml `ask:` (precedence ask > allow)."
            )
            violations.append(msg)
            hard.append(msg)

    # R2/R4 — untrusted content + filesystem boundary weakened.
    if untrusted and not fs.confine:
        msg = (
            f"[R2/R4] agent '{agent_id}': fs confine=false while untrusted-content "
            f"tools (web_fetch/RAG/MCP) are enabled, so an injection can read/write "
            f"outside the project root. Set fs_policy.yaml `confine: true`."
        )
        violations.append(msg)
        hard.append(msg)

    if untrusted and fs.allow_write and "fs_write" in ns:
        dw = evaluate(policy, "fs_write:write_file", "local", set(), set())
        if dw.action == "allow":
            msg = (
                f"[R2/R4] agent '{agent_id}': file writes resolve to 'allow' "
                f"(reason: {dw.reason}) with untrusted content enabled, so an injection "
                f"can write anywhere in the project root unprompted. Add 'fs_write:*' "
                f"to permissions.yaml `ask:`."
            )
            violations.append(msg)  # warn-only: still gated by deny_paths + confine

    for v in violations:
        logger.warning("insecure agent config: {}", v)

    if strict and hard:
        raise InsecureAgentConfig(
            "strict security mode (ZIRO_STRICT_SECURITY): "
            + " | ".join(hard)
        )
    return violations
