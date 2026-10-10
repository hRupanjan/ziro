"""Keep ``.vscode/launch.json``'s agent picker in sync with the agent folders.

VS Code's ``pickString`` input is static JSON — it cannot read the agent folders
live. This module regenerates the ``agentId`` input's ``options`` (and ``default``)
from the actual enabled agents, using each agent's **meta.yaml ``name``** as the
dropdown label and its folder id as the value VS Code passes to ``--agent``.

It runs two ways:
- explicitly: ``python -m ziro_cli.cli.manage_agents sync-launch``
- automatically: ``manage_agents add/remove/enable/disable/set-default`` call
  :func:`sync_launch_inputs` (best-effort) so the dropdown tracks the folders.

Pure stdlib + the agent-profile loader; no VS Code extension required.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ziro.core.agent_profiles import default_agent_id, list_agent_profiles
from ziro.core.paths import PROJECT_ROOT

LAUNCH_JSON = PROJECT_ROOT / ".vscode" / "launch.json"
_INPUT_ID = "agentId"


def _loads_jsonc(text: str) -> dict:
    """Parse launch.json, tolerating JSONC comments / trailing commas as a fallback.

    The shipped file is plain JSON, so the fast path is a plain ``json.loads``; the
    tolerant strip only runs if that fails (and is intentionally conservative)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        no_block = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        no_line = re.sub(r"(^|\s)//[^\n]*", r"\1", no_block)
        no_trailing = re.sub(r",(\s*[}\]])", r"\1", no_line)
        return json.loads(no_trailing)


def _agent_options() -> tuple[list[dict], str]:
    """(options, default-id) built from the enabled agents (folder-sorted).

    Each option is ``{"label": <meta.yaml name>, "value": <agent_id>}`` so the
    dropdown shows the friendly name while VS Code passes the id to ``--agent``.
    Only enabled agents are listed — a disabled agent can't be run."""
    profiles = list_agent_profiles()
    options = [{"label": p.name, "value": p.agent_id} for p in profiles]
    ids = [p.agent_id for p in profiles]
    default = default_agent_id()
    if default not in ids:
        default = ids[0] if ids else default
    return options, default


def sync_launch_inputs(launch_path: Path | None = None, *, quiet: bool = False) -> bool:
    """Rewrite the ``agentId`` picker in launch.json from the live agent folders.

    Returns True if the file was updated, False otherwise (missing file, no agents,
    unparseable JSON, or already in sync). ``quiet`` suppresses the success/skip
    prints — used by the best-effort auto-sync from manage_agents."""
    path = launch_path or LAUNCH_JSON
    if not path.exists():
        if not quiet:
            print(f"No launch.json at {path}; nothing to sync.")
        return False

    options, default = _agent_options()
    if not options:
        if not quiet:
            print("No enabled agents found; left launch.json unchanged.")
        return False

    try:
        data = _loads_jsonc(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        # Never corrupt the file we can't understand — report and bail.
        if not quiet:
            print(f"Could not parse {path}: {exc}. Left it unchanged.")
        return False

    inputs = data.setdefault("inputs", [])
    if not isinstance(inputs, list):
        if not quiet:
            print(f"{path} has an unexpected 'inputs' shape; left it unchanged.")
        return False

    target = next(
        (i for i in inputs if isinstance(i, dict) and i.get("id") == _INPUT_ID), None
    )
    if target is None:
        target = {
            "id": _INPUT_ID,
            "type": "pickString",
            "description": "Agent to run",
        }
        inputs.append(target)

    # Only rewrite if something actually changed (so auto-sync is a no-op when in sync).
    if target.get("options") == options and target.get("default") == default:
        if not quiet:
            print("launch.json agent picker already in sync.")
        return False

    target["type"] = "pickString"
    target.setdefault("description", "Agent to run")
    target["options"] = options
    target["default"] = default

    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if not quiet:
        labels = ", ".join(o["label"] for o in options)
        print(f"Synced launch.json agent picker ({len(options)}): {labels}")
    return True


if __name__ == "__main__":
    import sys

    sys.exit(0 if sync_launch_inputs() else 0)  # explicit run: always exit 0
