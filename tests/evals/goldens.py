"""Raw golden loader for the TUI harness.

Reads the same .dataset.json the DeepEval suites use, but returns plain dicts so
the harness-only fields (hitl, snapshot, forbidden_tools) survive. DeepEval's
Golden model would drop them."""

from __future__ import annotations

import json
import os
from pathlib import Path

_DEFAULT = Path(__file__).with_name(".dataset.json")


def load_goldens(path: str | None = None, limit: int = 0) -> list[dict]:
    data = json.loads(Path(path or _DEFAULT).read_text(encoding="utf-8"))
    goldens = data if isinstance(data, list) else data.get("goldens", data)
    n = limit or int(os.getenv("ZIRO_EVAL_LIMIT", "0"))
    return goldens[:n] if n else goldens
