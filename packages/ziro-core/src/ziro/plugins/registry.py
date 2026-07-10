"""In-memory enumeration of installed plugins (F32). Surfacing into the running
subsystems is F33; this only holds and filters the canonical models."""

from __future__ import annotations

from ziro.plugins.models import Plugin, PluginComponent


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: list[Plugin] = []

    def add(self, plugin: Plugin) -> None:
        self._plugins.append(plugin)

    def plugins(self) -> list[Plugin]:
        return list(self._plugins)

    def enabled(self) -> list[Plugin]:
        return [p for p in self._plugins if p.enabled]

    def components(self, kind: str) -> list[tuple[Plugin, PluginComponent]]:
        out: list[tuple[Plugin, PluginComponent]] = []
        for p in self.enabled():
            for c in p.components:
                if c.kind == kind:
                    out.append((p, c))
        return out
