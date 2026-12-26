"""`ziro plugin …` — the front-door CLI over the F34 installer + F35 marketplace.

Mirrors the in-chat `/plugins` command (F34.3) for a headless / scripting surface:
``ziro plugin {list | install | remove | enable | disable | update | retrust | info | config |
trust | untrust | validate | marketplace {add|list|remove|search|auto-update|accept|decline}}``. An id is
``market/plugin``, ``plugin@market`` or ``market:plugin``. Consent is interactive on a TTY, else
fail-closed (``auto_deny_dangerous``); ``--yes`` trusts, ``--safe`` installs with
dangerous parts inert. Exit codes: 0 done, 1 failed or refused, 2 the user cancelled.

Thin: all real work lives in ``ziro.plugins.installer`` / ``ziro.plugins.marketplace``.
Import-light (no torch/graph).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.installer import ApproveFn, InstallResult
    from ziro.plugins.models import Plugin

_MAX_ASKS = 3  # per field, empty-required and rejected answers together
OPTIONS_UNREADABLE = "plugin options could not be read"


def describe_options_lines(plugin: "Plugin") -> list[str]:
    """The plugin's option rows for a display surface. Never raises: an unreadable
    ``plugins/config.json`` (EACCES, EISDIR) yields one
    "plugin options could not be read" row instead of crashing the view."""
    from ziro.plugins import user_config as uc

    try:
        return uc.describe_options(plugin)
    except uc.UserConfigError:
        return [OPTIONS_UNREADABLE]


def _consent_for(args: argparse.Namespace, verb: str = "Install"):
    """A consent callback honouring --yes/--safe, else prompting on a TTY, else
    fail-closed (dangerous denied). ``verb`` words the question (a retrust trusts, it
    installs nothing)."""
    from ziro.plugins.consent import render_consent_manifest
    from ziro.plugins.installer import auto_deny_dangerous

    def consent(manifest):
        try:
            return _ask_consent(manifest)
        except (EOFError, KeyboardInterrupt):  # Ctrl-D or Ctrl-C at the prompt is a cancel
            print()
            return "cancel"

    def _ask_consent(manifest):
        print(render_consent_manifest(manifest))
        if getattr(args, "safe", False):
            return "safe_only"
        if getattr(args, "yes", False):
            return "install"
        if not sys.stdin.isatty():
            if manifest.has_dangerous:
                print("(non-interactive: dangerous grants denied, installing safe parts only)")
            return auto_deny_dangerous(manifest)
        if not manifest.has_dangerous:
            ans = input(f"{verb}? [Y/n] ").strip().lower()
            return "install" if ans in ("", "y", "yes") else "cancel"
        ans = input(f"Approve?  {verb.lower()} / safe / cancel  [{verb.lower()}]: ").strip().lower()
        # anything not listed ("n", "no", a typo) cancels: only a clear yes trusts the plugin
        return {"": "install", "install": "install", "trust": "install", "y": "install", "yes": "install",
                "safe": "safe_only", "safe-only": "safe_only"}.get(ans, "cancel")

    return consent


def _headless(args: argparse.Namespace) -> bool:
    """A run nobody could ask: no TTY and no explicit ``--yes``/``--safe`` (the Node
    packages of a plugin are not installed then)."""
    return not sys.stdin.isatty() and not (getattr(args, "yes", False) or getattr(args, "safe", False))


def _approve_command(args: argparse.Namespace) -> "ApproveFn | None":
    """The ask-first callback for a plugin source that runs a command (D18): None
    off a TTY (the install is refused), else a prompt that shows the exact text.
    ``--yes`` never approves a command; only a typed yes does."""
    if not sys.stdin.isatty():
        return None

    def approve(command: str) -> bool:
        print("This plugin source runs a command on this machine:")
        print(printable_ascii(command))
        try:
            return input("Run it? [y/N] ").strip().lower() in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False

    return approve


# --- plugin subcommands -----------------------------------------------------

def _register_preapproved_best_effort() -> None:
    """Register this agent's ``preapproved_marketplaces`` (plugin-config) as
    marketplace fetch origins before any marketplace resolution — mirroring the
    same call ``TurnRunner.__init__`` / ``ChatSession.__post_init__`` make at
    build time. Without this, ``ziro plugin install market:plugin`` only worked
    when some earlier, unrelated chat session had already run and persisted
    ``marketplaces.json`` — a CLI-first user got no benefit at all.

    The CLI has no agent/thread context (nothing here resolves one otherwise),
    so the default agent's profile stands in. Best-effort like
    ``register_preapproved`` itself: a profile/marketplace failure must never
    break the CLI, and this never touches trust (discovery-only).
    """
    try:
        from ziro.core.agent_profiles import get_agent_profile
        from ziro.plugins.marketplace import register_preapproved

        register_preapproved(get_agent_profile(None).load_plugin_config())
    except Exception:  # noqa: BLE001 — the CLI must never fail because of this
        pass


def _list() -> int:
    from ziro.plugins import discovery

    from ziro.plugins import installer

    plugins = discovery.get_registry().plugins()
    if not plugins:
        print("No plugins installed. `ziro plugin install <git-url|path>`.")
        return 0
    ledger = installer.list_installed()
    known = {p.id: p for p in plugins}
    for p in plugins:
        counts: dict[str, int] = {}
        for c in p.components:
            counts[c.kind] = counts.get(c.kind, 0) + 1
        comp = " ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "-"
        state = "on " if p.enabled else "off"
        label = f"{p.id} ({p.display_name})" if p.display_name and p.display_name != p.name else p.id
        ver = f" v{p.version}" if p.version else ""
        pending = "  update pending trust" if (ledger.get(p.id) or {}).get("pending_trust") else ""
        if discovery.plugin_needs_consent(p.id):
            # the plugin's tree holds content its consent never covered: it needs
            # a new consent (like PR 5's pending trust)
            pending += "  pending consent"
        print(printable_ascii(f"  {state} {label}{ver}  {comp}{pending}"))
        # a plugin whose dependency is missing stays off: say why, and how to fix it
        for line in discovery.dependency_status_lines(p, known):
            print(printable_ascii(f"    ! {line}"))
    return 0


def _status_line(res: "InstallResult") -> str:
    """The one line the CLI prints for an install result: the status, the plugin id
    and the reason (a refusal says WHY it was refused)."""
    detail = res.plugin_id or res.message
    if res.plugin_id and res.message and res.message != res.status:
        detail = f"{res.plugin_id} ({res.message})"
    return f"{res.status}: {detail}"


def _install(args: argparse.Namespace) -> int:
    from ziro.plugins import fetchers, installer

    # a marketplace install id goes through the marketplace-aware installer, which
    # applies the policy before any fetch and records the marketplace in the ledger.
    print(printable_ascii(f"fetching {fetchers.redact(args.source)} ..."))
    res = installer.install_from_arg(
        args.source, ref=args.ref, scope=args.scope, consent=_consent_for(args),
        approve_command=_approve_command(args), headless=_headless(args))
    if res.status == "needs_approval":
        print(fetchers.COMMAND_REFUSED)
        return 1
    print(printable_ascii(_status_line(res)))
    _print_notes(res)
    if res.status in ("installed", "safe_only"):
        _maybe_prompt(res.plugin_id)
        return 0
    return EXIT_CANCELLED if res.status == "cancelled" else 1


EXIT_CANCELLED = 2  # the user said no: a script can tell it from a failure (1)


def _print_notes(res: "InstallResult") -> None:
    for note in res.notes:
        print(printable_ascii(f"note: {note}"))


def _update(args: argparse.Namespace) -> int:
    from ziro.plugins import fetchers, installer

    if args.id not in installer.list_installed():
        print(printable_ascii(f"not installed: {args.id}"))
        return 1
    _refresh_marketplace(args.id)
    res = installer.update(args.id, consent=_consent_for(args), approve_command=_approve_command(args),
                           headless=_headless(args))
    if res.status == "needs_approval":
        print(fetchers.COMMAND_REFUSED)
        return 1
    print(printable_ascii(_status_line(res)))
    _print_notes(res)
    if res.status in ("installed", "safe_only"):
        _fire_setup(args.id)
        return 0
    return {"unchanged": 0, "cancelled": EXIT_CANCELLED}.get(res.status, 1)


def _refresh_marketplace(plugin_id: str) -> None:
    """Fetch the plugin's marketplace again, so an update sees what the marketplace lists
    now. The policy is checked first (a refused marketplace is never fetched). Never raises:
    a failed refresh updates from the cached listing."""
    from ziro.plugins import installer, marketplace

    name = (installer.list_installed().get(plugin_id) or {}).get("marketplace")
    if not isinstance(name, str) or not name:
        return
    try:
        if not marketplace.check_marketplace(name):
            marketplace.refresh(name)
    except Exception:  # noqa: BLE001 - the cached listing still serves the update
        pass


def _fire_setup(plugin_id: str) -> None:
    """The `Setup` hooks of a freshly updated plugin (D78). Never raises; only a
    trusted plugin's hooks run, so an update that needs re-consent fires nothing."""
    try:
        from ziro.hooks import setup as hook_setup

        hook_setup.fire_setup(plugin_id, "maintenance")
    except Exception:  # noqa: BLE001 - a Setup hook never fails an update
        pass


