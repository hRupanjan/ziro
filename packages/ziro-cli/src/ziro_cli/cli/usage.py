"""Show recorded usage without starting a chat."""
from __future__ import annotations

import argparse
import json
import shutil
import sys

from ziro_cli.usage_report import UsageReadError, read_usage, render_usage, supports_blocks


def main(argv: list[str], *, encoding: str | None) -> int:
    parser = argparse.ArgumentParser(prog="ziro usage", description="Show token and cost stats.")
    parser.add_argument("period", nargs="?", choices=("today", "7d", "30d", "all"), default="30d")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    args = parser.parse_args(argv)
    try:
        report = read_usage(args.period)
    except UsageReadError as exc:
        print(f"Usage cannot be read: {exc}.", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report.to_json()))
    else:
        width = shutil.get_terminal_size().columns
        print(render_usage(report, width=width, blocks=supports_blocks(encoding)).plain)
    return 0
