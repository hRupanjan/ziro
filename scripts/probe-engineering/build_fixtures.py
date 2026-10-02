"""Build the two throwaway git repos the engineering-flavour coding probes run in.

    python scripts/probe-engineering/build_fixtures.py <dest-dir>

Creates <dest>/shop (CRLF bug, a bug at the bottom of a 2405-line file, 12
rename targets, on branch feature/discounts) and <dest>/calc (20 modules with
one bug each). Findings: docs/planning/31-engineering-coding-agent-gaps.md.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=probe", "-c", "user.email=probe@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def build_shop(repo: Path) -> None:
    (repo / ".ziro").mkdir(parents=True)
    (repo / "shop").mkdir()
    (repo / "tests").mkdir()
    (repo / "shop/__init__.py").write_text("")
    (repo / "tests/__init__.py").write_text("")
    pricing = textwrap.dedent('''\
        def apply_discount(price, pct):
            """Return price after a percentage discount (0-100)."""
            return price - price * pct  # BUG: pct is a percentage, not a fraction


        def calc_total(items):
            return sum(i["price"] * i["qty"] for i in items)
        ''')
    (repo / "shop/pricing.py").write_bytes(pricing.replace("\n", "\r\n").encode())
    lines = ["# generated module", ""]
    for n in range(800):
        lines += [f"def helper_{n}(x):", f"    return x + {n}", ""]
    lines += [
        "def tax(amount):",
        '    """10 percent tax, rounded to 2dp."""',
        "    return round(amount * 0.01, 2)  # BUG: should be 0.10",
        "",
    ]
    (repo / "shop/big.py").write_text("\n".join(lines))
    for k in range(12):
        (repo / f"shop/report_{k}.py").write_text(
            f"from shop.pricing import calc_total\n\n\ndef report_{k}(items):\n"
            f'    return f"report {k}: {{calc_total(items)}}"\n'
        )
    (repo / "tests/test_pricing.py").write_text(textwrap.dedent('''\
        import unittest

        from shop.pricing import apply_discount, calc_total
        from shop.big import tax


        class PricingTests(unittest.TestCase):
            def test_discount(self):
                self.assertEqual(apply_discount(200, 25), 150)

            def test_total(self):
                self.assertEqual(calc_total([{"price": 2, "qty": 3}]), 6)

            def test_tax(self):
                self.assertEqual(tax(100), 10.0)
        '''))
    (repo / "README.md").write_text("# shop\nRun tests: `python -m unittest -v`\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial shop")
    _git(repo, "checkout", "-qb", "feature/discounts")
    with (repo / "README.md").open("a") as f:
        f.write("# wip\n")
    _git(repo, "commit", "-qam", "wip readme")


# (name, arg, buggy body, test input, expected)
_CALC_BUGS = [
    ("add_one", "x", "x + 2", 1, 2),
    ("double", "x", "x * 3", 2, 4),
    ("square", "x", "x * 2", 3, 9),
    ("negate", "x", "x", 5, -5),
    ("half", "x", "x // 3", 4, 2),
    ("is_even", "x", "x % 2 == 1", 4, True),
    ("clamp01", "x", "max(0, x)", 5, 1),
    ("abs_val", "x", "x if x > 0 else x", -3, 3),
    ("cube", "x", "x ** 2", 2, 8),
    ("inc_by_ten", "x", "x + 1", 0, 10),
    ("to_str", "x", "repr(x)", "a", "a"),
    ("first", "xs", "xs[1]", [7, 8], 7),
    ("last", "xs", "xs[0]", [7, 8], 8),
    ("length", "xs", "len(xs) - 1", [1, 2, 3], 3),
    ("total", "xs", "sum(xs[1:])", [1, 2, 3], 6),
    ("maximum", "xs", "min(xs)", [1, 5, 3], 5),
    ("reverse", "xs", "xs", [1, 2], [2, 1]),
    ("upper", "s", "s.lower()", "ab", "AB"),
    ("strip_all", "s", "s.lstrip()", " a ", "a"),
    ("count_a", "s", "s.count('b')", "aab", 2),
]


def build_calc(repo: Path) -> None:
    (repo / ".ziro").mkdir(parents=True)
    (repo / "calc").mkdir()
    (repo / "tests").mkdir()
    (repo / "calc/__init__.py").write_text("")
    (repo / "tests/__init__.py").write_text("")
    imports, cases = ["import unittest", ""], ["", "", "class AllTests(unittest.TestCase):"]
    for i, (name, arg, body, given, want) in enumerate(_CALC_BUGS):
        (repo / f"calc/m{i:02d}.py").write_text(f"def {name}({arg}):\n    return {body}\n")
        imports.append(f"from calc.m{i:02d} import {name}")
        cases.append(f"    def test_{name}(self):\n        self.assertEqual({name}({given!r}), {want!r})\n")
    (repo / "tests/test_all.py").write_text("\n".join(imports + cases))
    (repo / "README.md").write_text("# calc\nTests: `python -m unittest -v`\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")


if __name__ == "__main__":
    dest = Path(sys.argv[1]).resolve()
    build_shop(dest / "shop")
    build_calc(dest / "calc")
    print(f"built {dest / 'shop'} and {dest / 'calc'}")
