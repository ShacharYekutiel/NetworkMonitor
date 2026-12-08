"""[infra-S2] Kind `rest_get` (source `storage_api`, safety class R1, user-authorable;
architecture § IT.7.2, data-model § [infra-S2] Schema-2 additions).

A GET of a vendor REST API on the **bound device's own host** (the template never names a host),
with the login style of the device's `storage_api` credential. Typed fields only: our code builds
the URL and the query string.

Fields: `{path, query?, select, rows?, extract, paging?, cursor?, server_timeout_param?,
select_param?, list_separator?, login: "basic", expect_status?}`.

Run time: HTTPS only (Basic credentials are never sent in clear text); the egress guard on every
connect; redirects never followed (a 3xx is an error); TLS from the credential through `tlspin`
(verify with the system store + `ca_pem`, or a pin checked right after the handshake, before
any HTTP byte); `401` → `denied` + `auth_failed` (the F0 back-off), `403` → `denied`, `404` →
`not_present`; each answer capped at `infra_response_max_bytes`; deny-listed keys dropped from
every record before extraction; rows capped at `infra_query_max_rows` (`truncated`).

S2-01 is the single-page core; paging (`next_link`), the cursor and the field conversions are
S2-02 (`netmon.infra.rest`). Collector code: no database."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from netmon import __version__
from netmon.infra import denylist
from netmon.infra.collector.interface import (
    CollectFailure,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    Row,
    clip_cell,
    clip_message,
)
from netmon.infra.kinds import rest_login, tlspin
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    PATH_PARAM_TYPES,
    KindFieldError,
    ValidatedFields,
    field_name,
    int_in,
    join,
    json_pointer,
    known_keys,
    mapping,
    number_in,
    param_ref,
    text,
)
from netmon.infra.kinds.http_get import _path as http_path
from netmon.infra.kinds.http_get import host_for_url, resolve_pointer
from netmon.util.egress import EgressBlocked

SOURCE = "storage_api"
KEYS = (
    "path",
    "query",
    "select",
    "rows",
    "extract",
    "paging",
    "cursor",
    "server_timeout_param",
    "select_param",
    "list_separator",
    "login",
    "expect_status",
)
MAX_QUERY = 20
MAX_QUERY_VALUE = 256
MAX_QUERY_LIST = 50
MAX_SELECT = 64
MAX_EXTRACT = 32
MAX_EXPECT = 20
DEFAULT_PORT = 443
# query parameters the kind always manages itself (besides this query's own paging / cursor /
# select / server-timeout parameter names)
MANAGED_PARAMS = ("fields", "max_records", "return_records", "return_timeout", "order_by")
CONVERTS = ("duration_s", "present", "join", "first")
# + {scale: n}, {pct_of: {whole: ptr}}, {join: {key: k}}, {format: "...{}...{/ptr}..."},
# {map: {value: result}}

QUERY_NAME_RE = re.compile(r"^[a-z_][a-z0-9_.]{0,63}$")
SELECT_RE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*){0,7}$")
PARAM_NAME_RE = re.compile(r"^[a-z_][a-z0-9_.]{0,63}$")
_PLACEHOLDER = re.compile(r"\{\s*param\s*:\s*([^}\s]*)\s*\}")


# ------------------------------------------------------------------ field schema
def _name(v: Any, path: str) -> str:
    if not isinstance(v, str) or not PARAM_NAME_RE.match(v):
        raise KindFieldError(path, "invalid value: must match ^[a-z_][a-z0-9_.]{0,63}$")
    return v


def _deny_path(p: str, path: str) -> None:
    bare = _PLACEHOLDER.sub("x", p)
    if denylist.rest_path_denied(bare):
        raise KindFieldError(path, denylist.rest_path_message(p))


def _query(
    v: Any, path: str, managed: set[str]
) -> tuple[dict[str, Any], list[tuple[str, str, tuple[str, ...]]], list[str]]:
    d = mapping(v, path)
    if len(d) > MAX_QUERY:
        raise KindFieldError(path, f"invalid value: at most {MAX_QUERY} query parameters")
    out: dict[str, Any] = {}
    params: list[tuple[str, str, tuple[str, ...]]] = []
    used: list[str] = []
    for name, value in d.items():
        p = join(path, str(name))
        if not isinstance(name, str) or not QUERY_NAME_RE.match(name):
            raise KindFieldError(p, "invalid value: name must match ^[a-z_][a-z0-9_.]{0,63}$")
        if name in managed:
            raise KindFieldError(p, f"query parameter {name} is set by the kind")
        ref = param_ref(value)
        if ref is not None:
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(p, f"invalid value: invalid parameter name: {ref}")
            out[name] = {"param": ref}
            params.append((f"query.{name}", ref, PATH_PARAM_TYPES))
            used.append(ref)
        elif isinstance(value, bool) or (isinstance(value, int) and not isinstance(value, bool)):
            out[name] = value
        elif isinstance(value, str):
            out[name] = text(value, p, 0, MAX_QUERY_VALUE)
        elif isinstance(value, list):
            if not 1 <= len(value) <= MAX_QUERY_LIST:
                raise KindFieldError(p, f"invalid value: a list must have 1-{MAX_QUERY_LIST} items")
            out[name] = [text(x, join(p, i), 1, MAX_QUERY_VALUE) for i, x in enumerate(value)]
        else:
            raise KindFieldError(
                p, "invalid value: must be a string, integer, boolean, list or {param: key}"
            )
    return out, params, used


def _select(v: Any, path: str) -> list[str]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_SELECT:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_SELECT} items")
    out: list[str] = []
    for i, s in enumerate(v):
        p = join(path, i)
        if not isinstance(s, str) or not SELECT_RE.match(s):
            raise KindFieldError(
                p,
                "invalid value: a field path like space.size (no wildcards)",
            )
        if denylist.rest_field_denied(s):
            raise KindFieldError(p, denylist.rest_field_message(s))
        out.append(s)
    return list(dict.fromkeys(out))


def _convert(v: Any, path: str) -> Any:
    if isinstance(v, str):
        if v not in CONVERTS:
            raise KindFieldError(
                path,
                "invalid value: must be duration_s, present, join, first, {scale: n}, "
                "{pct_of: {whole: pointer}}, {join: {key: k}}, {format: text} or "
                "{map: {value: result}}",
            )
        return v
    d = mapping(v, path)
    if len(d) != 1:
        raise KindFieldError(path, "invalid value: one conversion")
    if "scale" in d:
        return {"scale": number_in(d["scale"], join(path, "scale"), -1e12, 1e12)}
    if "pct_of" in d:
        w = mapping(d["pct_of"], join(path, "pct_of"))
        known_keys(w, join(path, "pct_of"), ("whole",))
        if "whole" not in w:
            raise KindFieldError(join(path, "pct_of"), "missing key: whole")
        wp = join(join(path, "pct_of"), "whole")
        ptr = json_pointer(w["whole"], wp)
        if denylist.rest_field_denied(ptr):
            raise KindFieldError(wp, denylist.rest_field_message(ptr))
        return {"pct_of": {"whole": ptr}}
    if "join" in d:  # [infra-S2] S2-08 follow-up: a member of a list of objects
        jp = join(path, "join")
        j = mapping(d["join"], jp)
        known_keys(j, jp, ("key",))
        if "key" not in j:
            raise KindFieldError(jp, "missing key: key")
        key = field_name(j["key"], join(jp, "key"))
        if denylist.rest_field_denied(key):
            raise KindFieldError(join(jp, "key"), denylist.rest_field_message(key))
        return {"join": {"key": key}}
    if "format" in d:  # [infra-S2] S2-08 follow-up: `{svm}:{name}` labels
        return {"format": _format(d["format"], join(path, "format"))}
    if "map" in d:  # owner finding 2026-12-07: an enumeration → a value (takeover state)
        return {"map": _map(d["map"], join(path, "map"))}
    raise KindFieldError(path, f"unknown key: {next(iter(d))}")


def _map(v: Any, path: str) -> dict[str, Any]:
    """`{map: {<value>: <result>}}`: 1-32 entries; a key is the value's text (a boolean key reads
    true / false), a result a boolean, a number, a text of ≤ 128 characters or null."""
    from netmon.infra.rest import convert

    d = mapping(v, path)
    if not 1 <= len(d) <= convert.MAP_MAX:
        raise KindFieldError(path, f"invalid value: must have 1-{convert.MAP_MAX} entries")
    out: dict[str, Any] = {}
    for k, val in d.items():
        key = convert.scalar_text(k)
        if key is None or len(key) > convert.MAP_TEXT_MAX:
            raise KindFieldError(path, "invalid value: keys are texts, numbers or booleans")
        ok = val is None or isinstance(val, bool | int | float)
        ok = ok or (isinstance(val, str) and len(val) <= convert.MAP_TEXT_MAX)
        if not ok:
            raise KindFieldError(
                join(path, key), "invalid value: a boolean, a number, a text or null"
            )
        out[key] = val
    return out


def _format(v: Any, path: str) -> str | list[str]:
    """One format, or a list of 1-3 tried in order (owner finding 2026-12-07)."""
    from netmon.infra.rest import convert

    if isinstance(v, list):
        if not 1 <= len(v) <= convert.FORMAT_ALTERNATIVES:
            raise KindFieldError(
                path, f"invalid value: a list of 1-{convert.FORMAT_ALTERNATIVES} formats"
            )
        return [_one_format(x, join(path, i)) for i, x in enumerate(v)]
    return _one_format(v, path)


def _one_format(v: Any, path: str) -> str:
    from netmon.infra.rest import convert

    fmt = text(v, path, 1, convert.FORMAT_MAX)
    parts = list(convert.FORMAT_PART.finditer(fmt))
    if not parts:
        raise KindFieldError(path, "invalid value: a format names {} or {/pointer}")
    if "{" in convert.FORMAT_PART.sub("", fmt) or "}" in convert.FORMAT_PART.sub("", fmt):
        raise KindFieldError(path, "invalid value: { and } only around {} or {/pointer}")
    ptrs = convert.format_pointers(fmt)
    if len(ptrs) > convert.FORMAT_POINTERS:
        raise KindFieldError(
            path, f"invalid value: at most {convert.FORMAT_POINTERS} pointers in a format"
        )
    for ptr in ptrs:
        json_pointer(ptr, path)
        if denylist.rest_field_denied(ptr):
            raise KindFieldError(path, denylist.rest_field_message(ptr))
    return fmt


def _extract(v: Any, path: str) -> list[dict[str, Any]]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EXTRACT:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_EXTRACT} items")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, e in enumerate(v):
        p = join(path, i)
        d = mapping(e, p)
        known_keys(d, p, ("field", "json_pointer", "convert"))
        for k in ("field", "json_pointer"):
            if k not in d:
                raise KindFieldError(p, f"missing key: {k}")
        name = field_name(d["field"], join(p, "field"))
        if name in seen:
            raise KindFieldError(join(p, "field"), f"duplicate field: {name}")
        seen.add(name)
        ptr = json_pointer(d["json_pointer"], join(p, "json_pointer"))
        if denylist.rest_field_denied(ptr):
            raise KindFieldError(join(p, "json_pointer"), denylist.rest_field_message(ptr))
        item: dict[str, Any] = {"field": name, "json_pointer": ptr}
        if "convert" in d:
            item["convert"] = _convert(d["convert"], join(p, "convert"))
        out.append(item)
    return out


def _paging(v: Any, path: str) -> Any:
    if v is None or v == "none":
        return "none"
    d = mapping(v, path)
    known_keys(d, path, ("style", "link", "page_size_param"))
    if d.get("style") != "next_link":
        raise KindFieldError(join(path, "style"), "invalid value: must be next_link")
    if "link" not in d:
        raise KindFieldError(path, "missing key: link")
    out = {"style": "next_link", "link": json_pointer(d["link"], join(path, "link"))}
    if d.get("page_size_param") is not None:
        out["page_size_param"] = _name(d["page_size_param"], join(path, "page_size_param"))
    return out


def _cursor(v: Any, path: str, fields: set[str]) -> dict[str, str] | None:
    if v is None:
        return None
    d = mapping(v, path)
    known_keys(d, path, ("param", "field", "op", "format"))
    for k in ("param", "field"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    param = _name(d["param"], join(path, "param"))
    fld = d["field"]
    if not isinstance(fld, str) or fld not in fields:
        raise KindFieldError(join(path, "field"), f"unknown field: {fld}")
    op = d.get("op", ">")
    if op != ">":
        raise KindFieldError(join(path, "op"), "invalid value: must be >")
    fmt = d.get("format", "iso8601")
    if fmt != "iso8601":
        raise KindFieldError(join(path, "format"), "invalid value: must be iso8601")
    return {"param": param, "field": fld, "op": op, "format": fmt}


def _expect(v: Any, path: str) -> list[int]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EXPECT:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_EXPECT} items")
    return sorted({int_in(s, join(path, i), 100, 599) for i, s in enumerate(v)})


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("path", "select", "extract", "login"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    if d["login"] not in rest_login.STYLES:
        raise KindFieldError(join(path, "login"), rest_login.unknown_message(d["login"]))
    p, path_params = http_path(d["path"], join(path, "path"))
    _deny_path(p, join(path, "path"))
    select_param = _name(d.get("select_param", "fields"), join(path, "select_param"))
    sep = d.get("list_separator", "|")
    sep = text(sep, join(path, "list_separator"), 1, 4)
    paging = _paging(d.get("paging"), join(path, "paging"))
    stp = d.get("server_timeout_param")
    if stp is not None:
        stp = _name(stp, join(path, "server_timeout_param"))
    extract = _extract(d["extract"], join(path, "extract"))
    cursor = _cursor(d.get("cursor"), join(path, "cursor"), {e["field"] for e in extract})
    managed = set(MANAGED_PARAMS) | {select_param}
    if isinstance(paging, dict) and paging.get("page_size_param"):
        managed.add(paging["page_size_param"])
    if cursor is not None:
        managed.add(cursor["param"])
    if stp is not None:
        managed.add(stp)
    query, qparams, qused = _query(d.get("query") or {}, join(path, "query"), managed)
    rows = d.get("rows")
    if rows is not None:
        rows = json_pointer(rows, join(path, "rows"))
    out = {
        "path": p,
        "query": query,
        "select": _select(d["select"], join(path, "select")),
        "rows": rows,
        "extract": extract,
        "paging": paging,
        "cursor": cursor,
        "server_timeout_param": stp,
        "select_param": select_param,
        "list_separator": sep,
        "login": d["login"],
        "expect_status": _expect(d.get("expect_status", [200]), join(path, "expect_status")),
    }
    return ValidatedFields(
        fields=out,
        row_fields=tuple(e["field"] for e in extract),
        params_used=tuple(dict.fromkeys((*path_params, *qused))),
        param_fields=(*(("path", k, PATH_PARAM_TYPES) for k in path_params), *qparams),
    )


def describe(fields: Mapping[str, Any]) -> str:
    """`REST GET /api/storage/volumes (name, state, space.size …; paged)`."""
    sel = list(fields.get("select") or [])
    names = ", ".join(sel[:3]) + (" …" if len(sel) > 3 else "")
    paged = "; paged" if isinstance(fields.get("paging"), Mapping) else ""
    return f"REST GET {fields.get('path')} ({names}{paged})"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    """[IT-X8] What the array's administrator grants when a `rest_get` query is denied."""
    path = str(fields.get("path") or "/")
    return {
        "en": "Read-only access (role readonly, or a custom role with readonly access) to GET "
        f"{path} for the account of the device's storage API credential (storage_api).",
        "he": "הרשאת קריאה בלבד (תפקיד readonly, או תפקיד מותאם עם גישת readonly) ל-GET "
        f"{path} עבור החשבון של פרטי הגישה לממשק האחסון של ההתקן (storage_api).",
    }


FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": h}}
    for n, t, r, h in (
        ("path", "string", True, "/api/... on the bound device (deny-listed paths refused)"),
        ("query", "map", False, "query parameters (string, integer, boolean, list, {param})"),
        ("select", "string_list", True, "field paths to read (no wildcards)"),
        ("rows", "json_pointer", False, "the list of records, e.g. /records"),
        ("extract", "list", True, "{field, json_pointer, convert?}"),
        ("paging", "object", False, "none | {style: next_link, link, page_size_param?}"),
        ("cursor", "object", False, "{param, field, op: '>', format: iso8601}"),
        ("server_timeout_param", "string", False, "e.g. return_timeout"),
        ("select_param", "string", False, "default fields"),
        ("list_separator", "string", False, "default |"),
        ("login", "enum", True, "basic"),
        ("expect_status", "integer_list", False, "default [200]"),
    )
)


# ------------------------------------------------------------------ session and executor
class RestSession:
    """One httpx client per (device, `storage_api`). TLS from the credential (`tlspin`), the
    egress guard on every connect, `follow_redirects=False`, `trust_env=False`. The login is
    applied per request (`rest_login`), so the client itself carries no credential."""

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.client: httpx.AsyncClient | None = None
        self.port = DEFAULT_PORT
        self.auth_failed = False  # a 401 with credentials (the runtime's back-off)
        self._secret: dict[str, Any] = {}

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        if not s.get("username"):
            raise CollectFailure("No storage API credentials", step="auth", cls="no_credentials")
        self._secret = s
        self.port = int(s.get("port") or DEFAULT_PORT)
        self.device = device
        self.auth_failed = False
        self.client = tlspin.client(
            s,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": f"NetworkMonitor/{__version__}", "Accept": "application/json"},
        )

    def auth(self, style: str) -> httpx.Auth:
        return rest_login.auth_for(style, self._secret)

    def base_url(self) -> str:
        assert self.device is not None
        return f"https://{host_for_url(self.device.host)}:{self.port}"

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
        self.client = None
        self._secret = {}