def _retrust(args: argparse.Namespace) -> int:
    from ziro.plugins import installer

    res = installer.retrust(args.id, consent=_consent_for(args, "Trust"), headless=_headless(args))
    print(printable_ascii(_status_line(res)))
    _print_notes(res)
    if res.status in ("installed", "safe_only"):
        return 0
    return EXIT_CANCELLED if res.status == "cancelled" else 1


def _remove(args: argparse.Namespace) -> int:
    from ziro.plugins import installer

    ok = installer.remove(args.id, keep_data=args.keep_data)
    print(printable_ascii(f"removed {args.id}" if ok else f"not installed: {args.id}"))
    return 0 if ok else 1


def _enable(args: argparse.Namespace, want: bool) -> int:
    from ziro.plugins import installer

    try:
        ok = (installer.enable if want else installer.disable)(args.id)
    except OSError as exc:
        print(printable_ascii(f"could not change {args.id}: {exc}"))
        return 1
    print(printable_ascii(
        f"{'enabled' if want else 'disabled'} {args.id}" if ok else f"not installed: {args.id}"))
    if ok and want:
        _maybe_prompt(args.id)
    return 0 if ok else 1


# --- user config ------------------------------------------------------------

def _ask_hidden(asker: Callable[[str], str], prompt: str) -> str:
    """Read one answer, refusing a secret the terminal cannot hide.

    ``getpass`` falls back to an echoing read when it cannot turn echo off (it
    warns with ``GetPassWarning``): the secret would be printed, so the warning
    becomes an error and the read is refused. The warning is raised before the
    read, so nothing is typed and nothing is echoed."""
    import getpass
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return asker(prompt)


