"""[infra-F0] F0-02: kind registry, collector interface, `http_get` and `synthetic` executors,
deny-lists.

`http_get` runs against a local HTTP server built on asyncio streams (aiohttp, named in the work
breakdown, is not a dependency of the project and cannot be installed here)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from netmon.infra import denylist, kinds
from netmon.infra.collector.interface import (
    CollectError,
    CollectJob,
    CollectResult,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.kinds import http_get, synthetic
from netmon.infra.kinds.base import KindFieldError, KindSpec
from netmon.util import egress

# ------------------------------------------------------------------ local HTTP server
DOC = {
    "version": "1.2.3",
    "uptime": 3600,
    "ok": True,
    "none": None,
    "items": [
        {"name": "a", "v": 1, "state": "up"},
        {"name": "b", "v": 2.5, "nested": {"x": 1}, "state": "down"},
        {"name": "c/d", "v": None},
    ],
    "long": "x" * 5000,
    "a/b": {"m~n": 7},
}


class _Server:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.port = 0
        self._srv: asyncio.Server | None = None

    async def start(self) -> None:
        self._srv = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._srv.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._srv is not None
        self._srv.close()
        await self._srv.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        self.requests.append({"method": method, "target": target, "headers": headers})
        status, extra, body = await self._route(target, headers)
        reason = {200: "OK", 302: "Found", 401: "Unauthorized", 403: "Forbidden"}.get(status, "X")
        out = [f"HTTP/1.1 {status} {reason}", f"Content-Length: {len(body)}", "Connection: close"]
        out += [f"{k}: {v}" for k, v in extra.items()]
        writer.write(("\r\n".join(out) + "\r\n\r\n").encode() + body)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _route(self, target: str, headers: dict[str, str]) -> tuple[int, dict, bytes]:
        path = target.split("?", 1)[0]
        js = {"Content-Type": "application/json"}
        if path == "/json":
            return 200, js, json.dumps(DOC).encode()
        if path == "/list":
            return 200, js, json.dumps([{"k": i} for i in range(30)]).encode()
        if path == "/text":
            return 200, {"Content-Type": "text/plain"}, b"version=4.5.6\nstate=ok\n"
        if path == "/headers":
            return 200, js, json.dumps(headers).encode()
        if path == "/redirect":
            return 302, {"Location": "/json"}, b""
        if path in ("/401", "/403", "/404", "/500", "/204"):
            return int(path[1:]), {}, b""
        if path == "/big":
            return 200, js, b'"' + b"x" * 200_000 + b'"'
        if path == "/notjson":
            return 200, {"Content-Type": "text/html"}, b"<html>nope</html>"
        if path == "/slow":
            await asyncio.sleep(3)
            return 200, js, b"{}"
        if path.startswith("/p/"):
            return 200, js, json.dumps({"seg": path[3:]}).encode()
        return 404, {}, b""


@pytest.fixture
async def srv() -> AsyncIterator[_Server]:
    s = _Server()
    await s.start()
    yield s
    await s.stop()


DEVICE = DeviceRef(id=3, name="web-1", host="127.0.0.1", infra_kind="server")


def _q(srv: _Server | None = None, **fields: Any) -> ResolvedQuery:
    base: dict[str, Any] = {
        "scheme": "http",
        "port": srv.port if srv else None,
        "path": "/json",
        "extract": [{"field": "a", "regex": "(.*)"}],
    }
    base.update(fields)
    vf = http_get.validate_fields(base, "queries[0]")
    return ResolvedQuery(
        binding_id=7, query_id="q", kind="http_get", fields=vf.fields, timeout_s=2.0
    )


async def _run(q: ResolvedQuery, ctx: ExecCtx | None = None, secret: Any = None) -> QueryResult:
    session = http_get.HttpSession()
    await session.open(DEVICE, secret)
    try:
        return await http_get.execute(session, q, ctx or ExecCtx())
    finally:
        await session.close()


# ------------------------------------------------------------------ http_get: execution
async def test_http_get_json_pointer_single_row(srv: _Server) -> None:
    q = _q(
        srv,
        extract=[
            {"field": "version", "json_pointer": "/version"},
            {"field": "uptime", "json_pointer": "/uptime"},
            {"field": "ok", "json_pointer": "/ok"},
            {"field": "none", "json_pointer": "/none"},
            {"field": "missing", "json_pointer": "/nope/x"},
            {"field": "first", "json_pointer": "/items/0/name"},
            {"field": "obj", "json_pointer": "/items/1/nested"},
            {"field": "esc", "json_pointer": "/a~1b/m~0n"},
            {"field": "long", "json_pointer": "/long"},
            {"field": "ver_rx", "regex": '"version": "([0-9.]+)"'},
        ],
    )
    r = await _run(q)
    assert r.status == "ok" and r.truncated is False and r.message is None
    (row,) = r.rows
    assert row["version"] == "1.2.3" and row["uptime"] == 3600 and row["ok"] is True
    assert row["none"] is None and row["missing"] is None and row["first"] == "a"
    assert row["obj"] == '{"x":1}' and row["esc"] == 7
    assert row["long"] == "x" * 1024  # cells ≤ 1 KiB text
    assert row["ver_rx"] == "1.2.3"
    assert srv.requests[-1]["method"] == "GET" and srv.requests[-1]["target"] == "/json"


async def test_http_get_rows(srv: _Server) -> None:
    q = _q(
        srv,
        rows="/items",
        extract=[
            {"field": "name", "json_pointer": "/name"},
            {"field": "v", "json_pointer": "/v"},
            {"field": "state", "regex": '"state": "(\\w+)"'},
        ],
    )
    r = await _run(q)
    assert r.status == "ok"
    assert r.rows == [
        {"name": "a", "v": 1, "state": "up"},
        {"name": "b", "v": 2.5, "state": "down"},
        {"name": "c/d", "v": None, "state": None},
    ]


async def test_http_get_rows_cap(srv: _Server) -> None:
    q = _q(srv, path="/list", rows="", extract=[{"field": "k", "json_pointer": "/k"}])
    r = await _run(q, ExecCtx(query_max_rows=10))
    assert r.status == "ok" and r.truncated is True and len(r.rows) == 10
    assert r.rows[-1] == {"k": 9}


async def test_http_get_rows_pointer_not_a_list(srv: _Server) -> None:
    q = _q(srv, rows="/version", extract=[{"field": "k", "json_pointer": ""}])
    r = await _run(q)
    assert r.status == "error" and r.message == "rows pointer does not point to a list"


async def test_http_get_regex_on_text(srv: _Server) -> None:
    q = _q(
        srv,
        path="/text",
        extract=[
            {"field": "version", "regex": "version=(\\S+)"},
            {"field": "whole", "regex": "state=\\w+"},
            {"field": "none", "regex": "nomatch=(\\d+)"},
        ],
    )
    r = await _run(q)
    assert r.rows == [{"version": "4.5.6", "whole": "state=ok", "none": None}]


async def test_http_get_not_json(srv: _Server) -> None:
    r = await _run(_q(srv, path="/notjson", extract=[{"field": "a", "json_pointer": "/a"}]))
    assert r.status == "error" and r.message == "response is not JSON"
    # regex-only extraction does not need JSON
    r = await _run(_q(srv, path="/notjson", extract=[{"field": "a", "regex": "<(\\w+)>"}]))
    assert r.status == "ok" and r.rows == [{"a": "html"}]


@pytest.mark.parametrize(
    ("path", "expect", "status", "message"),
    [
        ("/401", None, "denied", "HTTP 401"),
        ("/403", None, "denied", "HTTP 403"),
        ("/404", None, "not_present", "HTTP 404"),
        ("/500", None, "error", "unexpected HTTP status 500"),
        ("/redirect", None, "error", "HTTP 302: redirect not followed"),
        ("/204", [204], "ok", None),
        ("/404", [200, 404], "ok", None),
    ],
)
async def test_http_get_status_expectations(
    srv: _Server, path: str, expect: list[int] | None, status: str, message: str | None
) -> None:
    fields: dict[str, Any] = {"path": path, "extract": [{"field": "a", "regex": "(.*)"}]}
    if expect is not None:
        fields["expect_status"] = expect
    r = await _run(_q(srv, **fields))
    assert (r.status, r.message) == (status, message)


async def test_http_get_401_with_and_without_credentials(srv: _Server) -> None:
    """Without credentials a 401 is only the query status `denied` (never back-off); with
    credentials it is an authentication failure the runtime reports (`auth_failed`)."""
    q = _q(srv, path="/401")
    s = http_get.HttpSession()
    await s.open(DEVICE, None)
    try:
        r = await http_get.execute(s, q, ExecCtx())
        assert (r.status, r.message, s.authenticated, s.auth_failed) == (
            "denied",
            "HTTP 401",
            False,
            False,
        )
    finally:
        await s.close()
    await s.open(DEVICE, {"username": "mon", "password": "x"})
    try:
        r = await http_get.execute(s, q, ExecCtx())
        assert (r.status, r.message) == ("denied", "HTTP 401: authentication failed")
        assert s.authenticated and s.auth_failed
        r = await http_get.execute(s, _q(srv, path="/403"), ExecCtx())
        assert r.status == "denied" and r.message == "HTTP 403"
    finally:
        await s.close()


async def test_http_get_never_follows_redirects(srv: _Server) -> None:
    await _run(_q(srv, path="/redirect", extract=[{"field": "a", "regex": "(.*)"}]))
    assert [x["target"] for x in srv.requests] == ["/redirect"]


async def test_http_get_response_size_cap(srv: _Server) -> None:
    q = _q(srv, path="/big", extract=[{"field": "a", "json_pointer": ""}])
    r = await _run(q, ExecCtx(response_max_bytes=65_536))
    assert r.status == "error" and r.message == "response larger than 65536 bytes"
    r = await _run(q, ExecCtx(response_max_bytes=1_000_000))
    assert r.status == "ok" and len(r.rows[0]["a"]) == 1024


async def test_http_get_timeout(srv: _Server) -> None:
    q = dataclasses.replace(
        _q(srv, path="/slow", extract=[{"field": "a", "regex": "(.*)"}]), timeout_s=0.3
    )
    r = await _run(q)
    assert r.status == "timeout" and r.message == "timed out after 0.3 s"


async def test_http_get_egress_guard_refuses_loopback(srv: _Server) -> None:
    egress.override_loopback(False)
    try:
        r = await _run(_q(srv, extract=[{"field": "a", "json_pointer": "/version"}]))
    finally:
        egress.override_loopback(True)
    assert r.status == "error" and "Blocked target" in (r.message or "")
    assert srv.requests == []


async def test_http_get_always_the_device_host(srv: _Server) -> None:
    """The template has no host field; the URL host is the bound device's."""
    with pytest.raises(KindFieldError):
        http_get.validate_fields({"path": "/x", "extract": [], "host": "evil"}, "q")
    r = await _run(_q(srv, extract=[{"field": "a", "json_pointer": "/version"}]))
    assert r.status == "ok"
    assert srv.requests[-1]["headers"]["host"] == f"127.0.0.1:{srv.port}"


