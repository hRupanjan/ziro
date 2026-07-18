# OpenAI provider + custom adapters Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a first-class `openai` provider and user-defined **custom adapters** (label-namespaced, openai- or anthropic-style, with base_url/api_key/extra_headers/models) selectable in the `ziro` TUI + console wizard.

**Architecture:** Native `openai` = a provider folder mirroring `anthropic` (1 registry line + 1 env entry). Custom = dynamic `ProviderSpec`s built at registry import from `~/.ziro/custom_providers.json` (structured config) + `.env` (`<LABEL>_API_KEY`/`<LABEL>_MODEL`), reusing the native openai/anthropic adapters. One-line `AnthropicAdapter` fix forwards `base_url`/`headers` so anthropic-style custom works without a duplicate adapter.

**Tech Stack:** Python, `langchain_openai.ChatOpenAI`, `langchain_anthropic.ChatAnthropic`, Textual (wizard), httpx (catalog), dataclasses.

## Global Constraints

- Engine code lives under `packages/ziro-core/src/ziro/`; frontends (`tui`, `onboarding`, `cli`, `main`) under `app/`. `app.<pkg>` aliases to `ziro.<pkg>` — edit real files under `packages/ziro-core/src/ziro/` for engine, `app/` for frontends.
- `mypy .` must stay green. No declared `Any`; concrete inferred types.
- Adapter SDK imports (`ChatOpenAI`, `ChatAnthropic`) MUST stay function-local inside `build()` (torch-free registry/capabilities reads — see openrouter/anthropic adapters).
- `adapter_loader` is a thunk `Callable[[], type[LLMAdapter]]` — never import the adapter at module top of `__init__.py`.
- Resolvers read env at call time (so in-session `/settings` key change takes effect on next rebuild).
- Secrets go in `~/.ziro/.env` only, never in `custom_providers.json`.
- Zero behavior change for `openrouter`/`anthropic` when no custom provider is defined.
- Run tests from repo root with `pytest`.

---

### Task 1: Native `openai` provider folder

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/providers/openai/__init__.py`
- Create: `packages/ziro-core/src/ziro/llm/providers/openai/adapter.py`
- Create: `packages/ziro-core/src/ziro/llm/providers/openai/catalog.py`
- Create: `packages/ziro-core/src/ziro/llm/providers/openai/connection.py`
- Test: `packages/ziro-core/tests/test_openai_provider.py`

**Interfaces:**
- Consumes: `ziro.llm.models` (`Connection`, `GenParams`, `ProviderSpec`, `CapabilitySource`), `ziro.llm.adapter.LLMAdapter`.
- Produces: module-level `PROVIDER: ProviderSpec` (name `"openai"`), `OpenAICapabilities`/`CAPABILITIES`, `OpenAIConnection`, `OpenAIAdapter`.

- [ ] **Step 0: Read the two templates in full**

Read `packages/ziro-core/src/ziro/llm/providers/openrouter/{__init__,adapter,catalog,connection}.py` and `.../anthropic/{__init__,catalog,connection}.py`. The openai adapter mirrors openrouter's `build()` (ChatOpenAI + base_url/headers); the openai catalog mirrors anthropic's (live fetch + `_FALLBACK`).

- [ ] **Step 1: Write the failing test**

```python
# test_openai_provider.py
def test_openai_provider_registered():
    from ziro.llm.registry import available_providers, get_provider
    assert "openai" in available_providers()
    spec = get_provider("openai")
    assert spec.name == "openai"
    assert spec.stub is False


def test_openai_provider_of_model():
    from ziro.llm.capabilities import provider_of_model
    assert provider_of_model("gpt-4o") == "openai"
    assert provider_of_model("o3-mini") == "openai"


def test_openai_connection_reads_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example/v1")
    from ziro.llm.providers.openai.connection import OpenAIConnection
    conn = OpenAIConnection().resolve()
    assert conn.api_key == "sk-test"
    assert conn.base_url == "https://example/v1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_openai_provider.py -v`
Expected: FAIL — `"openai" not in available_providers()` / import errors.

- [ ] **Step 3: Write `connection.py`**

