"""Background plugin auto-update (D25, D59, K9).

One update pass per interactive session, on a daemon thread. The pass goes
through the installer's normal staging and commit path, and it NEVER grants
anything: an update that needs a consent (a dangerous component, a persona, a new
or changed MCP server) is committed with ``pending_trust`` and stays inert until a
human runs ``retrust``. It never deletes an installed plugin either: a plugin its
marketplace dropped is marked and reported, the user removes it.

The thread never writes stdout or stderr (it froze the TUI once): it logs with
loguru and queues notices for the front-end (:func:`drain_notices`).
"""

from __future__ import annotations

import collections
import os
import random
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.installer import StagedInstall
    from ziro.plugins.marketplace import PluginListing
    from ziro.plugins.models import Marketplace

# The longest random wait before the first pass (spreads the start-up load).
_DELAY_MAX_S = 600.0
# The longest one pass may run; every fetch has its own timeout besides.
_RUN_BUDGET_S = 900.0
# The switches that turn the update off (decision 26: "set" = non-empty).
_OFF_SWITCHES = (
    "ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "DISABLE_AUTOUPDATER", "DISABLE_UPDATES",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
)
# The staging dir of the background pass (an interactive install waiting for a
# consent keeps ``.staging``).
_STAGING = ".staging-auto"

# The thread's name: a front-end routes its log lines by it (see ``ziro_cli.main``).
THREAD_NAME = "ziro-plugin-autoupdate"

# bounded: a front-end that never drains the queue must not grow it for the life of the process
_NOTICES: collections.deque[str] = collections.deque(maxlen=256)
_LOCK = threading.Lock()
_STOP = threading.Event()
_SCHEDULED = False
_THREAD: threading.Thread | None = None


def _traffic_disabled_by_env() -> bool:
    """A Claude Code switch that forbids background network traffic is set. Ziro's own
    ``ZIRO_DISABLE_PLUGIN_AUTOUPDATE`` stops the update pass only: the local repair of an installed
    plugin's packages is deliberately exempt from it."""
    return not os.environ.get("FORCE_AUTOUPDATE_PLUGINS") and any(
        os.environ.get(name) for name in _OFF_SWITCHES if name != "ZIRO_DISABLE_PLUGIN_AUTOUPDATE")


def updates_disabled_by_env() -> bool:
    """Whether an environment switch turns the update off (D59)."""
    if os.environ.get("FORCE_AUTOUPDATE_PLUGINS"):
        return False
    return any(os.environ.get(name) for name in _OFF_SWITCHES)


def drain_notices() -> list[str]:
    """Pop every queued notice (the front-ends call this from their own thread)."""
    out: list[str] = []
    while True:
        try:
            out.append(_NOTICES.popleft())
        except IndexError:
            return out


# How long a new session waits for the stopped session's thread to wind down.
_STOP_JOIN_S = 0.5


def _reset_for_tests() -> None:
    global _SCHEDULED, _THREAD, _STOP
    _STOP.set()
    thread = _THREAD
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    with _LOCK:
        _SCHEDULED = False
        _THREAD = None
    _NOTICES.clear()
    _STOP = threading.Event()


def _expired(deadline: float, stop: "threading.Event | None" = None) -> bool:
    """Whether the pass must stop: the session asked it to, or the budget is gone.

    ``stop`` is the event of the worker that runs the pass (each session has its own,
    so a slow pass of a previous session cannot silence the next one)."""
    return (stop if stop is not None else _STOP).is_set() or time.monotonic() > deadline


def _name(plugin_id: str) -> str:
    return printable_ascii(plugin_id.rsplit("/", 1)[-1])


def run_auto_update_once(*, headless: bool = False, stop: "threading.Event | None" = None) -> list[str]:
    """One update pass; the notices it produced. Never raises.

    Nothing runs in a headless context (nobody can consent there), under
    ``ZIRO_STRICT_SECURITY`` or when an env switch is set.
    Every marketplace is checked against the marketplace policy first (a
    refused one is never fetched), and one failing marketplace or plugin does
    not stop the others.
    ``stop`` is the stop event of the session that owns the pass.
    """
    notices: list[str] = []
    try:
        from ziro.core import trust
        from ziro.plugins import installer, marketplace

        if headless or updates_disabled_by_env() or trust.strict_security():
            return notices
        deadline = time.monotonic() + _RUN_BUDGET_S
        installed: dict[str, list[tuple[str, dict]]] = {}
        for plugin_id, entry in sorted(installer.list_installed().items()):
            market = entry.get("marketplace") if isinstance(entry, dict) else None
            if isinstance(market, str) and market:
                installed.setdefault(market, []).append((plugin_id, entry))
        for market in sorted(marketplace.load_marketplaces()):
            if _expired(deadline, stop):
                break
            if market not in installed:
                continue  # nothing installed from it: nothing to update, nothing to fetch
            try:
                _update_marketplace(market, installed[market], notices, deadline, stop)
            except Exception as exc:  # noqa: BLE001 - one marketplace never stops the others
                logger.info("plugin auto-update of marketplace {} failed: {}",
                            printable_ascii(market), type(exc).__name__)
    except Exception as exc:  # noqa: BLE001 - the pass never raises
        logger.info("plugin auto-update failed: {}", type(exc).__name__)
    return notices


