"""Setup hooks (D78): a plugin's `Setup` hook runs on its first interactive session for a version (`init`)
and after `ziro plugin update` (`maintenance`, fired by the plugin CLI). Output and exit code are discarded.

Only trusted, non-strict, non-headless plugin hooks run (`enabled_plugin_hook_specs`). Nothing here raises
and nothing is printed: this can run from the graph's background thread.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal

from loguru import logger

from ziro.hooks.models import HookEvent, HooksConfig, hook_context
from ziro.hooks.registry import HookRegistry
from ziro.hooks.runner import HookRunner

_STATE_FILE = "setup_state.json"


def fire_setup(plugin_id: str, trigger: Literal["init", "maintenance"], *, headless: bool = False) -> int:
    """Run the plugin's `Setup` hooks for ``trigger``; returns how many hooks matched the plugin."""
    try:
        from ziro.core.paths import resolve_workspace_root
        from ziro.plugins import discovery

        specs = [s for s in discovery.enabled_plugin_hook_specs(headless=headless)
                 if s.plugin_id == plugin_id and s.event is HookEvent.setup]
        if not specs:
            return 0
        runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), headless=headless)
        ctx = hook_context(HookEvent.setup, {"configurable": {"thread_id": None, "workspace": str(resolve_workspace_root())}},
                           event_data={"trigger": trigger})
        runner.run(HookEvent.setup, ctx)
        return len(specs)
    except Exception as exc:  # noqa: BLE001 - setup never takes a session down
        logger.debug("setup hook failed: {}", type(exc).__name__)
        return 0


def fire_setup_init(configurable: Mapping[str, object]) -> None:
    """Interactive sessions only (D66): fire `init` once per plugin version for each active plugin with a
    `Setup` hook, then record the version so the next session skips it."""
    try:
        if configurable.get("plugins_headless") is not False:
            return
        from ziro.core.paths import resolve_user_root
        from ziro.plugins import discovery
        from ziro.state.fileio import atomic_write_json

        path = resolve_user_root() / "plugins" / _STATE_FILE
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        state = {k: v for k, v in loaded.items() if isinstance(v, str)} if isinstance(loaded, dict) else {}
        active = discovery.active_ids_from_configurable(dict(configurable))
        changed = False
        for plugin in discovery.get_registry().plugins():
            if plugin.id not in active or state.get(plugin.id) == plugin.version:
                continue
            if not any(c.kind == "hook" and c.payload.get("cc_event") == "Setup" for c in plugin.components):
                continue
            if fire_setup(plugin.id, "init"):  # a gated (untrusted, strict) plugin is not recorded: it has not been set up
                state[plugin.id] = plugin.version
                changed = True
        if changed:
            atomic_write_json(path, state)
    except Exception as exc:  # noqa: BLE001
        logger.debug("setup init failed: {}", type(exc).__name__)
