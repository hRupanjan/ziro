"""The steps of a provider sign-in, without a screen (F61).

The list, the free check of a key or an address, saving, and signing out. ``ziro login``, the
REPL and the TUI all call these, so a provider behaves the same in each. Config-free like the
rest of this package. A key is never in a message, a log line or an error."""
from __future__ import annotations

import asyncio
import contextlib
import io
import ipaddress
import os
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from ziro.core.version import ziro_version
from ziro.llm.catalog import CATALOG, CatalogEntry, catalog_entry
from ziro.llm.catalog_models import ModelInfo, ollama_model, ollama_root
from ziro.llm.custom import (
    ProvidersFileError, custom_providers_file, has_header_login, key_name_conflict, linked_entry, load_custom_providers,
    provider_ready, remove_custom_provider, save_custom_provider, shown_name as provider_name, sync_custom_provider,
    update_custom_providers, validate_custom_provider,
)
from ziro.secrets import SecretStoreError
from ziro.state.env_store import DEFAULT_PROVIDER_ENV, PROVIDER_ENV, default_provider, persist_env, provider_env
from ziro_cli.secrets_store import (
    Credential, credential_source, default_store, delete_credential, save_credential, sign_in_blocker, source_names,
    stored_login,
)

_CHECK_TIMEOUT_S = 8.0
_TOP_UP = {"deepseek": "https://platform.deepseek.com/top_up"}
_WINDOW = 64_000  # the context ziro needs to work well
GO_NOTE = "The key must come from a workspace with OpenCode Go. The check cannot tell."
ODD_KEY = "That does not look like a key: it is empty, or has a space or an unusual character in it. Copy it again."

GROUP_TITLES: dict[str, str] = {
    "connected": "Connected", "popular": "Popular", "local": "On this computer", "other": "Other",
}

_HEADER_LOGIN = "signs in with its own header in `custom_providers.json`."
_REFUSED: set[str] = set()  # the key names a provider refused in this process


@dataclass(frozen=True)
class ProviderRow:
    """One line of the provider list. ``label`` is empty for "Something else"."""

    label: str
    name: str
    group: Literal["connected", "popular", "local", "other"]
    status: str = ""  # how it is connected; empty when it is not
    note: str = ""
    own_entry: bool = False
    this_chat: bool = False
    is_default: bool = False


def _status(label: str) -> str:
    key = provider_env(label)["key"]
    if not key:
        return "connected, no key"
    if key in _REFUSED:
        return "sign in again"
    found = credential_source(key)
    if found is None and has_header_login(label):
        return "signs in with its own header"
    return "signed in" if found is None or found.kind in ("stored", "home") else f"using {key}"


def provider_rows(active: str | None = None) -> list[ProviderRow]:
    """The provider list, connected ones first. ``active`` is the provider of the open chat. No
    network, but it can touch the keyring: call it off the UI thread."""
    entries = load_custom_providers()
    own = [label for label in entries if label not in PROVIDER_ENV and linked_entry(label) is None]
    default = default_provider()

    def row(label: str, name: str, group: Literal["popular", "local", "other"], note: str) -> ProviderRow:
        ready = provider_ready(label)
        return ProviderRow(label, name, "connected" if ready else group, _status(label) if ready else "", note,
                           own_entry=label in own, this_chat=label == active, is_default=ready and label == default)

    rows = [row(e.id, e.name, e.group, e.note) for e in CATALOG if e.id not in own]
    rows += [row(label, label, "other", "your own entry") for label in own]
    rows.append(ProviderRow("", "Something else", "other", note="any OpenAI or Anthropic style address"))
    return sorted(rows, key=lambda r: list(GROUP_TITLES).index(r.group))


