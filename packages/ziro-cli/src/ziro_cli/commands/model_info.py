"""``/model info``: the active model's capability record (F43), shared by the
REPL handler and the TUI."""

from __future__ import annotations

from dataclasses import fields

from rich.markup import escape

from ziro.llm.capabilities import ModelCapabilities, model_capabilities, provider_name
from ziro.llm.model_tiers import resolve_tier_model_source
from ziro.state.env_store import MODEL_TIERS


def _show(value: bool | int | None) -> str:
    if value is None:
        return "?"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def model_info_lines(model: str, provider: str | None, thread: str | None = None) -> list[str]:
    """``Model: {model} ({provider})`` then ``  {field}: {value} ({source})`` per
    field, then ``Tiers ({provider}):`` and ``  {tier}: {model} ({source})`` per tier."""
    rec = model_capabilities(model, provider, thread)
    name = provider_name(provider)
    lines = [f"Model: {escape(model)} ({escape(name)})"]
    for f in fields(ModelCapabilities):
        if f.name != "sources":
            value = escape(_show(getattr(rec, f.name)))
            lines.append(f"  {f.name}: {value} ({rec.sources[f.name]})")
    lines.append(f"Tiers ({escape(name)}):")
    for tier in MODEL_TIERS:
        tier_model, source = resolve_tier_model_source(tier, name)
        lines.append(f"  {tier}: {escape(tier_model)} ({escape(source)})")
    return lines
