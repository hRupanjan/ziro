"""``ziro config doctor``: find and explain problems in Ziro's config files.

The engine is ``ziro.config_doctor``; this adds the theme check (themes live in
``ziro_cli``), the report renderer and the exit code (0 clean or warnings only,
1 on any error, 2 on a usage error).

``ziro config copy-chats`` copies a project's saved chats from the location that is
not active (``data.location``) into the one that is; :func:`ask_copy` is the one-time
question an interactive launch asks after the trust question.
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


def _pick(prompt: str) -> str | None:
    """``"1"`` or ``"2"``; a bare Enter asks again (a stray key must not answer). None on EOF or Ctrl-C."""
    while True:
        try:
            answer = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if answer in ("1", "2"):
            return answer


def _do_copy(src: Path, dst: Path) -> int:
    from ziro.state.chat_copy import SETTING_HINT, copy_chats, record_answer

    try:
        count = copy_chats(src, dst)
    except Exception as exc:  # noqa: BLE001  OSError, sqlite3.Error: the source is never touched
        print(f"The copy failed ({exc}); nothing in {src} was changed. Try again with: ziro config copy-chats")
        return 1
    record_answer("copied", src)
    print(f"Copied {count} saved chat{'s' if count != 1 else ''} to {dst}. The originals stay in {src}.")
    print(SETTING_HINT)
    return 0


def ask_copy() -> None:
    """Interactive launch only, after the trust question: offer once to copy this project's
    old in-folder chats home, or print the one line when the other location holds chats."""
    from ziro.state.chat_copy import COMMAND, notice, pending_offer, record_answer, recorded_answer, titles

    try:
        offer = pending_offer()
    except Exception:  # noqa: BLE001  never block a launch on the offer
        return
    if offer is None:
        line = notice() if recorded_answer() != "declined" else None
        if line:
            print(line + "\n")
        return
    s = "s" if offer.count != 1 else ""
    print(f"\nFound {offer.count} saved chat{s} in this project's folder ({offer.src}). "
          "Copy them to your home folder and open them?")
    for title in titles(offer):
        print(f'  - "{title}"')
    print("Only say yes if you made them here: a saved chat can carry approvals.")
    print("  1) Copy them to my home folder (recommended)\n  2) Not now")
    choice = _pick("Choose 1 or 2: ")
    if choice == "1":
        _do_copy(offer.src, offer.dst)
    elif choice == "2":
        record_answer("declined", offer.src)
        print(f"Not copied. They stay in {offer.src}; to copy them later: {COMMAND}")
    print()


def copy_main(yes: bool) -> int:
    """``ziro config copy-chats``: the same checks as the launch question, in either direction."""
    from ziro.state.chat_copy import blocker, new_chats, pair

    found = pair()
    if found is None:
        print("Not in a project: run this in a folder with a .ziro folder.", file=sys.stderr)
        return 2
    src, dst, root = found
    reason = blocker(src, dst, root)
    if reason:
        print(f"Not copied: {reason}.", file=sys.stderr)
        return 1
    count = len(new_chats(src, dst))
    if not yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("Pass --yes to copy without a prompt.", file=sys.stderr)
            return 2
        print(f"Copy {count} saved chat{'s' if count != 1 else ''} from {src} to {dst}?")
        print("Only say yes if you made them: a saved chat can carry approvals.")
        print("  1) Copy them (recommended)\n  2) Not now")
        if _pick("Choose 1 or 2: ") != "1":
            print("Not copied.")
            return 1
    return _do_copy(src, dst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ziro config", description="Check Ziro's config files.")
    sub = parser.add_subparsers(dest="command")
    doctor = sub.add_parser("doctor", help="find problems in every config file Ziro reads")
    doctor.add_argument("--json", action="store_true", help="print the report as JSON")
    doctor.add_argument("--project", type=Path, help="check the project at this directory")
    copy = sub.add_parser("copy-chats", help="copy this project's saved chats from the other location "
                          "(project folder or home folder) into the one in use")
    copy.add_argument("--yes", action="store_true", help="copy without asking")
    args = parser.parse_args(argv)
    if args.command == "copy-chats":
        return copy_main(args.yes)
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