def clean_key(text: str) -> str | None:
    """A pasted key without the spaces, line breaks or quotes around it. None when nothing is left,
    or when it holds a character that no key has and no request header can carry."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text if text and all("!" <= c <= "~" for c in text) else None


@dataclass(frozen=True)
class CheckResult:
    """``save``: "on_repeat" means the user may save the key unchecked by confirming once more."""

    ok: bool
    message: str
    save: Literal["yes", "on_repeat", "no"]
    models: tuple[ModelInfo, ...] = ()


def _refuse(message: str) -> CheckResult:
    return CheckResult(False, message, "no")


async def check_sign_in(
    entry: CatalogEntry, *, key: str = "", base_url: str = "", transport: httpx.AsyncBaseTransport | None = None,
) -> CheckResult:
    """One free request (section 7.8), and for Ollama what it can run. Messages name a status
    number, never the answer's body, which could repeat the key."""
    headers = {"User-Agent": f"ziro/{ziro_version()}"}
    if entry.key_env:
        cleaned = clean_key(key)
        if cleaned is None:
            return _refuse(ODD_KEY)
        headers |= ({"x-api-key": cleaned, "anthropic-version": "2023-06-01"} if entry.id == "anthropic"
                    else {"Authorization": f"Bearer {cleaned}"})
    root = ollama_root(base_url or entry.base_url) if entry.ask_address else ""
    deadline = asyncio.get_running_loop().time() + _CHECK_TIMEOUT_S
    # A redirect would carry the key to another address.
    async with httpx.AsyncClient(transport=transport, timeout=_CHECK_TIMEOUT_S, follow_redirects=False,
                                 headers=headers) as client:
        try:
            async with asyncio.timeout_at(deadline):  # httpx's own limit starts again with every byte
                response = await client.get(root + entry.check)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):  # OSError: also the time limit
            if root:
                return _refuse(f"Nothing answers at `{root}`. Start Ollama, or change the address.")
            return CheckResult(False, f"Could not reach {entry.name}. Check your connection. "
                               "Enter again saves the key without a check.", "on_repeat")
        status = response.status_code
        if response.is_success:
            return await _ollama_models(client, root, response, deadline) if root else _key_works(entry, response)
    if entry.key_env and status in (401, 403):
        return _refuse(f"{entry.name} refused this key. Copy it again from `{entry.key_url}`.")
    if entry.key_env and (status == 429 or status >= 500):
        return CheckResult(False, f"{entry.name} has a problem right now ({status}). "
                           "Enter again saves the key without a check.", "on_repeat")
    return _refuse(f"{entry.name} answered {status}. Ziro may need an update.")


def _key_works(entry: CatalogEntry, response: httpx.Response) -> CheckResult:
    message = ""
    if top_up := _TOP_UP.get(entry.id):
        try:
            answer: object = response.json()
        except ValueError:
            answer = None
        if isinstance(answer, dict) and answer.get("is_available") is False:
            message = f"The key works, but the account has no balance. Top up at `{top_up}`."
    return CheckResult(True, message, "yes")


async def _ollama_models(client: httpx.AsyncClient, root: str, tags: httpx.Response, deadline: float) -> CheckResult:
    try:
        listed = tags.json()["models"]
        names = [m["name"] for m in listed if isinstance(m["name"], str) and usable_model(m["name"])]
    except (ValueError, KeyError, TypeError):
        return _refuse(f"What answers at `{root}` is not Ollama. Check the address.")
    at_once = asyncio.Semaphore(4)
    shown: dict[str, object] = {}

    async def show(name: str) -> None:
        async with at_once:
            with contextlib.suppress(httpx.HTTPError, ValueError):  # not described: still offered
                response = await client.post(f"{root}/api/show", json={"model": name})
                if response.is_success:
                    shown[name] = response.json()

    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout_at(deadline):
            await asyncio.gather(*(show(name) for name in names))
    models = [info for name in names if (info := ollama_model(name, shown.get(name)))]
    if not models:
        return _refuse("Ollama has no models yet. Run `ollama pull <model>`, then try again.")
    return CheckResult(True, "", "yes", tuple(sorted(models, key=lambda m: m.tools is False)))


_ADDRESS_FORM = "Type an address like `http://127.0.0.1:11434`"


