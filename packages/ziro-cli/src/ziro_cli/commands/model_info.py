"""``/model info``: the active model's capability record (F43), shared by the
REPL handler and the TUI."""

from __future__ import annotations

from dataclasses import fields

from rich.markup import escape

from ziro.llm.capabilities import ModelCapabilities, model_capabilities, provider_name


def _show(value: bool | int | None) -> str:
    if value is None:
        return "?"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def model_info_lines(model: str, provider: str | None, thread: str | None = None) -> list[str]:
    """``Model: {model} ({provider})`` then ``  {field}: {value} ({source})`` per field."""
    rec = model_capabilities(model, provider, thread)
    lines = [f"Model: {escape(model)} ({escape(provider_name(provider))})"]
    for f in fields(ModelCapabilities):
        if f.name != "sources":
            value = escape(_show(getattr(rec, f.name)))
            lines.append(f"  {f.name}: {value} ({rec.sources[f.name]})")
    return lines
