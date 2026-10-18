# Peeking at the TUI

Two ways to *see* the TUI without a live agent.

## SVG snapshots (CI regression)
- Run baselines:   `uv run pytest tests/test_tui_snapshots.py -q`
- Update baselines (after an intended visual change):
  `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
- Baselines live in `tests/__snapshots__/`. Baseline files use the `.raw` extension
  (the body is a serialized SVG). Review SVG diffs in the HTML report
  pytest-textual-snapshot prints on failure.

## Live browser (Playwright)
1. Serve the deterministic demo:
   `textual serve "python -m ziro_cli.tui.demo"`
   It prints a localhost URL (default http://localhost:8000).
2. Drive it with the Playwright MCP: navigate to the URL, then
   screenshot / click / type. The ScriptedRunner populates tokens, todos,
   active tools, and usage on a timeline.
3. To exercise the real engine instead (needs API keys, non-deterministic):
   `textual serve "python -m ziro_cli.tui.demo --real"`.

Keep the demo path torch-free — `test_demo_app_builds_torch_free` guards it.
