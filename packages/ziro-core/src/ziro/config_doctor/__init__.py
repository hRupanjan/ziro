"""``ziro config doctor``: find and explain problems in Ziro's config files.

Read-only. Validates every config file Ziro reads with the same models the
loaders use, strict about unknown keys, and says what the runtime does about
each problem.

Design: docs/superpowers/specs/2026-10-02-config-doctor-design.md
"""
from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Iterable, Iterator

from ziro.config_doctor.locate import Parsed, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Report
from ziro.config_doctor.validate import Problem, strict_problems, with_backend_types

__all__ = [
    "Issue", "Parsed", "Problem", "Report",
    "error_line", "parse", "resolve", "run_doctor", "strict_problems", "with_backend_types",
]


@contextlib.contextmanager
def _quiet() -> Iterator[None]:
    # Validators log (loguru and stdlib) while the doctor checks; the report is
    # the only output.
    from loguru import logger as loguru_logger

    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    loguru_logger.disable("ziro")
    try:
        yield
    finally:
        logging.disable(previous)
        loguru_logger.enable("ziro")


def run_doctor(*, extra_checks: Iterable[Callable[[], tuple[int, list[Issue]]]] = ()) -> Report:
    """Check every config file Ziro reads. ``extra_checks`` each return
    ``(files checked, issues)`` (the CLI adds themes, which live in ``ziro_cli``)."""
    from ziro.config_doctor.checks import (
        CHECKS,
        Context,
        check_custom_providers,
        check_data_location,
        check_mcp_env,
        check_plugin_mcp,
        check_registry_default,
        check_sandbox,
        check_scratch_root,
        dedupe,
    )
    from ziro.config_doctor.discover import discover

    with _quiet():
        files, agents = discover()
        ctx = Context(agents, files)
        report = Report(files_checked=len(files))
        for f in files:
            report.issues += dedupe(CHECKS[f.kind](f, ctx))
        registry = next((f for f in files if f.kind == "registry"), None)
        if registry is not None:
            report.issues += check_registry_default(registry, ctx)
        report.issues += check_plugin_mcp()
        report.issues += check_mcp_env()
        report.issues += check_data_location()
        report.issues += check_custom_providers()
        report.issues += check_scratch_root()
        report.issues += dedupe(check_sandbox(agents, files))
        for check in extra_checks:
            count, issues = check()
            report.files_checked += count
            report.issues += dedupe(issues)
    return report
