"""``ziro migrate-config`` — fold legacy per-agent split ``*.yaml`` files into one
``settings.yaml`` per agent.

Idempotent and safe: each folded file is renamed to ``<name>.migrated`` (kept as
a backup unless ``--delete``), and dual-read means an agent works the same before
and after. With no ``--path`` it scans the writable layer's ``agents/*`` (the
project ``.ziro/agents`` when in a project, else ``~/.ziro/agents``).

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

import argparse
from pathlib import Path

from ziro.core.settings_io import fold_agent_dir


def _writable_agents_root() -> Path:
    """The layer a user's own agents live in: project ``.ziro/agents`` when in a
    project, else ``~/.ziro/agents``. Bundled agents are never migrated (they are
    package files)."""
    from ziro.core.paths import project_config_dir, resolve_user_root

    proj = project_config_dir()
    base = proj if (proj is not None and proj.is_dir()) else resolve_user_root()
    return base / "agents"


def _agent_dirs(path: str | None) -> list[Path]:
    if path is not None:
        p = Path(path)
        return [p] if p.is_dir() else []
    root = _writable_agents_root()
    if not root.is_dir():
        return []
    return sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="ziro migrate-config",
        description="Fold legacy split per-agent config files into settings.yaml.",
    )
    ap.add_argument("--path", help="A single agent dir to fold (default: scan the writable layer).")
    ap.add_argument("--dry-run", action="store_true", help="Report what would fold; write nothing.")
    ap.add_argument("--delete", action="store_true", help="Delete originals instead of keeping .migrated backups.")
    args = ap.parse_args()

    dirs = _agent_dirs(args.path)
    if not dirs:
        print("No agent directories found to migrate.")
        return
    any_folded = False
    for d in dirs:
        folded = fold_agent_dir(d, dry_run=args.dry_run, backup=not args.delete)
        if not folded:
            continue
        any_folded = True
        verb = "would fold" if args.dry_run else "folded"
        print(f"{d.name}: {verb} {len(folded)} sections -> settings.yaml ({', '.join(folded)})")
    if not any_folded:
        print("Nothing to migrate (no legacy split files found).")
    elif args.dry_run:
        print("\nDry run - no files written. Re-run without --dry-run to apply.")
    else:
        print("\nDone. Originals kept as *.migrated (delete when satisfied)." if not args.delete
              else "\nDone. Originals deleted.")


if __name__ == "__main__":
    main()