def prompt_user_config(
    plugin: Plugin,
    *,
    ask: Callable[[str], str],
    ask_secret: Callable[[str], str],
    say: Callable[[str], None],
) -> bool:
    """Walk ``plugin``'s options in schema order. Empty input keeps the current value or default.
    Returns True when no required option is left without a value. ``say`` gets plain text:
    a Rich caller must escape it. Sensitive input goes through ``ask_secret`` only.

    Never raises: an unreadable config store is said and the walk stops. A secret is
    refused when the terminal cannot turn echo off (it would be echoed)."""
    import getpass

    from ziro.plugins import user_config as uc

    for key, opt in plugin.user_config_schema.items():
        try:
            have = uc.peek_values(plugin).get(key)
        except uc.UserConfigError as exc:
            say(printable_ascii(str(exc)))
            return False
        if opt.sensitive:
            # a sensitive option reads "set" only when the store marker says so; a
            # manifest default is the value in use, but the user set nothing.
            if not have:
                shown = ""
            elif opt.default is not None and have == uc.render(opt.default):
                shown = "default"
            else:
                shown = "set"
        else:
            shown = printable_ascii(have or "")[:80]
        suffix = f" [{shown}]" if shown else ""
        prompt = f"{printable_ascii(opt.title)[:80]} ({key}){suffix}: "
        for attempt in range(_MAX_ASKS):
            try:
                raw = _ask_hidden(ask_secret if opt.sensitive else ask, prompt)
            except getpass.GetPassWarning:
                say(f"{key} was not set: this terminal cannot read a secret without echoing it")
                break
            last = attempt == _MAX_ASKS - 1
            if not raw.strip():
                if not (opt.required and not have):
                    break
                say(f"{key} was not set" if last else f"{key} is required")
                continue
            try:
                uc.set_value(plugin.id, key, raw)
                break
            except uc.UserConfigError as exc:
                say(printable_ascii(str(exc)))
                if opt.sensitive and not uc.secret_store_available():
                    break  # no credential store: asking again cannot help
                if last:
                    say(f"{key} was not changed")
    try:
        uc.mark_configured(plugin.id)
    except uc.UserConfigError as exc:
        say(printable_ascii(str(exc)))
    try:
        return not uc.missing_required(plugin)
    except uc.UserConfigError:
        return False


