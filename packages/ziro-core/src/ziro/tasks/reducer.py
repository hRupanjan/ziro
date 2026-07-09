"""Replace-by-id reducer for the todo list.

Mirrors ``ReplaceActiveTools`` / ``_merge_unique`` (ziro/graph/state.py): a custom
list reducer that normally merges incremental per-id updates, plus a sentinel
dataclass that signals full replacement. The merge key here is ``id`` (active_tools
merges by string value; todos merge by ``id``).

Leaf module: imports only ``Todo`` from ``models``; nothing from the graph layer,
so ``state.py`` can import ``_merge_todos`` with no import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union, cast

from ziro.tasks.models import Todo


@dataclass
class ReplaceTodos:
    """Full-list replacement, bypassing the per-id merge.

    Used by write_todos when the model rewrites the whole plan (Deep-Agents style),
    and to clear the list. Mirrors ReplaceActiveTools for active_tools.
    """

    todos: list[Todo]


def _merge_todos(old: list[Todo], new: Union[list[Todo], ReplaceTodos]) -> list[Todo]:
    """Replace-by-id reducer for the todo list.

    - ReplaceTodos(...) -> return its list verbatim (full plan rewrite / clear),
      dropping any item lacking an ``id``.
    - list[Todo]        -> upsert each by ``id``: an incoming item with an existing
                          id field-patches that item in place (preserving order);
                          a new id is appended. Items already present and not
                          mentioned are left untouched.

    Mirrors ``_merge_unique``'s accept-list-or-sentinel contract. Does not mutate
    ``old``.
    """
    if isinstance(new, ReplaceTodos):
        return [t for t in new.todos if isinstance(t, dict) and t.get("id")]
    by_id = {t["id"]: i for i, t in enumerate(old) if t.get("id")}
    result = list(old)
    for item in new:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        tid = item["id"]
        if tid in by_id:
            merged = cast(Todo, {**result[by_id[tid]], **item})  # field-level patch
            result[by_id[tid]] = merged
        else:
            by_id[tid] = len(result)
            result.append(item)
    return result
