"""The `ziro` dist's README (its PyPI page) is a copy of the repo README, since
hatchling cannot read a readme from outside packages/ziro-cli."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cli_readme_matches_repo_readme() -> None:
    repo = (ROOT / "README.md").read_text(encoding="utf-8")
    member = (ROOT / "packages" / "ziro-cli" / "README.md").read_text(encoding="utf-8")
    assert member == repo, "run: cp README.md packages/ziro-cli/README.md"