def _prompt_tty(plugin: Plugin) -> bool:
    import getpass

    try:
        prompt_user_config(plugin, ask=input, ask_secret=getpass.getpass, say=print)
    except (EOFError, KeyboardInterrupt):
        print("\ncancelled")
        return False
    return True


def _maybe_prompt(plugin_id: str) -> None:
    """After enable or install: prompt on a TTY, else say how to configure. Never raises:
    an unreadable config store is reported, not raised (the plugin is already enabled)."""
    from ziro.plugins import discovery, user_config as uc

    try:
        plugin = next((p for p in discovery.get_registry().plugins() if p.id == plugin_id), None)
        if plugin is None or not uc.needs_prompt(plugin):
            return
    except uc.UserConfigError as exc:
        print(printable_ascii(str(exc)))
        return
    if sys.stdin.isatty():
        _prompt_tty(plugin)
    else:
        print(printable_ascii(f'{plugin.id} needs configuration: run "ziro plugin config {plugin.id}" in a terminal.'))


def _config(args: argparse.Namespace) -> int:
    from ziro.plugins import discovery, user_config as uc

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == args.id), None)
    if plugin is None:
        print(printable_ascii(f"no such plugin: {args.id}"))
        return 1
    if not plugin.user_config_schema:
        print(printable_ascii(f"{plugin.id} declares no options."))
        return 0
    rc = 0
    for item in args.set:
        key, eq, value = item.partition("=")
        opt = plugin.user_config_schema.get(key)
        if not eq:
            print("--set expects KEY=VALUE")  # never echo the argument: it may be a pasted secret
        elif opt is not None and opt.sensitive:
            # a value on the command line lands in shell history and ps
            print(printable_ascii(
                f"sensitive option {key} can only be set from the prompt (run ziro plugin config {plugin.id} in a terminal)"))
        else:
            try:
                uc.set_value(plugin.id, key, value)
                continue
            except uc.UserConfigError as exc:
                print(printable_ascii(str(exc)))
        rc = 1
    for key in args.unset:
        try:
            uc.unset_value(plugin.id, key)
        except uc.UserConfigError as exc:
            print(printable_ascii(str(exc)))
            rc = 1
    if not args.set and not args.unset and sys.stdin.isatty() and not _prompt_tty(plugin):
        rc = 1
    options = describe_options_lines(plugin)
    if options == [OPTIONS_UNREADABLE]:
        rc = 1  # the store could not be read: the rows are a placeholder, not the values
    for line in options:
        print(printable_ascii(line))
    return rc


