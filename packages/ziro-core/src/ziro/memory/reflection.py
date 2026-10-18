"""Memory consolidation pass (Factory pattern, mirrors compaction/summarizer.py).

A factory returning a runnable, fed a **clean, tool-free LLM** (see
``ziro.core.config.get_reflection_llm``). A tool-bound LLM could emit tool calls
instead of JSON; the reasoning LLM adds latency the pass doesn't need.

The reflector never deletes — it only rewrites the structured record set
(merge / supersede / re-rank). Any parse failure is a no-op that returns the
originals unchanged, so the pass can never lose facts to a bad response.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from ziro.graph.state import extract_text
from ziro.memory.models import MemoryConfig, MemoryRecord

REFLECT_PROMPT = """\
You are curating a user's long-term memory. Given the current records (each with an
id and the fact text), return a consolidated JSON array. Rules:
- Merge records stating the same fact into ONE canonical record (keep the clearest id).
- If a newer record contradicts an older one, mark the OLDER as superseded_by the newer id.
- Assign each surviving record a salience in [0,1]: 1.0 = load-bearing identity/preference/
  constraint; 0.2 = trivia. Do NOT invent facts. Do NOT delete, only merge/supersede/rank.

Current records (JSON):
{records}

Return ONLY a JSON array of objects: {{"id","content","salience","superseded_by"}}."""

ReflectFn = Callable[[list[MemoryRecord]], list[MemoryRecord]]


def _strip_fence(text: str) -> str:
    """Strip a Markdown code fence (```json ... ```), if present."""
    t = text.strip()
    if t.startswith("```"):
        # Drop the opening fence line and a trailing fence.
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.rstrip().endswith("```"):
            t = t.rstrip()[: -3]
    return t.strip()


def make_reflector(reflect_llm, cfg: MemoryConfig) -> ReflectFn:
    """``reflect(records) -> consolidated records``.

    ``reflect_llm`` is a clean, tool-free / reasoning-off chat model.
    """

    def reflect(records: list[MemoryRecord]) -> list[MemoryRecord]:
        payload = [
            {
                "id": r.id,
                "content": r.content,
                "salience": r.salience,
                "superseded_by": r.superseded_by,
            }
            for r in records
        ]
        prompt = REFLECT_PROMPT.format(records=json.dumps(payload, ensure_ascii=False))
        resp = reflect_llm.invoke(prompt)
        text = extract_text(getattr(resp, "content", resp)).strip()
        try:
            parsed = json.loads(_strip_fence(text))
        except Exception:  # noqa: BLE001 — parse failure → no-op, keep originals
            return records
        if not isinstance(parsed, list):
            return records
        by_id = {r.id: r for r in records}
        for obj in parsed:
            if not isinstance(obj, dict):
                continue
            rid = obj.get("id")
            if rid in by_id:
                rec = by_id[rid]
                rec.content = obj.get("content", rec.content)
                try:
                    rec.salience = float(obj.get("salience", rec.salience))
                except (TypeError, ValueError):
                    pass
                rec.superseded_by = obj.get("superseded_by") or rec.superseded_by
                # Provenance is retained (C1 review note M1): ``source`` is not
                # rewritten here, so an imported/extracted record keeps its own
                # origin through maintenance instead of being normalized away.
        return list(by_id.values())

    return reflect
