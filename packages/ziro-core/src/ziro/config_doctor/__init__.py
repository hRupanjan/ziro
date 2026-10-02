"""``ziro config doctor``: find and explain problems in Ziro's config files.

Read-only. Validates every config file Ziro reads with the same models the
loaders use, strict about unknown keys, and says what the runtime does about
each problem.

Design: docs/superpowers/specs/2026-10-02-config-doctor-design.md
"""
from __future__ import annotations

from ziro.config_doctor.locate import Parsed, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Report
from ziro.config_doctor.validate import Problem, strict_problems, with_backend_types

__all__ = [
    "Issue", "Parsed", "Problem", "Report",
    "error_line", "parse", "resolve", "strict_problems", "with_backend_types",
]
