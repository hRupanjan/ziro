"""Per-agent, config-driven execution modes (overlay on the F06 permission layer)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic.json_schema import SkipJsonSchema

Preset = Literal["passthrough", "readonly", "confirm", "auto", "accept_edits"]
BadgeColor = Literal["steel", "amber", "red", "muted"]


class ModeSpec(BaseModel):
    name: str
    label: str | None = None
    preset: Preset = "passthrough"
    deny: list[str] = []
    ask: list[str] = []
    allow: list[str] = []
    plan_gate: bool = False
    exec_mode: str = ""
    note: str = ""
    badge_color: BadgeColor | None = None
    ask_denies: SkipJsonSchema[bool] = False  # a subagent's `dontAsk` (F45): an ask resolves to deny; never in a file

    def badge(self) -> str:
        return self.label or self.name.upper()


class ModesConfig(BaseModel):
    version: str = "1"
    enabled: bool = False
    modes: list[ModeSpec] = []
    default: str = ""
    mutating_globs: list[str] = ["fs_write:*", "shell:*"]

    def by_name(self, name: str) -> ModeSpec | None:
        return next((m for m in self.modes if m.name == name), None)

    def default_name(self) -> str:
        if self.default and self.by_name(self.default):
            return self.default
        return self.modes[0].name if self.modes else "normal"

    def start_name(self) -> str:
        """The mode of a thread with none stored."""
        return self.default_name() if self.enabled else "normal"

    def next_name(self, current: str) -> str:
        names = [m.name for m in self.modes]
        if current not in names:
            return self.default_name()
        return names[(names.index(current) + 1) % len(names)]

    def has_plan_gate(self) -> bool:
        return any(m.plan_gate for m in self.modes)