```python
import os
from ziro.llm.models import Connection


class OpenAIConnection:
    def resolve(self) -> Connection:
        return Connection(
            api_key=os.getenv("OPENAI_API_KEY", ""),
            base_url=os.getenv("OPENAI_BASE_URL") or None,
            headers={},
        )
```

- [ ] **Step 4: Write `catalog.py`** (mirror `anthropic/catalog.py`)

```python
from __future__ import annotations
import json, os, time
from pathlib import Path
import httpx

_CACHE = Path.home() / ".ziro" / "openai_model_catalog.json"
_TTL = 24 * 3600
# API does not expose context/max-output; documented fallback (update as OpenAI ships).
_FALLBACK: dict[str, tuple[int, int]] = {
    "gpt-4o": (128_000, 16_384),
    "gpt-4o-mini": (128_000, 16_384),
    "gpt-4.1": (1_047_576, 32_768),
    "o3": (200_000, 100_000),
    "o3-mini": (200_000, 100_000),
}
_DEFAULT_CTX = 128_000
_DEFAULT_MAX_OUT = 16_384


def _fetch_ids() -> list[str]:
    key = os.getenv("OPENAI_API_KEY", "")
    if not key:
        return sorted(_FALLBACK)
    try:
        r = httpx.get("https://api.openai.com/v1/models",
                      headers={"Authorization": f"Bearer {key}"}, timeout=10.0)
        r.raise_for_status()
        return sorted(m["id"] for m in r.json().get("data", []))
    except Exception:
        return sorted(_FALLBACK)


def list_model_ids() -> list[str]:
    try:
        if _CACHE.is_file() and time.time() - _CACHE.stat().st_mtime < _TTL:
            return list(json.loads(_CACHE.read_text("utf-8")))
    except Exception:
        pass
    ids = _fetch_ids()
    try:
        _CACHE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE.write_text(json.dumps(ids), "utf-8")
    except Exception:
        pass
    return ids


def get_context_length(model: str) -> int:
    return _FALLBACK.get(model, (_DEFAULT_CTX, 0))[0]


def get_max_completion_tokens(model: str) -> int:
    return _FALLBACK.get(model, (0, _DEFAULT_MAX_OUT))[1] or _DEFAULT_MAX_OUT


def supports_parameter(model: str, parameter: str) -> bool:
    # OpenAI chat models accept these; o-series reasoning handled by adapter kwargs.
    return parameter in {"max_completion_tokens", "temperature", "reasoning"}


def supports_multimodal(model: str) -> bool:
    return model.startswith(("gpt-4o", "gpt-4.1", "o3", "o4"))


class OpenAICapabilities:
    def list_models(self) -> list[str]:
        return list_model_ids()

    def context_length(self, model: str) -> int:
        return get_context_length(model)

    def max_completion_tokens(self, model: str) -> int:
        return get_max_completion_tokens(model)

    def supports_parameter(self, model: str, parameter: str) -> bool:
        return supports_parameter(model, parameter)

    def supports_multimodal(self, model: str) -> bool:
        return supports_multimodal(model)


CAPABILITIES = OpenAICapabilities()
```

Confirm the exact `CapabilitySource` method names/signatures from `models.py` in Step 0 and match them precisely (the above mirrors anthropic; adjust if the protocol differs).

- [ ] **Step 5: Write `adapter.py`** (mirror `openrouter/adapter.py`, gate via this catalog)

```python
from __future__ import annotations
from pydantic import SecretStr
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import Connection, GenParams
from . import catalog


class OpenAIAdapter(LLMAdapter):
    # copy the OpenrouterAdapter body verbatim EXCEPT build(); reuse its
    # __init__/invoke/ainvoke/stream/astream/bind_tools/model/context_window/
    # max_output_tokens/supports implementations (they wrap a LangChain Runnable).

    @classmethod
    def build(cls, *, model: str, connection: Connection, params: GenParams,
              retry_cfg=None) -> "OpenAIAdapter":
        from langchain_openai import ChatOpenAI  # function-local (torch-free)
        kwargs: dict = {}
        if params.max_tokens and catalog.supports_parameter(model, "max_completion_tokens"):
            kwargs["max_completion_tokens"] = params.max_tokens
        if params.temperature is not None and catalog.supports_parameter(model, "temperature"):
            kwargs["temperature"] = params.temperature
        if params.reasoning_effort and catalog.supports_parameter(model, "reasoning"):
            kwargs["reasoning_effort"] = params.reasoning_effort
        llm = ChatOpenAI(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=connection.headers or {},
            **kwargs,
        )
        return cls(llm, model=model, caps=catalog.CAPABILITIES, retry_cfg=retry_cfg)
```

