"""``ziro login`` and ``ziro logout``: sign in to a provider in text (F61).

``run_login`` and ``run_logout`` are also the REPL's ``/login``, ``/logout`` and ``/settings``, and the
key and model steps of its first-run setup. They get ``ask`` and ``say``, so each front-end keeps its one
way to read the terminal. A key comes from a hidden prompt or from stdin, never from argv (argv lands in
shell history and ``ps``), and what was typed is never repeated. Exit codes: 0 done, 1 the sign-in
failed or could not be saved, 2 wrong usage.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import threading
import warnings
from collections.abc import Callable, Sequence
from typing import NoReturn

from ziro.llm.catalog import CatalogEntry, catalog_entry
from ziro.llm.catalog_models import ollama_load, ollama_root, ollama_running_context
from ziro.llm.custom import entry_model, linked_entry, load_custom_providers, provider_ready
from ziro.state.env_store import default_provider, provider_env
from ziro_cli.onboarding.login import (
    GROUP_TITLES, CheckResult, ProviderRow, SignInError, address_warning, blocked, check_sign_in, clean_key,
    offered_key, ollama_address, plan_sign_out, provider_name, provider_rows, save_default_pair, save_own_key,
    save_own_provider, save_sign_in, sign_out, usable_model,
)
from ziro_cli.secrets_store import plaintext_key_notice, sign_in_blocker, stored_login

Ask = Callable[[str, bool], str]  # prompt, hidden; raises EOFError to cancel
Say = Callable[[str], None]

_SHOWN = 20  # models on the screen at once
_WINDOW = 64_000  # the context ziro needs to work well
_SAVE_ANYWAY = " Enter again saves the key without a check."
_GO_NOTE = "The key must come from a workspace with OpenCode Go. The check cannot tell."
NO_KEY_ARGUMENT = "A key is never typed on the command line. Ziro asks for it."


class UsageError(SignInError):
    """The command was typed wrong: exit code 2."""


class Back(EOFError):
    """The user typed ``b``: one step back."""


def _asked(ask: Ask, question: str, hidden: bool = False) -> str:
    answer = ask(question, hidden).strip()
    if answer.lower() == "b":
        raise Back
    return answer


# -- the lists --------------------------------------------------------------------------------------


def _print_rows(rows: Sequence[ProviderRow], say: Say) -> None:
    group = ""
    for number, row in enumerate(rows, start=1):
        if row.group != group:
            group = row.group
            say(GROUP_TITLES[group])
        marks = [f"✓ {row.status}"] if row.status else []
        marks += ["this chat"] if row.this_chat else []
        marks += ["default"] if row.is_default else []
        say(f"  {number:>2}. {row.name:<14} {' · '.join(marks) or row.note}".rstrip())


def _pick_row(rows: Sequence[ProviderRow], ask: Ask, say: Say, start: str | None = None) -> ProviderRow:
    first = next((row for row in rows if row.label and row.label == start), None)
    while True:
        answer = _asked(ask, f"Pick a number or a name [{f'Enter = {first.name}, ' if first else ''}b = back]: ").lower()
        if not answer and first:
            return first
        if answer.isdecimal() and 1 <= int(answer) <= len(rows):
            return rows[int(answer) - 1]
        for row in rows:
            if answer and answer in (row.label.lower(), row.name.lower()):
                return row
        say("That is not in the list.")


def _known_label(typed: str) -> str:
    """The label behind what the user typed. An unknown one is not repeated: it could be a key."""
    label = typed.strip()
    if label in load_custom_providers():
        return label
    if catalog_entry(label.lower()):
        return label.lower()
    names = ", ".join(row.label for row in provider_rows() if row.label)
    raise UsageError(f"There is no provider with that name. Pick one of: {names}.")


def _pick_model(
    models: Sequence[str], ask: Ask, say: Say, *, current: str = "", notes: dict[str, str] | None = None,
    only_listed: bool = False,
) -> str | None:
    """A model from ``models`` by number, name, or a few letters that narrow the list. None when the
    user leaves it."""
    every = [model for model in models if usable_model(model)]
    shown = every
    enter = f"Enter = {current}" if current else "Enter skips"
    while True:
        if shown:
            say("Models")
        for number, model in enumerate(shown[:_SHOWN], start=1):
            say(f"  {number:>2}. {model}{(notes or {}).get(model, '')}")
        if len(shown) > _SHOWN:
            say(f"  and {len(shown) - _SHOWN} more: type a few letters to find one")
        answer = _asked(ask, f"Model, by number or name [{enter}, b = back]: ")
        if not answer:
            return current or None
        if answer.isdecimal() and 1 <= int(answer) <= len(shown[:_SHOWN]):
            return shown[int(answer) - 1]
        if answer in every:
            return answer
        if found := [model for model in every if answer.lower() in model.lower()]:
            shown = found
        elif only_listed or not usable_model(answer):
            say("That is not in the list.")
        elif not every or _asked(ask, "That is not in the list. Use it anyway? [y/N]: ").lower() in ("y", "yes"):
            return answer


def _listed_models(label: str) -> list[str]:
    try:
        from ziro.llm.capabilities import list_models

        return list_models(label)
    except Exception:  # noqa: BLE001 - with no list the user can still type a name
        return []


# -- signing in -------------------------------------------------------------------------------------


def _get_key(
    entry: CatalogEntry, ask: Ask, say: Say, *, offer: bool, use_exported: bool, interactive: bool,
) -> str | None:
    """A key the provider accepted, or None to go on with the one that is there. Raises ``SignInError``
    without a terminal, where nobody can answer a second question."""
    there = offered_key(entry) if offer or use_exported else None
    say(f"Make a key: {entry.key_url}")
    if entry.id == "opencode-go":
        say(_GO_NOTE)
    enter = f"Enter = use the {there} {entry.key_env}, " if there else ""
    question = f"Paste the {entry.name} key (input hidden) [{enter}b = back]: "
    value, keep, unchecked = "", False, False
    first = True
    while True:
        typed = "" if use_exported and first else _asked(ask, question, True)
        first = False
        if not typed and unchecked:
            return None if keep else value
        keep = not typed and there is not None
        if keep:  # the key the offer names: an exported one can differ from the saved one
            value = stored_login(entry.key_env) if there == "saved" else os.environ.get(entry.key_env, "")
        else:
            value = clean_key(typed) or ""
        result = asyncio.run(check_sign_in(entry, key=value))
        if result.ok:
            if result.message:
                say(result.message)
            return None if keep else value
        if not interactive:
            raise SignInError(result.message.removesuffix(_SAVE_ANYWAY))
        say(result.message)
        unchecked = result.save == "on_repeat"


def _save_key(entry: CatalogEntry, key: str | None, say: Say) -> None:
    save_sign_in(entry, key=key)
    say(f"{entry.name} is connected." if key is None else f"Signed in to {entry.name}.")
    if key is not None and (notice := plaintext_key_notice()):
        say(notice)


def _ollama(
    entry: CatalogEntry, ask: Ask, say: Say, *, address: str, model: str, current: str, interactive: bool,
) -> tuple[str, str] | None:
    """Section 7.3: the address, an installed model, and the context it really gets. ``address`` is
    tried first, without a question."""
    saved = ollama_root(load_custom_providers().get(entry.id, {}).get("base_url") or entry.base_url)
    typed = address
    while True:
        if not typed and interactive:
            typed = _asked(ask, f"Ollama address [Enter = {saved}, b = back]: ")
        try:
            root = ollama_address(typed or saved)
        except ValueError as exc:
            if not interactive:
                raise UsageError(str(exc)) from None
            result = CheckResult(False, str(exc), "no")
        else:
            result = asyncio.run(check_sign_in(entry, base_url=root))
        if result.ok:
            break
        if not interactive:
            raise SignInError(result.message)
        say(result.message)
        typed = ""
    if warning := address_warning(root):
        say(warning)
    save_sign_in(entry, key=None, base_url=root)
    say("Ollama is connected.")
    names = [info.id for info in result.models]
    if model:
        picked = next((name for name in names if name in (model, f"{model}:latest")), None)
        if picked is None:
            raise SignInError("Ollama does not have that model. Get it with `ollama pull <model>`, then try again.")
    else:
        notes = {info.id: "  (no tools)" for info in result.models if info.tools is False}
        try:
            picked = _pick_model(names, ask, say, current=current if current in names else "", notes=notes,
                                 only_listed=True)
        except EOFError:
            picked = None
        if picked is None:
            return None
    length = ollama_running_context(root, picked)
    if length is None:
        skip = " Ctrl+C skips this." if threading.current_thread() is threading.main_thread() else ""
        say(f"Loading {picked} in Ollama...{skip}")
        try:
            length = ollama_running_context(root, picked) if ollama_load(root, picked) else None
        except KeyboardInterrupt:
            say("Skipped.")
    if length and length < _WINDOW:
        say(f"Ollama gives this model {length} tokens. Ziro needs about {_WINDOW} to work well. In the Ollama app, "
            f"raise the context length in Settings. Or start Ollama with `OLLAMA_CONTEXT_LENGTH={_WINDOW} ollama serve`.")
    save_sign_in(entry, key=None, base_url=root, models=[picked], context_length=length)
    return entry.id, picked


def _something_else(ask: Ask, say: Say) -> str:
    """The form for an address that is not in the list. Returns the new label."""
    while True:
        style = _asked(ask, "Style of the API [openai/anthropic, b = back]: ").lower()
        if style not in ("openai", "anthropic"):
            say("Type openai or anthropic.")
            continue
        label = _asked(ask, "Short name (e.g. acme): ")
        base_url = _asked(ask, "Address (e.g. https://api.acme.com/v1): ")
        api_key = _asked(ask, "Key (input hidden): ", True)
        headers = _asked(ask, 'Extra headers as JSON (optional, e.g. {"X-Org":"foo"}): ')
        models = _asked(ask, "Models (comma-separated, first is default): ")
        try:
            save_own_provider(label=label, style=style, base_url=base_url, api_key=api_key,
                              extra_headers_json=headers, models_csv=models)
        except SignInError as exc:
            say(str(exc))
            continue
        say(f"{label} is connected.")
        if notice := plaintext_key_notice():
            say(notice)
        return label


def _sign_in(
    label: str, ask: Ask, say: Say, *, active: tuple[str, str] | None, model: str, address: str, use_exported: bool,
    interactive: bool,
) -> tuple[str, str] | None:
    own = label in load_custom_providers() and linked_entry(label) is None
    entry = None if own or not label else catalog_entry(label)
    if address and not (entry and entry.ask_address):
        raise UsageError("--address is only for Ollama.")
    if use_exported and not (entry and entry.key_env):
        raise UsageError("--use-exported is only for a provider from the list that needs a key.")
    if model and not usable_model(model):
        raise UsageError("That does not look like a model name.")
    suggested = entry.suggested_model if entry else ""
    if not interactive and not (model or suggested):
        raise UsageError("Without a terminal, name the model too: `--model <model>`.")
    sign_in = True
    if not label:
        label = _something_else(ask, say)
        sign_in = False
    else:
        say(provider_name(label))

    ready = provider_ready(label)
    if sign_in and ready and interactive and not (address or use_exported):
        again = next((row.status == "sign in again" for row in provider_rows() if row.label == label), False)
        options = ["Use it: pick a model"]
        stays = bool(plan_sign_out(label).refusal)
        options.append("Change the address" if entry and entry.ask_address
                       else "Sign in with a key" if entry and entry.builtin and stays else "New key")
        if not stays:
            options.append("Sign out")
        for number, option in enumerate(options, start=1):
            say(f"  {number}. {option}")
        usual = "2" if again else "1"
        while (choice := _asked(ask, f"Pick [Enter = {usual}, b = back]: ") or usual) not in "123"[:len(options)]:
            say("That is not in the list.")
        if choice == "3":
            run_logout(label, ask=ask, say=say, active=active[0] if active else None)
            return None
        sign_in = choice == "2"

    if active and active[0] == label:
        current = active[1]
    else:
        current = os.environ.get(provider_env(label)["model"]) or entry_model(label) or suggested
    if sign_in and (problem := blocked(entry, can_prompt=interactive) if entry
                    else sign_in_blocker(provider_env(label)["key"], can_prompt=interactive)):
        raise SignInError(problem)
    if entry and entry.ask_address:
        saved = ollama_root(load_custom_providers().get(label, {}).get("base_url") or "")
        return _ollama(entry, ask, say, address=address or ("" if sign_in else saved), model=model, current=current,
                       interactive=interactive)
    if sign_in and entry:
        if use_exported and (there := offered_key(entry)) != "exported":
            raise SignInError(
                f"{entry.key_env} is not exported." if there is None else
                f"Ziro uses the saved {entry.key_env}, not the exported one. Run `ziro logout {label}` first.")
        key = _get_key(entry, ask, say, offer=not ready, use_exported=use_exported, interactive=interactive)
        _save_key(entry, key, say)
    elif sign_in:
        save_own_key(label, _asked(ask, f"Key for {label} (input hidden) [b = back]: ", True))
        say(f"Saved the key of {label}. Ziro cannot check it here.")
    if model or not interactive:
        return label, model or suggested
    try:
        picked = _pick_model(_listed_models(label), ask, say, current=current)
    except EOFError:  # the login is saved: leaving here only leaves the model as it is
        picked = None
    return (label, picked) if picked else None


def run_login(
    provider: str | None, *, ask: Ask, say: Say, active: tuple[str, str] | None = None, model: str = "",
    address: str = "", use_exported: bool = False, interactive: bool = True,
) -> tuple[str, str] | None:
    """Sign in to ``provider`` (None: the user picks one) and return the picked provider and model, which
    the caller makes the default. None: the login is saved, or the user signed out, and no model was
    picked. ``active`` is the pair of the open chat. Raises ``EOFError`` when the user leaves before
    anything was saved, and ``SignInError`` with a text for the user. Blocks: run it off the event loop."""
    if provider is not None:
        return _sign_in(_known_label(provider), ask, say, active=active, model=model, address=address,
                        use_exported=use_exported, interactive=interactive)
    if not interactive:
        raise UsageError("Without a terminal, name the provider: `ziro login <provider>`.")
    while True:
        rows = provider_rows(active[0] if active else None)
        _print_rows(rows, say)
        row = _pick_row(rows, ask, say, active[0] if active else default_provider())
        try:
            return _sign_in(row.label, ask, say, active=active, model=model, address=address,
                            use_exported=use_exported, interactive=interactive)
        except Back:
            continue


def run_logout(
    provider: str | None, *, ask: Ask, say: Say, active: str | None = None, interactive: bool = True,
) -> bool:
    """Sign out of ``provider`` (None: the user picks one). False when nothing was signed out. Raises
    like ``run_login``."""
    if provider is None:
        if not interactive:
            raise UsageError("Without a terminal, name the provider: `ziro logout <provider>`.")
        rows = [row for row in provider_rows(active) if row.group == "connected"]
        if not rows:
            say("No provider is connected.")
            return False
        _print_rows(rows, say)
        label = _pick_row(rows, ask, say).label
    else:
        label = _known_label(provider)
    plan = plan_sign_out(label)
    if plan.refusal:
        raise SignInError(plan.refusal)
    if not interactive:
        if len(plan.labels) > 1:
            say(plan.question)
    elif _asked(ask, f"{plan.question} [y/N]: ").lower() not in ("y", "yes"):
        say("Nothing changed.")
        return False
    say(sign_out(plan, active=active))
    return True


# -- the commands -----------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    """Never repeats an argument: argparse would, and it could be a key."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: wrong usage. {NO_KEY_ARGUMENT}\n")