def ollama_address(text: str) -> str:
    """The root of an Ollama server from what the user typed. Raises ``ValueError`` with a text for
    the user, which does not repeat the address: it could hold a password."""
    text = text.strip()
    try:
        url = urlsplit(text)
        ok = url.scheme in ("http", "https") and bool(url.hostname) and url.port != 0
    except ValueError:  # a bad port or a broken IPv6 address
        ok = False
    if not ok or any(c.isspace() for c in text) or url.query or url.fragment:
        raise ValueError(f"{_ADDRESS_FORM}.")
    if "@" in url.netloc:
        raise ValueError(f"{_ADDRESS_FORM}, without a user name or password.")
    path = url.path.rstrip("/").removesuffix("/v1").removesuffix("/api").rstrip("/")
    return f"{url.scheme}://{url.netloc}{path}"


def ollama_window_note(length: int | None) -> str:
    if length and length < _WINDOW:
        command = (f"in PowerShell with `$env:OLLAMA_CONTEXT_LENGTH={_WINDOW}; ollama serve`"
                   if sys.platform == "win32" else f"with `OLLAMA_CONTEXT_LENGTH={_WINDOW} ollama serve`")
        return (f"Ollama gives this model {length} tokens. Ziro needs about {_WINDOW} to work well. In the Ollama app, "
                f"raise the context length in Settings. Or start Ollama {command}.")
    return ""


def address_warning(base_url: str) -> str:
    """What the user must know about plain ``http`` to another computer, else empty."""
    url = urlsplit(base_url)
    host = url.hostname or ""
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost"
    return "" if url.scheme != "http" or local else "Your chats will travel to this address without encryption."


def mark_refused(label: str) -> None:
    """The provider refused the login in use: the list says "sign in again" until a new one is saved."""
    if key := provider_env(label)["key"]:
        _REFUSED.add(key)


def login_refused(exc: BaseException, provider: str) -> str | None:
    """The text for a turn that failed because ``provider`` refused the saved login, else None."""
    seen: list[BaseException] = []
    link: BaseException | None = exc
    while link is not None and link not in seen:
        if getattr(link, "status_code", None) == 401:
            break
        seen.append(link)
        link = link.__cause__ or link.__context__
    else:
        return None
    key = provider_env(provider)["key"]
    if not key or not (linked_entry(provider) or stored_login(key)):  # an exported key is not a saved login
        return None
    mark_refused(provider)
    return f"{provider_name(provider)} refused the saved login. Run `/login {provider}`."


# -- saving -----------------------------------------------------------------------------------------


class SignInError(Exception):
    """A sign-in or sign-out that stopped. The text is for the user."""


@contextlib.contextmanager
def _file_errors() -> Iterator[None]:
    """A file that cannot be read or written becomes a text for the user."""
    try:
        yield
    except (ProvidersFileError, SecretStoreError) as exc:
        raise SignInError(str(exc)) from None
    except OSError as exc:
        raise SignInError(f"Ziro could not write in {custom_providers_file().parent} ({type(exc).__name__}).") from None


def blocked(entry: CatalogEntry, *, can_prompt: bool) -> str | None:
    """Why signing in to ``entry`` cannot work, asked before the user types a key. ``can_prompt`` is
    False where a passphrase cannot be asked for (the TUI)."""
    if entry.key_env and (problem := sign_in_blocker(entry.key_env, can_prompt=can_prompt)):
        return problem
    if not entry.builtin:
        try:
            with _file_errors():
                update_custom_providers(lambda entries: None)  # reads it, and refuses a broken file
        except SignInError as exc:
            return str(exc)
        if entry.id in load_custom_providers() and linked_entry(entry.id) is None:
            return (f"'{entry.id}' is your own entry in {custom_providers_file()}. "
                    f"Rename or remove it to connect {entry.name} from the list.")
    if other := key_name_conflict(entry.id, entry.key_env, entry.base_url):
        return (f"'{other}' already uses {entry.key_env} on another address, so {entry.name} would share its key. "
                f"Rename or remove that entry in {custom_providers_file()}.")
    return None


def offered_key(entry: CatalogEntry) -> Literal["saved", "exported"] | None:
    """A key that is there already, so the user does not have to paste one (section 7.2)."""
    if not entry.key_env:
        return None
    return "saved" if stored_login(entry.key_env) else "exported" if os.environ.get(entry.key_env) else None