async def test_http_get_headers_and_credentials(srv: _Server) -> None:
    q = _q(
        srv,
        path="/headers",
        headers={"Accept": "application/json", "X-Requested-With": "nm"},
        extract=[
            {"field": "accept", "json_pointer": "/accept"},
            {"field": "xrw", "json_pointer": "/x-requested-with"},
            {"field": "auth", "json_pointer": "/authorization"},
            {"field": "ua", "json_pointer": "/user-agent"},
        ],
    )
    r = await _run(q, secret={"username": "mon", "password": "pw"})
    row = r.rows[0]
    assert row["accept"] == "application/json" and row["xrw"] == "nm"
    assert str(row["auth"]).startswith("Basic ") and str(row["ua"]).startswith("NetworkMonitor/")
    r = await _run(q, secret={"token": "abc"})
    assert r.rows[0]["auth"] == "Bearer abc"
    r = await _run(q)
    assert r.rows[0]["auth"] is None
    # a denied header smuggled into the resolved fields is still not sent (defence in depth)
    bad = dataclasses.replace(q, fields={**q.fields, "headers": {"Cookie": "x=1"}})
    r = await _run(bad)
    assert "cookie" not in srv.requests[-1]["headers"]


async def test_http_get_param_path(srv: _Server) -> None:
    path = http_get.substitute_path("/p/{param: name}", {"name": "a b/../c"})
    assert path == "/p/a%20b%2F..%2Fc"
    r = await _run(_q(srv, path=path, extract=[{"field": "seg", "json_pointer": "/seg"}]))
    assert r.rows == [{"seg": "a%20b%2F..%2Fc"}]
    with pytest.raises(KindFieldError):
        http_get.substitute_path("/p/{param: x}", {})
    with pytest.raises(KindFieldError):
        http_get.substitute_path("/p/{param: x}", {"x": ".."})
    unresolved = ResolvedQuery(7, "q", "http_get", {**_q(srv).fields, "path": "/p/{param: x}"})
    r = await _run(unresolved)
    assert r.status == "error" and r.message == "unresolved or invalid path"


