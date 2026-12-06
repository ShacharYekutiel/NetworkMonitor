"""[ops] What may leave the service in an operation (architecture § 18.9).

- `error` (≤ 1000) and failure `message` (≤ 500): the notification-log redaction (URLs reduced
  to ``scheme://host/…``, userinfo never kept), the assistant's generic secret patterns
  (``key=…``, ``token …``, PEM, password hashes, long base64), control and bidi characters
  removed, cut with an ellipsis.
- names (target, failed item): control characters removed, cut to 200. Object names are not
  secrets; the redaction patterns would mangle ordinary names ("token ring switch").
- `params`: the kind's whitelist (registry), scalars only, strings cut to 200.
- an unexpected exception keeps only its class name (`error_code` ``internal``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

MAX_ERROR = 1000
MAX_MESSAGE = 500
MAX_NAME = 200
MAX_PARAM = 200
MAX_CODE = 64
MAX_RESULT_KEY = 64
MAX_FILE_NAME = 255

_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15})://([^\s/?#'\"<>]*)[^\s'\"<>]*")
_CODE_BAD = re.compile(r"[^A-Za-z0-9_.:-]")


def _url_sub(m: re.Match[str]) -> str:
    host = m.group(2).rsplit("@", 1)[-1]  # never the userinfo
    return f"{m.group(1)}://{host}/…"


def _cut(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[: limit - 1] + "…"


def redact(value: Any, limit: int = MAX_ERROR, secrets: Iterable[str] = ()) -> str | None:
    """Free text from a subsystem or an exception → safe to store, send and show."""
    from netmon.assistant.redact import SECRET_MARK, clean_control, redact_secrets

    if value is None:
        return None
    s = str(value)
    for sec in sorted({x for x in secrets if x and len(x) >= 4}, key=len, reverse=True):
        s = s.replace(sec, SECRET_MARK)
    s = _URL.sub(_url_sub, s)
    s = redact_secrets(s)
    s = clean_control(s).strip()
    if not s:
        return None
    return _cut(s, limit)


def error_text(value: Any, secrets: Iterable[str] = ()) -> str | None:
    return redact(value, MAX_ERROR, secrets)


def message_text(value: Any, secrets: Iterable[str] = ()) -> str | None:
    return redact(value, MAX_MESSAGE, secrets)


def name(value: Any, limit: int = MAX_NAME) -> str | None:
    from netmon.assistant.redact import clean_control

    if value is None:
        return None
    s = clean_control(str(value)).replace("\n", " ").replace("\t", " ").strip()
    return _cut(s, limit) if s else None


def code(value: Any) -> str:
    s = _CODE_BAD.sub("_", str(value or "error"))[:MAX_CODE]
    return s or "error"


def exception_text(exc: BaseException) -> str:
    """An unexpected exception: only its class name (details go to the server log)."""
    return type(exc).__name__[:MAX_CODE]


def params(allowed: Iterable[str], values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Only the whitelisted keys, only scalars (None, bool, int, float, str ≤ 200)."""
    out: dict[str, Any] = {}
    if not values:
        return out
    keys = set(allowed)
    for k, v in values.items():
        if k not in keys:
            continue
        if v is None or isinstance(v, bool | int):
            out[k] = v
        elif isinstance(v, float):
            out[k] = v if v == v and v not in (float("inf"), float("-inf")) else None
        elif isinstance(v, str):
            out[k] = name(v, MAX_PARAM) or ""
        # lists, objects and anything else are dropped: a param is a scalar
    return out


def counters(allowed: Iterable[str], values: Mapping[str, Any] | None) -> dict[str, int]:
    """Counter keys of the kind → non-negative integers (an empty `allowed` keeps none)."""
    out: dict[str, int] = {}
    if not values:
        return out
    keys = set(allowed)
    for k, v in values.items():
        if k in keys and isinstance(v, int | float) and not isinstance(v, bool):
            out[k] = max(0, int(v))
    return out


MAX_DETAIL_LIST = 200  # entries of a list inside a result `detail` (import `sensors_skipped`)

# [ops] x [infra-S7] operation warnings: code -> the params it may carry (scalars, never a
# secret: ids and names only). Unknown codes are dropped. `warnings_total` counts every warning;
# at most MAX_WARNINGS are stored (as `results` / `failures` keep a bounded list).
WARNING_PARAMS: dict[str, tuple[str, ...]] = {
    "vhost_credential_not_sent": ("device_id", "device"),
}
MAX_WARNINGS = 200


def warning(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """One `{code, message, params}` warning, or None for an unknown code / a bad value."""
    if not isinstance(value, Mapping):
        return None
    c = value.get("code")
    if not isinstance(c, str) or c not in WARNING_PARAMS:
        return None
    raw = value.get("params")
    return {
        "code": c,
        "message": message_text(value.get("message")),
        "params": params(WARNING_PARAMS[c], raw if isinstance(raw, Mapping) else None),
    }


MAX_OUTCOME = 32


def _detail_value(key: str, v: Any) -> Any:
    if v is None or isinstance(v, bool | int):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, str):
        return message_text(v) if key == "message" else name(v, MAX_PARAM)
    return None


def detail(allowed: Iterable[str], values: Mapping[str, Any] | None) -> dict[str, Any]:
    """A result item's `detail`: only the kind's whitelisted keys; values are scalars or a list
    (≤ `MAX_DETAIL_LIST` entries) of scalars / flat objects of scalars; a `message` text is
    redacted like an error, other strings cut to 200."""
    out: dict[str, Any] = {}
    if not values:
        return out
    keys = set(allowed)
    for k, v in values.items():
        if k not in keys:
            continue
        if isinstance(v, list | tuple):
            items: list[Any] = []
            for x in list(v)[:MAX_DETAIL_LIST]:
                if isinstance(x, Mapping):
                    items.append(
                        {
                            str(kk)[:64]: _detail_value(str(kk), vv)
                            for kk, vv in x.items()
                            if not isinstance(vv, Mapping | list | tuple)
                        }
                    )
                elif not isinstance(x, Mapping | list | tuple):
                    items.append(_detail_value(k, x))
            out[k] = items
        elif not isinstance(v, Mapping):
            out[k] = _detail_value(k, v)
    return out
