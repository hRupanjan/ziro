"""Claude Code ``userConfig`` schema, value coercion and rendering (spec D12).

The schema comes from an untrusted plugin manifest: parsing never raises (a bad entry
becomes a note) and coercion is strict and bounded. A sensitive value never appears in
a note, a log line or an exception message."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from loguru import logger
from rich.markup import escape

from ziro.plugins import cc_settings
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from ziro.plugins.models import Plugin

OptionType = Literal["string", "number", "boolean", "directory", "file"]
OptionValue = str | int | float | bool | list[str]

KEYRING_SERVICE = "ziro-plugins"
MAX_OPTIONS = 64
MAX_VALUE_LEN = 4096
MAX_ITEMS = 64
_MAX_SHOWN = 200

_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")  # fullmatch: "$" would admit a trailing newline
_NUMBER_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", re.ASCII)
MAX_TITLE = 200
MAX_DESCRIPTION = 1000
_MAX_LISTED = 10
REF_RE = re.compile(r"\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}")
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0"})


class UserConfigError(ValueError):
    """A value was rejected. The message never contains the rejected value. It may carry plugin
    text (option names, paths, option lists) already stripped of control characters but NOT markup
    escaped: pass it through ``display_text`` before showing it in Rich or Textual."""


def render(value: OptionValue) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list):
        return ",".join(value)
    return str(value)


def _check_value(opt: UserConfigOption, value: object) -> OptionValue:
    """Validate ``value`` against ``opt``; raises ValueError. No filesystem check
    (a default may name a path that does not exist yet). Messages never echo ``value``."""
    if opt.type == "boolean":
        if not isinstance(value, bool):
            raise ValueError("expected a boolean")
        return value
    if opt.type == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("expected a number")
        if abs(value) >= 2**63 if isinstance(value, int) else not math.isfinite(value):  # bound ints: isfinite overflows
            raise ValueError("expected a number")
        if opt.min is not None and value < opt.min:
            raise ValueError(f"must be at least {render(opt.min)}")
        if opt.max is not None and value > opt.max:
            raise ValueError(f"must be at most {render(opt.max)}")
        return value
    if opt.multiple:
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ValueError("expected a string or a list of strings")
        if len(items) > MAX_ITEMS:
            raise ValueError(f"must have at most {MAX_ITEMS} items")
        if any(len(i) > MAX_VALUE_LEN for i in items):
            raise ValueError(f"each item must be at most {MAX_VALUE_LEN} characters")
        if opt.required and not any(i.strip() for i in items):
            raise ValueError("must not be blank")
        return list(items)
    if not isinstance(value, str):
        raise ValueError("expected a string")
    if len(value) > MAX_VALUE_LEN:
        raise ValueError(f"must be at most {MAX_VALUE_LEN} characters")
    if opt.required and not value.strip():
        raise ValueError("must not be blank")
    if opt.options is not None and value not in opt.options:
        shown = ", ".join(_clean(o) for o in opt.options[:_MAX_LISTED])
        raise ValueError(f"must be one of: {shown}{', ...' if len(opt.options) > _MAX_LISTED else ''}")
    return value


class UserConfigOption(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: OptionType
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    description: str = Field(max_length=MAX_DESCRIPTION)
    required: bool = False
    default: OptionValue | None = None
    options: list[str] | None = Field(default=None, max_length=MAX_OPTIONS)
    multiple: bool = False
    sensitive: bool = False
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _rules(self) -> UserConfigOption:
        if not printable_ascii(self.title).strip():
            raise ValueError("title must not be blank")
        if self.multiple and self.type != "string":
            raise ValueError("multiple applies only to type string")
        if (self.min is not None or self.max is not None) and self.type != "number":
            raise ValueError("min and max apply only to type number")
        if any(b is not None and not math.isfinite(b) for b in (self.min, self.max)):
            raise ValueError("min and max must be finite")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min is greater than max")
        if self.options is not None:
            if self.type != "string" or self.multiple or self.sensitive:
                raise ValueError("options apply only to a string option that is not multiple or sensitive")
            if not self.options or any(not 1 <= len(o) <= 64 for o in self.options):
                raise ValueError("each option must be 1 to 64 characters")
            if self.default is None and not self.required:
                raise ValueError("an option list needs a default from the list or required: true")
        if self.default is not None:
            _check_value(self, self.default)
        return self


def _clean(text: object) -> str:
    return printable_ascii(str(text))[:_MAX_SHOWN]


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(_clean(p) for p in err["loc"])
    if err["type"] == "extra_forbidden":
        return f'unknown key "{loc}"'
    msg = err["msg"].removeprefix("Value error, ")
    return f"{loc}: {msg}" if loc else msg


def parse_user_config(raw: object) -> tuple[dict[str, UserConfigOption], list[str]]:
    """Never raises. Invalid options are left out of the result and named in the errors."""
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["userConfig must be an object"]
    schema: dict[str, UserConfigOption] = {}
    errors: list[str] = []
    items = list(raw.items())
    if len(items) > MAX_OPTIONS:
        errors.append(f"userConfig has more than {MAX_OPTIONS} options; the rest are ignored")
        items = items[:MAX_OPTIONS]
    for key, spec in items:
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            errors.append(f'userConfig key "{_clean(key)}" is not a valid identifier')
        elif not isinstance(spec, dict):
            errors.append(f"userConfig.{key} must be an object")
        else:
            try:
                schema[key] = UserConfigOption.model_validate(spec)
            except ValidationError as exc:
                errors.append(f"userConfig.{key}: {_first_error(exc)}")
            except Exception:  # noqa: BLE001, a hostile value (OverflowError, RecursionError) must not break import
                errors.append(f"userConfig.{key}: invalid option")
    return schema, errors


def _coerce_path(opt: UserConfigOption, text: str) -> str:
    shown = "" if opt.sensitive else f": {_clean(text)}"
    kind = "directory" if opt.type == "directory" else "file"
    try:
        p = Path(text).expanduser() if text else None
        if p is None or not (p.is_dir() if kind == "directory" else p.is_file()):
            raise ValueError(f"not a {kind}{shown}")
        return p.resolve().as_posix()
    except (OSError, RuntimeError):
        raise ValueError(f"not a {kind}{shown}") from None


def _coerce(opt: UserConfigOption, raw: str) -> OptionValue:
    if len(raw) > MAX_VALUE_LEN * 2:
        raise ValueError(f"must be at most {MAX_VALUE_LEN} characters")
    text = raw.strip()
    if opt.type == "boolean":
        word = text.lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError("expected true or false")
    if opt.type == "number":
        try:
            num = float(text) if _NUMBER_RE.fullmatch(text) else math.nan
        except ValueError:
            raise ValueError("expected a number") from None
        if not math.isfinite(num):
            raise ValueError("expected a number")
        return _check_value(opt, int(num) if num.is_integer() and abs(num) < 2**53 else num)
    if opt.type in ("directory", "file"):
        return _check_value(opt, _coerce_path(opt, text))
    if opt.multiple:
        return _check_value(opt, [i for i in (p.strip() for p in text.split(",")) if i])
    return _check_value(opt, text)


def coerce(option: UserConfigOption, raw: str) -> OptionValue:
    """Parse user-typed ``raw`` into the option's type. Raises ``UserConfigError``."""
    try:
        return _coerce(option, raw)
    except ValueError as exc:
        raise UserConfigError(str(exc)) from None


