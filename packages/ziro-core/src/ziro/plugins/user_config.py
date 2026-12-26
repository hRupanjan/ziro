"""Claude Code ``userConfig`` schema, value coercion and rendering (spec D12).

The schema comes from an untrusted plugin manifest: parsing never raises (a bad entry
becomes a note) and coercion is strict and bounded. A sensitive value never appears in
a note, a log line or an exception message."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from rich.markup import escape

from ziro.core.readonly import read_text_capped
from ziro.plugins import cc_settings
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ziro.plugins.models import Plugin, PluginComponent

OptionType = Literal["string", "number", "boolean", "directory", "file"]
OptionValue = str | int | float | bool | list[str]

KEYRING_SERVICE = "ziro-plugins"
MAX_OPTIONS = 64
OPTIONS_TRUNCATED_NOTE = f"userConfig has more than {MAX_OPTIONS} options; the rest are ignored"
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


class UserConfigReadError(UserConfigError):
    """The option store could not be READ (a directory, EACCES, a symlink loop).

    Distinct from a rejected value: the options are not known at all, so a gate that
    depends on them must fail closed (a hook that needs an option stays off) instead
    of treating the unknown as "no option is missing"."""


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
        errors.append(OPTIONS_TRUNCATED_NOTE)
        items = items[:MAX_OPTIONS]
    for key, spec in items:
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            errors.append(f'userConfig key "{_clean(key)}" is not a valid identifier')
        elif not isinstance(spec, dict):
            errors.append(f"userConfig.{key} must be an object")
        elif any(k.upper() == key.upper() for k in schema):
            # CLAUDE_PLUGIN_OPTION_<KEY> upper-cases the key: two keys would share one variable
            errors.append(f'userConfig key "{key}" differs from an earlier key only by case')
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


def _first_ref(value: object) -> str | None:
    refs = refs_in(value) if isinstance(value, str) else []
    return refs[0] if refs else None


def refuse_shell_refs(components: list[PluginComponent]) -> tuple[list[PluginComponent], list[str]]:
    """Drop components whose shell text would interpolate a user value (shell injection). Hooks in exec
    form (``args``) are fine: the values are argv entries, never parsed by a shell."""
    kept: list[PluginComponent] = []
    errors: list[str] = []
    for comp in components:
        payload = comp.payload
        config = payload.get("config")
        cfg = config if isinstance(config, dict) else {}
        key: str | None = None
        where = ""
        if comp.kind == "hook" and payload.get("hook_type", payload.get("type", "command")) == "command" \
                and not payload.get("args"):
            key, where = _first_ref(payload.get("command")), f"a shell-form hook command ({payload.get('cc_event') or comp.name})"
        elif comp.kind == "monitor":
            key, where = _first_ref(cfg.get("command")), f"a monitor command ({comp.name})"
        elif comp.kind == "mcp_server":
            key, where = _first_ref(cfg.get("headersHelper")), f"headersHelper ({comp.name})"
        if key is None:
            kept.append(comp)
        else:
            errors.append(f"${{user_config.{key}}} is not allowed in {printable_ascii(where)[:120]}")
    return kept, errors


def annotate_refs(components: list[PluginComponent], plugin_dir: Path) -> None:
    """Record the ``${user_config.KEY}`` keys each component's own text uses (payload plus its Markdown file)."""
    root: Path | None
    try:
        root = plugin_dir.resolve()
    except (OSError, RuntimeError):
        root = None
    for comp in components:
        text = ""
        if root is not None and comp.path.endswith(".md"):
            try:
                f = (plugin_dir / comp.path).resolve()
                if f.is_relative_to(root) and f.is_file():
                    text = read_text_capped(f)
            except (OSError, ValueError, RuntimeError):  # unreadable, NUL byte, symlink loop: payload text only
                text = ""
        comp.payload["user_config_refs"] = refs_in(json.dumps(comp.payload, default=str) + text)


# ---- storage: non-sensitive values in config.json, sensitive ones only in the OS keyring ----


