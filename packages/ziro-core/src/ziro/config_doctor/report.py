"""What ``ziro config doctor`` found."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    """One problem. ``line`` is 1-based (None when unknown); ``path`` is the dotted
    key inside the file (``""`` for the whole file); ``effect`` is what Ziro does
    about it at runtime."""

    file: str
    line: int | None
    layer: str
    severity: Severity
    path: str
    message: str
    effect: str


@dataclass
class Report:
    files_checked: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(i.severity == "error" for i in self.issues)

    @property
    def warnings(self) -> int:
        return sum(i.severity == "warning" for i in self.issues)

    @property
    def has_errors(self) -> bool:
        return self.errors > 0

    def to_json(self) -> dict[str, object]:
        return {
            "files_checked": self.files_checked,
            "errors": self.errors,
            "warnings": self.warnings,
            "issues": [asdict(i) for i in self.issues],
        }