def render_masked(option: UserConfigOption, value: OptionValue | None) -> str:
    """The UI form of a value: ``set`` / ``not set`` for a sensitive option, never the value."""
    if value is None:
        return "not set"
    return "set" if option.sensitive else render(value)


def display_text(text: str) -> str:
    """Plugin-controlled title/description for a Rich/Textual surface: control characters
    dropped, non-ASCII escaped, length capped, markup escaped."""
    cut = printable_ascii(text)
    return escape(cut[:_MAX_SHOWN] + ("..." if len(cut) > _MAX_SHOWN else ""))


def refs_in(text: str) -> list[str]:
    """Unique ``${user_config.KEY}`` keys in first-seen order."""
    return list(dict.fromkeys(REF_RE.findall(text)))


# ---- storage: non-sensitive values in config.json, sensitive ones only in the OS keyring ----


def _config_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "config.json"


def _load_store() -> dict[str, dict[str, object]]:
    from ziro.state.fileio import load_json

    return {k: v for k, v in load_json(_config_path()).items() if isinstance(v, dict)}


def _save_store(data: dict[str, dict[str, object]]) -> None:
    from ziro.state.fileio import atomic_write_json

    try:
        atomic_write_json(_config_path(), data)
    except OSError:
        raise UserConfigError("plugin options could not be saved") from None


def _plugin(plugin_id: str) -> Plugin | None:
    from ziro.plugins import discovery

    return next((p for p in discovery.get_registry().plugins() if p.id == plugin_id), None)


def _require(plugin_id: str) -> Plugin:
    plugin = _plugin(plugin_id)
    if plugin is None:
        raise UserConfigError(f"no such plugin: {_clean(plugin_id)}")
    return plugin


def _schema(plugin: object) -> dict[str, UserConfigOption]:
    return getattr(plugin, "user_config_schema", None) or {}


def keyring_available() -> bool:
    try:
        import keyring
        from keyring.backends import chainer, fail, null

        backend = keyring.get_keyring()
        if isinstance(backend, fail.Keyring | null.Keyring):
            return False
        return not (isinstance(backend, chainer.ChainerBackend) and not list(backend.backends))
    except Exception:  # noqa: BLE001, no usable backend is the answer, not an error
        return False


def _secret_name(plugin_id: str, key: str) -> str:
    return f"{plugin_id}:{key}"


def _secret_get(plugin_id: str, key: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, _secret_name(plugin_id, key)) or None
    except Exception:  # noqa: BLE001
        logger.warning("plugin option {} unreadable from the credential store", key)
        return None


