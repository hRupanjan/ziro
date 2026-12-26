"""``ziro config doctor``: find and explain problems in Ziro's config files.

The engine is ``ziro.config_doctor``; this adds the theme check (themes live in
``ziro_cli``), the report renderer and the exit code (0 clean or warnings only,
1 on any error, 2 on a usage error).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ziro.config_doctor import Issue, Report, error_line, parse, resolve, run_doctor, strict_problems
from ziro.config_doctor import effects as E


def _theme_issues(path: Path, layer: str) -> list[Issue]:
    from ziro_cli.tui.theme import _SLOTS, PaletteModel
    import yaml

    def issue(line: int | None, where: str, message: str, effect: str) -> Issue:
        return Issue(str(path), line, layer, "error", where, message, effect)

    try:
        parsed = parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [issue(None, "", f"cannot read: {exc}", E.THEME_SKIPPED)]
    except yaml.YAMLError as exc:
        return [issue(error_line(exc), "", f"YAML syntax error: {getattr(exc, 'problem', None) or exc}", E.THEME_SKIPPED)]
    data = parsed.data or {}
    if not isinstance(data, dict):
        return [issue(1, "", f"expected a mapping, got {type(data).__name__}", E.THEME_SKIPPED)]
    missing = [s for s in _SLOTS if not data.get(s)]
    if missing:
        return [issue(None, s, "missing colour slot", E.THEME_SKIPPED) for s in missing]
    out: list[Issue] = []
    for p in strict_problems(PaletteModel, data):
        line, where = resolve(parsed, p.loc)
        slot = p.loc[0] if p.loc else ""
        effect = E.IGNORED if p.unknown_key else (E.THEME_COLOUR if slot in _SLOTS else E.DEFAULT_USED)
        out.append(issue(line, where, p.message, effect))
    return out


def check_themes() -> tuple[int, list[Issue]]:
    import ziro_cli.tui.theme as T

    count, issues = 0, []
    for root, layer in ((T.BUNDLED_THEMES, "bundled"), (T.PROJECT_ROOT / "themes", "project"), (T.home_themes_dir(), "user")):
        if not root.is_dir():
            continue
        for f in sorted(root.glob("*.yaml")):
            count += 1
            issues += _theme_issues(f, layer)
    return count, issues


def _display(path: str) -> str:
    p = Path(path)
    for base, label in ((Path.cwd(), ""), (Path.home(), "~/")):
        try:
            return label + p.relative_to(base).as_posix()
        except ValueError:
            continue
    return p.as_posix()


def render(report: Report) -> str:
    lines: list[str] = []
    order = {"error": 0, "warning": 1}
    files: dict[str, list[Issue]] = {}
    for i in report.issues:
        files.setdefault(i.file, []).append(i)
    for file, issues in files.items():
        lines.append(f"{_display(file)}  ({issues[0].layer})")
        for i in sorted(issues, key=lambda i: (order[i.severity], i.line or 0)):
            where = f"line {i.line}" if i.line else "file"
            subject = f"{i.path}: " if i.path else ""
            lines.append(f"  {i.severity:<7} {where:<7} {subject}{i.message}. {i.effect}")
    if not report.issues:
        lines.append(f"{report.files_checked} files checked: no problems found.")
    else:
        e, w = report.errors, report.warnings
        lines.append("")
        lines.append(
            f"{report.files_checked} files checked: {e} error{'s' if e != 1 else ''}, "
            f"{w} warning{'s' if w != 1 else ''}."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ziro config", description="Check Ziro's config files.")
    sub = parser.add_subparsers(dest="command")
    doctor = sub.add_parser("doctor", help="find problems in every config file Ziro reads")
    doctor.add_argument("--json", action="store_true", help="print the report as JSON")
    doctor.add_argument("--project", type=Path, help="check the project at this directory")
    args = parser.parse_args(argv)
    if args.command != "doctor":
        parser.print_usage(sys.stderr)
        return 2
    if args.project is not None:
        project = args.project.resolve()
        if not (project / ".ziro").is_dir():
            print(f"{project} has no .ziro folder (run `ziro init` there first).", file=sys.stderr)
            return 2
        os.environ["ZIRO_PROJECT"] = os.environ["ZIRO_WORKSPACE"] = str(project)
    from ziro_cli.secrets_store import check_secrets

    report = run_doctor(extra_checks=[check_themes, check_secrets])
    print(json.dumps(report.to_json(), indent=2) if args.json else render(report))
    return 1 if report.has_errors else 0
