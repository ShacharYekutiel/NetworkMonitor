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
import dataclasses
import json
import re
import ssl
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

KEYS = (
    "scheme", "port", "path", "headers", "extract", "rows", "expect_status", "http_auth",
    "vhost",  # [infra-S7] IT.12.2
)  # fmt: skip
MAX_HEADERS = 10
MAX_EXTRACT = 32
MAX_REGEX = 200
MAX_PATH = 512
MAX_HEADER_VALUE = 256
MAX_EXPECT = 20
MAX_CONTAINS = 256
MAX_VHOST = 253
MAX_HEADER_CELL = 256  # [infra-S7] a response header value kept in a row
VHOST_MESSAGE = "vhost must be a host name"
VHOST_AUTH_MESSAGE = "http_auth cannot be true with vhost"
# [infra-S7] NL-V 5 at send time: a credential that would apply is never sent with a vhost, and
# the query says so (never the credential itself)
CREDENTIAL_NOT_SENT = "credential not sent: vhost set"
TLS_ERRORS = ("chain", "name", "expired", "pin")
# [infra-S7] the row fields an `http_get` with a vhost adds (the answer is a row, not a failure)
VHOST_ROW_FIELDS = ("alive", "status_code", "ms", "tls_ok", "tls_error")
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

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


def check_vhost(v: Any, path: str = "vhost") -> str:
    """[infra-S7] NL-V (1): an RFC 1123 host name (≤ 253, labels of letters, digits and inner
    hyphens), lower-cased; never an IP literal, a scheme, a port, a path, userinfo, whitespace
    or a line break."""
    if not isinstance(v, str) or not 1 <= len(v) <= MAX_VHOST:
        raise KindFieldError(path, VHOST_MESSAGE)
    name = v.lower()
    labels = name.split(".")
    if not all(_LABEL.match(x) for x in labels):
        raise KindFieldError(path, VHOST_MESSAGE)
    if labels[-1].isdigit():  # 10.0.0.1, 10.1 and other numeric forms read as addresses
        raise KindFieldError(path, VHOST_MESSAGE)
    return name