def query_string(f: Mapping[str, Any], ctx: ExecCtx, timeout_s: float) -> str:
    """The query string of the first page: the query's own parameters, the selected fields, the
    page size and the server-side timeout."""
    sep = str(f.get("list_separator") or "|")
    pairs: list[tuple[str, str]] = []
    for name, value in (f.get("query") or {}).items():
        if isinstance(value, bool):
            pairs.append((name, "true" if value else "false"))
        elif isinstance(value, list):
            pairs.append((name, sep.join(str(x) for x in value)))
        else:
            pairs.append((name, str(value)))
    pairs.append((str(f.get("select_param") or "fields"), ",".join(f.get("select") or [])))
    paging = f.get("paging")
    if isinstance(paging, Mapping) and paging.get("page_size_param"):
        pairs.append((str(paging["page_size_param"]), str(int(ctx.rest_page_size))))
    if f.get("server_timeout_param"):
        st = max(1, int(min(timeout_s, ctx.rest_server_timeout_s)))
        pairs.append((str(f["server_timeout_param"]), str(st)))
    return urlencode(pairs, safe=",|.:", quote_via=quote)


def _cell(v: Any, max_chars: int) -> Any:
    if v is None or v is _MISSING:
        return None
    if isinstance(v, dict | list):
        return clip_cell(json.dumps(v, ensure_ascii=False, separators=(",", ":")), max_chars)
    return clip_cell(v, max_chars)