Match `OpenrouterAdapter`'s exact constructor signature (from Step 0) — the `cls(llm, ...)` args above are illustrative; use whatever `OpenrouterAdapter.__init__`/`build` return-construct uses (likely stores the runnable, model, caps). Prefer subclassing or copying the shared body; do NOT invent a new base contract.

- [ ] **Step 6: Write `__init__.py`**

```python
from ziro.llm.models import ProviderSpec
from .catalog import CAPABILITIES
from .connection import OpenAIConnection


def _load_adapter():
    from .adapter import OpenAIAdapter
    return OpenAIAdapter


PROVIDER = ProviderSpec(
    name="openai",
    adapter_loader=_load_adapter,
    capabilities=CAPABILITIES,
    connection=OpenAIConnection(),
    stub=False,
)
```

- [ ] **Step 7: Register in the registry + env + config + validate**

- `registry.py` (~L12 import, L23-26 `_PROVIDERS`): `from ziro.llm.providers import openai` and add `"openai": openai.PROVIDER`.
- `env_store.py` `PROVIDER_ENV` (~L22): add `"openai": {"key": "OPENAI_API_KEY", "model": "OPENAI_MODEL"}`.
- `config.py` `PROVIDER_DEFAULT_MODEL` (~L39): add `"openai": "gpt-4o"` (or a sensible default).
- `capabilities.py` `provider_of_model` (~L22-35): add `if model.startswith(("gpt-", "o1", "o3", "o4")): return "openai"` (place BEFORE the `"/" in id → openrouter` check so `gpt-4o` isn't misread; verify ordering with the openrouter heuristic).
- `onboarding/validate.py` `_CHECK` (~L8): add `"openai"` entry validating `OPENAI_API_KEY` (mirror the openrouter/anthropic key check).

- [ ] **Step 8: Run tests + mypy**

Run: `pytest packages/ziro-core/tests/test_openai_provider.py -v && mypy packages/ziro-core/src/ziro/llm/providers/openai/`
Expected: PASS, no type errors.

- [ ] **Step 9: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/openai/ packages/ziro-core/tests/test_openai_provider.py packages/ziro-core/src/ziro/llm/registry.py packages/ziro-core/src/ziro/state/env_store.py packages/ziro-core/src/ziro/core/config.py packages/ziro-core/src/ziro/llm/capabilities.py packages/ziro-core/src/ziro/llm/providers/anthropic
git commit -m "feat(llm): add native openai provider"
```

---

### Task 2: `AnthropicAdapter` forwards `base_url` + `headers`

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py` (`build` ~L36-61)
- Test: `packages/ziro-core/tests/test_anthropic_adapter_base_url.py`

**Interfaces:**
- Consumes: `Connection.base_url`, `Connection.headers`.
- Produces: no signature change — `build` now passes `base_url`/`default_headers` to `ChatAnthropic` when present.

- [ ] **Step 1: Write the failing test**

```python
def test_anthropic_build_forwards_base_url(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

    import langchain_anthropic
    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", FakeChat)

    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.models import Connection, GenParams
    AnthropicAdapter.build(
        model="claude-sonnet-5",
        connection=Connection(api_key="k", base_url="https://proxy/v1",
                              headers={"X-Org": "foo"}),
        params=GenParams(max_tokens=1024),
    )
    assert captured.get("base_url") == "https://proxy/v1"
    assert captured.get("default_headers") == {"X-Org": "foo"}


def test_anthropic_build_omits_empty_base_url(monkeypatch):
    captured = {}

    class FakeChat:
        def __init__(self, **kw):
            captured.update(kw)

    import langchain_anthropic
    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", FakeChat)
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.models import Connection, GenParams
    AnthropicAdapter.build(model="claude-sonnet-5",
                           connection=Connection(api_key="k"),
                           params=GenParams(max_tokens=1024))
    assert "base_url" not in captured
    assert captured.get("default_headers") in (None, {})
```

Confirm the `ChatAnthropic` import path used by the real adapter in Step 0 of Task 1 (patch the same symbol the adapter imports).

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_anthropic_adapter_base_url.py -v`
Expected: FAIL — `base_url` not forwarded.

- [ ] **Step 3: Add the forwarding to `build`**

In `AnthropicAdapter.build`, after the existing kwargs are assembled and before `ChatAnthropic(...)`:

```python
if connection.base_url:
    kwargs["base_url"] = connection.base_url
if connection.headers:
    kwargs["default_headers"] = dict(connection.headers)
```

Do not otherwise change the existing forced-`max_tokens` / `thinking` logic.

- [ ] **Step 4: Run test + existing anthropic tests**

Run: `pytest packages/ziro-core/tests/test_anthropic_adapter_base_url.py -k anthropic -v && pytest -k anthropic -q`
Expected: PASS (native anthropic path unchanged — both `None`/empty → omitted).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py packages/ziro-core/tests/test_anthropic_adapter_base_url.py
git commit -m "feat(llm): anthropic adapter forwards base_url/headers when set"
```

---

### Task 3: `env_store.provider_env` helper for dynamic labels

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/env_store.py` (near `PROVIDER_ENV` ~L22, `resolve_api_key` ~L128)
- Test: `packages/ziro-core/tests/test_provider_env_helper.py`

**Interfaces:**
- Produces: `provider_env(provider: str) -> dict[str, str]` returning `{"key": ..., "model": ...}` — static `PROVIDER_ENV` entry for a built-in, else derived `<UPPER>_API_KEY`/`<UPPER>_MODEL` for a dynamic label. Consumed by config/wizard/prompts wherever they currently index `PROVIDER_ENV[provider]`.

- [ ] **Step 1: Write the failing test**

```python
def test_provider_env_builtin():
    from ziro.state.env_store import provider_env
    assert provider_env("openrouter")["key"] == "OPENROUTER_API_KEY"


def test_provider_env_dynamic_label():
    from ziro.state.env_store import provider_env
    assert provider_env("acme") == {"key": "ACME_API_KEY", "model": "ACME_MODEL"}


def test_provider_env_label_with_dashes():
    from ziro.state.env_store import provider_env
    # labels are sanitized to valid env-var stems
    assert provider_env("my-corp")["key"] == "MY_CORP_API_KEY"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_provider_env_helper.py -v`
Expected: FAIL — `ImportError: cannot import name 'provider_env'`.

- [ ] **Step 3: Add the helper**

```python
import re


def _env_stem(label: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", label.upper())


def provider_env(provider: str) -> dict[str, str]:
    if provider in PROVIDER_ENV:
        return PROVIDER_ENV[provider]
    stem = _env_stem(provider)
    return {"key": f"{stem}_API_KEY", "model": f"{stem}_MODEL"}
```

- [ ] **Step 4: Route existing `PROVIDER_ENV[provider]` index sites through the helper**

`git grep -n "PROVIDER_ENV\[" packages/ src/ app/`. Replace direct `PROVIDER_ENV[prov]["key"|"model"]` reads in `config.py` (`provider_api_key`, `get_default_model`), `wizard.py` (`_model_env_var`), and `prompts.py` with `provider_env(prov)["key"|"model"]`. Leave the `USER_ENV_KEYS` generation loop as-is (built-ins only — custom labels are authored explicitly by the wizard, see Task 4).

- [ ] **Step 5: Run tests + mypy**

Run: `pytest packages/ziro-core/tests/test_provider_env_helper.py -v && mypy packages/ziro-core/src/ziro/state/env_store.py`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/state/env_store.py packages/ziro-core/src/ziro/core/config.py app/tui/screens/wizard.py app/onboarding/prompts.py packages/ziro-core/tests/test_provider_env_helper.py
git commit -m "feat(llm): provider_env helper resolves dynamic custom labels"
```

---

### Task 4: Custom provider loading + dynamic registration

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/custom.py`
- Modify: `packages/ziro-core/src/ziro/llm/registry.py` (after static `_PROVIDERS`)
- Test: `packages/ziro-core/tests/test_custom_providers.py`

**Interfaces:**
- Consumes: `provider_env` (Task 3), `Connection`/`ProviderSpec`/`CapabilitySource` (`models.py`), native `OpenAIAdapter` (Task 1) + `AnthropicAdapter` (Task 2) via loader thunks.
- Produces:
  - `CUSTOM_PROVIDERS_FILE: Path` (`~/.ziro/custom_providers.json`).
  - `load_custom_providers() -> dict[str, dict]` — `{label: {"style","base_url","headers","models"}}`, tolerant ({} on missing/malformed).
  - `save_custom_provider(label, style, base_url, headers, models) -> None` — writes/merges the JSON (used by the wizard, Task 5).
  - `register_custom_providers(providers: dict[str, ProviderSpec]) -> None` — mutates the passed `_PROVIDERS` dict, skipping labels colliding with built-ins.
  - `StaticCapabilities(models: list[str])`, `CustomConnection(label, base_url, headers)`.

- [ ] **Step 0: Read `registry.py` end-to-end** to see exactly where to call `register_custom_providers` (after the two static entries, before `get_provider` is first callable) and confirm `_PROVIDERS` is the dict to mutate.

- [ ] **Step 1: Write the failing test**

```python
# test_custom_providers.py
import json
from pathlib import Path
import ziro.llm.custom as custom


def _write(tmp: Path, data: dict) -> Path:
    f = tmp / "custom_providers.json"
    f.write_text(json.dumps(data), "utf-8")
    return f


def test_load_and_register(tmp_path, monkeypatch):
    f = _write(tmp_path, {
        "acme": {"style": "openai", "base_url": "https://api.acme/v1",
                 "headers": {"X-Org": "foo"}, "models": ["acme-lg", "acme-sm"]},
    })
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    loaded = custom.load_custom_providers()
    assert loaded["acme"]["style"] == "openai"

    providers: dict = {}
    custom.register_custom_providers(providers)
    assert "acme" in providers
    assert providers["acme"].name == "acme"
    assert providers["acme"].capabilities.list_models() == ["acme-lg", "acme-sm"]


def test_custom_connection_reads_env(tmp_path, monkeypatch):
    f = _write(tmp_path, {"acme": {"style": "openai", "base_url": "https://api.acme/v1",
                                    "headers": {}, "models": ["acme-lg"]}})
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    monkeypatch.setenv("ACME_API_KEY", "sk-acme")
    providers: dict = {}
    custom.register_custom_providers(providers)
    conn = providers["acme"].connection.resolve()
    assert conn.api_key == "sk-acme"
    assert conn.base_url == "https://api.acme/v1"


def test_malformed_file_is_empty(tmp_path, monkeypatch):
    f = tmp_path / "custom_providers.json"
    f.write_text("{ not json", "utf-8")
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    assert custom.load_custom_providers() == {}


def test_collision_with_builtin_skipped(tmp_path, monkeypatch):
    f = _write(tmp_path, {"openrouter": {"style": "openai", "base_url": "x",
                                          "headers": {}, "models": ["m"]}})
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    providers = {"openrouter": object()}  # pretend built-in present
    custom.register_custom_providers(providers)
    assert providers["openrouter"].__class__ is object  # not overwritten
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_custom_providers.py -v`
Expected: FAIL — module/attrs missing.

- [ ] **Step 3: Write `custom.py`**

```python
from __future__ import annotations
import json, os
from pathlib import Path
from ziro.llm.models import Connection, GenParams, ProviderSpec
from ziro.state.env_store import provider_env

CUSTOM_PROVIDERS_FILE = Path.home() / ".ziro" / "custom_providers.json"


def load_custom_providers() -> dict[str, dict]:
    try:
        if not CUSTOM_PROVIDERS_FILE.is_file():
            return {}
        data = json.loads(CUSTOM_PROVIDERS_FILE.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_custom_provider(label: str, *, style: str, base_url: str,
                         headers: dict[str, str], models: list[str]) -> None:
    data = load_custom_providers()
    data[label] = {"style": style, "base_url": base_url,
                   "headers": headers, "models": models}
    CUSTOM_PROVIDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CUSTOM_PROVIDERS_FILE.write_text(json.dumps(data, indent=2), "utf-8")


class StaticCapabilities:
    def __init__(self, models: list[str]) -> None:
        self._models = list(models)

    def list_models(self) -> list[str]:
        return list(self._models)

    def context_length(self, model: str) -> int:
        return 128_000

    def max_completion_tokens(self, model: str) -> int:
        return 8_192

    def supports_parameter(self, model: str, parameter: str) -> bool:
        return True  # permissive: user's own endpoint; params sent as-is

    def supports_multimodal(self, model: str) -> bool:
        return False


class CustomConnection:
    def __init__(self, label: str, base_url: str, headers: dict[str, str]) -> None:
        self._key_env = provider_env(label)["key"]
        self._base_url = base_url or None
        self._headers = dict(headers or {})

    def resolve(self) -> Connection:
        return Connection(api_key=os.getenv(self._key_env, ""),
                          base_url=self._base_url, headers=dict(self._headers))


def _loader_for(style: str):
    def _load():
        if style == "anthropic":
            from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
            return AnthropicAdapter
        from ziro.llm.providers.openai.adapter import OpenAIAdapter
        return OpenAIAdapter
    return _load


def register_custom_providers(providers: dict[str, ProviderSpec]) -> None:
    for label, cfg in load_custom_providers().items():
        if label in providers:  # never shadow a built-in
            continue
        try:
            style = cfg.get("style", "openai")
            spec = ProviderSpec(
                name=label,
                adapter_loader=_loader_for(style),
                capabilities=StaticCapabilities(cfg.get("models", [])),
                connection=CustomConnection(label, cfg.get("base_url", ""),
                                            cfg.get("headers", {})),
                stub=False,
            )
            providers[label] = spec
        except Exception:
            continue  # a bad entry never blocks others
```

Match `StaticCapabilities` method names to the real `CapabilitySource` protocol (confirm in `models.py`). `GenParams` import kept only if referenced — drop if unused to keep mypy/lint clean.

- [ ] **Step 4: Call `register_custom_providers` from the registry**

In `registry.py`, right after `_PROVIDERS` is defined:

```python
from ziro.llm.custom import register_custom_providers
register_custom_providers(_PROVIDERS)
```

Place it so `available_providers()` / `get_provider()` see custom labels. Import must be after `_PROVIDERS` exists (module-level order) — or wrap in a function called at the bottom of the module to avoid a partially-initialized import cycle (verify no cycle: `custom.py` imports `env_store` + `models`, not `registry`).

- [ ] **Step 5: Run tests + mypy + full registry regression**

Run: `pytest packages/ziro-core/tests/test_custom_providers.py -v && pytest -k "provider or registry or llm" -q && mypy packages/ziro-core/src/ziro/llm/`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/custom.py packages/ziro-core/src/ziro/llm/registry.py packages/ziro-core/tests/test_custom_providers.py
git commit -m "feat(llm): dynamic custom providers from custom_providers.json"
```

---

### Task 5: Wizard — `+ Add custom…` flow (TUI)

**Files:**
- Modify: `app/tui/screens/wizard.py` (provider section ~L189-204, selection handler ~L437-441, add a style screen + a custom-connection form section, `_commit` ~L284-298)
- Test: `packages/ziro-core/tests/test_custom_wizard_commit.py` (test the persist path, not Textual rendering)

**Interfaces:**
- Consumes: `save_custom_provider` (Task 4), `register_custom_providers` (to hot-register after save), `persist_env` (env_store), `provider_env` (Task 3).
- Produces: a testable `commit_custom_provider(label, style, base_url, api_key, extra_headers_json, models_csv) -> None` free function (in `custom.py` or a small wizard helper module) that: validates, writes JSON via `save_custom_provider`, persists `<LABEL>_API_KEY` + `<LABEL>_MODEL`, and calls `register_custom_providers(_PROVIDERS)`. The Textual screen calls this; keeping the logic in a plain function makes it unit-testable and keeps the console path (Task 6) DRY.

- [ ] **Step 1: Write the failing test for the commit helper**

```python
# test_custom_wizard_commit.py
import json
from pathlib import Path
import ziro.llm.custom as custom


def test_commit_custom_provider(tmp_path, monkeypatch):
    f = tmp_path / "custom_providers.json"
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", f)
    persisted = {}
    monkeypatch.setattr(custom, "persist_env",
                        lambda updates: persisted.update(updates), raising=False)

    custom.commit_custom_provider(
        label="acme", style="openai", base_url="https://api.acme/v1",
        api_key="sk-acme", extra_headers_json='{"X-Org":"foo"}',
        models_csv="acme-lg, acme-sm")

    data = json.loads(f.read_text("utf-8"))
    assert data["acme"] == {"style": "openai", "base_url": "https://api.acme/v1",
                            "headers": {"X-Org": "foo"}, "models": ["acme-lg", "acme-sm"]}
    assert persisted["ACME_API_KEY"] == "sk-acme"
    assert persisted["ACME_MODEL"] == "acme-lg"


def test_commit_rejects_builtin_label(tmp_path, monkeypatch):
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    import pytest
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="openrouter", style="openai",
                                      base_url="x", api_key="k",
                                      extra_headers_json="", models_csv="m")


def test_commit_rejects_bad_headers(tmp_path, monkeypatch):
    monkeypatch.setattr(custom, "CUSTOM_PROVIDERS_FILE", tmp_path / "c.json")
    import pytest
    with pytest.raises(ValueError):
        custom.commit_custom_provider(label="acme", style="openai", base_url="x",
                                      api_key="k", extra_headers_json="{bad",
                                      models_csv="m")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest packages/ziro-core/tests/test_custom_wizard_commit.py -v`
Expected: FAIL — `commit_custom_provider` missing.

- [ ] **Step 3: Add `commit_custom_provider` to `custom.py`**

```python
from ziro.llm.registry import _PROVIDERS  # top-of-func import to avoid cycle
from ziro.state.env_store import persist_env, provider_env

_BUILTIN = {"openrouter", "anthropic", "openai"}


def commit_custom_provider(*, label: str, style: str, base_url: str, api_key: str,
                           extra_headers_json: str, models_csv: str) -> None:
    label = label.strip()
    if not label:
        raise ValueError("label required")
    if label in _BUILTIN:
        raise ValueError(f"'{label}' is a built-in provider name")
    if style not in {"openai", "anthropic"}:
        raise ValueError("style must be openai or anthropic")
    headers = json.loads(extra_headers_json) if extra_headers_json.strip() else {}
    if not isinstance(headers, dict):
        raise ValueError("extra_headers must be a JSON object")
    models = [m.strip() for m in models_csv.split(",") if m.strip()]
    if not models:
        raise ValueError("at least one model required")
    save_custom_provider(label, style=style, base_url=base_url.strip(),
                         headers=headers, models=models)
    env = provider_env(label)
    persist_env({env["key"]: api_key, env["model"]: models[0]})
    from ziro.llm.registry import _PROVIDERS as reg
    register_custom_providers(reg)
```

Keep the `_PROVIDERS`/`persist_env` imports function-local (import cycle safety). Confirm `persist_env`'s real signature (dict vs kwargs) in Step 0 and match it.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest packages/ziro-core/tests/test_custom_wizard_commit.py -v`
Expected: PASS.

- [ ] **Step 5: Wire the TUI screens**

In `wizard.py`:
- Provider `OptionList` (~L189-204): append an option `"+ Add custom…"` after `available_providers()`.
- Selection handler (~L437-441): if that option chosen, show a **style** OptionList (`openai`/`anthropic`), then a **connection form** section (Inputs: label, base_url, api_key, extra_headers, models) modeled on the `advanced` section (~L269-280, submit ~L467-480). On submit call `custom.commit_custom_provider(...)`; on `ValueError` show the message inline and stay on the form. After success, set `self._provider = label`, stage `ZIRO_LLM_PROVIDER=label`, and advance to the model section (which now lists the custom models via `provider_env`/the registered spec).

Follow the existing staged-input + `_show_section` pattern; do not invent new screen infrastructure. Reuse `WIZARD_SECTIONS` mechanics — add `"custom_style"` and `"custom_form"` transient sections entered only from the `+ Add custom…` path.

- [ ] **Step 6: mypy + snapshot baseline (if TUI snapshots exist)**

Run: `mypy app/tui/screens/wizard.py`. If a wizard snapshot test exists, regenerate: `pytest tests/test_tui_snapshots.py --snapshot-update` and review the diff (only the new provider row / screens should change).

- [ ] **Step 7: Commit**

```bash
git add app/tui/screens/wizard.py packages/ziro-core/src/ziro/llm/custom.py packages/ziro-core/tests/test_custom_wizard_commit.py
git commit -m "feat(wizard): add-custom-provider flow (style + connection form)"
```

---

### Task 6: Console wizard parity + provider listing

**Files:**
- Modify: `app/onboarding/prompts.py` (`_wizard_console` provider loop ~L63)
- Test: covered by `test_custom_wizard_commit.py` (shared helper) + one console-path assertion if a console test harness exists; else manual.

**Interfaces:**
- Consumes: `custom.commit_custom_provider`, `available_providers()`.

- [ ] **Step 1: Add the `+ Add custom…` branch to the console provider prompt**

In `_wizard_console`, after listing `available_providers()`, offer an extra numbered choice "Add custom provider". If chosen: `input()` prompts for style (openai/anthropic), label, base_url, api_key (`getpass`), extra_headers (JSON, blank ok), models (comma). Call `custom.commit_custom_provider(...)`; on `ValueError` print the message and re-prompt. Then set provider to the new label and persist `ZIRO_LLM_PROVIDER`.

Mirror the TUI validation/flow exactly (same helper) — the only difference is `input()`/`getpass` vs Textual Inputs.

- [ ] **Step 2: Sanity run + mypy**

Run: `mypy app/onboarding/prompts.py`
Manual: `python -m app.main --user testuser` (or `ziro setup`) → pick "Add custom provider" → fill fields → confirm the provider then appears and a turn runs against it (needs a reachable endpoint; otherwise confirm it's selectable and `custom_providers.json` + `.env` were written).

- [ ] **Step 3: Full suite + commit**

Run: `pytest -q && mypy .`
Expected: PASS / green.

```bash
git add app/onboarding/prompts.py
git commit -m "feat(wizard): console parity for add-custom-provider"
```

---

## Self-Review

**Spec coverage:**
- Native `openai` provider (folder, registry, env, config, validate, provider_of_model) → Task 1. ✓
- OpenAI catalog live `/models` + `_FALLBACK` → Task 1 Step 4. ✓
- Custom storage (JSON descriptor + key in `.env`, label-namespaced) → Task 4 (`load`/`save`) + Task 3 (`provider_env`). ✓
- Dynamic registration reusing native adapters, permissive static caps → Task 4. ✓
- Anthropic-style custom via base_url/headers forwarding → Task 2. ✓
- `available_providers()` lists custom labels → Task 4 Step 4 (registered into `_PROVIDERS`). ✓
- Wizard `+ Add custom…` (style screen + connection form, validation, live register) → Task 5. ✓
- Console parity → Task 6. ✓
- Error handling (malformed file, bad entry, collision, bad headers, empty label) → Task 4 + Task 5 tests. ✓

**Placeholder scan:** No TBDs. Illustrative constructor args in Task 1 Step 5 are explicitly flagged to match `OpenrouterAdapter`'s real signature after the Step 0 read — the plan cannot hardcode a signature it hasn't confirmed, and says so. `_FALLBACK`/`provider_of_model` ordering flagged for verification.

**Type consistency:** `provider_env` return `{"key","model"}` used identically in Tasks 3/4/5. `commit_custom_provider` kw signature identical in Task 5 helper + tests + Task 6 call. `register_custom_providers(dict)`, `save_custom_provider`, `CUSTOM_PROVIDERS_FILE`, `StaticCapabilities`, `CustomConnection` names consistent across Task 4/5.

**Dependencies:** Task order is a hard chain — Task 4 needs Task 1 (OpenAIAdapter) + Task 2 (anthropic forwarding) + Task 3 (provider_env); Task 5 needs Task 4; Task 6 needs Task 5. Execute in order.
