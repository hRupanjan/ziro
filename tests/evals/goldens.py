"""Raw golden loader for the TUI harness.

Returns plain dicts so the harness-only fields (hitl, snapshot,
forbidden_tools, harness_turns) survive; DeepEval's Golden model would drop
them. Reads .dataset.json by default, or the dataset named in
ZIRO_EVAL_DATASET (e.g. .dataset_multiturn.json for the conversational
goldens)."""

from __future__ import annotations

import json
import os
from pathlib import Path

_DEFAULT = Path(__file__).with_name(".dataset.json")


def _drivable(g: dict) -> dict | None:
    """Normalize a raw golden for the TUI harness, or drop it.

    Multi-turn goldens carry their turn script under `harness_turns`: a
    harness-only key, because `turns` is a real ConversationalGolden field
    that DeepEval's -p simulator seeds conversation history from, so it cannot
    be reused here. Rename it to the `turns` the driver and scorer already
    read. A golden with neither a single `input` nor a turn script is a
    prose-only scenario (DeepEval -p path only) and is not TUI-drivable, so
    drop it."""
    if "harness_turns" in g:
        g = {**g, "turns": g["harness_turns"]}
    if "input" in g or g.get("turns"):
        return g
    return None


def load_goldens(path: str | None = None, limit: int = 0) -> list[dict]:
    src = path or os.getenv("ZIRO_EVAL_DATASET") or _DEFAULT
    data = json.loads(Path(src).read_text(encoding="utf-8"))
    raw = data if isinstance(data, list) else data.get("goldens", data)
    goldens = [d for g in raw if (d := _drivable(g)) is not None]
    n = limit or int(os.getenv("ZIRO_EVAL_LIMIT", "0"))
    return goldens[:n] if n else goldens
