"""Every tracked bundled config file starts with the modeline for its schema."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ziro.core.settings_io import MODELINE_PREFIX, schema_for
from ziro.schemas.finalize import schema_url

ROOT = Path(__file__).resolve().parents[1]
PUBLISHED = ROOT / "apps" / "web" / "public" / "schemas" / "v1"
_ROOTS = (
    "packages/ziro-core/src/ziro/agents/",
    "packages/ziro-core/src/ziro/flavours/",
    "packages/ziro-cli/src/ziro_cli/tui/themes/",
    ".ziro/",
)


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--", "*.yaml"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    return sorted(p for p in out if p.startswith(_ROOTS))


def _expected(rel: str) -> str | None:
    return "theme" if rel.startswith("packages/ziro-cli/src/ziro_cli/tui/themes/") else schema_for(Path(rel))


def test_bundled_set_is_found() -> None:
    assert len(_tracked()) >= 19


@pytest.mark.parametrize("rel", _tracked())
def test_bundled_file_has_modeline(rel: str) -> None:
    schema = _expected(rel)
    assert schema is not None, f"{rel} has no published schema; map it in schema_for"
    assert (PUBLISHED / f"{schema}.schema.json").is_file()
    first = (ROOT / rel).read_text(encoding="utf-8").splitlines()[0]
    assert first == MODELINE_PREFIX + schema_url(schema)