def _info(args: argparse.Namespace) -> int:
    import dataclasses

    from ziro.plugins import discovery
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == args.id), None)
    if plugin is None:
        print(printable_ascii(f"no such plugin: {args.id}"))
        return 1
    try:  # the theme pass adds its notes to the plugin before they are listed
        from ziro_cli.tui.cc_theme import plugin_palettes

        plugin_palettes()
    except Exception:  # noqa: BLE001 - an advisory pass must not break the view
        pass
    m = build_consent_manifest(plugin)
    notes = [*m.notes, *discovery.plugin_runtime_notes(plugin)]
    # a missing dependency keeps the plugin off: say why, and how to fix it
    notes.extend(discovery.dependency_status_lines(plugin))
    m = dataclasses.replace(m, notes=notes)
    print(render_consent_manifest(m))
    from ziro.plugins.extras import extras_lines

    for line in extras_lines(plugin):
        print(printable_ascii(line))
    from ziro.plugins import installer

    if (installer.list_installed().get(plugin.id) or {}).get("pending_trust"):
        print(printable_ascii(f"update pending trust: run `ziro plugin retrust {plugin.id}`"))
    if discovery.plugin_needs_consent(plugin.id):
        # the tree holds content the consent never covered: the plugin needs a
        # new consent, and the user is told how to give it
        if plugin.id in installer.list_installed():
            print(printable_ascii(f"pending consent: run `ziro plugin retrust {plugin.id}`"))
        else:
            print(printable_ascii(
                "pending consent: this plugin's tree holds content its consent "
                "never covered, so it stays untrusted until you consent again"))
    from ziro.plugins.user_config import blocked_components

    options = describe_options_lines(plugin)
    if options:
        print("Config:")
        for line in options:
            print(f"  {printable_ascii(line)}")
    for line in blocked_components(plugin):
        print(printable_ascii(line))
    from ziro.plugins.invocables import component_detail_lines

    for line in component_detail_lines(plugin):
        print(printable_ascii(line))
    return 0


def _trust(args: argparse.Namespace, trust_it: bool) -> int:
    """Record (after the user sees every grant and agrees) or revoke trust for any discovered plugin."""
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == args.id), None)
    if plugin is None:
        print(printable_ascii(f"no such plugin: {args.id}"))
        return 1
    base = discovery._plugin_dir(plugin)
    if base is None:
        print(printable_ascii(f"plugin {plugin.id} has no directory on disk"))
        return 1
    if not trust_it:
        trust.revoke_plugin_trust(plugin.id)
        trust.revoke_plugin_persona_consent(plugin.id)  # an untrusted plugin keeps no persona either
        print(printable_ascii(f"untrusted {plugin.id}"))
        return 0
    cand = discovery.fresh_trust_candidate(plugin.id)  # consent and hash come from one fresh read
    if cand is None:
        print(printable_ascii(f"plugin changed on disk, run trust again: {plugin.id}"))
        return 1
    fresh, base, digest = cand
    print(render_consent_manifest(build_consent_manifest(fresh)))
    if not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            print("(non-interactive: pass --yes to trust)")
            return 1
        if input("Trust this plugin? [y/N] ").strip().lower() not in ("y", "yes"):
            print("not trusted")
            return 1
    unhashed = trust.unhashed_root_content(fresh.id, base)
    if unhashed:
        print(printable_ascii(f"cannot trust {plugin.id}: {', '.join(unhashed)} at the plugin root holds code "
                              "the trust hash does not cover"))
        return 1
    if not trust.record_plugin_trust(fresh.id, base, fresh.trust_entry, expected_hash=digest):
        print(printable_ascii(f"plugin changed on disk, run trust again: {plugin.id}"))
        return 1
    print(printable_ascii(f"trusted {plugin.id}"))
    if trust._strict_security():
        print("ZIRO_STRICT_SECURITY is set: dangerous parts stay inert.")
    return 0


# --- marketplace subcommands ------------------------------------------------

def _marketplace(args: argparse.Namespace) -> int:
    from ziro.plugins import marketplace

    op = args.mcmd
    if op == "add":
        try:
            marketplace.add_marketplace(args.name, args.source, args.ref)
        except marketplace.MarketplaceRefused as exc:
            print(printable_ascii(str(exc)))
            return 1
        print(printable_ascii(f"added marketplace {args.name} -> {_redact(args.source)}"))
        return 0
    if op == "remove":
        ok = marketplace.remove_marketplace(args.name)
        print(printable_ascii(f"removed {args.name}" if ok else f"no such marketplace: {args.name}"))
        return 0 if ok else 1
    if op == "auto-update":
        return _auto_update(args.name, args.state == "on")
    if op in ("accept", "decline"):
        return _extra_marketplaces(accept=op == "accept", yes=getattr(args, "yes", False))
    if op == "search":
        hits = marketplace.search(args.query)
        if not hits:
            print("no matches.")
            return 0
        for h in hits:
            desc = f"  ({h.description})" if h.description else ""
            print(printable_ascii(f"  {h.marketplace}:{h.name}{desc}"))
        return 0
    # list (default)
    markets = marketplace.list_marketplaces()
    if not markets:
        print("No marketplaces. `ziro plugin marketplace add <name> <git-url|path>`.")
        return 0
    for name, entry in sorted(markets.items()):
        ref = f" @ {entry.get('ref')}" if entry.get("ref") else ""
        print(printable_ascii(f"  {name}  {_redact(str(entry.get('source', '')))}{ref}"))
    return 0


