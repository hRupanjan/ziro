"""The live model list and limits of a connected catalog provider (F61).

DeepSeek, OpenCode and Ollama each describe their models in their own shape; this reads
them into one ``CapabilitySource`` that the adapters also use as their gate. Nothing is
requested before the first question, and a question never waits longer than the read's
time limit: until an answer is there, the models of the user's entry stand in, with
unknown limits. Errors are logged by status or type only, because a body can repeat the key.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

from ziro.core.paths import resolve_user_data_dir
from ziro.core.version import ziro_version
from ziro.llm.catalog import CatalogEntry
from ziro.secrets import get_secret
from ziro.state.fileio import atomic_write_text, read_text_retry

if TYPE_CHECKING:
    import httpx

_TTL_S = 24 * 3600.0
_RETRY_S = 300.0  # after a failed read, so a turn does not wait for a dead server again and again
_OLLAMA_TTL_S = 30.0
_TIMEOUT_S = 5.0
_OLLAMA_TIMEOUT_S = 2.0
_REFRESH_WAIT_S = 0.25  # with an older answer at hand, a slow read finishes behind the caller's back
_OLLAMA_LOAD_S = 300.0
_OLLAMA_CONTEXT = 32_768
_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})
_SWITCH_LEVELS = frozenset({"low", "medium", "high"})  # Ollama maps a level to "on" for a model with only a switch

_now = time.monotonic


@dataclass(frozen=True)
class ModelInfo:
    """One model as its provider describes it; ``None`` is unknown."""

    id: str
    context: int | None = None
    max_output: int | None = None
    modalities: frozenset[str] | None = None
    tools: bool | None = None
    efforts: frozenset[str] = frozenset()
    thinks: bool = False  # send an explicit opt-out for off/none
    temperature: bool | None = None


class _Refused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")


def catalog_cache_path(provider_id: str) -> Path:
    return resolve_user_data_dir() / f"catalog_{provider_id}_models.json"


def _dig(value: object, *keys: str) -> object:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _items(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _levels(value: object) -> frozenset[str]:
    return frozenset(v for v in _items(value) if isinstance(v, str)) & _LEVELS


def _kinds(value: object) -> frozenset[str] | None:
    """Input types as ziro names them: ``image/png`` is an image and ``application/pdf`` a file."""
    kinds = {v.partition("/")[0] for v in _items(value) if isinstance(v, str)}
    return frozenset("file" if k == "application" else k for k in kinds) or None


def _prices(value: object) -> Iterator[float]:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in ("price", "read", "write") and isinstance(inner, (int, float)):
                yield inner
            else:
                yield from _prices(inner)


def _deepseek(item: object, model: str) -> ModelInfo:
    return ModelInfo(
        model, _count(_dig(item, "context_window")), _count(_dig(item, "max_output_tokens")),
        _kinds(_dig(item, "input_modalities")), True, _levels(_dig(item, "effort", "supported_levels")), True,
    )


def _opencode(item: object, model: str) -> ModelInfo | None:
    """None for a model ziro cannot use: not a chat model, or a free one, which answers 403 outside OpenCode."""
    prices = list(_prices(_dig(item, "cost")))
    if _dig(item, "type") not in (None, "chat") or (prices and not any(prices)):
        return None
    limits = [n for key in ("context", "input") if (n := _count(_dig(item, "limit", key)))]
    tools = _dig(item, "capabilities", "tools", "supported")
    temperature = _dig(item, "capabilities", "temperature")
    return ModelInfo(
        model, min(limits, default=None), _count(_dig(item, "limit", "output")),
        _kinds(_dig(item, "modalities", "input")), tools if isinstance(tools, bool) else None,
        _levels(_dig(item, "capabilities", "reasoning", "effort")),
        # OpenCode models can think even without a default or a list of effort levels.
        thinks=_dig(item, "capabilities", "reasoning", "supported") is True,
        temperature=temperature if isinstance(temperature, bool) else None,
    )


def ollama_root(base_url: str) -> str:
    return base_url.rstrip("/").removesuffix("/v1").rstrip("/")


def ollama_name(model: str) -> str:
    """Ollama reads a name without a tag as ``:latest``, and lists it that way."""
    return model if ":" in model.rpartition("/")[2] else f"{model}:latest"


def _running(answer: object) -> dict[str, int]:
    return {
        ollama_name(name): length for m in _items(_dig(answer, "models"))
        if isinstance(name := _dig(m, "name"), str) and (length := _count(_dig(m, "context_length")))
    }


def _client(timeout: float, transport: httpx.BaseTransport | None, key: str = "") -> httpx.Client:
    import httpx

    # A redirect would carry the key to another address.
    headers = {"User-Agent": f"ziro/{ziro_version()}"} | ({"Authorization": f"Bearer {key}"} if key else {})
    return httpx.Client(timeout=timeout, transport=transport, follow_redirects=False, headers=headers)


def _json(response: httpx.Response) -> object:
    if response.status_code != 200:
        raise _Refused(response.status_code)
    return response.json()


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, _Refused) else type(exc).__name__


def ollama_running_context(
    base_url: str, model: str, *, transport: httpx.BaseTransport | None = None,
) -> int | None:
    """The context length of ``model`` as it runs now; None when it does not run or nothing answers."""
    try:
        with _client(_OLLAMA_TIMEOUT_S, transport) as client:
            return _running(_json(client.get(f"{ollama_root(base_url)}/api/ps"))).get(ollama_name(model))
    except Exception as exc:  # noqa: BLE001
        logger.info("ollama did not say what is running ({})", _reason(exc))
        return None


def ollama_load(base_url: str, model: str, *, transport: httpx.BaseTransport | None = None) -> bool:
    """Ask Ollama to load ``model`` (a request without a prompt). Waits until it has: run it off the UI thread."""
    try:
        with _client(_OLLAMA_LOAD_S, transport) as client:
            _json(client.post(f"{ollama_root(base_url)}/api/generate", json={"model": model}))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.info("ollama did not load the model ({})", _reason(exc))
        return False


def ollama_model(name: str, shown: object, length: int | None = None) -> ModelInfo | None:
    """One Ollama model from its ``/api/show`` answer (None: not described) and the context ``length``
    it runs with. None for a model that cannot chat."""
    context = length or _OLLAMA_CONTEXT
    for key, value in details.items() if isinstance(details := _dig(shown, "model_info"), dict) else ():
        if key.endswith(".context_length") and (own := _count(value)):
            context = min(context, own)
    # Ollama has no output limit of its own; the reply shares the window with the question.
    limits = ModelInfo(name, context, max(1, context // 4))
    if not isinstance(capabilities := _dig(shown, "capabilities"), list):
        return limits
    if "completion" not in capabilities:
        return None
    efforts: frozenset[str] = frozenset()
    thinks = False
    if "thinking" in capabilities:
        values = _dig(shown, "thinking", "values")
        if values is None or True in _items(values):
            efforts = _SWITCH_LEVELS
        efforts = _levels(values) or efforts
        thinks = bool(efforts) and _dig(shown, "thinking", "default") is not False
    return ModelInfo(
        name, limits.context, limits.max_output,
        frozenset({"text", "image"} if "vision" in capabilities else {"text"}),
        "tools" in capabilities, efforts, thinks,
    )


class CatalogCapabilities:
    """The ``GatedSource`` of an entry linked to ``entry``, a row of the catalog."""

    answers_from: Literal["catalog", "fallback"] = "catalog"

    def __init__(
        self,
        entry: CatalogEntry,
        *,
        base_url: str,
        key_env: str,
        models: list[str],
        context_length: int | None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._entry = entry
        self._ollama = entry.models == "ollama"
        self._root = ollama_root(base_url)
        self._key_env = key_env
        self._fallback = [m for m in models if isinstance(m, str) and m]
        self._saved_context = _count(context_length)
        self._transport = transport
        self._timeout = _OLLAMA_TIMEOUT_S if self._ollama else _TIMEOUT_S
        self._cache_path = catalog_cache_path(entry.id)
        self._lock = threading.Lock()
        self._found: dict[str, ModelInfo] = {}
        self._good_until = 0.0
        self._reading: threading.Event | None = None
        self._answer_by = 0.0
        self._failed = False
        self._shown: dict[tuple[str, str], object] = {}  # (name, digest) -> /api/show, which only a new digest changes

    # --- reading ---

    @property
    def ollama_address(self) -> str:
        return self._root if self._ollama else ""

    def _answers(self) -> dict[str, ModelInfo]:
        """The models by id; empty when the provider gave no answer yet."""
        with self._lock:
            now = _now()
            if self._reading is None:
                if now < self._good_until:
                    return self._found
                key = get_secret(self._key_env) if self._key_env else ""
                if self._key_env and not key:
                    self._good_until = now + _RETRY_S
                    return self._found
                self._answer_by = now + (_REFRESH_WAIT_S if self._found else self._timeout)
                self._reading = threading.Event()
                threading.Thread(target=self._read, args=(key, self._reading), daemon=True,
                                 name=f"models-{self._entry.id}").start()
            reading, left = self._reading, self._answer_by - now
        reading.wait(max(0.0, left))
        return self._found

    def _read(self, key: str, done: threading.Event) -> None:
        found: list[ModelInfo] = []
        level = "INFO" if self._failed else "WARNING"  # a server that stays down is asked every 30 seconds
        try:
            found = self._read_ollama() if self._ollama else self._read_hosted(key)
            if not found:
                logger.log(level, "model list for {} is empty or has an unknown form", self._entry.id)
        except Exception as exc:  # noqa: BLE001, a list must never break a chat
            logger.log(level, "model list for {} not read ({})", self._entry.id, _reason(exc))
        finally:
            with self._lock:
                self._failed = not found
                if found:
                    self._found = {info.id: info for info in found}
                keep = _OLLAMA_TTL_S if self._ollama else _TTL_S if found else _RETRY_S
                self._good_until = _now() + keep
                self._reading = None
            done.set()

    def _read_hosted(self, key: str) -> list[ModelInfo]:
        try:
            if time.time() - os.path.getmtime(self._cache_path) < _TTL_S:
                if found := self._parse(json.loads(read_text_retry(self._cache_path))):
                    return found
        except (OSError, ValueError):
            pass
        with _client(self._timeout, self._transport, key) as client:
            answer = _json(client.get(self._entry.models_url))
        found = self._parse(answer)
        if found:
            try:
                atomic_write_text(self._cache_path, json.dumps(answer))
            except OSError as exc:
                logger.info("model list for {} not saved ({})", self._entry.id, type(exc).__name__)
        return found

    def _parse(self, answer: object) -> list[ModelInfo]:
        parse = _deepseek if self._entry.models == "deepseek" else _opencode
        return [info for item in _items(_dig(answer, "data"))
                if isinstance(model := _dig(item, "id"), str) and model and (info := parse(item, model))]

    def _read_ollama(self) -> list[ModelInfo]:
        with _client(self._timeout, self._transport) as client:

            def show(model: tuple[str, str]) -> object:
                if model in self._shown:
                    return self._shown[model]
                try:
                    answer = _json(client.post(f"{self._root}/api/show", json={"model": model[0]}))
                except Exception as exc:  # noqa: BLE001, one broken model does not hide the others
                    logger.info("ollama did not describe a model ({})", _reason(exc))
                    return None
                self._shown[model] = answer
                return answer

            tags = _items(_dig(_json(client.get(f"{self._root}{self._entry.models_url}")), "models"))
            models = [(name, str(_dig(m, "digest"))) for m in tags if isinstance(name := _dig(m, "name"), str) and name]
            try:
                running = _running(_json(client.get(f"{self._root}/api/ps")))
            except Exception as exc:  # noqa: BLE001, the saved length stands in
                logger.info("ollama did not say what is running ({})", _reason(exc))
                running = {}
            with ThreadPoolExecutor(4) as pool:
                shown = list(pool.map(show, models))
        return [info for (name, _), answer in zip(models, shown)
                if (info := ollama_model(name, answer, running.get(ollama_name(name)) or self._saved_context))]

    def _info(self, model: str) -> ModelInfo:
        found = self._answers()
        info = found.get(model) or (found.get(ollama_name(model)) if self._ollama else None)
        return info or self._unknown(model)

    def _unknown(self, model: str) -> ModelInfo:
        # A window guessed too large loses the start of a chat in silence, so Ollama's is never unknown.
        known = ollama_model(model, None, self._saved_context) if self._ollama else None
        return known or ModelInfo(model)

    # --- answers ---

    def models(self) -> list[ModelInfo]:
        """Every model this provider offers, else the ones of the user's entry."""
        found = self._answers()
        return [found[m] for m in sorted(found)] or [self._unknown(m) for m in self._fallback]

    def list_models(self) -> list[str]:
        return [info.id for info in self.models()]

    def context_length(self, model: str) -> int | None:
        return self._info(model).context

    def max_completion_tokens(self, model: str) -> int | None:
        return self._info(model).max_output

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        if parameter == "temperature":
            return self._entry.models != "opencode" or self._info(model).temperature is not False
        if parameter in ("max_tokens", "max_completion_tokens"):
            return True
        if parameter == "tool_choice":
            return False if self._ollama else None  # Ollama ignores it
        info = self._info(model)
        if parameter == "tools":
            return info.tools
        if parameter == "reasoning":
            if info.efforts or self.thinks_by_default(model):
                return True
            return None if info.tools is None else False  # no tools answer: the provider said nothing about it
        return None

    def input_modalities(self, model: str) -> frozenset[str] | None:
        return self._info(model).modalities

    def efforts(self, model: str) -> frozenset[str]:
        return self._info(model).efforts

    def thinks_by_default(self, model: str) -> bool:
        # DeepSeek's models think unless told not to, also when OpenCode serves them.
        if self._entry.models == "deepseek" or (self._entry.models == "opencode" and "deepseek" in model.lower()):
            return True
        return self._info(model).thinks