def at_terminal() -> bool:
    """Whether a person can answer. Windows calls its null device a terminal too, and a hidden prompt
    would wait there for a console key that never comes."""
    if not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    import msvcrt

    mode = ctypes.c_ulong()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def terminal_ask(question: str, hidden: bool) -> str:
    """Ask on the terminal. Without one a key is a line of stdin."""
    if not hidden:
        return input(question)
    if not at_terminal():
        return sys.stdin.readline()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(question)
        except getpass.GetPassWarning:
            raise SignInError("This terminal cannot hide what you type. Send the key on standard input.") from None


def _run(prog: str, step: Callable[[], None]) -> int:
    try:
        step()
    except UsageError as exc:
        print(f"{prog}: {exc}", file=sys.stderr)
        return 2
    except SignInError as exc:
        print(f"{prog}: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print(f"{prog}: stopped.", file=sys.stderr)
        return 1
    return 0


def login_main(argv: list[str]) -> int:
    parser = _Parser(prog="ziro login", allow_abbrev=False, description=(
        "Sign in to a provider and pick the model for new chats. The key is asked for, or read from standard input."))
    parser.add_argument("provider", nargs="?", help="the provider's name, like deepseek; without it ziro shows the list")
    parser.add_argument("--model", default="", help="the model for new chats")
    parser.add_argument("--address", default="", help="the address of your Ollama server")
    parser.add_argument("--use-exported", action="store_true", help="connect with the key in the environment")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    def step() -> None:
        pair = run_login(args.provider, ask=terminal_ask, say=print, model=args.model, address=args.address,
                         use_exported=args.use_exported, interactive=at_terminal())
        if pair:
            save_default_pair(*pair)
            print(f"New chats use {provider_name(pair[0])} with {pair[1]}.")

    return _run("ziro login", step)


def logout_main(argv: list[str]) -> int:
    parser = _Parser(prog="ziro logout", allow_abbrev=False,
                     description="Sign out of a provider: delete the key ziro saved for it in this home.")
    parser.add_argument("provider", nargs="?", help="the provider's name; without it ziro shows the list")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    def step() -> None:
        run_logout(args.provider, ask=terminal_ask, say=print, interactive=at_terminal())

    return _run("ziro logout", step)
