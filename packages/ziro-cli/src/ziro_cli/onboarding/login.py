"""The steps of a provider sign-in, without a screen (F61).

The list, the free check of a key or an address, saving, and signing out. ``ziro login``, the
REPL and the TUI all call these, so a provider behaves the same in each. Config-free like the
rest of this package. A key is never in a message, a log line or an error."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx

from ziro.core.version import ziro_version
from ziro.llm.catalog import CATALOG, CatalogEntry
from ziro.llm.catalog_models import ModelInfo, ollama_model, ollama_root
from ziro.llm.custom import linked_entry, load_custom_providers, provider_ready
from ziro.state.env_store import PROVIDER_ENV, default_provider, provider_env
from ziro_cli.secrets_store import credential_source

_CHECK_TIMEOUT_S = 8.0
_TOP_UP = {"deepseek": "https://platform.deepseek.com/top_up"}
ODD_KEY = "That does not look like a key: it is empty, or has a space or an unusual character in it. Copy it again."

GROUP_TITLES: dict[str, str] = {
    "connected": "Connected", "popular": "Popular", "local": "On this computer", "other": "Other",
}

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
        names = [m["name"] for m in listed if isinstance(m["name"], str) and m["name"]]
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
