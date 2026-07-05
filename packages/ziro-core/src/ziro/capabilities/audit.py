"""Capability-op audit sink (F21) — mirrors the F10 shell-audit shape.

Append-only JSON lines at ``<workspace data>/audit/capability-audit.jsonl`` (dev)
plus an optional prod ``tool_audit`` row. Best-effort: a sink failure never breaks
a capability op (the manager wraps this in a try/except too).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from ziro.core.paths import resolve_workspace_data_dir


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(op: str, result: Any, profile_id: str) -> dict[str, Any]:
    steps = getattr(result, "steps", [])
    state = result.state
    return {
        "ts": _now_iso(),
        "phase": "capability",
        "op": op,
        "capability": result.id,
        "agent_id": profile_id,
        "ready": state.ready,
        "deps_present": state.deps_present,
        "models_present": state.models_present,
        "enabled": state.enabled,
        "steps": [{"kind": s.kind, "detail": s.detail, "ok": s.ok} for s in steps],
    }


def log_capability_op(op: str, result: Any, *, profile_id: str) -> None:
    record = _record(op, result, profile_id)
    try:
        audit_dir = resolve_workspace_data_dir() / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        with (audit_dir / "capability-audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("capability-audit file write failed: {}", exc)
    if os.environ.get("DATABASE_URL"):
        _write_prod(record)


def _write_prod(record: dict[str, Any]) -> None:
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
                (record.get("phase", "capability"), json.dumps(record)),
            )
    except Exception as exc:  # pragma: no cover - prod-only path
        logger.warning("capability-audit DB write failed (kept JSONL line): {}", exc)
