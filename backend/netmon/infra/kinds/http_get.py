"""[infra-F0] Kind `http_get` (source `http`, safety class R1; data-model § `queries[]`).

Fields: `{scheme: "https"|"http" (default https), port: 1–65535 | {param: key} | null, path:
"/…" (≤ 512 characters; segments may be `{param: key}`), headers: {name: value} (≤ 10,
allow-listed names), extract: [{field, json_pointer | regex | contains}] (1–32; RE2 ≤ 200), rows:
json_pointer | null, expect_status: [int] (default [200])}`.

[infra-S3] S3-11 (`http_paths`): `scheme` and the whole `path` may be `{param: key}`;
`expect_status` may be `{param: key}` (an integer param; null → [200]); an extract
`contains: text | {param: key}` (≤ 256 characters, a literal, never a pattern) gives 1 when the
body holds the text, 0 when not, null when the text is empty. `http_auth: bool` (default true;
forced false when `scheme` comes from a param / an item): false = over plain `http` the credential
is never sent (no auth, no Authorization header); the egress guard applies as for https.

Run time: a GET to the **bound device's own host** only (the template never names a host),
through the egress guard (`netmon.util.egress`: every resolved address checked, connection pinned
to the checked address), redirects never followed, the body read up to `infra_response_max_bytes`
(`ExecCtx.response_max_bytes`), rows capped at `infra_query_max_rows`, cells at 1 KiB. Credentials
come from the session's secret (connection profile), never from the template."""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import quote

import httpx

from netmon import __version__
from netmon.infra import denylist
from netmon.infra.collector.interface import (
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    Row,
    clip_cell,
    clip_message,
)
from netmon.infra.kinds import tlspin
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
    param_ref,
    text,
)
from netmon.util.egress import EgressBlocked
from netmon.util.saferegex import SafePatternError, check_safe, compile_safe

KEYS = ("scheme", "port", "path", "headers", "extract", "rows", "expect_status", "http_auth")
MAX_HEADERS = 10
MAX_EXTRACT = 32
MAX_REGEX = 200
MAX_PATH = 512
MAX_HEADER_VALUE = 256
MAX_EXPECT = 20
MAX_CONTAINS = 256

# Unambiguous (as the S3-11 {item} patterns): a non-empty key, so the whitespace runs never compete;
# a key never holds `{` (a scan stops at the next placeholder); an empty key is `_EMPTY_PLACEHOLDER`
# (one `\s*` run) with the same message as before.
_PLACEHOLDER = re.compile(r"\{\s*param\s*:\s*([^{}\s]+)\s*\}")
_EMPTY_PLACEHOLDER = re.compile(r"\{\s*param\s*:\s*\}")
_PATH_CHARS = re.compile(r"^[A-Za-z0-9\-._~!$&'()*+,;=:@/%?]*$")
_PCT = re.compile(r"%(?![0-9A-Fa-f]{2})")


# ------------------------------------------------------------------ field schema
def _path(v: Any, path: str) -> tuple[str, tuple[str, ...]]:
    p = text(v, path, 1, MAX_PATH)
    if not p.startswith("/") or p.startswith("//"):
        raise KindFieldError(path, "invalid value: the path must start with a single /")
    params: list[str] = []
    for m in _PLACEHOLDER.finditer(p):
        key = m.group(1)
        if not PARAM_KEY_RE.match(key):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {key}")
        params.append(key)
    bare = _PLACEHOLDER.sub("x", p)
    if _EMPTY_PLACEHOLDER.search(p):
        raise KindFieldError(path, "invalid value: invalid parameter name: ")
    if "{" in bare or "}" in bare:
        raise KindFieldError(path, "invalid value: a path segment may only be {param: key}")
    if not _PATH_CHARS.match(bare) or _PCT.search(bare):
        raise KindFieldError(
            path, "invalid value: the path contains characters not allowed in a URL"
        )
    return p, tuple(dict.fromkeys(params))


