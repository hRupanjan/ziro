"""``ziro secrets``: set, list and delete the current home's secrets (F57).

Values come from a hidden prompt, or from stdin when it is not a terminal, never from argv
(argv lands in shell history and ``ps``). ``list`` prints names only. Exit codes: 0 ok, 1 the
store failed, 2 a usage error.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import secrets as _random
import contextlib
import os
import sys
import threading
from collections.abc import Callable

from ziro.secrets import SecretStoreError
from ziro_cli.secrets_store import STORES_ENV, EncryptedFileStore, default_store, source_names


def _read_value(name: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"{name} (input hidden): ").strip()
    return sys.stdin.readline().strip()


def _drop_plaintext(name: str) -> bool:
    """Remove ``name`` from the home's ``.env``: a plaintext copy is loaded into the environment,
    which beats the store, so it would shadow the value just stored."""
    from ziro.state.env_store import persist_env, read_env_file, user_env_path

    env_path = user_env_path()
    if name not in read_env_file(env_path):
        return False
    persist_env({name: ""}, path=env_path)  # an explicit path writes the file only
    return True


def _migrate() -> int:
    from ziro.state.env_store import (
        persist_env,
        provider_key_names,
        read_env_file,
        user_env_path,
    )

    env_path = user_env_path()
    keys = provider_key_names()
    found = {k: v for k, v in read_env_file(env_path).items() if k in keys and v}
    if not found:
        print(f"No provider API keys in {env_path}.")
        return 0
    if "file" not in source_names():  # the moved keys would resolve to nothing
        print(f"ziro secrets: {STORES_ENV} does not list `file`, so migrated keys would not be read; "
              f"add `file` to it first.", file=sys.stderr)
        return 1
    store = default_store()
    for name, value in found.items():
        store.set(name, value)  # raises before the file is touched
    backup = env_path.with_name(env_path.name + ".bak")
    data = env_path.read_bytes()
    with contextlib.suppress(FileNotFoundError):
        backup.unlink()  # an old backup: replaced, and the new one is created private from the start
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:  # the user deletes it once the store works for them
        fh.write(data)
    persist_env(dict.fromkeys(found, ""), path=env_path)  # an explicit path writes the file only
    print(f"Moved {', '.join(sorted(found))} from {env_path} into {store.path}. "
          f"A copy of the old file is in {backup}; delete it once ziro works.")
    return 0


DECLINED_FILE = ".secrets-migrate-declined"


def offer_migration(ask: Callable[[str], str]) -> list[str]:
    """F57 item 10: at an interactive launch, offer once to move this home's plaintext provider keys
    into the store. A "no" is remembered in the home, so the offer does not repeat; the launch
    notice and ``ziro config doctor`` keep saying the keys are in plaintext."""
    from ziro.core.paths import resolve_user_root
    from ziro_cli.secrets_store import store_available

    declined = resolve_user_root() / DECLINED_FILE
    if declined.exists() or not sys.stdin.isatty() or not store_available():
        return []
    try:
        answer = ask("Move these keys into the encrypted store now? [Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return []
    if answer not in ("", "y", "yes"):
        with contextlib.suppress(OSError):  # not remembered: asked again next launch, nothing lost
            declined.write_text("declined\n")
        return [f"Not moved. Run `ziro secrets migrate` any time (delete {declined} to be asked again)."]
    import io

    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            _migrate()
    except Exception as exc:  # noqa: BLE001 - startup must go on; the keys stay where they were
        return [f"Not moved: {exc if isinstance(exc, SecretStoreError) else type(exc).__name__}"]
    return out.getvalue().splitlines()


async def aoffer_migration() -> list[str]:
    """``offer_migration`` on a DAEMON thread: Ctrl-C at the prompt must not leave the process waiting
    on a non-daemon executor thread for Enter (the same reason as ``repl_input.aread_chat_line``)."""
    import asyncio

    loop = asyncio.get_running_loop()
    done: asyncio.Future[list[str]] = loop.create_future()

    def run() -> None:
        try:
            lines = offer_migration(input)
        except BaseException:  # noqa: BLE001 - the offer is optional
            lines = []
        def deliver() -> None:
            if not done.done():
                done.set_result(lines)

        loop.call_soon_threadsafe(deliver)

    threading.Thread(target=run, name="secrets-migrate-offer", daemon=True).start()
    return await done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ziro secrets", description="Manage the API keys stored encrypted in this ziro home.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("list", help="list the names of the stored secrets (never the values)")
    p_set = sub.add_parser("set", help="store a secret; the value is read from a hidden prompt or stdin")
    p_set.add_argument("name", help="the env-style name, like OPENROUTER_API_KEY")
    p_del = sub.add_parser("delete", help="remove a stored secret")
    p_del.add_argument("name")
    sub.add_parser("migrate", help="move the API keys in this home's .env into the store")
    sub.add_parser("keygen", help="print a new key for ZIRO_SECRETS_KEY (boxes with no OS credential store)")
    args = parser.parse_args(argv)
    store = default_store()
    try:
        if args.command == "list":
            names = store.names()
            print("\n".join(names) if names else f"No secrets stored in {store.home}.")
        elif args.command == "set":
            value = _read_value(args.name)
            if not value:
                print("No value given; nothing stored.", file=sys.stderr)
                return 2
            store.set(args.name, value)
            dropped = _drop_plaintext(args.name)
            print(f"Stored {args.name} in {store.path}" + (", and removed its plaintext copy from .env." if dropped else "."))
            if "file" not in source_names():
                print(f"Note: {STORES_ENV} does not list `file`, so ziro will not read this value.", file=sys.stderr)
        elif args.command == "delete":
            deleted = store.delete(args.name)
            dropped = _drop_plaintext(args.name)
            if not (deleted or dropped):
                print(f"{args.name} is not stored.", file=sys.stderr)
                return 1
            print(f"Deleted {args.name}" + (" (and its plaintext copy in .env)." if dropped else "."))
        elif args.command == "migrate":
            return _migrate()
        elif args.command == "keygen":
            print(base64.urlsafe_b64encode(_random.token_bytes(32)).decode())
        else:
            parser.print_usage(sys.stderr)
            return 2
    except SecretStoreError as exc:
        print(f"ziro secrets: {exc}", file=sys.stderr)
        return 1
    finally:
        if args.command in ("set", "delete", "migrate"):
            _record_names(store)
    return 0


def _record_names(store: EncryptedFileStore) -> None:
    from ziro_cli.homes import record_home

    try:
        names = store.names()
    except Exception:  # noqa: BLE001, the index is a convenience
        return
    record_home(names)
