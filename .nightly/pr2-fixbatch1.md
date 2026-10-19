status: DONE
commit: 612b26d93f3b9b3cefb39afa0acda8ce9a32260c

Tests:
- `uv run pytest tests/test_plugin_frontmatter.py tests/test_skill_frontmatter_split.py tests/test_llm_effort_support.py tests/test_tui_snapshots.py -q -p no:cacheprovider`: 34 passed, 9 existing TUI snapshot mismatches.
- Focused regression run for frontmatter, effort support, and the new Ctrl+T test: 28 passed.
- `uv run mypy .`: Success, no issues found in 619 source files.
- `git diff --check`: passed.

Decisions made where the plan left a choice:
- Kept the existing bounded Ctrl+T recovery behavior: an effort set through `/think max` advances to `low` when Ctrl+T is pressed.
- Kept the existing quote callback contract and tested that it is applied to every substituted value. The shell-marker regression uses an escaping quote callback so substituted user text remains plain text to the shell-block detector.

Deviations from the plan and why:
- No plan checkbox was changed, per the task instruction.
- TUI snapshot baselines were not regenerated. The requested snapshot file has 9 mismatches unrelated to the changed rendering code; the new Ctrl+T behavior test passes independently.

Reviewer focus:
- `lower_effort_adapter` now rebuilds with `reasoning_effort="off"` when `low` is rejected, enabling the same-turn retry.
- Frontmatter numeric parsing accepts only ASCII digit strings of 1 to 18 characters, and oversized argument indexes become empty substitutions without raising.
- `license: null` is treated as absent.
