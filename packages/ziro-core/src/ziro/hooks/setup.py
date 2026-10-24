"""Setup hooks (D78): a plugin's `Setup` hook runs on its first interactive session for a version (`init`)
and after `ziro plugin update` (`maintenance`, fired by the plugin CLI). Output and exit code are discarded.

Only trusted, non-strict, non-headless plugin hooks run (`enabled_plugin_hook_specs`). Nothing here raises
and nothing is printed: this can run from the graph's background thread.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Literal

from loguru import logger

from ziro.hooks.models import HookEvent, HooksConfig, hook_context
from ziro.hooks.registry import HookRegistry
from ziro.hooks.runner import HookRunner

_STATE_FILE = "setup_state.json"


@contextlib.contextmanager
def _init_lock(path: Path) -> Iterator[bool]:
    """Yield True when this process holds the init lock, False when another process does (it is running
    `init` now, so skip). An OS file lock, so a crashed holder never leaves it stuck. shortcut: a platform
    with neither fcntl nor msvcrt (or a lock file that cannot be opened) runs unlocked, so two sessions that
    start together can both run `init`; upgrade if such a platform matters."""
    fd = -1
    try:
        fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (ImportError, AttributeError):
        pass
    except OSError:
        if fd >= 0:  # the lock file opened but is held elsewhere
            os.close(fd)
            yield False
            return
    try:
        yield True
    finally:
        if fd >= 0:
            os.close(fd)  # closing releases the lock


_SCOPE_KEYS = ("thread_id", "plugin_active_ids", "plugin_gate")  # what decides which plugins are active


def fire_setup(plugin_id: str, trigger: Literal["init", "maintenance"], *, headless: bool = False,
               configurable: Mapping[str, object] | None = None) -> int:
    """Run the plugin's `Setup` hooks for ``trigger``; returns how many hooks matched the plugin. ``configurable``
    carries the thread's active-plugin scope, so a plugin enabled for one thread only still has its hook run."""
    try:
        from ziro.core.paths import resolve_workspace_root
        from ziro.plugins import discovery

        specs = [s for s in discovery.enabled_plugin_hook_specs(headless=headless)
                 if s.plugin_id == plugin_id and s.event is HookEvent.setup]
        if not specs:
            return 0
        runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), headless=headless)
        scope = {"thread_id": None, **{k: configurable[k] for k in _SCOPE_KEYS if configurable and k in configurable}}
        ctx = hook_context(HookEvent.setup, {"configurable": {**scope, "workspace": str(resolve_workspace_root())}},
                           event_data={"trigger": trigger})
        runner.run(HookEvent.setup, ctx)
        return len(specs)
    except Exception as exc:  # noqa: BLE001 - setup never takes a session down
        logger.debug("setup hook failed: {}", type(exc).__name__)
        return 0


def fire_setup_init_async(configurable: Mapping[str, object]) -> None:
    """`fire_setup_init` on the hook worker pool: Setup never blocks the first model call (D78)."""
    from ziro.hooks.runner import _ASYNC_POOL

    try:
        _ASYNC_POOL.submit(fire_setup_init, dict(configurable))
    except Exception as exc:  # noqa: BLE001 - e.g. the pool is shut down at interpreter exit
        logger.debug("setup init not started: {}", type(exc).__name__)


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
        path.parent.mkdir(parents=True, exist_ok=True)
        with _init_lock(path) as held:
            if held:
                _run_init(path, configurable)
    except Exception as exc:  # noqa: BLE001
        logger.debug("setup init failed: {}", type(exc).__name__)


def _run_init(path: Path, configurable: Mapping[str, object]) -> None:
    from ziro.plugins import discovery
    from ziro.state.fileio import atomic_write_json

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
        if fire_setup(plugin.id, "init", configurable=configurable):  # a gated (untrusted, strict) plugin is not recorded: it has not been set up
            state[plugin.id] = plugin.version
            changed = True
    if changed:
        atomic_write_json(path, state)