def _vhost(v: Any, path: str, param_fields: list[Any]) -> str | dict[str, str]:
    ref = param_ref(v)
    if ref is not None:  # {param: key} / {item: field} (the loader turned it into a param)
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {ref}")
        param_fields.append(("vhost", ref, ("string",)))
        return {"param": ref}
    return check_vhost(v, path)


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
        known_keys(d, p, ("field", "json_pointer", "regex", "contains", "header"))
        if "field" not in d:
            raise KindFieldError(p, "missing key: field")
        name = field_name(d["field"], join(p, "field"))
        if name in seen:
            raise KindFieldError(join(p, "field"), f"duplicate field: {name}")
        seen.add(name)
        has_ptr, has_rx, has_in = "json_pointer" in d, "regex" in d, "contains" in d
        has_hdr = "header" in d
        if has_ptr + has_rx + has_in + has_hdr != 1:
            raise KindFieldError(
                p, "invalid value: exactly one of json_pointer, regex, contains and header"
            )
        if has_hdr:  # [infra-S7] an allow-listed response header (NL-3)
            canon = denylist.http_response_header(d["header"])
            if canon is None:
                raise KindFieldError(
                    join(p, "header"), f"response header {d['header']} is not readable"
                )
            out.append({"field": name, "header": canon})
        elif has_in:  # [infra-S3] a literal text (a keyword), never a pattern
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
    if isinstance(v, list):  # [infra-S7] a string_list item's values ("200", "302")
        v = [int(x) if isinstance(x, str) and x.strip().isdigit() else x for x in v]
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
        # [infra-S7] or a list of status codes from a string_list item field (`{item: f}`)
        param_fields.append(("expect_status", expect_param, ("integer", "string_list")))
    else:
        expect = _expect(expect, join(path, "expect_status"))
    vhost: Any = None
    if d.get("vhost") is not None:  # [infra-S7] SNI / name check / Host; destination unchanged
        vhost = _vhost(d["vhost"], join(path, "vhost"), param_fields)
        if d.get("http_auth") is True:
            raise KindFieldError(join(path, "http_auth"), VHOST_AUTH_MESSAGE)
        http_auth = False  # NL-1: never a credential with a vhost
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
    row_fields = tuple(e["field"] for e in extract)
    if vhost is not None:  # present only when set; rows gain the answer's fields
        out["vhost"] = vhost
        row_fields = tuple(dict.fromkeys((*row_fields, *VHOST_ROW_FIELDS)))
    return ValidatedFields(
        fields=out,
        row_fields=row_fields,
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
        # [infra-S7] the credential's trust only (verify / CA / pin): a vhost request's own client
        self.trust: dict[str, Any] = {}

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        self.trust = {k: s[k] for k in ("verify_tls", "ca_pem", "pinned_sha256") if k in s}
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


def header_value(headers: Any, name: str) -> str | None:
    """[infra-S7] An allow-listed response header's first value (≤ 256 characters, control
    characters stripped); None when absent or not allow-listed (NL-3: nothing else is read)."""
    canon = denylist.http_response_header(name)
    if canon is None or headers is None:
        return None
    values = headers.get_list(canon) if hasattr(headers, "get_list") else []
    if not values:
        return None
    return _CTRL.sub("", str(values[0]))[:MAX_HEADER_CELL]


def _row(
    item: Any,
    item_text: str,
    extract: list[dict[str, str]],
    max_chars: int,
    headers: Any = None,
    body_fields: bool = True,
) -> Row:
    """`body_fields` false ([infra-S7] a vhost answer outside `expect_status`, or no answer):
    the JSON / regex fields are null; `contains` and the headers are still read."""
    row: Row = {}
    for e in extract:
        if "header" in e:  # [infra-S7]
            row[e["field"]] = header_value(headers, e["header"])
        elif "contains" in e:
            needle = e["contains"]
            row[e["field"]] = (
                (1 if needle in item_text else 0) if isinstance(needle, str) and needle else None
            )
        elif not body_fields:
            row[e["field"]] = None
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
    if f.get("vhost") is not None:  # [infra-S7] IT.12.2: SNI / name check / Host only
        return await _execute_vhost(session, q, ctx, url, headers, expect, started)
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
            resp_headers = resp.headers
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
        rows = [_row(doc, text_body, extract, max_chars, resp_headers)]
    else:
        items = resolve_pointer(doc, rows_ptr)
        if not isinstance(items, list):
            return _result(q, started, "error", message="rows pointer does not point to a list")
        rows = []
        for item in items[: ctx.query_max_rows]:
            item_text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            rows.append(_row(item, item_text, extract, max_chars, resp_headers))
        if len(items) > ctx.query_max_rows:
            return _result(q, started, "ok", rows=rows, truncated=True)
    return _result(q, started, "ok", rows=rows)


# ------------------------------------------------------------------ [infra-S7] vhost
@dataclasses.dataclass
class _Answer:
    status: int
    headers: httpx.Headers
    body: bytes
    encoding: str
    too_large: bool


def tls_failure(exc: BaseException) -> str | None:
    """A certificate failure of the handshake → `chain` | `name` | `expired` | `pin`; None for
    anything else (a refused connection, a protocol error, a timeout)."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if tlspin.PIN_MISMATCH in str(cur):
            return "pin"
        if isinstance(cur, ssl.SSLCertVerificationError):
            code = getattr(cur, "verify_code", None)
            words = f"{getattr(cur, 'verify_message', '')} {cur}".lower()
            if code == 62 or "hostname mismatch" in words or "ip address mismatch" in words:
                return "name"
            if code == 10 or "expired" in words:
                return "expired"
            return "chain"
        cur = cur.__cause__ or cur.__context__
    return None


async def _send(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    extensions: dict[str, Any],
    timeout: float,
    limit: int,
) -> _Answer:
    """One GET without a credential (no client auth, no Authorization / Cookie header) and
    without following a redirect: a 3xx is the answer (NL-V 4). The body is read up to
    `limit`."""
    req = client.build_request("GET", url, headers=headers, timeout=timeout, extensions=extensions)
    req.headers.pop("Authorization", None)
    req.headers.pop("Cookie", None)
    resp = await client.send(req, stream=True, auth=None, follow_redirects=False)
    try:
        body = bytearray()
        too_large = False
        async for chunk in resp.aiter_bytes():
            body += chunk
            if len(body) > limit:
                too_large = True
                break
        return _Answer(resp.status_code, resp.headers, bytes(body), resp.encoding or "utf-8",
                       too_large)  # fmt: skip
    finally:
        await resp.aclose()


async def _execute_vhost(
    session: HttpSession,
    q: ResolvedQuery,
    ctx: ExecCtx,
    url: str,
    headers: dict[str, str],
    expect: list[int],
    started: float,
) -> QueryResult:
    """[infra-S7] IT.12.2 a GET whose TLS SNI, certificate name check and `Host` header are the
    vhost; the connection goes only to the device's own egress-checked address (the URL host
    stays the device's; the vhost is never resolved, NL-V 2). Never a credential (NL-1 /
    NL-V 5). TLS verification runs exactly as configured and is never relaxed (NL-V 3): a
    certificate failure is **reported** as the row (`tls_ok: 0`, `tls_error`, `alive: 0`, no
    status) instead of failing the query, and no GET is sent over an unverified connection.
    Any HTTP answer — a redirect included, never followed (NL-V 4) — is the row, `alive` 1 / 0
    by `expect_status`."""
    f = q.fields
    try:
        vhost = check_vhost(f.get("vhost"))
    except KindFieldError:
        return _result(q, started, "error", message="unresolved or invalid vhost")
    port = f.get("port")
    https = (f.get("scheme") or "https") == "https"
    hdrs = {**headers, "Host": f"{vhost}:{int(port)}" if port else vhost}
    ext: dict[str, Any] = {"sni_hostname": vhost} if https else {}
    limit = ctx.response_max_bytes
    extract = list(f.get("extract") or [])
    t0 = time.perf_counter()
    try:
        # a client of its own per request: a pooled connection verified for another vhost (or for
        # the device's name) is never reused, and the client holds no credential at all (NL-1)
        async with tlspin.client(
            session.trust, follow_redirects=False, trust_env=False,
            headers={"User-Agent": f"NetworkMonitor/{__version__}"},
        ) as client:  # fmt: skip
            ans = await _send(client, url, hdrs, ext, q.timeout_s, limit)
    except httpx.ConnectError as exc:
        kind = tls_failure(exc) if https else None
        if kind is None:
            return _result(q, started, "error", message=f"ConnectError: {exc}"[:300])
        row = _row(None, "", extract, ctx.cell_max_chars, None, body_fields=False)
        for e in extract:  # no answer: no keyword either
            row[e["field"]] = None
        row.update(alive=0, status_code=None, ms=int((time.perf_counter() - t0) * 1000),
                   tls_ok=0, tls_error=kind)  # fmt: skip
        return _result(
            q, started, "ok", rows=[row],
            message=_with_note(session, f"TLS certificate check failed: {kind}"),
        )  # fmt: skip
    except EgressBlocked as exc:
        return _result(q, started, "error", message=str(exc))
    except httpx.TimeoutException:
        return _result(q, started, "timeout", message=f"timed out after {q.timeout_s:g} s")
    except httpx.HTTPError as exc:
        return _result(q, started, "error", message=f"{type(exc).__name__}: {exc}"[:300])
    ms = int((time.perf_counter() - t0) * 1000)
    if ans.too_large:
        return _result(q, started, "error", message=f"response larger than {limit} bytes")
    alive = ans.status in expect
    text_body = ans.body.decode(ans.encoding, errors="replace")
    doc: Any = None
    if alive and any("json_pointer" in e for e in extract):
        try:
            doc = json.loads(text_body)
        except ValueError:
            doc = None
    row = _row(doc, text_body, extract, ctx.cell_max_chars, ans.headers, body_fields=alive)
    row.update(alive=int(alive), status_code=ans.status, ms=ms, tls_ok=1 if https else None,
               tls_error=None)  # fmt: skip
    note = None
    if 300 <= ans.status < 400:
        note = f"HTTP {ans.status}: redirect not followed"
    elif not alive:
        note = f"HTTP {ans.status}"
    note = _with_note(session, note)
    return _result(q, started, "ok", rows=[row], **({"message": note} if note else {}))


def _with_note(session: HttpSession, message: str | None) -> str | None:
    """A query message with [infra-S7] `credential not sent: vhost set` when the session holds
    a credential that would authenticate (its secret is never read here, nor shown)."""
    if not session.authenticated:
        return message
    return f"{message}; {CREDENTIAL_NOT_SENT}" if message else CREDENTIAL_NOT_SENT


# ------------------------------------------------------------------ [infra-S7] NL-V 5 at save
VHOST_CREDENTIAL_MESSAGE = (
    "a check with vhost never sends a credential: remove the user name / password / token of "
    "this device's http_api credential (its CA and pin may stay)"
)


def snapshot_has_vhost(snapshot: Mapping[str, Any]) -> bool:
    """Whether any query (or variant) of a binding snapshot is an `http_get` with a `vhost`."""
    for q in snapshot.get("queries") or []:
        for part in q.get("variants") or [q]:
            if part.get("kind") == "http_get" and (part.get("fields") or {}).get("vhost"):
                return True
    return False


def secret_conflicts_with_vhost(plain: Mapping[str, Any] | None) -> bool:
    """An `http_api` credential that would authenticate (basic / bearer, or a stored user name /
    password / token): not allowed beside a vhost check (NL-V 5). Trust only (`ca_pem`, pin,
    `verify_tls`) is allowed."""
    p = dict(plain or {})
    return p.get("auth", "none") != "none" or any(
        p.get(k) for k in ("username", "password", "token")
    )


async def check_vhost_credential(session: Any, device: Any, snapshot: Mapping[str, Any]) -> None:
    """[infra-S7] NL-V 5: binding (or changing the params of) a template whose snapshot has a
    vhost check on a device whose effective `http_api` credential (profile or stored) would
    authenticate → `422` at `["body", "template_id"]`; never silently dropped. Reads the
    credential only when the snapshot has a vhost check."""
    if not snapshot_has_vhost(snapshot):
        return
    from netmon.api.errors import validation_error
    from netmon.infra import credentials as cr

    res = await cr.resolve_device(session, device, cr.HTTP_API)
    if res.handle is None:
        return
    plain = await cr.open_handle(session, res.handle)
    if plain is None or secret_conflicts_with_vhost(plain):
        # an unreadable stored secret is refused too: it cannot be shown to hold no credential
        raise validation_error(["body", "template_id"], VHOST_CREDENTIAL_MESSAGE)


async def vhost_credential_conflict(session: Any) -> str | None:
    """[infra-S7] NL-V 5, the credential side: after a change to an `http_api` credential (a
    device's / group's own data, a profile, a profile choice) is flushed — the name of the first
    device that has a binding with a vhost check and whose effective `http_api` credential would
    now authenticate; None when there is none. Reads the vhost bindings (few: farms) and
    resolves only their devices."""
    from sqlalchemy import text as sql_text

    from netmon.infra import credentials as cr
    from netmon.models import Device

    rows = (
        await session.execute(
            sql_text(
                "SELECT b.resolved, b.device_id FROM template_bindings b "
                "WHERE CAST(b.resolved -> 'queries' AS text) LIKE '%\"vhost\"%' ORDER BY b.id"
            )
        )
    ).all()
    seen: set[int] = set()
    for r in rows:
        did = int(r.device_id)
        if did in seen or not snapshot_has_vhost(r.resolved or {}):
            continue
        seen.add(did)
        device = await session.get(Device, did)
        if device is None:
            continue
        res = await cr.resolve_device(session, device, cr.HTTP_API)
        if res.handle is None:
            continue
        plain = await cr.open_handle(session, res.handle)
        if plain is None or secret_conflicts_with_vhost(plain):
            return str(device.name)
    return None


def vhost_save_message(device_name: str) -> str:
    return (
        f"device {device_name} has a check with vhost, which never sends a credential: this "
        "http_api credential would authenticate (remove its user name / password / token; its "
        "CA and pin may stay)"
    )