def _values(plugin: object, *, include_sensitive: bool) -> dict[str, str]:
    pid: str = getattr(plugin, "id", "")
    schema = _schema(plugin)
    stored = _load_store().get(pid, {})
    cc = cc_settings.load_cc_settings(cc_settings.default_project_dir()).plugin_configs.get(cc_settings.cc_key(pid), {})
    have_keyring = include_sensitive and any(o.sensitive for o in schema.values()) and keyring_available()
    out: dict[str, str] = {}
    for key, opt in schema.items():
        if opt.sensitive:
            secret = _secret_get(pid, key) if have_keyring else None
            if secret is not None:
                out[key] = secret
            elif include_sensitive and opt.default is not None:
                out[key] = render(opt.default)
            continue
        for layer in (stored, cc):
            if key in layer:
                try:
                    out[key] = render(_check_value(opt, layer[key]))
                    break
                except ValueError:
                    continue  # a bad stored or CC value falls through to the next layer
        else:
            if opt.default is not None:
                out[key] = render(opt.default)
    return out


def get_values(plugin_id: str, *, include_sensitive: bool) -> dict[str, str]:
    plugin = _plugin(plugin_id)
    return {} if plugin is None else _values(plugin, include_sensitive=include_sensitive)


def _option(plugin_id: str, key: str) -> UserConfigOption:
    opt = _schema(_require(plugin_id)).get(key)
    if opt is None:
        raise UserConfigError(f"{_clean(plugin_id)} has no option {_clean(key)}")
    return opt


def set_value(plugin_id: str, key: str, value: str) -> None:
    opt = _option(plugin_id, key)
    try:
        typed = _coerce(opt, value)
    except ValueError as exc:
        raise UserConfigError(f"{key}: {exc}") from None
    if opt.sensitive:
        if not keyring_available():
            raise UserConfigError(
                f"No OS credential store is available, so {key} was not saved. Sensitive values are never written to disk."
            )
        failure = ""
        try:
            import keyring

            keyring.set_password(KEYRING_SERVICE, _secret_name(plugin_id, key), render(typed))
        except Exception as exc:  # noqa: BLE001
            failure = type(exc).__name__  # raised below, outside the handler: no secret in __context__
        if failure:
            raise UserConfigError(f"The OS credential store refused {key}: {failure}")
        mark_configured(plugin_id)
        return
    store = _load_store()
    store.setdefault(plugin_id, {})[key] = typed
    _save_store(store)


def unset_value(plugin_id: str, key: str) -> None:
    opt = _option(plugin_id, key)
    if opt.sensitive:
        try:
            import keyring

            keyring.delete_password(KEYRING_SERVICE, _secret_name(plugin_id, key))
        except Exception:  # noqa: BLE001, nothing stored or no backend: already unset
            pass
        return
    store = _load_store()
    if key in store.get(plugin_id, {}):
        del store[plugin_id][key]  # the entry stays, so the plugin still counts as configured
        _save_store(store)


def mark_configured(plugin_id: str) -> None:
    _require(plugin_id)
    store = _load_store()
    if plugin_id not in store:
        store[plugin_id] = {}
        _save_store(store)


def is_configured(plugin_id: str) -> bool:
    cc = cc_settings.load_cc_settings(cc_settings.default_project_dir()).plugin_configs
    return plugin_id in _load_store() or cc_settings.cc_key(plugin_id) in cc


def missing_required(plugin: Plugin) -> list[str]:
    values = _values(plugin, include_sensitive=True)
    return [k for k, o in _schema(plugin).items() if o.required and not values.get(k)]


def needs_prompt(plugin: object) -> bool:
    if not _schema(plugin):
        return False
    return not is_configured(getattr(plugin, "id", "")) or bool(missing_required(plugin))  # type: ignore[arg-type]


def _view(plugin_id: str, *, mask_sensitive: bool) -> dict[str, str]:
    plugin = _plugin(plugin_id)
    if plugin is None:
        return {}
    values = _values(plugin, include_sensitive=not mask_sensitive)
    return {
        k: "<sensitive:" + k + ">" if mask_sensitive and o.sensitive else values.get(k, "")
        for k, o in _schema(plugin).items()
    }


def markdown_values(plugin_id: str) -> dict[str, str]:
    return _view(plugin_id, mask_sensitive=True)


def code_values(plugin_id: str) -> dict[str, str]:
    return _view(plugin_id, mask_sensitive=False)


def option_env(plugin_id: str) -> dict[str, str]:
    try:
        return {f"CLAUDE_PLUGIN_OPTION_{k.upper()}": v for k, v in get_values(plugin_id, include_sensitive=True).items()}
    except Exception:  # noqa: BLE001, a hook env must never break a run
        return {}


def describe_options(plugin: Plugin) -> list[str]:
    values = _values(plugin, include_sensitive=True)
    lines = []
    for key, opt in _schema(plugin).items():
        flags = "".join(f", {n}" for n in ("required", "sensitive", "multiple") if getattr(opt, n))
        lines.append(f"{key} ({opt.type}{flags}): {render_masked(opt, values.get(key))}")
    return lines