def save_sign_in(
    entry: CatalogEntry, *, key: str | None, base_url: str = "", models: Sequence[str] = (),
    context_length: int | None = None,
) -> None:
    """Save a login: the key, then the entry, then the live registry. ``key=None`` keeps the key that
    is there. With no ``models``, the ones of an earlier sign-in stay. Raises ``SignInError``."""
    with _file_errors():
        if key is not None and entry.key_env:
            save_credential(entry.key_env, key)
        if not entry.builtin:
            old = load_custom_providers().get(entry.id, {}) if linked_entry(entry.id) else {}
            address = f"{ollama_root(base_url)}/v1" if entry.ask_address and base_url else entry.base_url
            if not models:
                models = old.get("models") or ([entry.suggested_model] if entry.suggested_model else [])
                if context_length is None and old.get("base_url") == address:
                    context_length = old.get("context_length")
            # Headers the user added can hold a token: they stay with the address they were written for.
            headers = old.get("headers") or {} if old.get("base_url") == address else {}
            save_custom_provider(entry.id, style=entry.style, base_url=address, headers=headers,
                                 models=list(models), catalog=entry.id, context_length=context_length)
    sync_custom_provider(entry.id)
    _REFUSED.discard(entry.key_env)


def usable_model(name: str) -> bool:
    """Whether ``name`` can be shown, and kept in ``.env`` as it is. Names come from a server's list."""
    return bool(name) and all("!" <= c <= "~" for c in name) and dotenv_values(
        stream=io.StringIO(f"M={name}\n")) == {"M": name}


def listed_models(provider: str | None, *, current: str | None = None) -> list[str]:
    """The provider's usable model ids for either chat. Call off the event loop."""
    from ziro.llm.capabilities import list_models

    try:
        models = list_models(provider)
    except Exception:  # noqa: BLE001 - an offline catalog still allows a typed model
        models = []
    if current:
        models = [current, *models]
    return [model for model in dict.fromkeys(models) if usable_model(model)]


def default_save_error(label: str, model: str, error: SignInError) -> str:
    return f"This chat uses {provider_name(label)} with {model}. It is not the default: {error}"


def save_default_pair(label: str, model: str) -> None:
    """Make a picked model the default for new chats: first in its entry, then the two settings.
    Raises ``SignInError``."""
    from ziro.llm.registry import get_provider

    if not usable_model(model):
        raise SignInError("That does not look like a model name: it is empty, or has an unusual character in it.")
    row = linked_entry(label)
    listed = get_provider(label).capabilities.list_models() if row and row.models == "deepseek" else []

    def first(entries: dict[str, dict]) -> None:
        if entry := entries.get(label):
            old = [] if row else entry.get("models") or []
            entry["models"] = list(dict.fromkeys([model, *listed, *old]))

    with _file_errors():
        if label not in PROVIDER_ENV:
            update_custom_providers(first)
        persist_env({DEFAULT_PROVIDER_ENV: label, provider_env(label)["model"]: model})
        from ziro.core.ui_prefs import set_setup_pending, setup_pending

        if setup_pending():
            set_setup_pending(False)


def save_own_provider(
    *, label: str, style: str, base_url: str, api_key: str, extra_headers_json: str, models_csv: str,
) -> None:
    """Save a "Something else" form. Raises ``SignInError``; nothing is written on a rejected form."""
    try:
        url = urlsplit(base_url.strip())
        if url.scheme not in ("http", "https") or not url.hostname:  # with none, the key would go to OpenAI
            raise ValueError("The address must start with http:// or https://.")
        form = validate_custom_provider(label=label, style=style, base_url=base_url,
                                        extra_headers_json=extra_headers_json, models_csv=models_csv)
    except ValueError as exc:
        raise SignInError(str(exc)) from None
    key = clean_key(api_key)
    if key is None:
        raise SignInError(f"{ODD_KEY} For a server that needs no key, type any word.")
    name = provider_env(form["label"])["key"]
    with _file_errors():
        update_custom_providers(lambda entries: None)
        save_credential(name, key)
        save_custom_provider(**form)
    sync_custom_provider(form["label"])
    _REFUSED.discard(name)


