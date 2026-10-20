"""Claude Code ``userConfig`` schema, value coercion and rendering (spec D12).

The schema comes from an untrusted plugin manifest: parsing never raises (a bad entry
becomes a note) and coercion is strict and bounded. A sensitive value never appears in
a note, a log line or an exception message."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from rich.markup import escape

from ziro.plugins.text import printable_ascii

OptionType = Literal["string", "number", "boolean", "directory", "file"]
OptionValue = str | int | float | bool | list[str]

MAX_OPTIONS = 64
MAX_VALUE_LEN = 4096
MAX_ITEMS = 64
_MAX_SHOWN = 200

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
REF_RE = re.compile(r"\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}")
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0"})


class UserConfigError(ValueError):
    """A value was rejected. The message never contains the rejected value."""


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
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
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
        return list(items)
    if not isinstance(value, str):
        raise ValueError("expected a string")
    if len(value) > MAX_VALUE_LEN:
        raise ValueError(f"must be at most {MAX_VALUE_LEN} characters")
    if opt.options is not None and value not in opt.options:
        raise ValueError(f"must be one of: {', '.join(opt.options)}")
    return value


class UserConfigOption(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: OptionType
    title: str = Field(min_length=1)
    description: str
    required: bool = False
    default: OptionValue | None = None
    options: list[str] | None = None
    multiple: bool = False
    sensitive: bool = False
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _rules(self) -> UserConfigOption:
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
        if not isinstance(key, str) or not _KEY_RE.match(key):
            errors.append(f'userConfig key "{_clean(key)}" is not a valid identifier')
        elif not isinstance(spec, dict):
            errors.append(f"userConfig.{key} must be an object")
        else:
            try:
                schema[key] = UserConfigOption.model_validate(spec)
            except ValidationError as exc:
                errors.append(f"userConfig.{key}: {_first_error(exc)}")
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
            num = float(text)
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