def _config_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "config.json"


_SET_MARK = "$sensitive_set"  # not a valid option key; lists the sensitive keys held in the keyring
# not a valid option key either: the canonical hash of the marketplace SOURCE the stored values were
# entered for. A marketplace alias is a local name, so another source under the same alias (and the
# same plugin id) must never read or inherit them.
_ORIGIN_MARK = "$origin"


def _load_store() -> dict[str, dict[str, object]]:
    """Missing or non-JSON file reads as empty; any other read error raises, so a transient
    failure can never lead to the next save wiping every other plugin's options."""
    try:
        data = json.loads(_config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        return {}
    except OSError:
        raise UserConfigReadError("plugin options could not be read") from None
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save_store(data: dict[str, dict[str, object]]) -> None:
    from ziro.state.fileio import atomic_write_json

    try:
        atomic_write_json(_config_path(), data)
    except OSError:
        raise UserConfigError("plugin options could not be saved") from None


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    """Exclusive cross-process lock around a config.json read-modify-write."""
    lock = _config_path().with_name("config.json.lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise UserConfigError("plugin options could not be saved") from None
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # raises OSError after about 10 s of contention
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        os.close(fd)
        raise UserConfigError("plugin options could not be saved: the option store is busy") from None
    try:
        yield
    finally:
        if sys.platform == "win32":
            import msvcrt

            with contextlib.suppress(OSError):
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)  # closing releases the lock


def _quarantine_bad_store() -> None:
    """A config.json that is not JSON is moved to config.json.bad before a save replaces it, so the
    options and ``$sensitive_set`` markers it held can still be recovered by hand."""
    path = _config_path()
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        with contextlib.suppress(OSError):
            os.replace(path, path.with_name("config.json.bad"))
    except OSError:
        pass  # missing: nothing to keep; unreadable: _load_store raises


def _update_store(
    change: Callable[[dict[str, dict[str, object]]], bool], *, bind: tuple[str, str] | None = None,
) -> None:
    """Re-read the store under the lock, apply ``change`` (True = modified), save atomically.

    ``bind`` is ``(plugin id, source key)``: a modified entry is stamped with the source it belongs to."""
    with _locked():
        _quarantine_bad_store()
        store = _load_store()
        if change(store):
            if bind is not None and bind[1] and bind[0] in store:
                store[bind[0]][_ORIGIN_MARK] = bind[1]
            _save_store(store)


def _stored(plugin_id: str, origin_key: str) -> dict[str, object]:
    """The stored options of a plugin, ``{}`` when they were entered for ANOTHER marketplace source.

    An entry without a source mark predates it: it is adopted by the source that asks first, once."""
    entry = _load_store().get(plugin_id, {})
    have = entry.get(_ORIGIN_MARK)
    if not origin_key:
        return entry
    if have is None and entry:
        try:
            _update_store(lambda store: plugin_id in store and _ORIGIN_MARK not in store[plugin_id],
                          bind=(plugin_id, origin_key))
        except (UserConfigError, UserConfigReadError):
            logger.debug("the plugin options could not be bound to their source")
        return entry
    return {} if have != origin_key else entry


def _rebind(plugin: Plugin) -> None:
    """Before a write: options entered for another source are dropped (secrets included), none carry over."""
    want = plugin.origin_key
    have = _load_store().get(plugin.id, {}).get(_ORIGIN_MARK)
    if want and have is not None and have != want:
        forget_plugin(plugin.id)


def _cc_layer(plugin: Plugin) -> Mapping[str, object] | None:
    """The Claude Code ``pluginConfigs`` defaults of a plugin: a plugin from another source does not read them.

    ``deploy@acme`` in CC's settings belongs to CC's marketplace ``acme``; a Ziro install that registered
    its own marketplace under that alias gets them only when both marketplaces have one source."""
    cfg = cc_settings.load_cc_settings(cc_settings.default_project_dir()).plugin_configs.get(
        cc_settings.cc_key(plugin.id))
    if cfg is not None and plugin.origin != "claude-code" and plugin.origin_key != _cc_market_key(plugin.id):
        return None
    return cfg


def _cc_market_key(plugin_id: str) -> str:
    from ziro.plugins import discovery

    market = plugin_id.partition("/")[0]
    return discovery.marketplace_source_key(
        discovery._cc_market_source(cc_settings.user_settings_dir() / "plugins", market))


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
    """True only for a real OS credential store. A plaintext or file backend (``keyrings.alt``, or one an
    environment variable selects) does not count: "never plaintext" must hold on a headless box too."""
    try:
        import keyring
        from keyring.backends import chainer, fail, null

        backend = keyring.get_keyring()
        if isinstance(backend, fail.Keyring | null.Keyring):
            return False
        if isinstance(backend, chainer.ChainerBackend):
            # set_password goes to the first child that accepts it
            children = list(backend.backends)
            if not children:
                return False
            backend = children[0]
        return not (type(backend).__module__.startswith("keyrings.alt") or backend.priority < 1)
    except Exception:  # noqa: BLE001, no usable backend is the answer, not an error
        return False


NO_CREDENTIAL_STORE = "No OS credential store is available"


def _secret_name(plugin_id: str, key: str) -> str:
    """The keyring account of a plugin secret: prefixed with the home id (F57), so two homes with the
    same plugin keep separate secrets. Raises ``SecretStoreError`` when the home id file is unreadable."""
    from ziro.core.paths import resolve_user_root
    from ziro.secrets import home_id

    return f"{home_id(resolve_user_root(), create=True)}:{plugin_id}:{key}"


def _legacy_secret_name(plugin_id: str, key: str) -> str:
    """The account used before F57, shared by every home."""
    return f"{plugin_id}:{key}"


def _secret_get(plugin_id: str, key: str) -> str | None:
    """Only called for an option this home's ``config.json`` marker lists, so an entry from before F57
    is read (and copied to this home's name) only by a home that set the option itself."""
    try:
        import keyring

        name = _secret_name(plugin_id, key)
        value = keyring.get_password(KEYRING_SERVICE, name)
        if value is None:
            value = keyring.get_password(KEYRING_SERVICE, _legacy_secret_name(plugin_id, key))
            if value is not None:
                try:
                    keyring.set_password(KEYRING_SERVICE, name, value)
                except Exception:  # noqa: BLE001, the value was read: a refused copy must not lose it
                    logger.warning("plugin option {} could not be copied to this home's name", key)
        return value or None
    except Exception:  # noqa: BLE001
        logger.warning("plugin option {} unreadable from the credential store", key)
        return None


def _values(plugin: object, *, include_sensitive: bool, peek: bool = False) -> dict[str, str]:
    """``peek``: report a held sensitive option as ``<set>`` from its config.json marker
    instead of reading the secret (a locked keyring can prompt on every read).

    The marker is a claim, not a fact: a secret deleted outside Ziro still reads
    ``<set>`` and satisfies ``missing_required`` until the option is re-saved. That is
    the accepted cost of showing the state without reading the keyring. It is also
    the only thing that lets a secret be read at all."""
    pid: str = getattr(plugin, "id", "")
    schema = _schema(plugin)
    stored = _stored(pid, getattr(plugin, "origin_key", ""))
    cc = (_cc_layer(plugin) if hasattr(plugin, "origin_key") else None) or {}  # type: ignore[arg-type]
    held = stored.get(_SET_MARK)
    held_keys = held if isinstance(held, list) else []
    have_keyring = include_sensitive and not peek and any(k in held_keys for k, o in schema.items() if o.sensitive) \
        and keyring_available()
    out: dict[str, str] = {}
    for key, opt in schema.items():
        if opt.sensitive:
            # the marker is authoritative: a secret it does not list (removed, unset, stale) is never read
            secret = _secret_get(pid, key) if have_keyring and key in held_keys else None
            if peek and include_sensitive and key in held_keys:
                out[key] = "<set>"
            elif secret is not None:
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


def peek_values(plugin: Plugin) -> dict[str, str]:
    """Values for display: a held sensitive option reads ``<set>``, the secret itself is never fetched."""
    return _values(plugin, include_sensitive=True, peek=True)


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
    origin = _require(plugin_id).origin_key
    _rebind(_require(plugin_id))
    try:
        typed = _coerce(opt, value)
    except ValueError as exc:
        raise UserConfigError(f"{key}: {exc}") from None
    if opt.sensitive:
        if not keyring_available():
            raise UserConfigError(
                f"{NO_CREDENTIAL_STORE}, so {key} was not saved. Sensitive values are never written to disk"
                " (a plaintext or file backend does not count)."
            )
        failure = ""
        try:
            import keyring

            keyring.set_password(KEYRING_SERVICE, _secret_name(plugin_id, key), render(typed))
        except Exception as exc:  # noqa: BLE001
            failure = type(exc).__name__  # raised below, outside the handler: no secret in __context__
        if failure:
            raise UserConfigError(f"The OS credential store refused {key}: {failure}")
        _update_store(lambda store: _mark_held(store, plugin_id, key, held=True), bind=(plugin_id, origin))
        return

    def change(store: dict[str, dict[str, object]]) -> bool:
        store.setdefault(plugin_id, {})[key] = typed
        return True

    _update_store(change, bind=(plugin_id, origin))


def _mark_held(store: dict[str, dict[str, object]], plugin_id: str, key: str, *, held: bool) -> bool:
    entry = store.setdefault(plugin_id, {})  # the entry itself marks the plugin as configured
    current = entry.get(_SET_MARK)
    keys = {k for k in current if isinstance(k, str)} if isinstance(current, list) else set()
    keys.add(key) if held else keys.discard(key)
    if keys:
        entry[_SET_MARK] = sorted(keys)
    else:
        entry.pop(_SET_MARK, None)
    return True


def unset_value(plugin_id: str, key: str) -> None:
    opt = _option(plugin_id, key)
    if opt.sensitive:
        failure = ""
        if keyring_available():
            try:
                import keyring

                # the legacy name too: removing it is what unset did before F57
                for name in (_secret_name(plugin_id, key), _legacy_secret_name(plugin_id, key)):
                    if keyring.get_password(KEYRING_SERVICE, name) is not None:  # an absent entry is already unset
                        keyring.delete_password(KEYRING_SERVICE, name)
            except Exception as exc:  # noqa: BLE001
                failure = type(exc).__name__
        elif key in _held_keys(plugin_id):
            # The secret cannot be deleted without a store: say so and keep the marker, instead of
            # reporting an unset that the next session with a store would undo.
            raise UserConfigError(f"{NO_CREDENTIAL_STORE}, so {key} could not be removed.")
        if failure:
            raise UserConfigError(f"The OS credential store refused to remove {key}: {failure}")
        _update_store(lambda store: plugin_id in store and _mark_held(store, plugin_id, key, held=False))
        return

    def change(store: dict[str, dict[str, object]]) -> bool:
        entry = store.get(plugin_id, {})  # the entry stays, so the plugin still counts as configured
        return entry.pop(key, _MISSING) is not _MISSING

    _update_store(change)


def _held_keys(plugin_id: str) -> list[object]:
    held = _load_store().get(plugin_id, {}).get(_SET_MARK)
    return held if isinstance(held, list) else []


def forget_plugin(plugin_id: str) -> None:
    """A removed plugin leaves no options and no secrets behind (a plugin later installed under the same
    id must not inherit them). Never raises: a store that cannot be read or a keyring that refuses is logged."""
    try:
        held = [k for k in _held_keys(plugin_id) if isinstance(k, str)]
        if held and keyring_available():
            import keyring

            for key in held:
                for name in (_secret_name, _legacy_secret_name):
                    try:
                        keyring.delete_password(KEYRING_SERVICE, name(plugin_id, key))
                    except Exception:  # noqa: BLE001, an absent entry or a refusal: the marker goes either way
                        if name is _secret_name:
                            logger.warning("plugin option {} could not be deleted from the credential store", key)
        _update_store(lambda store: store.pop(plugin_id, None) is not None)
    except Exception:  # noqa: BLE001
        logger.debug("the plugin options could not be removed")


_MISSING = object()


def mark_configured(plugin_id: str) -> None:
    plugin = _require(plugin_id)
    _rebind(plugin)

    def change(store: dict[str, dict[str, object]]) -> bool:
        if plugin_id in store:
            return False
        store[plugin_id] = {}
        return True

    _update_store(change, bind=(plugin_id, plugin.origin_key))


def is_configured(plugin_id: str) -> bool:
    plugin = _plugin(plugin_id)
    if plugin is None:
        cc = cc_settings.load_cc_settings(cc_settings.default_project_dir()).plugin_configs
        return plugin_id in _load_store() or cc_settings.cc_key(plugin_id) in cc
    entry = _load_store().get(plugin_id)
    ours = entry is not None and (not plugin.origin_key or entry.get(_ORIGIN_MARK, plugin.origin_key) == plugin.origin_key)
    return ours or _cc_layer(plugin) is not None


def missing_required(plugin: Plugin) -> list[str]:
    """The required options that have no value. A plugin with no required option never
    reads the store: the gate is about a MISSING value, not about the store."""
    required = [k for k, o in _schema(plugin).items() if o.required]
    if not required:
        return []
    values = _values(plugin, include_sensitive=True, peek=True)
    return [k for k in required if not values.get(k)]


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
    """The MASKED view: a sensitive option reads ``<sensitive:KEY>``. Safe for a
    Markdown body (it reaches the model)."""
    return _view(plugin_id, mask_sensitive=True)


class CodeValues(dict[str, str]):
    """The CODE view: a sensitive option carries the REAL value.

    ``expand_plugin_vars`` refuses to expand this view unless the caller passes
    ``allow_sensitive=True``, so a secret cannot reach a sink that asked for the
    masked view (a Markdown body, an argv entry, ...). The marker is an attribute,
    so the check needs no import and no plugin model."""

    holds_secrets = True

    def __repr__(self) -> str:  # a traceback or a log line that shows this object never shows a secret
        return f"CodeValues(<{len(self)} values hidden>)"


def code_values(plugin_id: str) -> CodeValues:
    """The CODE view: a sensitive option carries the REAL value. Only for a sink
    that is allowed to see it (an MCP env/header, a hook env)."""
    return CodeValues(_view(plugin_id, mask_sensitive=False))


def argv_values(plugin_id: str) -> dict[str, str]:
    """The code view minus sensitive options: an argv entry shows in ``ps``, so a secret never goes there.
    Sensitive options are not even read (a hook run would otherwise read the keyring just to drop them)."""
    plugin = _plugin(plugin_id)
    if plugin is None:
        return {}
    values = _values(plugin, include_sensitive=False)
    return {k: values.get(k, "") for k, o in _schema(plugin).items() if not o.sensitive}


def sensitive_ref(plugin_id: str, text: str) -> str | None:
    """The first sensitive option key ``text`` references (the key name only, never a value)."""
    plugin = _plugin(plugin_id)
    sensitive = {k for k, o in _schema(plugin).items() if o.sensitive}
    return next((k for k in refs_in(text) if k in sensitive), None)


def option_env(plugin_id: str) -> dict[str, str]:
    try:
        return {f"CLAUDE_PLUGIN_OPTION_{k.upper()}": v for k, v in get_values(plugin_id, include_sensitive=True).items()
                if "\x00" not in v}  # a NUL in an environment value makes the spawn raise
    except Exception:  # noqa: BLE001, a hook env must never break a run
        return {}


def component_blocked(plugin: Plugin, comp: PluginComponent) -> str | None:
    """Why ``comp`` stays off until a required option has a value (Decision 13), else ``None``. Never raises."""
    try:
        required = {k for k, o in _schema(plugin).items() if o.required}
        if not required:
            return None
        refs = comp.payload.get("user_config_refs")
        needed = required if comp.kind == "hook" else required & set(refs if isinstance(refs, list) else [])
        if not needed:
            return None
        key = next((k for k in missing_required(plugin) if k in needed), None)
        if key is None:
            return None
        kind = comp.kind.replace("_", " ")
        return (f"{kind} {printable_ascii(comp.name)[:80]} is off: it needs plugin option {key} "
                f"(run /plugins config {printable_ascii(plugin.id)[:80]})")
    except UserConfigReadError:
        # The store cannot be read: the options are unknown, so the component stays off
        # (the fail-open direction would run it without the options it needs).
        kind = comp.kind.replace("_", " ")
        return (f"{kind} {printable_ascii(comp.name)[:80]} is off: "
                "plugin options could not be read")
    except Exception:  # noqa: BLE001, a failed check never breaks discovery, and never lets a component run
        logger.debug("component_blocked failed for {}", getattr(plugin, "id", "?"))
        kind = comp.kind.replace("_", " ")
        return f"{kind} {printable_ascii(comp.name)[:80]} is off: its plugin options could not be checked"


def blocked_components(plugin: Plugin) -> list[str]:
    notes = (component_blocked(plugin, c) for c in plugin.components)
    return [n for n in notes if n]


_HOOKS_TTL = 3.0  # seconds; bounds how stale a verdict is when only CC settings changed
_hooks_blocked_cache: dict[str, tuple[float, tuple[object, ...], bool]] = {}


def _cc_settings_stamp() -> tuple[object, ...]:
    """The CC settings files' stamp: a required option that was satisfied only by a
    CC value must flip the verdict when the CC file changes, not after the TTL."""
    from ziro.plugins import cc_settings

    try:
        return cc_settings.settings_files_stamp(cc_settings.default_project_dir())
    except Exception:  # noqa: BLE001 - a stamp is best-effort
        return ()


def hooks_blocked(plugin_id: str) -> bool:
    """True when the registered plugin has a required option without a value. Never raises. Called on every
    hook run, so the verdict is reused for ``_HOOKS_TTL`` seconds unless ``config.json``, the CC settings
    files or the registry changed."""
    try:
        from ziro.plugins import discovery

        st = _config_path().stat()
        stamp: tuple[object, ...] = (discovery._REGISTRY, st.st_mtime_ns, st.st_size,
                                     _cc_settings_stamp())
    except OSError:
        stamp = (discovery._REGISTRY, None)
    except Exception:  # noqa: BLE001, a gate that cannot be evaluated stays closed
        return True
    now = time.monotonic()
    hit = _hooks_blocked_cache.get(plugin_id)
    if hit is not None and hit[1] == stamp and now - hit[0] < _HOOKS_TTL:
        return hit[2]
    try:
        plugin = _plugin(plugin_id)
        if plugin is None:
            blocked = False
        else:
            try:
                blocked = bool(missing_required(plugin))
            except UserConfigReadError:
                # The store cannot be read: the options are unknown, so the hook stays
                # OFF. Running it without the options it needs is the fail-open
                # direction of a configuration gate.
                blocked = True
    except Exception:  # noqa: BLE001, a gate that cannot be evaluated stays closed
        return True
    _hooks_blocked_cache[plugin_id] = (now, stamp, blocked)
    return blocked


def describe_options(plugin: Plugin) -> list[str]:
    values = _values(plugin, include_sensitive=True, peek=True)
    lines = []
    for key, opt in _schema(plugin).items():
        flags = "".join(f", {n}" for n in ("required", "sensitive", "multiple") if getattr(opt, n))
        lines.append(f"{key} ({opt.type}{flags}): {render_masked(opt, values.get(key))}")
    return lines
