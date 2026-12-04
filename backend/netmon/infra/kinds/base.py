"""[infra-F0] Kind registry entry type and field-validation helpers shared by the kinds.

Field errors carry a `path` and a `message` in the style of the schema-1 template loader
(`queries[3].path`, `invalid value: …`), so the schema-2 loader (F0-04a) can report them
unchanged. Pure module."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery

SafetyClass = Literal["R1", "R2", "X"]
UserAuthorable = Literal["yes", "switch", "reference_only"]

FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
PARAM_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class KindFieldError(ValueError):
    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}" if path else message)
        self.path = path
        self.message = message


@dataclass(frozen=True)
class ValidatedFields:
    """What a kind's field schema returns: the normalised fields (defaults filled), the row
    fields the query declares (None when the kind cannot know them), and the param keys used in
    typed fields (the loader checks they are declared in `params`)."""

    fields: dict[str, Any]
    row_fields: tuple[str, ...] | None = None
    params_used: tuple[str, ...] = ()
    # [F0-04a] the param types each typed field accepts, by the field's path relative to the
    # query (e.g. {"port": ("integer",)}); the loader checks a `{param: key}` there names a param
    # of one of these types. A param used only in text segments (an http_get path) accepts any
    # scalar type: `PATH_PARAM_TYPES`.
    param_fields: tuple[tuple[str, str, tuple[str, ...]], ...] = ()  # (field path, key, types)


PATH_PARAM_TYPES = ("string", "integer", "enum")


def param_ref(v: Any) -> str | None:
    """The param key when `v` is a typed-field parameter reference `{param: key}`, else None."""
    if isinstance(v, Mapping) and len(v) == 1 and "param" in v:
        key = v["param"]
        return key if isinstance(key, str) else ""
    return None


@dataclass(frozen=True)
class KindSpec:
    kind: str
    source: str
    safety_class: SafetyClass
    user_authorable: UserAuthorable
    field_schema: Callable[[Mapping[str, Any], str], ValidatedFields]
    deny_checks: tuple[str, ...]
    executor: Callable[[Any, ResolvedQuery, ExecCtx], Any]  # async → QueryResult
    session_factory: Callable[[], Any]  # → SourceSession
    harness_only: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)
    # [F0-04b] one line for the safety summary's `reads[].what` from the normalised fields
    describe: Callable[[Mapping[str, Any]], str] | None = None
    # [IT-X8] what the target's administrator grants when a query of this kind is denied:
    # built-in en / he text from the query's fields (a query's own `grant` replaces it)
    grant_text: Callable[[Mapping[str, Any]], dict[str, str]] | None = None
    # [infra-S1] whether the kind's protocol library is present (architecture § IT.6.1: a
    # library imported lazily by its collector module); None = always (no optional library).
    # Missing → `QueryKindInfo.installed: false` and the job fails `connect` / `not_installed`.
    installed: Callable[[], bool] | None = None
    # [infra-S1] `QueryKindInfo.fields` of `GET /api/infra/kinds`: {name, type, required, help}
    field_info: tuple[Mapping[str, Any], ...] = ()
    # [infra-S6] the refusal text for every user / community file (None: the generic rules);
    # `mgmt_cmdlet`: "mgmt_cmdlet queries are allowed only in shipped templates"
    user_refusal: str | None = None

    def is_installed(self) -> bool:
        return True if self.installed is None else bool(self.installed())

    async def execute(self, session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
        return await self.executor(session, q, ctx)


# ------------------------------------------------------------------ helpers
def join(path: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else key


def mapping(v: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(v, Mapping):
        raise KindFieldError(path, "invalid value: must be a mapping")
    return v


def known_keys(d: Mapping[str, Any], path: str, allowed: tuple[str, ...]) -> None:
    for k in d:
        if k not in allowed:
            raise KindFieldError(path, f"unknown key: {k}")


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def int_in(v: Any, path: str, lo: int, hi: int) -> int:
    if not is_int(v):
        raise KindFieldError(path, "invalid value: must be an integer")
    if not lo <= v <= hi:
        raise KindFieldError(path, f"invalid value: must be {lo}-{hi}")
    return int(v)


def number_in(v: Any, path: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise KindFieldError(path, "invalid value: must be a number")
    if not lo <= v <= hi:
        raise KindFieldError(path, f"invalid value: must be {lo:g}-{hi:g}")
    return float(v)


def text(v: Any, path: str, lo: int, hi: int) -> str:
    if not isinstance(v, str):
        raise KindFieldError(path, "invalid value: must be a string")
    if not lo <= len(v) <= hi:
        raise KindFieldError(path, f"invalid value: must be {lo}-{hi} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in v):
        raise KindFieldError(path, "invalid value: control characters are not allowed")
    return v


def json_pointer(v: Any, path: str) -> str:
    """RFC 6901: "" (the whole document) or "/a/b~1c"."""
    p = text(v, path, 0, 512)
    if p and not p.startswith("/"):
        raise KindFieldError(path, "invalid value: a JSON pointer starts with /")
    for i, ch in enumerate(p):
        if ch == "~" and (i + 1 >= len(p) or p[i + 1] not in "01"):
            raise KindFieldError(path, "invalid value: ~ must be followed by 0 or 1")
    return p


def field_name(v: Any, path: str) -> str:
    if not isinstance(v, str) or not FIELD_NAME_RE.match(v):
        raise KindFieldError(path, "invalid value: field must match ^[a-z][a-z0-9_]{0,31}$")
    return v
