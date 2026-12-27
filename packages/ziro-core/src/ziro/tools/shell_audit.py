"""Audit sink for F10 ``run_shell`` — pre_tool intent + post_tool outcome hooks.

Wired declaratively from a per-agent ``hooks.yaml`` (``python:`` dotted paths):

    - name: shell-audit-intent
      event: pre_tool
      matcher: "*run_shell"          # the model calls it unqualified, so glob the suffix
      python: ziro.tools.shell_audit:log_intent
    - name: shell-audit-outcome
      event: post_tool
      matcher: "*run_shell"
      python: ziro.tools.shell_audit:log_outcome

Both callables take a ``HookContext`` and return ``None`` (convention: allow) — they
are pure side-effect recorders, never a gate. A blocked / timed-out / errored
command is the most security-relevant record, so the outcome hook classifies the
tool-result string and logs the same fields regardless.

Sink: append-only JSON lines at ``data/audit/shell-audit.jsonl`` (dev). When
``DATABASE_URL`` is set (prod), the same record is ALSO appended to a ``tool_audit``
row — best-effort, never raising into the turn. See ``docs/audit-log.md``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from ziro.core.paths import resolve_workspace_data_dir

if TYPE_CHECKING:
    from ziro.hooks.models import HookContext

# Tests point these at a temp dir; unset, the sink follows the data dir (it can move after import).
_AUDIT_DIR: Path | None = None
_AUDIT_FILE: Path | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write(record: dict[str, Any]) -> None:
    """Append one JSON line to the dev sink; mirror to prod table if configured.

    Any failure is swallowed — auditing must never crash a turn.
    """
    try:
        audit_dir = _AUDIT_DIR or resolve_workspace_data_dir() / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        with (_AUDIT_FILE or audit_dir / "shell-audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("shell-audit file write failed: {}", exc)
    if os.environ.get("DATABASE_URL"):
        _write_prod(record)


def _write_prod(record: dict[str, Any]) -> None:
    """Append-only ``tool_audit`` row so the trail survives restarts (prod).

    Lazy import + best-effort: a DB hiccup degrades to the JSONL line, never a
    failed turn. The table is created on first use.
    """
    try:
        import psycopg

        url = os.environ["DATABASE_URL"]
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS tool_audit ("
                "  id BIGSERIAL PRIMARY KEY,"
                "  ts TIMESTAMPTZ NOT NULL DEFAULT now(),"
                "  phase TEXT NOT NULL,"
                "  record JSONB NOT NULL)"
            )
            conn.execute(
                "INSERT INTO tool_audit (phase, record) VALUES (%s, %s)",
                (record.get("phase", "?"), json.dumps(record)),
            )
    except Exception as exc:  # pragma: no cover - prod-only path
        logger.warning("shell-audit DB write failed (kept JSONL line): {}", exc)


def _ctx_ids(ctx: "HookContext") -> dict[str, Any]:
    cfg = getattr(ctx, "config", None) or {}
    return {
        "user_id": cfg.get("user_id"),
        "agent_id": cfg.get("agent_id"),
        "thread_id": cfg.get("thread_id"),
    }


def _sandbox_name(ctx: "HookContext") -> str | None:
    """The agent's resolved sandbox backend, or ``None`` in host mode.

    Loaded per call: the hook context carries the agent id, not the config, and
    a rebuild can change which backend the agent runs under."""
    from ziro.sandbox.select import sandbox_name

    cfg = getattr(ctx, "config", None) or {}
    return sandbox_name(cfg.get("agent_id"))


def log_intent(ctx: "HookContext") -> None:
    """pre_tool: record the command + cwd a shell call is about to run."""
    args = getattr(ctx, "tool_args", None) or {}
    record = {
        "ts": _now_iso(),
        "phase": "intent",
        "tool": getattr(ctx, "tool_name", None),
        "command": args.get("command"),
        "cwd": args.get("cwd"),
        "sandbox": _sandbox_name(ctx),
        **_ctx_ids(ctx),
    }
    _write(record)
    logger.info("shell-audit intent: {}", record.get("command"))


def _classify(result_text: str) -> str:
    if result_text.startswith("Error: sandbox unavailable"):
        return "sandbox_unavailable"
    if result_text.startswith("[blocked:"):
        return "blocked"
    if result_text.startswith("[timeout:"):
        return "timeout"
    if result_text.startswith("[error:"):
        return "error"
    return "ran"


def log_outcome(ctx: "HookContext") -> None:
    """post_tool: record exit status, output size, and outcome classification."""
    result = getattr(ctx, "tool_result", None)
    text = getattr(result, "content", None)
    if not isinstance(text, str):
        text = str(result if text is None else text)

    exit_code: int | None = None
    first = text.splitlines()[0] if text else ""
    if first.startswith("exit_code="):
        try:
            exit_code = int(first.split("=", 1)[1])
        except ValueError:
            exit_code = None

    args = getattr(ctx, "tool_args", None) or {}
    record = {
        "ts": _now_iso(),
        "phase": "outcome",
        "tool": getattr(ctx, "tool_name", None),
        "command": args.get("command"),
        "outcome": _classify(text),
        "exit_code": exit_code,
        "bytes_out": len(text.encode("utf-8", "replace")),
        "truncated": "...truncated" in text,
        "sandbox": _sandbox_name(ctx),
        **_ctx_ids(ctx),
    }
    _write(record)
    logger.info(
        "shell-audit outcome: {} exit={}", record["outcome"], record["exit_code"]
    )