_MISSING = resolve_pointer({}, "/x")  # http_get's "not resolved" marker
MISSING = _MISSING


def extract_row(
    item: Any,
    extract: list[Mapping[str, Any]],
    max_chars: int,
    failed: dict[str, int] | None = None,
) -> Row:
    """One row from one record (conversions: S2-02, `netmon.infra.rest.convert`). `failed`
    counts, per field, the values present but not convertible (never a silent null)."""
    from netmon.infra.rest import convert

    row: Row = {}
    for e in extract:
        v = resolve_pointer(item, str(e["json_pointer"]))
        conv = e.get("convert")
        if conv is not None:
            raw = None if v is _MISSING else v
            v = convert.apply(conv, raw, item)
            if failed is not None and convert.failed(conv, raw, v):
                failed[str(e["field"])] = failed.get(str(e["field"]), 0) + 1
        row[str(e["field"])] = _cell(v, max_chars)
    return row


def conversion_message(failed: Mapping[str, int], extract: list[Mapping[str, Any]]) -> str | None:
    """The result's note when values could not be converted: "3 values could not be converted:
    lag_s (duration_s) 3" — shown with the query's result."""
    if not failed:
        return None
    convs = {str(e["field"]): e.get("convert") for e in extract}

    def name(c: Any) -> str:
        return c if isinstance(c, str) else next(iter(c))

    parts = [f"{f} ({name(convs.get(f))}) {n}" for f, n in sorted(failed.items())]
    total = sum(failed.values())
    return f"{total} value{'s' if total != 1 else ''} could not be converted: " + ", ".join(parts)


