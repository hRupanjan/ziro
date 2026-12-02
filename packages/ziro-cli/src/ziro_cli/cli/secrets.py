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
import sys

from ziro.secrets import SecretStoreError, default_store, is_secret_name


def _read_value(name: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"{name} (input hidden): ").strip()
    return sys.stdin.readline().strip()


def _migrate() -> int:
    from ziro.state.env_store import persist_env, read_env_file, user_env_path

    env_path = user_env_path()
    found = {k: v for k, v in read_env_file(env_path).items() if is_secret_name(k) and v}
    if not found:
        print(f"No API keys in {env_path}.")
        return 0
    store = default_store()
    for name, value in found.items():
        store.set(name, value)  # raises before the file is touched
    persist_env(dict.fromkeys(found, ""), path=env_path)  # an explicit path writes the file only
    print(f"Moved {', '.join(sorted(found))} from {env_path} into {store.path}.")
    return 0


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
            print(f"Stored {args.name} in {store.path}.")
        elif args.command == "delete":
            if not store.delete(args.name):
                print(f"{args.name} is not stored.", file=sys.stderr)
                return 1
            print(f"Deleted {args.name}.")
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
    return 0