def save_own_key(label: str, text: str) -> None:
    """Save a typed key for the user's own entry ``label``, unchecked: ziro knows no free request for
    it. Raises ``SignInError``."""
    key = clean_key(text)
    if key is None:
        raise SignInError(ODD_KEY)
    name = provider_env(label)["key"]
    with _file_errors():
        save_credential(name, key)
    sync_custom_provider(label)
    _REFUSED.discard(name)


# -- signing out ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SignOutPlan:
    """What signing out of ``label`` does. ``labels`` lose their login with it. With a ``refusal``
    there is nothing ziro can remove."""

    label: str
    key_env: str
    labels: tuple[str, ...]
    question: str
    refusal: str = ""


def _joined(labels: Sequence[str]) -> str:
    names = [provider_name(label) for label in labels]
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]


def _uses(key_env: str, found: Credential) -> str:
    if found.kind == "stored":
        return f"this key from `{found.source}`"
    return f"the exported `{key_env}`" if found.kind == "exported" else f"`{key_env}` from a `.env` file"


def _unreadable(key_env: str) -> bool:
    try:
        default_store().get(key_env)
    except SecretStoreError:
        return "file" in source_names()
    return False


def plan_sign_out(label: str) -> SignOutPlan:
    """What ``sign_out`` would do, for the question before it. Changes nothing."""
    entries = load_custom_providers()
    if label not in PROVIDER_ENV and label not in entries:
        return SignOutPlan(label, "", (label,), "", f"{provider_name(label)} is not connected.")
    key_env = provider_env(label)["key"]
    labels = tuple(dict.fromkeys(
        other for other in (*PROVIDER_ENV, *entries)
        if other == label or (key_env and provider_env(other)["key"] == key_env)))
    question = f"Sign out of {provider_name(label)}?"
    if len(labels) > 1:
        question = f"{_joined(labels)} share this key. {'Both' if len(labels) == 2 else 'All'} will be signed out."
    refusal = ""
    if key_env and not _unreadable(key_env):  # an unreadable store: sign_out says what is wrong
        found = credential_source(key_env)
        if found and found.kind == "stored" and found.source != "file":
            refusal = f"This key comes from `{found.source}`. Remove it there."
        elif linked_entry(label) is None:  # no entry of ours to remove either
            if found is None:
                refusal = (f"{provider_name(label)} {_HEADER_LOGIN} Ziro has no key to remove."
                           if has_header_login(label) else f"{provider_name(label)} is not connected.")
            elif found.kind in ("exported", "project"):
                refusal = f"{provider_name(label)} uses {_uses(key_env, found)}. Ziro does not remove it."
    return SignOutPlan(label, key_env, labels, question, refusal)


def sign_out(plan: SignOutPlan, *, active: str | None = None) -> str:
    """Delete the key and the entries ziro wrote, and return what to tell the user. ``active`` is the
    provider of the open chat. Raises ``SignInError``; no entry is removed when the key stays."""
    from ziro.llm.registry import note_signed_out

    if plan.refusal:
        raise SignInError(plan.refusal)
    who = _joined(plan.labels)  # the names come from the entries
    with _file_errors():
        deleted = bool(plan.key_env) and delete_credential(plan.key_env)
        try:
            for label in plan.labels:
                if linked_entry(label):
                    remove_custom_provider(label)
        finally:
            for label in plan.labels:
                sync_custom_provider(label)
                note_signed_out(label)
        still = [label for label in plan.labels if provider_ready(label)]
        if (default := os.environ.get(DEFAULT_PROVIDER_ENV)) in plan.labels and default not in still:
            persist_env({DEFAULT_PROVIDER_ENV: ""})
    _REFUSED.discard(plan.key_env)
    text = f"Signed out of {who}."
    if still and (found := credential_source(plan.key_env)):
        text += f" Ziro now uses {_uses(plan.key_env, found)}"
        text += "." if len(still) == len(plan.labels) else f" for {_joined(still)}."
    elif headers := [label for label in still if has_header_login(label)]:
        text += f" {'It still' if len(plan.labels) == 1 else _joined(headers)} {_HEADER_LOGIN}"
    if active in plan.labels and active not in still:
        text += f" This chat waits. Run `/login {active}` to go on, or pick another model with `/model`."
    return text + (" To cancel the key itself, delete it on the provider's page." if deleted else "")