def _redact(text: str) -> str:
    from ziro.plugins.fetchers import redact

    return redact(text)


def _auto_update(name: str, on: bool) -> int:
    from ziro.plugins import marketplace

    shown = printable_ascii(name)
    if name not in marketplace.list_marketplaces():
        print(f"no such marketplace: {shown}")
        return 1
    if not marketplace.set_auto_update(name, on):
        print(printable_ascii(
            marketplace.check_marketplace(name) or f"auto-update could not be changed for {name}"))
        return 1
    print(f"auto-update {'on' if on else 'off'} for {shown}")
    return 0


def _extra_marketplaces(*, accept: bool, yes: bool = False) -> int:
    """Answer the extra-marketplace prompt (D24). Accepting fails closed: off a TTY it needs
    ``--yes`` (a script never accepts what a project's settings list on its own); on a TTY it
    names each marketplace with its source and asks."""
    from ziro.plugins import cc_settings, marketplace

    project_dir = cc_settings.default_project_dir()
    if not accept:
        pending = marketplace.pending_extra_marketplaces(project_dir)
        rc = 0
        for line in marketplace.decline_extra_marketplaces(project_dir):
            print(printable_ascii(f"declined {line}" if line in pending else line))
            rc = rc or int(line not in pending)
        return rc
    pending = marketplace.pending_extra_marketplaces(project_dir)
    if pending and not yes:
        if not sys.stdin.isatty():
            print("(non-interactive: pass --yes to add these marketplaces)")
            return 1
        for name, entry in sorted(pending.items()):
            print(printable_ascii(f"  {marketplace.pending_label(name, entry)}"))
        try:
            answer = input("Add these marketplaces? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            print("not added")
            return 1
    lines = marketplace.register_extra_marketplaces(project_dir, consent=True)
    for line in lines:
        print(printable_ascii(line))
    return int(any(not line.startswith("added marketplace") for line in lines))


# --- argparse router --------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ziro plugin", description="Manage plugins.")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("list", help="List installed plugins.")

    ins = sub.add_parser("install", help="Install from a git url, local path, or marketplace:plugin.")
    ins.add_argument("source")
    ins.add_argument("ref", nargs="?", default=None, help="Pinned ref (branch/tag).")
    ins.add_argument("--scope", default="user", choices=("user", "project"))
    ins.add_argument("--yes", action="store_true", help="Trust + install without prompting.")
    ins.add_argument("--safe", action="store_true", help="Install with dangerous parts inert.")

    up = sub.add_parser("update", help="Re-fetch an installed plugin.")
    up.add_argument("id")
    up.add_argument("--yes", action="store_true")
    up.add_argument("--safe", action="store_true")

    rt = sub.add_parser("retrust", help="Consent again to an installed plugin whose update is pending trust.")
    rt.add_argument("id")
    rt.add_argument("--yes", action="store_true", help="Trust without prompting.")
    rt.add_argument("--safe", action="store_true", help="Keep dangerous parts inert.")

    for name in ("enable", "disable", "info"):
        sp = sub.add_parser(name)
        sp.add_argument("id")

    cfg = sub.add_parser("config", help="Set a plugin's userConfig options.")
    cfg.add_argument("id")
    cfg.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                     help="Set a non-sensitive option (sensitive ones are prompted for).")
    cfg.add_argument("--unset", action="append", default=[], metavar="KEY")

    tr = sub.add_parser("trust", help="Trust a discovered plugin (shows its grants first).")
    tr.add_argument("id")
    tr.add_argument("--yes", action="store_true", help="Trust without prompting.")
    ut = sub.add_parser("untrust", help="Revoke trust for a plugin.")
    ut.add_argument("id")

    va = sub.add_parser("validate", help="Check a plugin or marketplace directory.")
    va.add_argument("path")
    va.add_argument("--strict", action="store_true", help="Treat warnings as failures.")
    va.add_argument("--json", action="store_true", help="Print the result as JSON.")

    rm = sub.add_parser("remove")
    rm.add_argument("id")
    rm.add_argument("--keep-data", action="store_true", help="Keep the plugin's data dir.")

    mk = sub.add_parser("marketplace", help="Manage marketplaces.")
    msub = mk.add_subparsers(dest="mcmd")
    mka = msub.add_parser("add")
    mka.add_argument("name")
    mka.add_argument("source")
    mka.add_argument("ref", nargs="?", default=None)
    msub.add_parser("list")
    mkr = msub.add_parser("remove")
    mkr.add_argument("name")
    mks = msub.add_parser("search")
    mks.add_argument("query")
    mau = msub.add_parser("auto-update", help="Turn a marketplace's background auto-update on or off.")
    mau.add_argument("name")
    mau.add_argument("state", choices=("on", "off"))
    mkacc = msub.add_parser("accept", help="Add the marketplaces Claude Code settings list.")
    mkacc.add_argument("--yes", action="store_true", help="Add them without prompting (required off a TTY).")
    msub.add_parser("decline", help="Skip the marketplaces Claude Code settings list.")
    return p