def check_path(v: Any) -> str:
    """[infra-S3] A path given whole by a param / an item, once substituted: the same rules as a
    path in the file, and no placeholder left."""
    p, params = _path(v, "path")
    if params:
        raise KindFieldError("path", "invalid value: a path from a parameter cannot hold {param}")
    return p


def _headers(v: Any, path: str) -> dict[str, str]:
    d = mapping(v, path)
    if len(d) > MAX_HEADERS:
        raise KindFieldError(path, f"invalid value: at most {MAX_HEADERS} headers")
    out: dict[str, str] = {}
    for name, value in d.items():
        if not isinstance(name, str) or denylist.http_header_denied(name):
            raise KindFieldError(join(path, str(name)), denylist.http_header_message(str(name)))
        out[name] = text(value, join(path, name), 0, MAX_HEADER_VALUE)
    return out


def _extract(v: Any, path: str, param_fields: list[Any] | None = None) -> list[dict[str, Any]]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EXTRACT:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_EXTRACT} items")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, e in enumerate(v):
        p = join(path, i)
        d = mapping(e, p)
        known_keys(d, p, ("field", "json_pointer", "regex", "contains"))
        if "field" not in d:
            raise KindFieldError(p, "missing key: field")
        name = field_name(d["field"], join(p, "field"))
        if name in seen:
            raise KindFieldError(join(p, "field"), f"duplicate field: {name}")
        seen.add(name)
        has_ptr, has_rx, has_in = "json_pointer" in d, "regex" in d, "contains" in d
        if has_ptr + has_rx + has_in != 1:
            raise KindFieldError(
                p, "invalid value: exactly one of json_pointer, regex and contains"
            )
        if has_in:  # [infra-S3] a literal text (a keyword), never a pattern
            ref = param_ref(d["contains"])
            if ref is not None:
                if not PARAM_KEY_RE.match(ref):
                    raise KindFieldError(
                        join(p, "contains"), f"invalid value: invalid parameter name: {ref}"
                    )
                if param_fields is not None:
                    param_fields.append((join(join("extract", i), "contains"), ref, ("string",)))
                out.append({"field": name, "contains": {"param": ref}})
            else:
                raw = "" if d["contains"] is None else d["contains"]  # an empty optional item
                out.append(
                    {"field": name, "contains": text(raw, join(p, "contains"), 0, MAX_CONTAINS)}
                )
        elif has_ptr:
            out.append(
                {
                    "field": name,
                    "json_pointer": json_pointer(d["json_pointer"], join(p, "json_pointer")),
                }
            )
        else:
            rx = text(d["regex"], join(p, "regex"), 1, MAX_REGEX)
            try:
                check_safe(rx, max_len=MAX_REGEX, ignorecase=False)
            except SafePatternError as exc:
                raise KindFieldError(join(p, "regex"), f"invalid regex: {exc}") from None
            out.append({"field": name, "regex": rx})
    return out