def _update_marketplace(
    market: str, plugins: list[tuple[str, dict]], notices: list[str], deadline: float,
    stop: "threading.Event | None" = None,
) -> None:
    from ziro.plugins import marketplace

    if not marketplace.auto_update_enabled(market):
        return
    if marketplace.check_marketplace(market):
        logger.info("plugin auto-update skipped: the policy refuses marketplace {}",
                    printable_ascii(market))
        return
    fresh = marketplace.refresh(market)
    mkt = fresh
    if mkt is None:
        # the old checkout is kept (D59): carry on with the cached index, but never
        # fetch again here and never act on stale data that removes something.
        logger.info("marketplace {} could not be refreshed", printable_ascii(market))
        if not marketplace._market_cache(market).is_dir():
            return
        mkt = marketplace.parse_marketplace(market)
        if mkt is None:
            return
    for plugin_id, entry in plugins:
        if _expired(deadline, stop):
            return
        try:
            _update_plugin(market, plugin_id, entry, mkt, fresh is not None, notices)
        except Exception as exc:  # noqa: BLE001 - one plugin never stops the others
            logger.info("plugin auto-update of {} failed: {}", printable_ascii(plugin_id),
                        type(exc).__name__)


def _update_plugin(
    market: str, plugin_id: str, entry: dict, mkt: Marketplace, fresh: bool, notices: list[str]
) -> None:
    from ziro.plugins import installer, marketplace
    from ziro.plugins.installer import InstallResult

    if entry.get("scope") == "project":
        return  # the project layer of another working directory is not ours to write to
    # the policy again, per plugin: the marketplace as installed and as registered,
    # and the entry's own source (D58).
    refusal = marketplace.check_marketplace(market) or installer.installed_policy_refusal(entry)
    if refusal:
        logger.info("plugin auto-update skipped for {}: {}", printable_ascii(plugin_id), refusal)
        return
    raw_name = entry.get("entry_name")
    entry_name = raw_name if isinstance(raw_name, str) and raw_name else plugin_id.rsplit("/", 1)[-1]
    listing, notes = marketplace.find_listing(market, entry_name)
    if listing is None:
        listed = {e.get("name") for e in mkt.index if isinstance(e, dict)}
        # only a fresh index may flag a removal: a stale one proves nothing, and an entry
        # that is listed but cannot be resolved (an unsupported source) is not one. The
        # pass never deletes (the plugin and its data dir are the user's): it marks the
        # plugin once and says how to remove it.
        if fresh and mkt.force_remove_deleted_plugins and (notes or entry_name not in listed):
            if installer.mark_unlisted(plugin_id, True):
                notices.append(
                    f'Plugin "{printable_ascii(entry_name)}" is no longer listed by marketplace '
                    f'"{printable_ascii(market)}"; it is kept. Remove it with '
                    f'`ziro plugin remove {printable_ascii(plugin_id)}`')
        return
    if entry.get("unlisted"):
        installer.mark_unlisted(plugin_id, False)  # listed again
    if listing.spec is None or listing.spec.kind == "command" or _headers_helper(listing):
        return  # a command never runs unattended (defense in depth: no approval is given)
    staged = installer.stage_listing(
        listing, scope="user", plugin_id=plugin_id, approve_command=None,
        allow_commands=False, staging_name=_STAGING)
    if isinstance(staged, InstallResult):
        logger.info("plugin auto-update of {} did not stage: {}", printable_ascii(plugin_id),
                    staged.message)
        return
    if installer.is_unchanged(staged, entry):
        installer.commit(staged, "cancel")  # drops the staging tree
        if listing.name != entry.get("entry_name"):
            installer.repoint_entry_name(plugin_id, listing.name)
            notices.extend(notes)
        return
    if installer.is_older(staged.version, str(entry.get("version") or "")):
        installer.commit(staged, "cancel")
        logger.info("plugin auto-update of {} skipped: the listed version is older",
                    printable_ascii(plugin_id))
        return
    # Nothing is consented to here. An update that would need a consent (a dangerous
    # component, a persona, an MCP server it did not have) keeps the old trust record,
    # which no longer matches the new content, so it stays inert until a human
    # re-consents (K9); the ledger's pending_trust also holds its MCP servers back.
    # A consent that is still pending stays pending: a later harmless update never
    # lets the earlier, unconsented one go live.
    needs_consent = (bool(entry.get("pending_trust")) or staged.manifest.has_dangerous
                     or bool(staged.persona_agent) or _mcp_servers_added(staged, entry))
    staged.replaces = plugin_id  # an update keeps the user's on/off choice
    result = installer.commit(staged, "safe_only" if needs_consent else "install",
                              pending_trust=needs_consent)
    if result.status not in ("installed", "safe_only"):
        logger.info("plugin auto-update of {} failed: {}", printable_ascii(plugin_id), result.message)
        return
    notices.extend(notes)
    notices.append(f"Plugin updated: {_name(plugin_id)}. Run /reload-plugins to apply")
    if needs_consent:
        notices.append(f"Plugin {_name(plugin_id)} needs your consent again before its new code runs: "
                       f"`ziro plugin retrust {printable_ascii(plugin_id)}` or /plugins")