def _result(q: ResolvedQuery, started: float, status: str, **kw: Any) -> QueryResult:
    if "message" in kw:
        kw["message"] = clip_message(kw["message"])
    return QueryResult(
        q.query_id,
        q.binding_id,
        status,  # type: ignore[arg-type]
        duration_ms=int((time.perf_counter() - started) * 1000),
        **kw,
    )


class PageError(Exception):
    """A page answered with a status / size / body that ends the query (status, message)."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def get_page(
    session: RestSession, url: str, q: ResolvedQuery, ctx: ExecCtx, timeout_s: float
) -> Any:
    """GET one page and return its JSON document with deny-listed keys dropped. Raises
    PageError for every answer that ends the query (the F0 status mapping)."""
    assert session.client is not None
    f = q.fields
    expect = list(f.get("expect_status") or [200])
    limit = ctx.response_max_bytes
    try:
        async with session.client.stream(
            "GET", url, auth=session.auth(str(f.get("login") or "basic")), timeout=timeout_s
        ) as resp:
            status = resp.status_code
            if status not in expect:
                if status == 401:
                    session.auth_failed = True
                    raise PageError("denied", "HTTP 401: authentication failed")
                if status == 403:
                    raise PageError("denied", "HTTP 403: the account may not read this")
                if status == 404:
                    raise PageError("not_present", "HTTP 404")
                if 300 <= status < 400:
                    raise PageError("error", f"HTTP {status}: redirect not followed")
                if status == 400:  # a field this release does not know → not_present (IT.7.4)
                    raise await _bad_request(resp, str(f.get("select_param") or "fields"))
                raise PageError("error", f"unexpected HTTP status {status}")
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > limit:
                    raise PageError("error", f"response larger than {limit} bytes")
            encoding = resp.encoding or "utf-8"
    except EgressBlocked as exc:
        raise PageError("error", str(exc)) from None
    except httpx.TimeoutException:
        raise PageError("timeout", f"timed out after {timeout_s:g} s") from None
    except httpx.HTTPError as exc:
        raise PageError("error", f"{type(exc).__name__}: {exc}"[:300]) from None
    except CollectFailure as exc:  # the login style (no credential, unknown style)
        raise PageError("error", str(exc)) from None
    try:
        doc = json.loads(bytes(body).decode(encoding, errors="replace"))
    except ValueError:
        raise PageError("error", "response is not JSON") from None
    return denylist.rest_strip(doc)


async def _bad_request(resp: httpx.Response, select_param: str) -> PageError:
    """A `400` whose error names the field list (ONTAP: `"target": "fields"`) means a field this
    release does not know: `not_present` ("not supported on this version", F0) — only this query
    is affected. Any other `400` is an error. At most 64 KiB of the answer are read."""
    body = bytearray()
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > 65536:
            break
    try:
        err = json.loads(bytes(body).decode("utf-8", errors="replace")).get("error") or {}
    except (ValueError, AttributeError):
        err = {}
    msg = clip_message(str(err.get("message") or ""))
    if isinstance(err, dict) and err.get("target") == select_param:
        return PageError("not_present", f"HTTP 400: a field is not known to this release ({msg})")
    return PageError("error", f"HTTP 400: {msg}" if msg else "HTTP 400")


def records_of(doc: Any, rows_ptr: str | None) -> list[Any] | None:
    if rows_ptr is None:
        return [doc]
    items = resolve_pointer(doc, rows_ptr)
    return items if isinstance(items, list) else None


async def execute(session: RestSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    started = time.perf_counter()
    f = q.fields
    if session.client is None or session.device is None:
        return _result(q, started, "error", message="session not open")
    path = str(f.get("path") or "/")
    if _PLACEHOLDER.search(path) or not path.startswith("/") or path.startswith("//"):
        return _result(q, started, "error", message="unresolved or invalid path")
    if denylist.rest_path_denied(path):  # a param value can not open a denied path
        return _result(q, started, "error", message=denylist.rest_path_message(path))
    if any(isinstance(v, Mapping) for v in (f.get("query") or {}).values()):
        return _result(q, started, "error", message="unresolved query parameter")
    from netmon.infra.rest import paging

    url = f"{session.base_url()}{path}?{query_string(f, ctx, q.timeout_s)}"
    start = None
    if f.get("cursor"):  # a "since" query: from the stored cursor, else the look-back
        start = paging.cursor_start(q, ctx)
        url += "&" + paging.cursor_param(f, start)
    try:
        records, truncated = await paging.collect(session, url, q, ctx, started)
    except PageError as exc:
        return _result(q, started, exc.status, message=exc.message)
    extract = list(f.get("extract") or [])
    failed: dict[str, int] = {}
    rows = [extract_row(r, extract, ctx.cell_max_chars, failed) for r in records]
    cursor = None
    if start is not None:
        cursor = paging.next_cursor(rows, str(f["cursor"]["field"]), start)
    note = conversion_message(failed, extract)
    return _result(q, started, "ok", rows=rows, truncated=truncated, cursor=cursor, message=note)
