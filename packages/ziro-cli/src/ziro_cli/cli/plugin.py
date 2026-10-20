"""`ziro plugin …` — the front-door CLI over the F34 installer + F35 marketplace.

Mirrors the in-chat `/plugins` command (F34.3) for a headless / scripting surface:
``ziro plugin {list | install | remove | enable | disable | update | info | trust | untrust |
marketplace {add|list|remove|search}}``. Consent is interactive on a TTY, else
fail-closed (``auto_deny_dangerous``); ``--yes`` trusts, ``--safe`` installs with
dangerous parts inert.

Thin: all real work lives in ``ziro.plugins.installer`` / ``ziro.plugins.marketplace``.
Import-light (no torch/graph).
"""

from __future__ import annotations

import argparse
import sys

from ziro.plugins.text import printable_ascii


def _consent_for(args: argparse.Namespace):
    """A consent callback honouring --yes/--safe, else prompting on a TTY, else
    fail-closed (dangerous denied)."""
    from ziro.plugins.consent import render_consent_manifest
    from ziro.plugins.installer import auto_deny_dangerous

    def consent(manifest):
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
            ans = input("Install? [Y/n] ").strip().lower()
            return "install" if ans in ("", "y", "yes") else "cancel"
        ans = input("Approve?  install / safe / cancel  [install]: ").strip().lower()
        return {"": "install", "install": "install", "safe": "safe_only",
                "safe-only": "safe_only", "cancel": "cancel"}.get(ans, "install")

    return consent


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

    plugins = discovery.get_registry().plugins()
    if not plugins:
        print("No plugins installed. `ziro plugin install <git-url|path>`.")
        return 0
    for p in plugins:
        counts: dict[str, int] = {}
        for c in p.components:
            counts[c.kind] = counts.get(c.kind, 0) + 1
        comp = " ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "-"
        state = "on " if p.enabled else "off"
        label = f"{p.id} ({p.display_name})" if p.display_name and p.display_name != p.name else p.id
        ver = f" v{p.version}" if p.version else ""
        print(printable_ascii(f"  {state} {label}{ver}  {comp}"))
    return 0


def _install(args: argparse.Namespace) -> int:
    from ziro.plugins import installer, marketplace

    source, ref = args.source, args.ref
    resolved = marketplace.resolve(source)
    if resolved is not None:
        source, ref = resolved
    print(printable_ascii(f"fetching {source} ..."))
    res = installer.install(source, ref=ref, scope=args.scope, consent=_consent_for(args))
    print(printable_ascii(f"{res.status}: {res.plugin_id or res.message}"))
    return 0 if res.status in ("installed", "safe_only") else 1


def _update(args: argparse.Namespace) -> int:
    from ziro.plugins import installer

    if args.id not in installer.list_installed():
        print(printable_ascii(f"not installed: {args.id}"))
        return 1
    res = installer.update(args.id, consent=_consent_for(args))
    print(printable_ascii(f"{res.status}: {res.plugin_id or res.message}"))
    return 0 if res.status in ("installed", "safe_only") else 1


def _remove(args: argparse.Namespace) -> int:
    from ziro.plugins import installer

    ok = installer.remove(args.id, keep_data=args.keep_data)
    print(printable_ascii(f"removed {args.id}" if ok else f"not installed: {args.id}"))
    return 0 if ok else 1


def _enable(args: argparse.Namespace, want: bool) -> int:
    from ziro.plugins import installer

    ok = (installer.enable if want else installer.disable)(args.id)
    print(printable_ascii(
        f"{'enabled' if want else 'disabled'} {args.id}" if ok else f"not installed: {args.id}"))
    return 0 if ok else 1


def _info(args: argparse.Namespace) -> int:
    import dataclasses

    from ziro.plugins import discovery
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest

    plugin = next((p for p in discovery.get_registry().plugins() if p.id == args.id), None)
    if plugin is None:
        print(printable_ascii(f"no such plugin: {args.id}"))
        return 1
    m = build_consent_manifest(plugin)
    m = dataclasses.replace(m, notes=[*m.notes, *discovery.plugin_runtime_notes(plugin)])
    print(render_consent_manifest(m))
    from ziro.plugins.user_config import blocked_components, describe_options

    options = describe_options(plugin)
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
        marketplace.add_marketplace(args.name, args.source, args.ref)
        print(printable_ascii(f"added marketplace {args.name} -> {args.source}"))
        return 0
    if op == "remove":
        ok = marketplace.remove_marketplace(args.name)
        print(printable_ascii(f"removed {args.name}" if ok else f"no such marketplace: {args.name}"))
        return 0 if ok else 1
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
        print(printable_ascii(f"  {name}  {entry.get('source', '')}{ref}"))
    return 0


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

    for name in ("enable", "disable", "info"):
        sp = sub.add_parser(name)
        sp.add_argument("id")

    tr = sub.add_parser("trust", help="Trust a discovered plugin (shows its grants first).")
    tr.add_argument("id")
    tr.add_argument("--yes", action="store_true", help="Trust without prompting.")
    ut = sub.add_parser("untrust", help="Revoke trust for a plugin.")
    ut.add_argument("id")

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
    return p


def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in ("install", "marketplace"):
        # Preapproved marketplaces must be registered before any marketplace
        # resolution — this one call site benefits both `install market:plugin`
        # (marketplace.resolve, in _install) and `marketplace search`/`list`
        # (_marketplace).
        _register_preapproved_best_effort()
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
    if args.cmd == "info":
        return _info(args)
    if args.cmd in ("trust", "untrust"):
        return _trust(args, args.cmd == "trust")
    if args.cmd == "marketplace":
        return _marketplace(args)
    return 0


def main() -> None:
    raise SystemExit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