def _expect(v: Any, path: str) -> list[int]:
    if v is None:  # [infra-S3] an optional item / param left empty
        return [200]
    if isinstance(v, int) and not isinstance(v, bool):
        v = [v]
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EXPECT:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_EXPECT} items")
    return sorted({int_in(s, join(path, i), 100, 599) for i, s in enumerate(v)})


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("path", "extract"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    param_fields: list[tuple[str, str, tuple[str, ...]]] = []
    scheme: Any = d.get("scheme", "https")
    scheme_param = param_ref(scheme)
    if scheme_param is not None:  # [infra-S3] from an enum / string param (http_paths items)
        if not PARAM_KEY_RE.match(scheme_param):
            raise KindFieldError(
                join(path, "scheme"), f"invalid value: invalid parameter name: {scheme_param}"
            )
        scheme = {"param": scheme_param}
        param_fields.append(("scheme", scheme_param, ("enum", "string")))
    http_auth = d.get("http_auth", True)
    if not isinstance(http_auth, bool):
        raise KindFieldError(join(path, "http_auth"), "invalid value: must be true or false")
    if scheme_param is not None:  # a user-chosen scheme: plain http never carries the credential
        http_auth = False
    elif scheme is None:  # an optional item / param left empty
        scheme = "https"
    elif scheme not in ("https", "http"):
        raise KindFieldError(join(path, "scheme"), "invalid value: must be https or http")
    port = d.get("port")
    port_param = param_ref(port)
    if port_param is not None:  # [F0-04a] `port: {param: key}` (an integer param)
        if not PARAM_KEY_RE.match(port_param):
            raise KindFieldError(
                join(path, "port"), f"invalid value: invalid parameter name: {port_param}"
            )
        port = {"param": port_param}
        param_fields.append(("port", port_param, ("integer",)))
    elif port is not None:
        port = int_in(port, join(path, "port"), 1, 65535)
    whole = param_ref(d["path"])
    if whole is not None:  # [infra-S3] S3-11: the whole path from a param / an item
        if not PARAM_KEY_RE.match(whole):
            raise KindFieldError(
                join(path, "path"), f"invalid value: invalid parameter name: {whole}"
            )
        p, params = {"param": whole}, (whole,)
        param_fields.append(("path", whole, ("string",)))
    else:
        p, params = _path(d["path"], join(path, "path"))
        param_fields += [("path", k, PATH_PARAM_TYPES) for k in params]
    if port_param is not None:
        params = tuple(dict.fromkeys((*params, port_param)))
    rows = d.get("rows")
    if rows is not None:
        rows = json_pointer(rows, join(path, "rows"))
    extract = _extract(d["extract"], join(path, "extract"), param_fields)
    expect: Any = d.get("expect_status", [200])
    expect_param = param_ref(expect)
    if expect_param is not None:  # [infra-S3] one expected status from an integer param
        if not PARAM_KEY_RE.match(expect_param):
            raise KindFieldError(
                join(path, "expect_status"),
                f"invalid value: invalid parameter name: {expect_param}",
            )
        expect = {"param": expect_param}
        param_fields.append(("expect_status", expect_param, ("integer",)))
    else:
        expect = _expect(expect, join(path, "expect_status"))
    params = tuple(dict.fromkeys((*params, *(k for _, k, _ in param_fields))))
    out = {
        "scheme": scheme,
        "port": port,
        "path": p,
        "headers": _headers(d.get("headers") or {}, join(path, "headers")),
        "extract": extract,
        "rows": rows,
        "expect_status": expect,
    }
    if http_auth is False:  # present only when false: digests of other templates unchanged
        out["http_auth"] = False
    return ValidatedFields(
        fields=out,
        row_fields=tuple(e["field"] for e in extract),
        params_used=params,
        param_fields=tuple(param_fields),
    )


def describe(fields: Mapping[str, Any]) -> str:
    """Safety summary line: `HTTP GET :8080/api/about (version, edition)` (the host is always
    the bound device)."""
    port = fields.get("port")
    if isinstance(port, Mapping):
        port_text = f":{{param: {port.get('param')}}}"
    else:
        port_text = f":{port}" if port else ""
    names = ", ".join(str(e.get("field")) for e in fields.get("extract") or [])
    scheme = _path_text(fields.get("scheme") or "https").upper()
    return f"{scheme} GET {port_text}{_path_text(fields.get('path'))} ({names})"


def _path_text(p: Any) -> str:
    """A path for texts; a whole path from a param / an item as `{param: key}` / `{item: f}`."""
    if isinstance(p, Mapping):
        k, v = next(iter(p.items()))
        return f"{{{k}: {v}}}"
    return str(p or "/")


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    """[IT-X8] The built-in "right to grant" of a denied `http_get` query (en / he)."""
    path = _path_text(fields.get("path"))
    return {
        "en": f"Read-only access to HTTP GET {path} for the account of the device's API "
        "credential (http_api).",
        "he": f"הרשאת קריאה בלבד ל-HTTP GET {path} עבור החשבון של פרטי הגישה ל-API של "
        "ההתקן (http_api).",
    }


def substitute_path(path: str, params: Mapping[str, Any]) -> str:
    """Put param values into the `{param: key}` segments, percent-encoded as one path segment
    (a value can never add a segment, a query or another host). Used by the binding resolver."""

    def _one(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in params:
            raise KindFieldError("path", f"missing parameter: {key}")
        value = str(params[key])
        if value in ("", ".", ".."):
            raise KindFieldError("path", f"invalid value for parameter {key}")
        return quote(value, safe="")

    return _PLACEHOLDER.sub(_one, path)


# ------------------------------------------------------------------ session and executor
def host_for_url(host: str) -> str:
    h = host.strip().strip("[]")
    return f"[{h}]" if ":" in h else h


class HttpSession:
    """One httpx client per (device, source). The secret (`credentials.session_secret` of the
    device's `http_api` credential, F0-08) may carry `username` / `password` (basic), `token`
    (bearer), `verify_tls` (default true), `ca_pem` and `pinned_sha256`."""

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.client: httpx.AsyncClient | None = None
        self.authenticated = False  # credentials were sent
        # a 401 with credentials: an authentication failure the runtime reports as
        # `auth_failed` (back-off); without credentials a 401 is only the query status `denied`
        self.auth_failed = False

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        auth: httpx.Auth | None = None
        headers = {"User-Agent": f"NetworkMonitor/{__version__}"}
        if s.get("username") is not None:
            auth = httpx.BasicAuth(str(s["username"]), str(s.get("password") or ""))
        elif s.get("token"):
            headers["Authorization"] = f"Bearer {s['token']}"
        self.authenticated = auth is not None or "Authorization" in headers
        self.auth_failed = False
        self.device = device
        # [F0-08] TLS from the credential: verify (default) with the system store + `ca_pem`,
        # or a pinned certificate (`verify_tls: false` is only stored with a pin)
        self.client = tlspin.client(
            s, follow_redirects=False, trust_env=False, auth=auth, headers=headers
        )

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
        self.client = None


_MISSING = object()


def resolve_pointer(doc: Any, pointer: str) -> Any:
    """RFC 6901; `_MISSING` when the pointer does not resolve."""
    if pointer == "":
        return doc
    cur = doc
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit() or (len(part) > 1 and part[0] == "0") or int(part) >= len(cur):
                return _MISSING
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _cell(v: Any, max_chars: int) -> Any:
    if v is _MISSING:
        return None
    if isinstance(v, dict | list):
        return clip_cell(json.dumps(v, ensure_ascii=False, separators=(",", ":")), max_chars)
    return clip_cell(v, max_chars)


def _regex_value(rx_text: str, subject: str, max_chars: int) -> Any:
    rx = compile_safe(rx_text, ignorecase=False, max_input=max(len(subject), 1))
    if rx is None:
        return None
    m = rx.search(subject)
    if m is None:
        return None
    return clip_cell(m.group(1) if rx.groups else m.group(0), max_chars)


def _row(item: Any, item_text: str, extract: list[dict[str, str]], max_chars: int) -> Row:
    row: Row = {}
    for e in extract:
        if "contains" in e:
            needle = e["contains"]
            row[e["field"]] = (
                (1 if needle in item_text else 0) if isinstance(needle, str) and needle else None
            )
        elif "json_pointer" in e:
            row[e["field"]] = _cell(resolve_pointer(item, e["json_pointer"]), max_chars)
        else:
            row[e["field"]] = _regex_value(e["regex"], item_text, max_chars)
    return row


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


@contextlib.asynccontextmanager
async def _get(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], timeout: float, no_auth: bool
) -> AsyncIterator[httpx.Response]:
    """The GET through the session's client (its egress-guarded transport). [infra-S3] `no_auth`
    (plain http with `http_auth: false`): no client auth, no Authorization header."""
    if not no_auth:
        async with client.stream("GET", url, headers=headers, timeout=timeout) as resp:
            yield resp
        return
    req = client.build_request("GET", url, headers=headers, timeout=timeout)
    req.headers.pop("Authorization", None)
    resp = await client.send(req, stream=True, auth=None)
    try:
        yield resp
    finally:
        await resp.aclose()


async def execute(session: HttpSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    started = time.perf_counter()
    f = q.fields
    if session.client is None or session.device is None:
        return _result(q, started, "error", message="session not open")
    path = str(f.get("path") or "/")
    if (
        _PLACEHOLDER.search(path)
        or _EMPTY_PLACEHOLDER.search(path)
        or not path.startswith("/")
        or path.startswith("//")
    ):
        return _result(q, started, "error", message="unresolved or invalid path")
    port = f.get("port")
    if port is not None and not isinstance(port, int):
        return _result(q, started, "error", message="unresolved or invalid port")
    scheme = f.get("scheme") or "https"
    if scheme not in ("https", "http"):
        return _result(q, started, "error", message="unresolved or invalid scheme")
    url = f"{scheme}://{host_for_url(session.device.host)}"
    url += f":{int(port)}{path}" if port else path
    headers = {
        k: v for k, v in (f.get("headers") or {}).items() if not denylist.http_header_denied(k)
    }
    try:
        expect = _expect(f.get("expect_status"), "expect_status")
    except KindFieldError:
        return _result(q, started, "error", message="unresolved or invalid expect_status")
    limit = ctx.response_max_bytes
    try:
        no_auth = scheme == "http" and f.get("http_auth") is False
        async with _get(session.client, url, headers, q.timeout_s, no_auth) as resp:
            status = resp.status_code
            if status not in expect:
                if status == 401 and session.authenticated and not no_auth:
                    session.auth_failed = True
                    return _result(q, started, "denied", message="HTTP 401: authentication failed")
                if status in (401, 403):
                    return _result(q, started, "denied", message=f"HTTP {status}")
                if status == 404:
                    return _result(q, started, "not_present", message="HTTP 404")
                if 300 <= status < 400:
                    return _result(
                        q, started, "error", message=f"HTTP {status}: redirect not followed"
                    )
                return _result(q, started, "error", message=f"unexpected HTTP status {status}")
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > limit:
                    return _result(
                        q, started, "error", message=f"response larger than {limit} bytes"
                    )
            encoding = resp.encoding or "utf-8"
    except EgressBlocked as exc:
        return _result(q, started, "error", message=str(exc))
    except httpx.TimeoutException:
        return _result(q, started, "timeout", message=f"timed out after {q.timeout_s:g} s")
    except httpx.HTTPError as exc:
        return _result(q, started, "error", message=f"{type(exc).__name__}: {exc}"[:300])
    text_body = bytes(body).decode(encoding, errors="replace")
    extract = list(f.get("extract") or [])
    needs_json = f.get("rows") is not None or any("json_pointer" in e for e in extract)
    doc: Any = None
    if needs_json:
        try:
            doc = json.loads(text_body)
        except ValueError:
            return _result(q, started, "error", message="response is not JSON")
    max_chars = ctx.cell_max_chars
    rows_ptr = f.get("rows")
    if rows_ptr is None:
        rows = [_row(doc, text_body, extract, max_chars)]
    else:
        items = resolve_pointer(doc, rows_ptr)
        if not isinstance(items, list):
            return _result(q, started, "error", message="rows pointer does not point to a list")
        rows = []
        for item in items[: ctx.query_max_rows]:
            item_text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            rows.append(_row(item, item_text, extract, max_chars))
        if len(items) > ctx.query_max_rows:
            return _result(q, started, "ok", rows=rows, truncated=True)
    return _result(q, started, "ok", rows=rows)