async def test_http_get_session_not_open() -> None:
    r = await http_get.execute(http_get.HttpSession(), _q(), ExecCtx())
    assert r.status == "error" and r.message == "session not open"


def test_resolve_pointer() -> None:
    doc = {"a": [10, 20], "": 1}
    assert http_get.resolve_pointer(doc, "/a/1") == 20
    assert http_get.resolve_pointer(doc, "/") == 1
    for bad in ("/a/2", "/a/01", "/a/x", "/b", "/a/0/z"):
        assert http_get.resolve_pointer(doc, bad) is http_get._MISSING


# ------------------------------------------------------------------ http_get: field schema
def _ferr(fields: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(KindFieldError) as e:
        http_get.validate_fields(fields, "queries[2]")
    return e.value.path, e.value.message


def _f(**kw: Any) -> dict[str, Any]:
    return {"path": "/api", "extract": [{"field": "a", "json_pointer": "/a"}], **kw}


def test_http_get_defaults() -> None:
    vf = http_get.validate_fields(_f(path="/x/{param: site}/{ param:id }"), "q")
    assert vf.fields == {
        "scheme": "https",
        "port": None,
        "path": "/x/{param: site}/{ param:id }",
        "headers": {},
        "extract": [{"field": "a", "json_pointer": "/a"}],
        "rows": None,
        "expect_status": [200],
    }
    assert vf.row_fields == ("a",) and vf.params_used == ("site", "id")


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [
        ({"extract": [{"field": "a", "regex": "x"}]}, "queries[2]", "missing key: path"),
        ({"path": "/x"}, "queries[2]", "missing key: extract"),
        (_f(method="POST"), "queries[2]", "unknown key: method"),
        (_f(scheme="ftp"), "queries[2].scheme", "invalid value: must be https or http"),
        (_f(port=0), "queries[2].port", "invalid value: must be 1-65535"),
        (_f(port="80"), "queries[2].port", "invalid value: must be an integer"),
        (_f(path="api"), "queries[2].path", "invalid value: the path must start with a single /"),
        (
            _f(path="//evil/x"),
            "queries[2].path",
            "invalid value: the path must start with a single /",
        ),
        (_f(path="/" + "a" * 512), "queries[2].path", "invalid value: must be 1-512 characters"),
        (
            _f(path="/a b"),
            "queries[2].path",
            "invalid value: the path contains characters not allowed in a URL",
        ),
        (
            _f(path="/a#b"),
            "queries[2].path",
            "invalid value: the path contains characters not allowed in a URL",
        ),
        (
            _f(path="/a\\b"),
            "queries[2].path",
            "invalid value: the path contains characters not allowed in a URL",
        ),
        (
            _f(path="/a%zz"),
            "queries[2].path",
            "invalid value: the path contains characters not allowed in a URL",
        ),
        (
            _f(path="/a/{x}"),
            "queries[2].path",
            "invalid value: a path segment may only be {param: key}",
        ),
        (
            _f(path="/a/{param: Bad}"),
            "queries[2].path",
            "invalid value: invalid parameter name: Bad",
        ),
        (
            _f(headers={"Authorization": "Basic x"}),
            "queries[2].headers.Authorization",
            "header Authorization is not allowed (credentials come from the profile)",
        ),
        (
            _f(headers={"cookie": "a"}),
            "queries[2].headers.cookie",
            "header cookie is not allowed (credentials come from the profile)",
        ),
        (
            _f(headers={"X-Api-Key": "a"}),
            "queries[2].headers.X-Api-Key",
            "header X-Api-Key is not allowed (credentials come from the profile)",
        ),
        (
            _f(headers={"X-Auth-Token": "a"}),
            "queries[2].headers.X-Auth-Token",
            "header X-Auth-Token is not allowed (credentials come from the profile)",
        ),
        (
            _f(headers={"Host": "evil"}),
            "queries[2].headers.Host",
            "header Host is not allowed (credentials come from the profile)",
        ),
        (
            _f(headers={"Accept": "a\r\nX: y"}),
            "queries[2].headers.Accept",
            "invalid value: control characters are not allowed",
        ),
        (
            _f(headers={f"Accept{i}": "a" for i in range(11)}),
            "queries[2].headers",
            "invalid value: at most 10 headers",
        ),
        (_f(headers="Accept: x"), "queries[2].headers", "invalid value: must be a mapping"),
        (_f(extract=[]), "queries[2].extract", "invalid value: must be a list of 1-32 items"),
        (
            _f(extract=[{"field": f"f{i}", "regex": "x"} for i in range(33)]),
            "queries[2].extract",
            "invalid value: must be a list of 1-32 items",
        ),
        (_f(extract=[{"json_pointer": "/a"}]), "queries[2].extract[0]", "missing key: field"),
        (
            _f(extract=[{"field": "A", "regex": "x"}]),
            "queries[2].extract[0].field",
            "invalid value: field must match ^[a-z][a-z0-9_]{0,31}$",
        ),
        (
            _f(extract=[{"field": "a", "regex": "x"}, {"field": "a", "regex": "y"}]),
            "queries[2].extract[1].field",
            "duplicate field: a",
        ),
        (
            _f(extract=[{"field": "a"}]),
            "queries[2].extract[0]",
            "invalid value: exactly one of json_pointer, regex, contains and header",
        ),
        (
            _f(extract=[{"field": "a", "regex": "x", "json_pointer": "/a"}]),
            "queries[2].extract[0]",
            "invalid value: exactly one of json_pointer, regex, contains and header",
        ),
        (
            _f(extract=[{"field": "a", "json_pointer": "a"}]),
            "queries[2].extract[0].json_pointer",
            "invalid value: a JSON pointer starts with /",
        ),
        (
            _f(extract=[{"field": "a", "json_pointer": "/a~2"}]),
            "queries[2].extract[0].json_pointer",
            "invalid value: ~ must be followed by 0 or 1",
        ),
        (_f(extract=[{"field": "a", "regex": "(a)\\1"}]), "queries[2].extract[0].regex", None),
        (
            _f(extract=[{"field": "a", "regex": "a" * 201}]),
            "queries[2].extract[0].regex",
            "invalid value: must be 1-200 characters",
        ),
        (
            _f(extract=[{"field": "a", "regex": "x", "colour": 1}]),
            "queries[2].extract[0]",
            "unknown key: colour",
        ),
        (_f(rows="items"), "queries[2].rows", "invalid value: a JSON pointer starts with /"),
        (
            _f(expect_status=[]),
            "queries[2].expect_status",
            "invalid value: must be a list of 1-20 items",
        ),
        (_f(expect_status=[99]), "queries[2].expect_status[0]", "invalid value: must be 100-599"),
        (
            _f(expect_status=[True]),
            "queries[2].expect_status[0]",
            "invalid value: must be an integer",
        ),
        ("not a map", "queries[2]", "invalid value: must be a mapping"),
    ],
)
def test_http_get_field_errors(fields: Any, path: str, message: str | None) -> None:
    got_path, got_message = _ferr(fields)
    assert got_path == path
    if message is None:  # RE2 refusal text comes from the library
        assert got_message.startswith("invalid regex: ")
    else:
        assert got_message == message


