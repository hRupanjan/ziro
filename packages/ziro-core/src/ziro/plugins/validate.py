"""``ziro plugin validate``: a pure, read-only analysis of a plugin or marketplace tree.

Strict checks layered on PR 1's lenient parser (D19: standalone, no ``ziro config doctor``
integration). The plugin tree is untrusted input: the validator never executes plugin code,
never extracts a bundle, never runs a hook or a monitor and never raises on hostile input;
a crash becomes a reported error. Messages are built from ASCII literals plus the user's
own names and paths; the renderer sanitizes those before printing.

Reserved plugin names come only from the vendor policy (D102): this module holds no
vendor name of its own.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ziro.plugins.vendor_policy import load_vendor_policy

Level = Literal["error", "warning", "note"]
Result = Literal["passed", "passed_with_warnings", "failed"]

SUMMARY: dict[Result, str] = {
    "passed": "Validation passed",
    "passed_with_warnings": "Validation passed with warnings",
    "failed": "Validation failed",
}
_RANK: dict[Result, int] = {"passed": 0, "passed_with_warnings": 1, "failed": 2}


@dataclass(frozen=True)
class Finding:
    level: Level
    message: str


@dataclass
class ValidationReport:
    kind: Literal["plugin", "marketplace"]
    path: Path
    name: str = ""
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: Level, message: str) -> None:
        """Record a finding; a message already present keeps its first level."""
        if all(f.message != message for f in self.findings):
            self.findings.append(Finding(level, message))

    def _of(self, level: Level) -> list[str]:
        return [f.message for f in self.findings if f.level == level]

    @property
    def errors(self) -> list[str]:
        return self._of("error")

    @property
    def warnings(self) -> list[str]:
        return self._of("warning")

    @property
    def notes(self) -> list[str]:
        return self._of("note")

    def result(self, *, strict: bool = False) -> Result:
        if self.errors or (strict and self.warnings):
            return "failed"
        return "passed_with_warnings" if self.warnings else "passed"


def overall(reports: Sequence[ValidationReport], *, strict: bool = False) -> Result:
    """The worst result of the reports (``passed`` for none)."""
    worst: Result = "passed"
    for r in reports:
        res = r.result(strict=strict)
        if _RANK[res] > _RANK[worst]:
            worst = res
    return worst


_SEP_RUN = re.compile(r"[\s_.\-]+")
_BAD_CHARS = re.compile(r"[\s@:/\\\x00-\x1f\x7f‎‏‪-‮⁦-⁩]")
_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def check_name(name: str, *, what: str = "Plugin", reserved: bool = True) -> list[Finding]:
    """The name rules: characters and reserved names are errors, non-kebab and a brand word
    elsewhere are warnings. ``what`` words the empty, character and kebab messages."""
    if not name.strip():
        return [Finding("error", f"{what} name is empty")]
    out: list[Finding] = []
    if _BAD_CHARS.search(name):
        out.append(Finding("error", f'{what} name "{name}" must not contain spaces, "@", ":", '
                                    "path separators, control or bidi characters"))
    if reserved:
        rules = load_vendor_policy().reserved_plugin_names  # D102: the only source of vendor names
        norm = _SEP_RUN.sub("-", name.strip().lower()).strip("-")
        words = set(norm.split("-"))
        if (norm in rules.error_exact or norm.startswith(rules.error_prefixes)
                or ("official" in words and words & rules.official_with)):
            out.append(Finding("error", f'Plugin name "{name}" is reserved: it passes as one of Anthropic\'s own'))
        elif words & rules.warning_words:
            out.append(Finding("warning", f'Plugin name "{name}" reads as one of Anthropic\'s own'))
    if not _KEBAB.match(name):
        out.append(Finding("warning", f'{what} name "{name}" is not kebab-case '
                                      "(lowercase letters, digits and single hyphens)"))
    return out