_ID_COMMANDS = ("update", "remove", "enable", "disable", "info", "retrust")
# Discovered plugins (config, trust) keep their own ids, so a spelling is only mapped when no
# discovered plugin has the typed id.
_DISCOVERED_ID_COMMANDS = ("config", "trust", "untrust")


def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _dispatch(args)
    except OSError as exc:  # a state file that cannot be written ends in an exit code, not a traceback
        print(printable_ascii(f"ziro plugin: {exc}"))
        return 1


def _validate(args: argparse.Namespace) -> int:
    """Read-only: analyses the tree, never builds the registry or touches plugin state."""
    import json
    from pathlib import Path

    from ziro.plugins import validate

    reports = validate.validate_path(Path(args.path))
    if args.json:
        print(json.dumps(validate.to_json(reports, strict=args.strict), indent=2))
    else:
        print(validate.render_text(reports, strict=args.strict))
    return 1 if validate.overall(reports, strict=args.strict) == "failed" else 0


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "validate":
        return _validate(args)
    if args.cmd in ("install", "marketplace"):
        # Preapproved marketplaces must be registered before any marketplace
        # resolution — this one call site benefits both `install market:plugin`
        # (marketplace.resolve, in _install) and `marketplace search`/`list`
        # (_marketplace).
        _register_preapproved_best_effort()
    if args.cmd in _ID_COMMANDS:
        from ziro.plugins.installer import normalize_plugin_id

        args.id = normalize_plugin_id(args.id)  # plugin@market and market:plugin
    elif args.cmd in _DISCOVERED_ID_COMMANDS:
        from ziro.plugins import discovery
        from ziro.plugins.installer import normalize_plugin_id

        if all(p.id != args.id for p in discovery.get_registry().plugins()):
            args.id = normalize_plugin_id(args.id)
    if args.cmd == "list" or args.cmd is None:
        return _list()
    if args.cmd == "install":
        return _install(args)
    if args.cmd == "update":
        return _update(args)
    if args.cmd == "remove":
        return _remove(args)
    if args.cmd == "enable":
        return _enable(args, True)
    if args.cmd == "disable":
        return _enable(args, False)
    if args.cmd == "retrust":
        return _retrust(args)
    if args.cmd == "info":
        return _info(args)
    if args.cmd == "config":
        return _config(args)
    if args.cmd in ("trust", "untrust"):
        return _trust(args, args.cmd == "trust")
    if args.cmd == "marketplace":
        return _marketplace(args)
    return 0


def main() -> None:
    from ziro.lsp.process import install_process_hooks

    # main thread: a SIGTERM/SIGHUP ends the install's npm/git children and unwinds (scratch dirs are removed)
    install_process_hooks(unwind=True)
    raise SystemExit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