# ------------------------------------------------------------------ synthetic
def _sq(**fields: Any) -> ResolvedQuery:
    vf = synthetic.validate_fields(fields, "q")
    return ResolvedQuery(binding_id=1, query_id="s", kind="synthetic", fields=vf.fields)


async def _srun(q: ResolvedQuery, device: DeviceRef = DEVICE, **ctx: Any) -> QueryResult:
    s = synthetic.SyntheticSession()
    await s.open(device, None)
    try:
        return await synthetic.execute(s, q, ExecCtx(load_harness=True, **ctx))
    finally:
        await s.close()


async def test_synthetic_deterministic() -> None:
    q = _sq(rows=50, fields=5, churn=0.3)
    a, b = await _srun(q), await _srun(q)
    assert a.status == "ok" and a.rows == b.rows and len(a.rows) == 50
    assert list(a.rows[0]) == ["key", "label", "f1", "f2", "f3"]
    other = await _srun(q, DeviceRef(id=4, name="x", host="h"))
    assert other.rows != a.rows
    nxt = await _srun(dataclasses.replace(q, cursor=a.cursor))
    assert a.cursor == {"cycle": 1} and nxt.cursor == {"cycle": 2}
    assert nxt.rows != a.rows  # churn and values move with the cycle
    stable = _sq(rows=20, churn=0.0)
    keys0 = [r["key"] for r in (await _srun(stable)).rows]
    keys1 = [r["key"] for r in (await _srun(dataclasses.replace(stable, cursor={"cycle": 5}))).rows]
    assert keys0 == keys1 == [f"i{i}" for i in range(20)]