def _mcp_servers_added(staged: StagedInstall, entry: dict) -> bool:
    """Whether the staged update has an MCP server the installed tree did not have
    (new or changed). A remote server carries no dangerous grant, so the manifest
    does not flag it. A tree that cannot be read counts as changed."""
    from ziro.plugins import installer

    new = installer.mcp_server_set(Path(staged.staging))
    if new is None:
        return True
    if not new:
        return False
    raw = entry.get("path")
    old = installer.mcp_server_set(Path(raw)) if isinstance(raw, str) and raw else None
    return old is None or not new <= old


def _headers_helper(listing: PluginListing) -> bool:
    """Whether the entry names a headers helper (a command), wherever it sits."""
    source = listing.entry.get("source")
    return bool(listing.spec and listing.spec.headers_helper
                or listing.entry.get("headersHelper")
                or isinstance(source, dict) and source.get("headersHelper"))


def _worker() -> None:
    """The thread body. After a random wait (it spreads the start-up load, and the repairs
    below shell out to a package manager): the orphan cleanup, the Node repair, then the
    update pass. Each step is on its own: one failing never skips the next.

    The stop event is the one of THIS session, captured when the thread starts: a later
    session replaces it with a fresh one, so a slow pass here cannot silence it."""
    stop = _STOP
    if stop.wait(random.uniform(0, _DELAY_MAX_S)):
        return
    try:
        from ziro.plugins import installer

        installer.cleanup_orphans()
    except Exception as exc:  # noqa: BLE001
        logger.info("plugin orphan cleanup failed: {}", type(exc).__name__)
    if _traffic_disabled_by_env():
        return  # the repair below talks to the package registry: Claude Code's traffic switches stop it too
    try:
        from ziro.plugins import node_deps

        _NOTICES.extend(node_deps.ensure_enabled_node_deps(stop))
    except Exception as exc:  # noqa: BLE001
        logger.info("plugin Node repair failed: {}", type(exc).__name__)
    if updates_disabled_by_env():
        return
    _NOTICES.extend(run_auto_update_once(stop=stop))


def stop_auto_update() -> None:
    """Session teardown: the thread stops waiting and stops between fetches, and the package manager
    or git it is running is killed with its process tree (they run in their own session, so the end of
    the process would not reach them). Does not block."""
    _STOP.set()
    from ziro.core.proctree import kill_all

    kill_all(THREAD_NAME)


def schedule_auto_update(*, interactive: bool) -> None:
    """Start the background pass: interactive sessions only, once per session (a session
    ended by ``stop_auto_update`` lets the next one schedule again).

    The next session gets its OWN stop event: the previous session's event stays set, so a
    slow pass of a previous session can never silence this one (and it still stops when its
    own session ends)."""
    global _SCHEDULED, _THREAD, _STOP
    if not interactive:
        return
    with _LOCK:
        if _SCHEDULED:
            old = _THREAD
            if not _STOP.is_set():
                return                     # the same session: one pass
            if old is not None and old.is_alive():
                old.join(timeout=_STOP_JOIN_S)   # a short wait; the old pass keeps its event
        # a fresh stop event for this session: the old worker still sees its own (set)
        _STOP = threading.Event()
        _SCHEDULED = True
        thread = threading.Thread(target=_worker, name=THREAD_NAME, daemon=True)
        try:
            thread.start()
        except RuntimeError:
            _SCHEDULED = False
            return
        _THREAD = thread
