"""The committed config schemas match the models (drift guard)."""
from __future__ import annotations

from ziro_cli.cli import schema as schema_cli


def test_published_schemas_match_models() -> None:
    problems = schema_cli.check(schema_cli.REPO_SCHEMA_DIR)
    assert not problems, (
        "Config schemas in apps/web/public/schemas/ are out of date:\n"
        + "\n".join(problems)
        + "\nRun: ziro schema --write  (then commit the result)"
    )


def test_published_text_has_no_em_dashes() -> None:
    # Schema text is editor hover text, so it follows the user-facing copy rules.
    offenders = [rel for rel, text in schema_cli.rendered().items() if "—" in text]
    assert offenders == []