async def test_synthetic_failure_latency_cap_and_harness_gate() -> None:
    assert (await _srun(_sq(fail_rate=1.0))).status == "error"
    assert (await _srun(_sq(fail_rate=0.0))).status == "ok"
    r = await _srun(_sq(rows=100), query_max_rows=10)
    assert r.truncated is True and len(r.rows) == 10
    slow = dataclasses.replace(_sq(latency_ms=50), timeout_s=0.01)
    assert (await _srun(slow)).status == "timeout"
    assert (await _srun(_sq(latency_ms=20))).status == "ok"
    s = synthetic.SyntheticSession()
    await s.open(DEVICE, None)
    r = await synthetic.execute(s, _sq(), ExecCtx(load_harness=False))
    assert r.status == "error" and r.message == synthetic.HARNESS_MESSAGE


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [
        ({"rows": 0}, "q.rows", "invalid value: must be 1-5000"),
        ({"rows": 5001}, "q.rows", "invalid value: must be 1-5000"),
        ({"fields": 17}, "q.fields", "invalid value: must be 1-16"),
        ({"latency_ms": 60_001}, "q.latency_ms", "invalid value: must be 0-60000"),
        ({"fail_rate": 1.5}, "q.fail_rate", "invalid value: must be 0-1"),
        ({"churn": "x"}, "q.churn", "invalid value: must be a number"),
        ({"other": 1}, "q", "unknown key: other"),
    ],
)
def test_synthetic_field_errors(fields: dict[str, Any], path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        synthetic.validate_fields(fields, "q")
    assert (e.value.path, e.value.message) == (path, message)


# ------------------------------------------------------------------ registry
def test_registry_entries() -> None:
    h = kinds.REGISTRY["http_get"]
    assert (h.source, h.safety_class, h.user_authorable) == ("http", "R1", "yes")
    assert h.deny_checks == (denylist.HTTP_HEADERS,)
    s = kinds.REGISTRY["synthetic"]
    assert s.harness_only and s.safety_class == "R1"
    # [infra-S1] vsphere, [infra-S2] storage_api (rest_get), [infra-S3] winrm (six kinds)
    # [infra-S5] db (sql_query), [infra-S6] ldap (ldap_read), psrp (mgmt_cmdlet)
    # [1.11 stage E] ssh (ssh_read), redfish (redfish_get), ipmi (ipmi_read)
    assert set(kinds.SOURCES) == {
        "http", "synthetic", "vsphere", "storage_api", "winrm", "db", "ldap", "psrp",
        "ssh", "redfish", "ipmi",
    }  # fmt: skip
    for spec in kinds.REGISTRY.values():
        assert spec.safety_class in ("R1", "R2", "X")
        assert spec.user_authorable in ("yes", "switch", "reference_only")
        assert set(spec.deny_checks) <= set(denylist.FAMILIES)


async def _never(*_a: Any) -> QueryResult:  # pragma: no cover
    raise AssertionError


def _spec(kind: str, cls: str, auth: str) -> KindSpec:
    return KindSpec(
        kind=kind,
        source="x",
        safety_class=cls,  # type: ignore[arg-type]
        user_authorable=auth,  # type: ignore[arg-type]
        field_schema=lambda f, p: kinds.ValidatedFields(dict(f)),
        deny_checks=(),
        executor=_never,
        session_factory=object,
    )


FAKE = {
    "http_get": kinds.REGISTRY["http_get"],
    "synthetic": kinds.REGISTRY["synthetic"],
    "sql_query": _spec("sql_query", "R2", "switch"),
    "mgmt_cmdlet": _spec("mgmt_cmdlet", "R2", "reference_only"),
    "ssh_command": _spec("ssh_command", "X", "reference_only"),
    "wmi_method_read": _spec("wmi_method_read", "R1", "reference_only"),
}


@pytest.mark.parametrize(
    ("kind", "source", "sql", "fields", "expected"),
    [
        ("nope", "shipped", False, None, "unknown query kind: nope"),
        (5, "user", False, None, "unknown query kind: 5"),
        ("http_get", "shipped", False, None, None),
        ("http_get", "user", False, None, None),
        ("http_get", "community", False, None, None),
        ("sql_query", "shipped", False, None, None),
        (
            "sql_query",
            "user",
            False,
            None,
            "user SQL is turned off (setting infra_user_sql_allowed)",
        ),
        (
            "sql_query",
            "community",
            False,
            None,
            "user SQL is turned off (setting infra_user_sql_allowed)",
        ),
        ("sql_query", "user", True, None, None),
        ("mgmt_cmdlet", "shipped", False, {"ref": "x"}, None),
        (
            "mgmt_cmdlet",
            "user",
            True,
            {"ref": "x"},
            "kind mgmt_cmdlet is not allowed in user templates (safety class R2)",
        ),
        ("ssh_command", "shipped", False, {"script": "rm -rf /"}, None),
        ("ssh_command", "user", False, {"ref": "linux.df"}, None),
        ("ssh_command", "user", False, {"ref": "linux.df", "args": {"mount": "/"}}, None),
        (
            "ssh_command",
            "user",
            False,
            {"ref": "linux.df", "command": "df -h"},
            "kind ssh_command can only be referenced by id (safety class X)",
        ),
        (
            "ssh_command",
            "user",
            False,
            None,
            "kind ssh_command can only be referenced by id (safety class X)",
        ),
        ("wmi_method_read", "user", False, {"ref": "reg.enum"}, None),
        (
            "wmi_method_read",
            "user",
            False,
            {"class": "x"},
            "kind wmi_method_read can only be referenced by id (safety class R1)",
        ),
    ],
)
def test_kind_refusal(kind: Any, source: str, sql: bool, fields: Any, expected: str | None) -> None:
    got = kinds.kind_refusal(
        kind, source, user_sql_allowed=sql, fields=fields, registry=FAKE, load_harness=False
    )
    assert got == expected


def test_kind_refusal_synthetic_needs_the_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NETMON_LOAD_HARNESS", raising=False)
    msg = "kind synthetic is only available to the load harness"
    assert kinds.kind_refusal("synthetic", "shipped") == msg
    assert kinds.kind_refusal("synthetic", "user") == msg
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    assert kinds.kind_refusal("synthetic", "shipped") is None
    assert kinds.kind_refusal("synthetic", "user") is None
    with pytest.raises(ValueError):
        kinds.kind_refusal("http_get", "elsewhere")


def test_validate_query_fields_strips_common_keys() -> None:
    q = {
        "id": "status",
        "kind": "http_get",
        "interval_s": 60,
        "timeout_s": 10,
        "path": "/status",
        "extract": [{"field": "v", "json_pointer": "/v"}],
    }
    vf = kinds.validate_query_fields("http_get", q, "queries[0]")
    assert vf.fields["path"] == "/status" and "interval_s" not in vf.fields
    with pytest.raises(KindFieldError) as e:
        kinds.validate_query_fields("nope", q, "queries[0]")
    assert (e.value.path, e.value.message) == ("queries[0].kind", "unknown query kind: nope")


# ------------------------------------------------------------------ deny-lists
@pytest.mark.parametrize(
    ("name", "denied"),
    [
        ("CommandLine", True),
        ("commandline", True),
        ("AdminPassword", True),
        ("ClientSecret", True),
        ("ProductKey", True),
        ("keyLength", False),
        ("KeyboardType", False),
        ("KeyName", False),
        ("Keys", True),
        ("Name", False),
        ("ExecutablePath", False),
        ("ProcessId", False),
    ],
)
def test_wmi_denylist(name: str, denied: bool) -> None:
    assert denylist.wmi_property_denied(name) is denied
    if denied:
        assert denylist.wmi_message(name) == f"property {name} is on the deny-list"


@pytest.mark.parametrize("name", denylist.LDAP_DENIED_ATTRIBUTES)
def test_ldap_denylist(name: str) -> None:
    assert denylist.ldap_attribute_denied(name)
    assert denylist.ldap_attribute_denied(name.upper())
    assert denylist.ldap_attribute_denied(f"{name};binary")
    assert denylist.ldap_message(name) == f"attribute {name} is on the deny-list"


def test_ldap_allowed() -> None:
    for name in ("cn", "sAMAccountName", "pwdLastSet", "memberOf", "lastLogonTimestamp"):
        assert not denylist.ldap_attribute_denied(name)


@pytest.mark.parametrize(
    ("name", "denied"),
    [
        ("Accept", False),
        ("accept-language", False),
        ("User-Agent", False),
        ("X-Requested-With", False),
        ("Authorization", True),
        ("Proxy-Authorization", True),
        ("Cookie", True),
        ("X-API-Key", True),
        ("X-Auth-Token", True),
        ("Host", True),
        ("X-Forwarded-For", True),
    ],
)
def test_http_header_denylist(name: str, denied: bool) -> None:
    assert denylist.http_header_denied(name) is denied


@pytest.mark.parametrize(
    ("value", "cut"),
    [
        ('"C:\\Program Files\\App\\svc.exe" -k secret', "C:\\Program Files\\App\\svc.exe"),
        ("C:\\Windows\\system32\\svchost.exe -k netsvcs", "C:\\Windows\\system32\\svchost.exe"),
        ("C:\\x\\run.CMD /pw:x", "C:\\x\\run.CMD"),
        ("/usr/bin/daemon --password=x", "/usr/bin/daemon --password=x".split(" -", 1)[0]),
        ("C:\\x\\plain.exe", "C:\\x\\plain.exe"),
        ('"unterminated', "unterminated"),
    ],
)
def test_cut_arguments(value: str, cut: str) -> None:
    assert denylist.cut_arguments(value) == cut


def test_filter_row_runtime() -> None:
    row = {
        "Name": "svc",
        "CommandLine": "svc.exe --pw x",
        "AdminPassword": "x",
        "KeyLength": 2048,
        "ExecutablePath": '"C:\\a b\\svc.exe" -token y',
        "unicodePwd": "z",
    }
    assert denylist.filter_row(row, [denylist.WMI]) == {
        "Name": "svc",
        "KeyLength": 2048,
        "ExecutablePath": "C:\\a b\\svc.exe",
        "unicodePwd": "z",
    }
    assert denylist.filter_row(row, [denylist.LDAP]) == {
        k: v for k, v in row.items() if k != "unicodePwd"
    }
    assert denylist.filter_row(row, []) == row


# ------------------------------------------------------------------ interface round-trip
def _job() -> CollectJob:
    return CollectJob(
        job_id=CollectJob.new_id(),
        source="http",
        device=DEVICE,
        binding_ids=[7, 8],
        queries=[
            ResolvedQuery(7, "status", "http_get", {"path": "/s", "extract": []}, 0, 10.0, None),
            ResolvedQuery(8, "log", "http_get", {"path": "/l"}, None, 30.0, {"since": "x"}),
        ],
        credential=CredentialHandle(kind="http_api", ref="profile:5", version=3),
        deadline_s=45.0,
        previous_facts={"version": "1.2.3"},
    )


def _result() -> CollectResult:
    return CollectResult(
        job_id="ab" * 16,
        source="http",
        device_id=3,
        started_at="2026-12-02T10:00:00Z",
        finished_at="2026-12-02T10:00:01Z",
        outcome="partial",
        error=CollectError(step="query", cls="error", message="HTTP 500"),
        auth_failed=False,
        results=[
            QueryResult("status", 7, "ok", [{"a": 1, "b": "x", "c": None, "d": True, "e": 1.5}]),
            QueryResult("log", 8, "denied", [], False, "HTTP 401", None, 12),
        ],
        facts={"version": "1.2.3"},
    )


@pytest.mark.parametrize("make", [_job, _result])
def test_interface_json_round_trip(make: Any) -> None:
    obj = make()
    text = json.dumps(dataclasses.asdict(obj))
    back = type(obj).from_dict(json.loads(text))
    assert back == obj
    assert to_dict(back) == dataclasses.asdict(obj)


def test_interface_round_trip_without_optionals() -> None:
    job = dataclasses.replace(_job(), credential=None, previous_facts=None, queries=[])
    assert CollectJob.from_dict(json.loads(json.dumps(to_dict(job)))) == job
    res = dataclasses.replace(_result(), error=None, facts=None, results=[])
    assert CollectResult.from_dict(json.loads(json.dumps(to_dict(res)))) == res


def test_interface_rejects_unknown_status() -> None:
    d = to_dict(_result())
    d["outcome"] = "weird"
    with pytest.raises(ValueError):
        CollectResult.from_dict(d)
    d = to_dict(_result().results[0])
    d["status"] = "fine"
    with pytest.raises(ValueError):
        QueryResult.from_dict(d)


def test_job_carries_no_secret() -> None:
    text = json.dumps(to_dict(_job()))
    assert "password" not in text.lower() and "secret" not in text.lower()
    assert len(CollectJob.new_id()) == 32
