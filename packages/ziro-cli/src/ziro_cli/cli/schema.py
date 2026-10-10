"""``ziro schema``: write or check the published config JSON Schemas.

``--write`` regenerates ``apps/web/public/schemas/`` in a source checkout,
``--check`` exits 1 when the committed files differ from the models, and
``--out DIR`` writes the same tree anywhere (air-gapped or SDK use).

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ziro.core.paths import PACKAGE_ROOT
from ziro.schemas.finalize import SCHEMA_VERSION, render_schema

REPO_SCHEMA_DIR = PACKAGE_ROOT / "apps" / "web" / "public" / "schemas"


def rendered() -> dict[str, str]:
    """Every schema's file text, keyed by its path under the schemas root."""
    from ziro_cli.tui.theme import theme_schema
    from ziro.schemas.build import build_schemas

    schemas = build_schemas()
    schemas["theme"] = theme_schema()
    return {f"{SCHEMA_VERSION}/{name}.schema.json": render_schema(s) for name, s in sorted(schemas.items())}


def write(root: Path) -> list[Path]:
    """Write every schema under ``root``. Never deletes: within a version the
    published set only grows."""
    paths: list[Path] = []
    for rel, text in rendered().items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        paths.append(path)
    return paths


def check(root: Path) -> list[str]:
    """Problems between the generated schemas and the files under ``root``;
    empty when in sync. Line endings are ignored (a Windows checkout may be CRLF)."""
    expected = rendered()
    problems: list[str] = []
    for rel, text in expected.items():
        path = root / rel
        if not path.is_file():
            problems.append(f"missing: {rel}")
        elif path.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
            problems.append(f"out of date: {rel}")
    version_dir = root / SCHEMA_VERSION
    if version_dir.is_dir():
        for path in sorted(version_dir.rglob("*.json")):
            rel = path.relative_to(root).as_posix()
            if rel not in expected:
                problems.append(f"not generated (removed from the models?): {rel}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="ziro schema",
        description="Write or check the JSON Schemas for Ziro's YAML config.",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Regenerate apps/web/public/schemas/ (source checkout).")
    mode.add_argument("--check", action="store_true", help="Exit 1 if the committed schemas are out of date.")
    mode.add_argument("--out", metavar="DIR", help="Write the schemas under DIR instead.")
    args = ap.parse_args(argv)

    if args.out:
        paths = write(Path(args.out))
        print(f"wrote {len(paths)} schemas under {args.out}")
        return 0
    if not (args.write or args.check):
        ap.print_usage()
        return 2
    if not REPO_SCHEMA_DIR.parent.is_dir():
        print(
            f"ziro schema --write/--check need a source checkout ({REPO_SCHEMA_DIR.parent} not found). "
            "Use --out DIR to write the schemas elsewhere.",
            file=sys.stderr,
        )
        return 2
    if args.write:
        paths = write(REPO_SCHEMA_DIR)
        print(f"wrote {len(paths)} schemas under {REPO_SCHEMA_DIR}")
        return 0
    problems = check(REPO_SCHEMA_DIR)
    if problems:
        print("Config schemas are out of date:", *problems, "Run: ziro schema --write", sep="\n", file=sys.stderr)
        return 1
    print("Config schemas are up to date.")
    return 0
