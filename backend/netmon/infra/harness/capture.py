"""[infra-S2] S2-Q4 — `netmon infra-capture --binding <id> --out <file>`: a sanitised capture of a
binding's REST answers, written as ONTAP-mock fixtures (architecture § IT.7.10; plan S2-Q4).

The binding's `rest_get` queries run **once**, through the normal path: the binding's resolved
snapshot and variant choice, the device's credential (resolver handle, the secret opened only
inside the session, TLS verify / pin from the credential), the kind registry's executor and
session (`preview.Runner`). Every page the executor reads is recorded **after** the run-time
deny-list (`denylist.rest_strip`), then sanitised:

- **free text is safe by default:** a string is kept only under a known-safe key (enumerations,
  times, durations, the version text, codes, object names and paths); every other string (EMS
  messages, comments, descriptions, reasons, …) becomes `[text: <length class>]`.
  `--keep-free-text` keeps it (names / addresses replaced) and prints a warning;
- names of objects (cluster, nodes, SVMs, aggregates, volumes, LUNs, LIFs, …) → `node-1`,
  `vol-3`, … everywhere they appear, also inside paths; other names → `name-N` (port, disk
  and EMS event-type names are kept); host names (`a.b.c` tokens anywhere, `*host*` / `*fqdn*` /
  `*domain*` / `*address*` keys) → `host-N.example.invalid`;
- IPv4 / IPv6 addresses → RFC 5737 / RFC 3849 documentation addresses; MAC addresses →
  locally administered `02:00:00:00:…`;
- UUIDs → `00000000-0000-4000-8000-000000000001`, …;
- serial numbers, WWNs / IQNs → `SERIAL-0001`, …; e-mail addresses, host / domain names,
  `contact` / `location` texts → placeholders.

Placeholders are stable within one capture (the same original → the same placeholder). The file
holds no request header, no credential, no URL query string and no host; a `_comment` names the
release and the date. Refused: a binding whose template's feature is OFF, or that has no
`rest_get` or WinRM query. `tests/sim/ontap/server.py --capture FILE` serves a capture.

[infra-S3] S3-Q4 — **`winrm` bindings** (Windows): the binding's WinRM queries run once on the
device's `WinrmSession` (the kinds' executors, `prepare_job` first, the read-only WS-Man client
only); every enumerate / invoke answer is recorded after the client's parsing and written as
WS-Man simulator fixtures (`classes` per namespace, `registry` of the StdRegProv reads; served by
`tests/sim/winrm/server.py --capture FILE`), sanitised by `WinrmSanitizer`, safe by default:
computer names → `HOST-n` (DNS names → `host-n.example.invalid`), domains → `DOMAIN-n`, account
names → `user-n` (built-in accounts and groups kept), domain SIDs → `S-1-5-21-0-0-n-<rid>`,
GUIDs, IPs, MACs, serials, e-mails as above, volume labels / mount paths / renamed adapters →
placeholders; event messages, descriptions and registry strings → their length class unless
`--keep-free-text`. Software names (services, processes, event sources, adapter models) are
kept, with any of the names above replaced inside them.

[infra-S4] S4-Q4 — **failover-cluster bindings** (a template with `members`, bound on the
cluster's service device): captured **through the member nodes**, never the cluster's own host
(IT.9.1). The nodes come in collection order (`node_order`, then the other `member_of` devices);
a node that may not serve (blocked / unaccepted excess rights, runtime rule 3), whose credential
is paused or that does not answer is skipped and named. The ordinary queries run on the first
node that answers, the `each_node` queries on every node; each node's answers are kept apart
(`nodes[]`, the S3 fixture format) and sanitised by ONE `ClusterSanitizer`, so a name has the
same placeholder on every node: cluster and node names → `HOST-n`, roles → `role-n`, resources →
`resource-n`, networks → `network-n` (built-in names kept), CSV paths, labels and the witness
share → placeholders. The cluster's security descriptor: which property answers and its ACEs
(type, mask, SID with domain SIDs replaced) for IT.9.9-4; its bytes are dropped (the property is
kept, null). Served by `tests/sim/winrm/cluster/cluster_sim.py --capture FILE`.

[infra-S6] S6-Q4 — **Exchange organisation bindings** (`exchange_org`, source `ldap`): the
`ldap_read` rows through the organisation's LDAP session and, only while both toggles and the
organisation's opt-in are ON, the `mgmt_cmdlet` rows through the PSRP session on its member
servers (one pass, always closed). Rows are kept per query id as the kinds return them (the
deny-list and the CLIXML reduction already applied); queries are named by id and cmdlets by
allow-list ref. One `ExchangeSanitizer` for both parts: organisation → `org-n`, servers →
`HOST-n` / `host-n.example.invalid`, DAGs → `dag-n`, databases → `db-n`, sites → `site-n`,
users → `user-n`, certificate subjects → `CN=cert-n`, thumbprints, GUIDs, addresses, DNS names
and the domain DN → placeholders. Served by `tests/sim/ldap/fake_ad.py --capture FILE` (the
`directory`) and `tests/sim/psrp/stub.py --capture FILE` (the `cmdlets`). An `exchange_server`
binding is a `winrm` capture; its Exchange counter instances (database names) → `db-n`.

[infra-S7] S7-Q5 — **SharePoint** (NL-3). A `sharepoint_server` binding is a `winrm` capture whose
sanitiser also knows the farm's web applications (the IIS site instances `SharePoint - <host><port>`
→ `webapp-n.example.invalid`, their first label in pool names → `webapp-n`) and keeps the three
`registry.sharepoint_setup` values (`Version`, `ServerRole`, `ConfigDb` `Id`: its GUID replaced);
the `dsn` value is never read, so never captured. A `sharepoint_farm` binding (source `http`) runs
each `web_app` / `web_app_cert` query once on the farm device (its `http_api` credential's trust
only) and each `each_member` query once on every member device (no credential, as the runtime);
kept per request: query id, via (`farm` / the member), vhost, scheme, path, the HTTP status, the
**allow-listed** response headers (`denylist.http_response_header`; never `Set-Cookie`,
`WWW-Authenticate`, `Location`, …), the TLS fields (`tls_ok`, `tls_error`) and the certificate
fields of `tls_cert`; never a body, request header, credential or port. Server names → `HOST-n`
(`host-n.example.invalid`), the farm device → `farm-n`, web applications (host, item id, first
label, keyword) → `webapp-n`, the farm id and other GUIDs, addresses, other DNS names
(`name-n.example.invalid`), issuers (`issuer-n`) and fingerprints → placeholders, consistently in
one capture. The file is also a sites file of the HTTP mock (`farms`): `tests/sim/sharepoint_http.py
--sites FILE --farm farm-1`; its `params` replay the binding.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import re
import sys
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FORMAT = "netmon-capture/1"
WINRM_KINDS = (
    "wmi_class",
    "perf_counter",
    "event_log",
    "wmi_method_read",
    "service_state",
    "process",
)
KEYS = ("uuid", "name", "index")  # how records of the same path are merged


class CaptureError(Exception):
    """A refusal or a failure the CLI reports as `error: …`."""


# ------------------------------------------------------------------ refusal (pure)
def refusal(snapshot: Mapping[str, Any], features: Mapping[str, bool]) -> str | None:
    """Why this binding cannot be captured, or None."""
    meta = snapshot.get("template") or {}
    feature = (meta.get("requires") or {}).get("feature")
    if not feature:
        return f"template {meta.get('id')} declares no feature: nothing to capture"
    if not features.get(feature):
        return f"the feature {feature} is turned off"
    if source_of(snapshot) is None:
        return (
            f"template {meta.get('id')} has no rest_get or winrm query or sql_query statement "
            "or ldap_read / mgmt_cmdlet query and is not a sharepoint_farm"
        )
    return None


def source_of(snapshot: Mapping[str, Any]) -> str | None:
    """ "winrm" when the binding has a query of a WinRM kind, "db" for `sql_query` ([infra-S5]),
    "ldap" for `ldap_read` / `mgmt_cmdlet` ([infra-S6]), "sharepoint_http" for a `sharepoint_farm`
    ([infra-S7]), "rest" for `rest_get`, else None."""
    if (snapshot.get("template") or {}).get("id") == SP_FARM_TEMPLATE:
        return SP_HTTP_SOURCE
    kinds = set()
    for q in snapshot.get("queries") or []:
        for v in q.get("variants") or [q]:
            kinds.add(v.get("kind"))
    if kinds & set(WINRM_KINDS):
        return "winrm"
    if "sql_query" in kinds:
        return DB_SOURCE
    if kinds & set(LDAP_KINDS):  # [infra-S6] an Exchange organisation (LDAP, option-B cmdlets)
        return LDAP_SOURCE
    if "rest_get" in kinds:
        return "rest"
    return None


# ------------------------------------------------------------------ recording
@dataclass
class Page:
    path: str
    status: int
    body: bytes


@dataclass
class WsmanCall:
    """One WS-Man exchange as the kind saw it (after the client's parsing): an `enumerate`
    (namespace, WQL text, rows) or an `invoke` (namespace, class, method, arguments, output);
    `error` is the WsmanError status and `wmi_code` its WMI code when it failed."""

    op: str
    namespace: str
    query: str | None = None
    cls: str | None = None
    method: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    out: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    wmi_code: int | None = None


@dataclass
class Recorder:
    pages: list[Page] = field(default_factory=list)
    calls: list[WsmanCall] = field(default_factory=list)


class _RecordingResponse:
    def __init__(self, resp: Any, rec: Recorder, path: str) -> None:
        self._resp = resp
        self._rec = rec
        self._path = path

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resp, name)

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        body = bytearray()
        async for chunk in self._resp.aiter_bytes():
            body += chunk
            yield chunk
        self._rec.pages.append(Page(self._path, self._resp.status_code, bytes(body)))


class RecordingClient:
    """Wraps a session's httpx client: what the executor reads is kept (path + body only)."""

    def __init__(self, client: Any, rec: Recorder) -> None:
        self._client = client
        self._rec = rec

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    @contextlib.asynccontextmanager
    async def stream(self, method: str, url: Any, **kw: Any) -> AsyncIterator[Any]:
        async with self._client.stream(method, url, **kw) as resp:
            yield _RecordingResponse(resp, self._rec, urlsplit(str(url)).path)


class RecordingWsman:
    """Wraps a session's read-only `WsmanClient`: every enumerate / invoke the kinds make is
    kept with its parsed answer (no envelope, header or credential)."""

    def __init__(self, client: Any, rec: Recorder) -> None:
        self._client = client
        self._rec = rec

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def _call(self, call: WsmanCall, coro: Any) -> Any:
        from netmon.infra.winrm import wsman

        try:
            res = await coro
        except wsman.WsmanError as exc:
            call.error, call.wmi_code = exc.status, exc.wmi_code
            self._rec.calls.append(call)
            raise
        self._rec.calls.append(call)
        return res

    async def enumerate(self, namespace: str, query: str, limits: Any) -> Any:
        call = WsmanCall("enumerate", namespace, query=query)
        rows, truncated = await self._call(call, self._client.enumerate(namespace, query, limits))
        call.rows = [dict(r) for r in rows]
        return rows, truncated

    async def invoke(
        self, namespace: str, cls: str, method: str, args: Mapping[str, Any], limits: Any
    ) -> Any:
        call = WsmanCall("invoke", namespace, cls=cls, method=method, args=dict(args))
        out = await self._call(call, self._client.invoke(namespace, cls, method, args, limits))
        call.out = dict(out)
        return out


def record_winrm(sess: Any, rec: Recorder) -> Any:
    """Makes a `WinrmSession` hand out a recording client (`ensure(ctx)` is how every WinRM kind
    reaches its client); idempotent."""
    if getattr(sess, "_capture_recorder", None) is rec:
        return sess
    orig = sess.ensure

    async def ensure(ctx: Any) -> Any:
        return RecordingWsman(await orig(ctx), rec)

    sess.ensure = ensure
    sess._capture_recorder = rec
    return sess


def recording_runner(runner_cls: type) -> type:
    """A `preview.Runner` subclass whose sessions record what their client reads (the httpx
    pages of `rest_get`, the WS-Man answers of the WinRM kinds)."""

    class _Recording(runner_cls):  # type: ignore[misc, valid-type]
        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            self.recorder = Recorder()

        async def _session(self, source: str, spec: Any) -> Any:
            sess = await super()._session(source, spec)
            if source == "winrm":
                return record_winrm(sess, self.recorder)
            client = getattr(sess, "client", None)
            if client is not None and not isinstance(client, RecordingClient):
                sess.client = RecordingClient(client, self.recorder)
            return sess

    return _Recording


async def run_queries(queries: list[Any], runner: Any) -> list[dict[str, Any]]:
    """Runs each `ResolvedQuery` once (sequentially, as a preview); the per-query outcome."""
    out = []
    try:
        for rq in queries:
            res = await runner.run(rq, rq.timeout_s)
            out.append(
                {
                    "id": rq.query_id,
                    "path": str(rq.fields.get("path") or ""),
                    "status": res.status,
                    "rows": len(res.rows) if res.status == "ok" else 0,
                }
            )
    finally:
        await runner.close()
    return out


def endpoints_of(pages: list[Page]) -> dict[str, Any]:
    """{path: document}: a collection's pages merged into `{"records": [...]}` (records of the
    same object from several queries merged field by field), a single document as it is. Only
    2xx JSON answers; `_links` / `num_records` dropped (the mock writes its own)."""
    from netmon.infra import denylist

    strip = getattr(denylist, "rest_strip", None)
    if strip is None:
        raise CaptureError("the REST deny-list (S2-01) is not available in this build")
    out: dict[str, Any] = {}
    for p in pages:
        if not 200 <= p.status < 300:
            continue
        try:
            doc = strip(json.loads(p.body.decode("utf-8", errors="replace")))
        except ValueError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("records"), list):
            coll = out.setdefault(p.path, {"records": []})
            if "records" not in coll:  # a document seen first: keep the collection
                coll = out[p.path] = {"records": []}
            for r in doc["records"]:
                _merge_record(coll["records"], r)
        elif isinstance(doc, dict):
            doc = {k: v for k, v in doc.items() if k not in ("_links", "num_records")}
            prev = out.get(p.path)
            out[p.path] = _deep_merge(prev, doc) if isinstance(prev, dict) else doc
    for coll in out.values():
        for r in coll.get("records", []):
            r.pop("_links", None)
    return out


def _key_of(r: Mapping[str, Any]) -> tuple[str, Any] | None:
    for k in KEYS:
        if k in r and isinstance(r[k], str | int):
            return (k, r[k])
    return None


def _merge_record(records: list[dict[str, Any]], r: Any) -> None:
    if not isinstance(r, dict):
        return
    key = _key_of(r)
    if key is not None:
        for i, old in enumerate(records):
            if _key_of(old) == key:
                records[i] = _deep_merge(old, r)
                return
    records.append(r)


def _deep_merge(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _deep_merge(a.get(k), v) if k in a else v
        return out
    return b


# ------------------------------------------------------------------ sanitising (pure)
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
IPV6_RE = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z:])")
MAC_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# host names with at least one dot ending in a letter label (`filer01.corp.example`); `.invalid`
# (our own placeholders) is left alone
FQDN_RE = re.compile(
    r"(?<![\w.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{1,62}(?![\w-])"
)
SERIAL_KEYS = {"serial_number", "serial", "system_id", "system_serial_number", "wwn", "wwpn"}
SERIAL_KEYS |= {"wwnn", "iqn", "nqn", "naa", "partner_serial_number", "uid"}
HOST_KEY_RE = re.compile(r"(fqdn|hostname|host_name|dns|domain|address|server)", re.I)
# Safe by default: a string is kept (with names, addresses, UUIDs replaced) only under one of these
# keys — enumerations, times / durations, the version text, codes, object names and paths. Every
# other string is free text and becomes `[text: <length class>]` (unless --keep-free-text).
SAFE_KEYS = {
    "name", "path", "uuid", "state", "status", "type", "style", "subtype", "severity", "class",
    "disk_class", "container_type", "os_type", "model", "full", "time", "timestamp", "lag_time",
    "duration", "family", "netmask", "access", "application", "authentication_methods",
    "second_authentication_method", "scope", "raid_type", "over_temperature", "code",
    "logical_unit", "reasons", "policy", "speed", "protocol", "mode", "role",
}  # fmt: skip
# names that identify nothing (ports, interface groups, VLANs, disk positions, built-in domains)
SAFE_NAME_RE = re.compile(
    r"^(?:[ea]\d+[a-z](?:-\d+)?|\d+\.\d+\.\d+(?:\.[A-Z]?\d+)?|Default|Cluster|Data)$"
)
EMS_NAME_RE = re.compile(
    r"^[a-z0-9_]+(?:\.[A-Za-z0-9_]+)+$"
)  # an EMS event type, e.g. wafl.vol.full
PLACEHOLDER_RE = re.compile(r"^(?:cluster|node|svm|aggr|vol|lun|lif|qtree|igroup|name|obj)-\d+$")
REDACTED_RE = re.compile(r"^\[text: [^\]]+\]$")
# where a name is an object's name, and the placeholder's prefix
ENDPOINT_PREFIX = {
    "/api/cluster": "cluster",
    "/api/cluster/nodes": "node",
    "/api/storage/aggregates": "aggr",
    "/api/storage/volumes": "vol",
    "/api/storage/luns": "lun",
    "/api/svm/svms": "svm",
    "/api/network/ip/interfaces": "lif",
    "/api/storage/qtrees": "qtree",
    "/api/protocols/san/igroups": "igroup",
}
REF_PREFIX = {
    "cluster": "cluster",
    "node": "node",
    "home_node": "node",
    "partners": "node",
    "svm": "svm",
    "owner": "svm",
    "aggregates": "aggr",
    "aggregate": "aggr",
    "volume": "vol",
    "lun": "lun",
    "igroups": "igroup",
    "interfaces": "lif",
}
SVM_PATH_RE = re.compile(r"^([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+)$")
MIN_NAME = 3  # shorter names (e.g. `a`) are not replaced as substrings


@dataclass
class Sanitizer:
    names: dict[str, str] = field(default_factory=dict)
    uuids: dict[str, str] = field(default_factory=dict)
    v4: dict[str, str] = field(default_factory=dict)
    v6: dict[str, str] = field(default_factory=dict)
    macs: dict[str, str] = field(default_factory=dict)
    serials: dict[str, str] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    keep_text: bool = False  # --keep-free-text: free text kept, only names / addresses replaced
    _name_re: re.Pattern[str] | None = None

    def _next(self, prefix: str) -> int:
        self.counters[prefix] = self.counters.get(prefix, 0) + 1
        return self.counters[prefix]

    # ---- pass 1: the object names
    def collect(self, endpoints: Mapping[str, Any]) -> None:
        for path in sorted(endpoints):
            doc = endpoints[path]
            recs = doc["records"] if isinstance(doc, dict) and "records" in doc else [doc]
            prefix = ENDPOINT_PREFIX.get(path)
            for r in recs:
                if prefix and isinstance(r, dict) and isinstance(r.get("name"), str):
                    self._name(r["name"], prefix)
                self._refs(r, None)

    def _name(self, value: str, prefix: str) -> None:
        if PLACEHOLDER_RE.match(value):  # already a placeholder (a capture captured again)
            return
        if len(value) >= MIN_NAME and value not in self.names:
            self.names[value] = f"{prefix}-{self._next(prefix)}"

    def _refs(self, v: Any, parent: str | None) -> None:
        if isinstance(v, dict):
            if parent in REF_PREFIX and isinstance(v.get("name"), str):
                self._name(v["name"], REF_PREFIX[parent])
            p = v.get("path")
            m = SVM_PATH_RE.match(p) if isinstance(p, str) else None
            if m:  # SnapMirror endpoints "<svm>:<volume>"
                self._name(m.group(1), "svm")
                self._name(m.group(2), "vol")
            for k, x in v.items():
                self._refs(x, k)
        elif isinstance(v, list):
            for x in v:
                self._refs(x, parent)

    # ---- pass 2: rewrite every string
    def apply(self, endpoints: Mapping[str, Any]) -> dict[str, Any]:
        names = sorted(self.names, key=len, reverse=True)  # longest first: LUN paths before volumes
        self._name_re = (
            re.compile("|".join(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])" for n in names))
            if names
            else None
        )
        return {path: self._walk(doc, None, None) for path, doc in endpoints.items()}

    def _walk(self, v: Any, key: str | None, parent: str | None) -> Any:
        if isinstance(v, dict):
            return {k: self._walk(x, k, key) for k, x in v.items()}
        if isinstance(v, list):
            return [self._walk(x, key, parent) for x in v]
        if not isinstance(v, str) or not v:
            return v
        if key in SERIAL_KEYS:
            if v.startswith("SERIAL-"):
                return v
            return self._map(self.serials, v, lambda n: f"SERIAL-{n:04d}", "serial")
        if key and HOST_KEY_RE.search(key):
            return (
                self.text(v) if _is_addr(v.split("/")[0]) or MAC_RE.fullmatch(v) else self._host(v)
            )
        if key == "name":
            return self._object_name(v, parent)
        if key not in SAFE_KEYS:
            return self.text(v) if self.keep_text else _redacted(v)
        return self.text(v)

    def _object_name(self, v: str, parent: str | None) -> str:
        if v in self.names or PLACEHOLDER_RE.match(v):
            return self.names.get(v, v)
        if parent == "message":  # an EMS event type
            return v if EMS_NAME_RE.match(v) else _redacted(v)
        if SAFE_NAME_RE.match(v):
            return v
        return self._map(self.names, v, lambda n: f"name-{n}", "name")

    def _host(self, v: str) -> str:
        if v.endswith(".invalid"):
            return v
        return self._map(self.texts, v.lower(), lambda n: f"host-{n}.example.invalid", "host")

    def text(self, s: str) -> str:
        s = UUID_RE.sub(self._uuid, s)
        s = MAC_RE.sub(
            lambda m: self._map(
                self.macs,
                m.group(0).lower(),
                lambda n: f"02:00:00:00:{n // 256:02x}:{n % 256:02x}",
                "mac",
            ),
            s,
        )
        s = IPV4_RE.sub(self._v4, s)
        s = IPV6_RE.sub(self._v6, s)
        s = EMAIL_RE.sub("user@example.invalid", s)
        if self._name_re is not None:
            s = self._name_re.sub(lambda m: self.names[m.group(0)], s)
        return FQDN_RE.sub(lambda m: self._host(m.group(0)), s)

    def _map(self, table: dict[str, str], v: str, make: Callable[[int], str], prefix: str) -> str:
        if v not in table:
            table[v] = make(self._next(prefix))
        return table[v]

    def _uuid(self, m: re.Match[str]) -> str:
        u = m.group(0).lower()
        return (
            u
            if u.startswith("00000000-0000-4000-8000-")
            else self._map(self.uuids, u, _uuid, "uuid")
        )

    def _v4(self, m: re.Match[str]) -> str:
        try:
            ipaddress.IPv4Address(m.group(0))
        except ValueError:
            return m.group(0)
        return self._map(self.v4, m.group(0), _doc_v4, "v4")

    def _v6(self, m: re.Match[str]) -> str:
        try:
            addr = ipaddress.IPv6Address(m.group(0))
        except ValueError:
            return m.group(0)
        return self._map(self.v6, str(addr), lambda n: f"2001:db8::{n:x}", "v6")

    def originals(self) -> list[str]:
        """Every original value replaced (for the tests: none may remain in the output)."""
        return [
            *self.names,
            *self.uuids,
            *self.v4,
            *self.v6,
            *self.macs,
            *self.serials,
            *self.texts,
        ]


def _redacted(v: str) -> str:
    """Free text → its length class only (safe by default)."""
    if REDACTED_RE.match(v):
        return v
    n = len(v)
    return f"[text: {'1-31' if n < 32 else '32-127' if n < 128 else '128+'} chars]"


def _uuid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _doc_v4(n: int) -> str:
    nets = ("192.0.2", "198.51.100", "203.0.113")
    return f"{nets[(n - 1) // 254 % 3]}.{(n - 1) % 254 + 1}"


def _is_addr(v: str) -> bool:
    try:
        ipaddress.ip_address(v)
    except ValueError:
        return False
    return True


def sanitize(
    endpoints: Mapping[str, Any], *, keep_text: bool = False
) -> tuple[dict[str, Any], Sanitizer]:
    s = Sanitizer(keep_text=keep_text)
    s.collect(endpoints)
    return s.apply(endpoints), s


def document(
    endpoints: Mapping[str, Any],
    queries: list[dict[str, Any]],
    *,
    release: str | None,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
) -> dict[str, Any]:
    """The capture file (JSON; the "header comment" is `_comment`)."""
    clean, _ = sanitize(endpoints, keep_text=keep_text)
    text_note = (
        "FREE TEXT KEPT (--keep-free-text): review it before the file leaves the site"
        if keep_text
        else "free text (messages, comments, descriptions) is replaced by its length class"
    )
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding, release "
            f"{release or 'unknown'}, captured {today}. Names, host names, addresses, serial "
            f"numbers and UUIDs are replaced by placeholders; {text_note}; no request header, "
            "credential, host or query string. Serve it with tests/sim/ontap/server.py "
            "--capture FILE."
        ),
        "format": FORMAT,
        "free_text": "kept" if keep_text else "redacted",
        "release": release,
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "queries": [{k: q[k] for k in ("id", "path", "status", "rows")} for q in queries],
        "endpoints": clean,
    }


# ------------------------------------------------------------------ [infra-S3] S3-Q4 WinRM (pure)
# What the WS-Man simulator (tests/sim/winrm/server.py --capture FILE) serves: per namespace and
# class `{"properties": [...], "instances": [...]}` and the StdRegProv keys
# `{"<subkey of HKLM>": {"subkeys": [...], "values": {name: {"type", "value"}}}}`.
HKLM = 0x80000002
_WQL_RE = re.compile(
    r"^SELECT (?P<props>.+?) FROM (?P<cls>[A-Za-z_][A-Za-z0-9_]*)(?: WHERE (?P<where>.*))?$", re.S
)
_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_LIT = r'"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?|TRUE|FALSE'
_EQ_RE = re.compile(rf"^(?P<p>{_IDENT}) = (?P<v>{_LIT})$")
_OR_RE = re.compile(rf"^\((?P<p>{_IDENT}) = (?P<v>{_LIT})(?: OR (?P=p) = (?:{_LIT}))*\)$")
_NULL_RE = re.compile(rf"^(?P<p>{_IDENT}) IS (?:NOT )?NULL$")
_TERM_PROP_RE = re.compile(rf"^\(?(?P<p>{_IDENT}) ")
# merge rows of one class from several queries: the first key both rows carry (non-null)
MERGE_KEYS = (("Logfile", "RecordNumber"), ("DeviceID",), ("ProcessId",), ("SID",), ("Name",))
_REG_TYPES = {"GetDWORDValue": ("dword", "uValue"), "GetStringValue": ("string", "sValue"),
              "GetMultiStringValue": ("multi_string", "sValue")}  # fmt: skip


def _lit(v: str) -> Any:
    if v.startswith('"'):
        return re.sub(r"\\(.)", r"\1", v[1:-1])
    if v in ("TRUE", "FALSE"):
        return v == "TRUE"
    return float(v) if "." in v else int(v)


def _split_and(where: str) -> list[str]:
    """Top-level AND terms of our builder's WHERE text (strings may hold " AND ")."""
    out, depth, cur, i, q = [], 0, "", 0, False
    while i < len(where):
        c = where[i]
        if q:
            cur += c
            if c == "\\" and i + 1 < len(where):
                cur += where[i + 1]
                i += 1
            elif c == '"':
                q = False
        elif c == '"':
            q, cur = True, cur + c
        elif c == "(":
            depth, cur = depth + 1, cur + c
        elif c == ")":
            depth, cur = depth - 1, cur + c
        elif depth == 0 and where.startswith(" AND ", i):
            out.append(cur)
            cur, i = "", i + 5
            continue
        else:
            cur += c
        i += 1
    return [*out, cur] if cur else out


def parse_wql(text: str) -> tuple[str, list[str], dict[str, Any], list[str]] | None:
    """Our builder's WQL → (class, selected properties, {property: a value every row has}
    for the `=` / OR-list / IS NULL terms, every property the WHERE names). None: not ours."""
    m = _WQL_RE.match(text.strip())
    if not m:
        return None
    props = [p.strip() for p in m["props"].split(",")]
    fixed: dict[str, Any] = {}
    named: list[str] = []
    for t in _split_and(m["where"] or ""):
        t = t.strip()
        if mm := _EQ_RE.match(t) or _OR_RE.match(t):
            fixed.setdefault(mm["p"], _lit(mm["v"]))
        elif mm := _NULL_RE.match(t):
            if " NOT " not in t:
                fixed.setdefault(mm["p"], None)
        mp = _TERM_PROP_RE.match(t)
        if mp:
            named.append(mp["p"])
    return m["cls"], props, fixed, named


def _same_object(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """The first key of `MERGE_KEYS` both rows carry decides; with none in common, the rows
    are one object when every property they share has the same value (a singleton such as
    `Win32_OperatingSystem` read by two queries with different properties)."""
    for keys in MERGE_KEYS:
        va, vb = [a.get(k) for k in keys], [b.get(k) for k in keys]
        if None not in va and None not in vb:
            return va == vb
    return all(a[k] == b[k] for k in a.keys() & b.keys())


def wmi_value(v: Any) -> Any:
    """WMI answers are text: plain decimals and true / false become JSON numbers / booleans (the
    product's own reading, `winrm.run.value`), so the simulator compares them as the server did."""
    from netmon.infra.winrm import run

    return run.value(v)


def winrm_fixtures(calls: list[WsmanCall]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(classes, registry) in the simulator's fixture format from the recorded calls.

    - a class is written only from successful enumerations; its properties are the union of
      what those asked for (so a property a version refused stays refused) and what their WHERE
      named; each row gets the values its `=` / OR-list terms fixed (e.g. `Logfile`); values
      typed as the product reads them (`wmi_value`);
    - rows of one class from several queries merge by `MERGE_KEYS` (else by equality);
    - a class whose enumeration failed `not_present` is left out (the simulator answers
      "invalid class" for it, as the server did);
    - registry keys from `StdRegProv` reads of HKLM: EnumKey → subkeys, Get*Value → values;
      a key or value the server did not have is left out. `CheckAccess` answers are not data
      (the simulator's profiles answer them)."""
    classes: dict[str, dict[str, Any]] = {}
    seen: dict[int, set[int]] = {}  # id(instance) → the calls merged into it
    for n, c in enumerate(calls):
        if c.op != "enumerate" or c.error is not None or c.query is None:
            continue
        parsed = parse_wql(c.query)
        if parsed is None:
            continue
        cls, props, fixed, named = parsed
        entry = classes.setdefault(c.namespace, {}).setdefault(
            cls, {"properties": [], "instances": []}
        )
        for p in [*props, *named]:
            if p != "*" and p not in entry["properties"]:
                entry["properties"].append(p)
        for raw in c.rows:
            r = {k: wmi_value(v) for k, v in raw.items()}
            row = {**{k: v for k, v in fixed.items() if k not in r}, **r}
            for k in row:
                if k not in entry["properties"]:
                    entry["properties"].append(k)
            for i, old in enumerate(entry["instances"]):
                # two rows of one answer are two objects, whatever they hold
                if n not in seen.get(id(old), set()) and _same_object(old, row):
                    merged = entry["instances"][i] = {**old, **row}
                    seen[id(merged)] = {*seen.pop(id(old), set()), n}
                    break
            else:
                entry["instances"].append(row)
                seen[id(row)] = {n}
    registry: dict[str, dict[str, Any]] = {}
    for c in calls:
        if c.op != "invoke" or c.error is not None or c.cls != "StdRegProv":
            continue
        try:
            hive = int(str(c.args.get("hDefKey")))
            rv = int(str(c.out.get("ReturnValue")))
        except ValueError:
            continue
        sub = str(c.args.get("sSubKeyName") or "")
        if hive != HKLM or rv != 0 or not sub:
            continue
        if c.method == "EnumKey":
            names = c.out.get("sNames")
            names = names if isinstance(names, list) else ([] if names in (None, "") else [names])
            registry.setdefault(sub, {"subkeys": [], "values": {}})["subkeys"] = [
                str(n) for n in names
            ]
        elif c.method in _REG_TYPES:
            typ, field_ = _REG_TYPES[c.method]
            v = c.out.get(field_)
            if typ == "dword":
                try:
                    v = int(str(v))
                except ValueError:
                    continue
            elif typ == "multi_string":
                v = v if isinstance(v, list) else ([] if v is None else [v])
            name = str(c.args.get("sValueName") or "")
            registry.setdefault(sub, {"subkeys": [], "values": {}})["values"][name] = {
                "type": typ,
                "value": v,
            }
    return classes, registry


# Which WMI properties hold what (by property name, any class).
WMI_HOST_PROPS = {
    "CSName",
    "ComputerName",
    "SystemName",
    "DNSHostName",
    "PSComputerName",
    "__SERVER",
    "MachineName",
    "Server",
}
WMI_DOMAIN_PROPS = {"Domain", "DNSDomain", "Workgroup", "DomainName"}
WMI_USER_PROPS = {"StartName", "User", "UserName", "Owner", "AccountName"}
WMI_REF_PROPS = {"GroupComponent", "PartComponent", "Antecedent", "Dependent"}
WMI_FREE_TEXT = {
    "Message",
    "Description",
    "InsertionStrings",
    "Comment",
    "Data",
    "Status",
    "StatusInfo",
    "PathName",
    "CommandLine",
    "ExecutablePath",
    "InstallLocation",
    "Notes",
}
WMI_SERIAL_RE = re.compile(r"serial|^uuid$|^IdentifyingNumber$|^ProcessorId$|^SMBIOS", re.I)
# kept as they are (after names / addresses / GUIDs / SIDs in them are replaced): enumerations,
# versions, codes, software and service names, times; everything else that is text is free text
WMI_SAFE = {
    "Name",
    "DisplayName",
    "Caption",
    "Version",
    "BuildNumber",
    "State",
    "StartMode",
    "SourceName",
    "Logfile",
    "Type",
    "FileSystem",
    "DeviceID",
    "MACAddress",
    "OSArchitecture",
    "SID",
    "Label",
    "NetConnectionID",
    "ServiceName",
    "Manufacturer",
    "AdapterType",
    "ProductName",
    "Started",
    "ServiceType",
    "ErrorControl",
    "EventType",
    "Category",
    "CategoryString",
    "SIDType",
    "DriveLetter",
    "VolumeName",
    *WMI_HOST_PROPS,
    *WMI_DOMAIN_PROPS,
    *WMI_USER_PROPS,
    *WMI_REF_PROPS,
}
WMI_TIME_RE = re.compile(r"(Time|Date|UpTime|_Perf\w*|_Sys100NS)$")
BUILTIN_DOMAINS = {
    "nt authority",
    "nt service",
    "builtin",
    "window manager",
    "font driver host",
    "nt virtual machine",
    "iis apppool",
    ".",
}
BUILTIN_USERS = {
    "localsystem",
    "localservice",
    "networkservice",
    "system",
    "local service",
    "network service",
    "administrator",
    "guest",
    "defaultaccount",
    "wdagutilityaccount",
    "krbtgt",
    "administrators",
    "users",
    "guests",
    "domain admins",
    "domain users",
    "remote management users",
    "performance monitor users",
    "event log readers",
    "backup operators",
    "server operators",
    "print operators",
    "account operators",
    "hyper-v administrators",
}
PLAIN_VALUE_RE = re.compile(r"^(?:-?\d{1,20}(?:\.\d{1,17})?|true|false|TRUE|FALSE)$")
FILE_NAME_RE = re.compile(
    r"(?<![\w.-])[\w$-]+(?:\.[\w$-]+)*\.(?:exe|dll|sys|msi|msu|cab|ps1|psm1|bat|cmd|vbs|log|txt|"
    r"ini|inf|xml|json|config|cpl|drv|ocx|efi|evtx|etl|dat|tmp|bak|vhdx?|iso|mui|cat|manifest)"
    r"(?![\w-])",
    re.I,
)
SID_RE = re.compile(r"\bS-1-5-21-(\d+)-(\d+)-(\d+)((?:-\d+)?)\b")
REF_PART_RE = re.compile(r"(?:\\\\(?P<host>[^\\]+)\\)?[^:]*:(?P<cls>\w+)\.(?P<keys>.*)$")
REF_KEY_RE = re.compile(r'(\w+)="((?:\\.|[^"\\])*)"')
DRIVE_RE = re.compile(r"^[A-Za-z]:\\?$|^[A-Za-z]:\\$")
MOUNT_RE = re.compile(r"^([A-Za-z]):\\(.+)$")
DEFAULT_NIC_RE = re.compile(
    r"^(?:Ethernet|Local Area Connection|vEthernet \(.*\)|Wi-Fi|NIC)(?: ?#?\d+)?$"
)


# [infra-S6] S6-Q4 Exchange counter classes whose instances are mailbox databases (`exchange_server`
# `replication` / `mounted`): an instance name → `db-n` (`_total` kept)
EXCH_DB_PERF_RE = re.compile(
    r"^Win32_Perf(?:Formatted|Raw)Data_MSExchange(?:Replication_MSExchangeReplication|"
    r"ActiveManager_MSExchangeActiveManager|IS_MSExchangeISStore)$"
)


@dataclass
class WinrmSanitizer:
    """Stable placeholders for one capture: computers → `HOST-n` (FQDNs `host-n.example.invalid`),
    domains → `DOMAIN-n`, accounts → `user-n`, domain SIDs → `S-1-5-21-0-0-n-<rid>` (the RID
    and well-known SIDs kept), GUIDs, IPs, MACs, serials, e-mails as the S2 sanitiser; volume
    labels → `label-n`, mount paths → `<letter>:\\mount-n\\`, renamed NICs → `nic-n`; free text
    (event messages, descriptions, …) → its length class unless `keep_text`."""

    keep_text: bool = False
    base: Sanitizer = field(default_factory=Sanitizer)
    hosts: dict[str, str] = field(default_factory=dict)
    domains: dict[str, str] = field(default_factory=dict)
    users: dict[str, str] = field(default_factory=dict)
    sids: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    databases: dict[str, str] = field(default_factory=dict)  # [infra-S6] Exchange counter instances
    _table: dict[str, str] = field(default_factory=dict)
    _re: re.Pattern[str] | None = None

    def __post_init__(self) -> None:
        self.base.keep_text = self.keep_text

    # ---- pass 1
    def _add(self, table: dict[str, str], v: Any, make: Callable[[int], str], prefix: str) -> None:
        if not isinstance(v, str) or not v.strip():
            return
        v = v.strip()
        low = v.lower()
        if low in BUILTIN_DOMAINS or low in BUILTIN_USERS or low.endswith(".invalid"):
            return
        if re.match(r"^(?:HOST|DOMAIN)-\d+$|^(?:user|db)-\d+$", v):
            return
        if prefix == "computer" and "." in v and FQDN_RE.fullmatch(v):  # a DNS name
            self.base._host(v)
            v = v.split(".", 1)[0]
            low = v.lower()
        if low not in table:
            n = self.base._next(prefix)
            table[low] = make(n)

    def _account(self, v: Any) -> None:
        if not isinstance(v, str) or not v:
            return
        if "\\" in v:
            dom, _, user = v.partition("\\")
            self._add(self.domains, dom, lambda n: f"DOMAIN-{n}", "domain")
            self._add(self.users, user, lambda n: f"user-{n}", "user")
        elif "@" in v:
            user, _, realm = v.partition("@")
            self._add(self.users, user, lambda n: f"user-{n}", "user")
            self._add(self.domains, realm, lambda n: f"DOMAIN-{n}", "domain")
        else:
            self._add(self.users, v, lambda n: f"user-{n}", "user")

    def collect(self, classes: Mapping[str, Any]) -> None:
        rows = [(cls, r) for ns in sorted(classes) for cls in sorted(classes[ns])
                for r in classes[ns][cls]["instances"]]  # fmt: skip
        for _cls, r in rows:  # computers first: a group's Domain is often the computer
            for k, v in r.items():
                if k in WMI_HOST_PROPS:
                    self._add(self.hosts, v, lambda n: f"HOST-{n}", "computer")
        for cls, r in rows:
            for k, v in r.items():
                if k in WMI_DOMAIN_PROPS and isinstance(v, str) and v.lower() not in self.hosts:
                    self._add(self.domains, v, lambda n: f"DOMAIN-{n}", "domain")
                elif k in WMI_USER_PROPS:
                    self._account(v)
                elif k in WMI_REF_PROPS and isinstance(v, str):
                    self._ref(v)
            if cls in ("Win32_UserAccount", "Win32_Account", "Win32_SystemAccount"):
                self._add(self.users, r.get("Name"), lambda n: f"user-{n}", "user")
            if EXCH_DB_PERF_RE.match(cls):  # [infra-S6] instances are database names
                name = r.get("Name")
                if isinstance(name, str) and name.strip() and name.lower() != "_total":
                    self._add(self.databases, name, lambda n: f"db-{n}", "database")

    def _ref(self, v: str) -> None:
        m = REF_PART_RE.match(v)
        if not m:
            return
        self._add(self.hosts, m["host"], lambda n: f"HOST-{n}", "computer")
        keys = dict(REF_KEY_RE.findall(m["keys"]))
        dom = keys.get("Domain")
        if dom and dom.lower() not in self.hosts:
            self._add(self.domains, dom, lambda n: f"DOMAIN-{n}", "domain")
        if m["cls"] in ("Win32_UserAccount", "Win32_Account") and keys.get("Name"):
            self._add(self.users, keys["Name"], lambda n: f"user-{n}", "user")

    # ---- pass 2
    def compile(self) -> None:
        # hosts win a name in two tables
        table = {**self.databases, **self.users, **self.domains, **self.hosts}
        names = sorted(table, key=len, reverse=True)
        self._table = table
        self._re = (
            re.compile(
                "|".join(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])" for n in names), re.I
            )
            if names
            else None
        )

    def text(self, s: str) -> str:
        s = SID_RE.sub(self._sid, s)
        if self._re is not None:
            s = self._re.sub(lambda m: self._table[m.group(0).lower()], s)
        files: list[str] = []  # `lsass.exe`, `qa-app.dll` are file names, not DNS names

        def keep(m: re.Match[str]) -> str:
            files.append(IPV4_RE.sub(self.base._v4, UUID_RE.sub(self.base._uuid, m.group(0))))
            return f"\x00{len(files) - 1}\x00"

        s = self.base.text(FILE_NAME_RE.sub(keep, s))
        return re.sub("\x00(\\d+)\x00", lambda m: files[int(m.group(1))], s) if files else s

    def _sid(self, m: re.Match[str]) -> str:
        dom = "-".join(m.groups()[:3])
        if dom not in self.sids:
            self.sids[dom] = f"0-0-{self.base._next('sid')}"
        return f"S-1-5-21-{self.sids[dom]}{m.group(4)}"

    def _label(self, v: str, prefix: str) -> str:
        if v not in self.labels:
            self.labels[v] = f"{prefix}-{self.base._next(prefix)}"
        return self.labels[v]

    def value(self, cls: str, k: str, v: Any) -> Any:
        if isinstance(v, list):
            return [self.value(cls, k, x) for x in v]
        if WMI_SERIAL_RE.search(k) and v not in (None, "") and not isinstance(v, bool):
            v = str(v)
            if v.startswith("SERIAL-"):
                return v
            return self.base._map(self.base.serials, v, lambda n: f"SERIAL-{n:04d}", "serial")
        if not isinstance(v, str) or not v:
            return v
        if PLAIN_VALUE_RE.match(v):  # a number or a boolean as WMI sends it: not text
            return v
        if k in WMI_FREE_TEXT:
            return self.text(v) if self.keep_text else _redacted(v)
        if k == "Label" and cls == "Win32_Volume":
            return v if re.match(r"^label-\d+$", v) else self._label(v, "label")
        if k == "NetConnectionID" and not DEFAULT_NIC_RE.match(v):
            return v if re.match(r"^nic-\d+$", v) else self._label(v, "nic")
        if k == "Name" and cls == "Win32_Volume" and not DRIVE_RE.match(v):
            mm = MOUNT_RE.match(v)
            if mm and not re.match(r"^mount-\d+\\?$", mm[2]):
                return f"{mm[1]}:\\{self._label(v, 'mount')}\\"
        if k in WMI_SAFE or WMI_TIME_RE.search(k):
            return self.text(v)
        return self.text(v) if self.keep_text else _redacted(v)

    def apply(self, classes: Mapping[str, Any]) -> dict[str, Any]:
        self.compile()
        out: dict[str, Any] = {}
        for ns, by_cls in classes.items():
            out[ns] = {}
            for cls, entry in by_cls.items():
                out[ns][cls] = {
                    "properties": list(entry["properties"]),
                    "instances": [
                        {k: self.value(cls, k, v) for k, v in r.items()} for r in entry["instances"]
                    ],
                }
        return out

    def registry(self, reg: Mapping[str, Any]) -> dict[str, Any]:
        """Key and subkey names keep their text (system names) with names replaced; string
        values are free text (a pending file rename names user paths)."""
        if self._re is None:
            self.compile()
        out: dict[str, Any] = {}
        for key, e in reg.items():
            vals = {}
            for name, val in e.get("values", {}).items():
                v = val["value"]
                if val["type"] in ("string", "multi_string"):
                    v = (
                        [self._reg_value(key, name, x) for x in v]
                        if isinstance(v, list)
                        else self._reg_value(key, name, v)
                    )
                vals[self.text(name)] = {"type": val["type"], "value": v}
            out[self.text(key)] = {
                "subkeys": [self.text(x) for x in e.get("subkeys", [])],
                "values": vals,
            }
        return out

    def _reg_value(self, key: str, name: str, x: Any) -> Any:
        """A registry string value (`key` / `name` for a subclass that knows safe values)."""
        del key, name
        return self._reg_text(x)

    def _reg_text(self, x: Any) -> Any:
        if not isinstance(x, str) or not x:
            return x
        return self.text(x) if self.keep_text else _redacted(x)

    def originals(self) -> list[str]:
        return [*self.hosts, *self.domains, *self.users, *(f"S-1-5-21-{d}" for d in self.sids),
                *self.labels, *self.databases, *self.base.originals()]  # fmt: skip


def sanitize_winrm(
    classes: Mapping[str, Any],
    registry: Mapping[str, Any],
    *,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    accounts: Iterable[str] = (),
    sharepoint: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], WinrmSanitizer]:
    """`hosts` / `accounts`: names known besides the answers (the device's name and host, the
    credential's user name) — masked wherever they appear, also in kept free text.
    `sharepoint` ([infra-S7]): a `sharepoint_server` binding (`SharePointWinrmSanitizer`)."""
    s = (
        SharePointWinrmSanitizer(keep_text=keep_text)
        if sharepoint
        else WinrmSanitizer(keep_text=keep_text)
    )
    for h in hosts:
        if h and not _is_addr(h):
            s._add(s.hosts, h, lambda n: f"HOST-{n}", "computer")
    for a in accounts:
        s._account(a)
    s.collect(classes)
    return s.apply(classes), s.registry(registry), s


def winrm_document(
    calls: list[WsmanCall],
    queries: list[dict[str, Any]],
    *,
    template: Mapping[str, Any],
    today: str,
    release: str | None = None,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    accounts: Iterable[str] = (),
) -> dict[str, Any]:
    """The capture file of a `winrm` binding (served by tests/sim/winrm/server.py --capture)."""
    classes, registry = winrm_fixtures(calls)
    clean, reg, _ = sanitize_winrm(
        classes, registry, keep_text=keep_text, hosts=hosts, accounts=accounts,
        sharepoint=template.get("id") == SP_SERVER_TEMPLATE,
    )  # fmt: skip
    os_rows = clean.get("root/cimv2", {}).get("Win32_OperatingSystem", {}).get("instances") or [{}]
    about = {k: os_rows[0].get(k) for k in ("Caption", "Version", "ProductType")}
    text_note = (
        "FREE TEXT KEPT (--keep-free-text): review it before the file leaves the site"
        if keep_text
        else "free text (event messages, descriptions, registry strings) is replaced by its "
        "length class"
    )
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding (WinRM), Windows "
            f"{about.get('Version') or release or 'unknown'}, captured {today}. Computer, domain "
            "and account names, SIDs, GUIDs, addresses, MAC addresses and serial numbers are "
            f"replaced by placeholders; {text_note}; no request, header, credential or host. "
            "Serve it with tests/sim/winrm/server.py --capture FILE."
        ),
        "format": FORMAT,
        "source": "winrm",
        "free_text": "kept" if keep_text else "redacted",
        "release": about.get("Version") or release,
        "about": about,
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "queries": [{k: q.get(k) for k in ("id", "kind", "status", "rows")} for q in queries],
        "classes": clean,
        "registry": reg,
    }


async def server_names(session: Any, ctx: Any) -> list[str]:
    """The computer's own name (`Win32_OperatingSystem.CSName`, one read-only enumeration that
    is not recorded): the templates do not read it, yet it appears in event messages and
    registry paths, so the sanitiser must know it. [] when it cannot be read."""
    from netmon.infra.winrm import session as ws
    from netmon.infra.winrm import wql, wsman

    try:
        client = await session.ensure(ctx)
        rows, _t = await client.enumerate(
            "root/cimv2", wql.select("Win32_OperatingSystem", ["CSName"]), ws.limits(ctx, 30)
        )
    except (wsman.WsmanError, AttributeError):
        return []
    return [str(r["CSName"]) for r in rows if r.get("CSName")]


async def capture_winrm(
    session: Any,
    queries: list[Any],
    ctx: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    accounts: Iterable[str] = (),
) -> dict[str, Any]:
    """Runs each WinRM `ResolvedQuery` once on an open `WinrmSession` (the kinds' executors,
    the session's `prepare_job` first, as a collection) and returns the capture document.
    `hosts` / `accounts`: the device's name / host and the credential's user name (masked
    everywhere; the password is never handed in). The session is not closed here."""
    from netmon.infra import kinds

    names = [*hosts, *await server_names(session, ctx)]
    rec = Recorder()
    record_winrm(session, rec)
    prep = getattr(session, "prepare_job", None)
    if prep is not None:
        await prep(queries, ctx)
    out = []
    for q in queries:
        spec = kinds.get(q.kind)
        res = await spec.execute(session, q, ctx)  # type: ignore[union-attr]
        out.append({"id": q.query_id, "kind": q.kind, "status": res.status,
                    "rows": len(res.rows) if res.status == "ok" else 0})  # fmt: skip
    return winrm_document(
        rec.calls, out, template=template, today=today, keep_text=keep_text, hosts=names,
        accounts=accounts,
    )  # fmt: skip


# ------------------------------------------------------------------ [infra-S4] S4-Q4 clusters
# A failover-cluster binding (template with `members`, bound on the cluster's service device) is
# captured **through its member nodes** (IT.9.1; never the cluster's own host): the ordinary
# queries on the first node that answers (the collection node), the `each_node` queries on every
# node; per node its own answers (`nodes[]`, each in the S3 fixture format), sanitised with ONE
# sanitiser so a name has the same placeholder on every node. Served by
# `tests/sim/winrm/cluster/cluster_sim.py --capture FILE`.
CLUSTER_SOURCE = "winrm_cluster"
SD_PROPERTIES = ("Security_Descriptor", "SecurityDescriptor")  # cluster_access.SD_PROPERTIES
# names that identify nothing: the cluster's built-in groups / resources / networks / disks
CLUSTER_BUILTIN_RE = re.compile(
    r"^(?:Cluster Group|Available Storage|Cluster Name|Cluster IP Address(?: \d+)?|"
    r"Cluster Disk \d+|Cluster Network \d+|File Share Witness|Cloud Witness|Disk Witness|"
    r"Virtual Machine Cluster WMI|Storage Qos Resource|Task Scheduler|Health)$",
    re.I,
)
CLUSTER_PLACEHOLDER_RE = re.compile(r"^(?:role|resource|network|share)-\d+$")
CSV_PATH_RE = re.compile(r"^([A-Za-z]):\\ClusterStorage\\(.+?)\\?$", re.I)
UNC_RE = re.compile(r"^\\\\([^\\]+)\\(.+)$")
IFACE_RE = re.compile(r"^(?P<node>.+?) - (?P<adapter>.+)$")
# kept as they are (names / addresses / GUIDs replaced inside): names, owners, enumerations
MSCLUSTER_SAFE = {"Name", "Fqdn", "QuorumType", "OwnerNode", "OwnerGroup", "Node", "Network",
                  "Type", "Caption", "FileSystem", "Id", "VolumeGuid"}  # fmt: skip


@dataclass
class ClusterSanitizer(WinrmSanitizer):
    """The S3 sanitiser plus the cluster's own names: the cluster and its nodes → `HOST-n`
    (with the computers), roles → `role-n`, resources → `resource-n`, networks → `network-n`
    (built-in names kept), CSV paths → `C:\\ClusterStorage\\mount-n`, volume labels → `label-n`,
    the witness share → `\\\\<host>\\share-n`; the security descriptor's bytes → null."""

    roles: dict[str, str] = field(default_factory=dict)
    resources: dict[str, str] = field(default_factory=dict)
    networks: dict[str, str] = field(default_factory=dict)

    def _obj(self, table: dict[str, str], v: Any, prefix: str) -> None:
        if not isinstance(v, str) or not v.strip():
            return
        v = v.strip()
        if (
            CLUSTER_BUILTIN_RE.match(v)
            or CLUSTER_PLACEHOLDER_RE.match(v)
            or PLAIN_VALUE_RE.match(v)
        ):
            return
        if v.lower() not in table and v.lower() not in self.hosts:
            table[v.lower()] = f"{prefix}-{self.base._next(prefix)}"

    def collect_cluster(self, mscluster: Mapping[str, Any]) -> None:
        def rows(cls: str) -> list[dict[str, Any]]:
            return list((mscluster.get(cls) or {}).get("instances") or [])

        for r in rows("MSCluster_Cluster"):
            self._add(self.hosts, r.get("Name"), lambda n: f"HOST-{n}", "computer")
            self._add(self.hosts, r.get("Fqdn"), lambda n: f"HOST-{n}", "computer")
        for r in rows("MSCluster_Node"):
            self._add(self.hosts, r.get("Name"), lambda n: f"HOST-{n}", "computer")
        owners = (
            ("MSCluster_ResourceGroup", "OwnerNode"),
            ("MSCluster_Resource", "OwnerNode"),
            ("MSCluster_NetworkInterface", "Node"),
        )
        for cls, key in owners:
            for r in rows(cls):
                self._add(self.hosts, r.get(key), lambda n: f"HOST-{n}", "computer")
        for r in rows("MSCluster_ResourceGroup"):
            self._obj(self.roles, r.get("Name"), "role")
        for r in rows("MSCluster_Resource"):
            self._obj(self.roles, r.get("OwnerGroup"), "role")
        for cls in ("MSCluster_Resource", "MSCluster_ClusterSharedVolume"):
            for r in rows(cls):
                self._obj(self.resources, r.get("Name"), "resource")
        for r in rows("MSCluster_Network"):
            self._obj(self.networks, r.get("Name"), "network")
        for r in rows("MSCluster_NetworkInterface"):
            self._obj(self.networks, r.get("Network"), "network")

    def compile(self) -> None:
        table = {**self.resources, **self.roles, **self.networks, **self.users, **self.domains,
                 **self.hosts}  # fmt: skip
        names = sorted(table, key=len, reverse=True)
        self._table = table
        self._re = (
            re.compile(
                "|".join(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])" for n in names), re.I
            )
            if names
            else None
        )

    def value(self, cls: str, k: str, v: Any) -> Any:
        if not cls.startswith("MSCluster_"):
            return super().value(cls, k, v)
        if k in SD_PROPERTIES:
            return None  # the security descriptor's bytes are never kept
        if isinstance(v, list):
            return [self.value(cls, k, x) for x in v]
        if not isinstance(v, str) or not v or PLAIN_VALUE_RE.match(v):
            return v
        if k == "VolumeLabel":
            return v if re.match(r"^label-\d+$", v) else self._label(v, "label")
        if k == "Path" and (m := CSV_PATH_RE.match(v)):
            if re.match(r"^(?:Volume\d+|mount-\d+)$", m[2], re.I):
                return v
            return f"{m[1]}:\\ClusterStorage\\{self._label(m[2], 'mount')}"
        if k == "QuorumPath":
            return self._unc(v)
        if k == "Adapter":
            return self._adapter(v)
        if k == "Name" and cls == "MSCluster_NetworkInterface" and (m := IFACE_RE.match(v)):
            return f"{self.text(m['node'])} - {self._adapter(m['adapter'])}"
        if k in MSCLUSTER_SAFE:
            return self.text(v)
        return super().value(cls, k, v)

    def _adapter(self, v: str) -> str:
        if DEFAULT_NIC_RE.match(v) or re.match(r"^nic-\d+$", v):
            return v
        return self._label(v, "nic")

    def _unc(self, v: str) -> str:
        m = UNC_RE.match(v)
        if not m:  # a disk witness path, a cloud account, …: names replaced, else free text
            return self.text(v) if self.keep_text or DRIVE_RE.match(v) else _redacted(v)
        host = m[1]
        if host.lower() in self._table:
            host = self._table[host.lower()]
        elif not host.endswith(".invalid") and not re.match(r"^HOST-\d+$", host):
            host = self.base._host(host) if "." in host else self._host_short(host)
        share = m[2] if CLUSTER_PLACEHOLDER_RE.match(m[2]) else self._label(m[2], "share")
        return f"\\\\{host}\\{share}"

    def _host_short(self, v: str) -> str:
        if v.lower() not in self.hosts:
            self.hosts[v.lower()] = f"HOST-{self.base._next('computer')}"
        return self.hosts[v.lower()]

    def sid(self, v: str) -> str:
        return SID_RE.sub(self._sid, v)

    def originals(self) -> list[str]:
        return [*super().originals(), *self.roles, *self.resources, *self.networks]


async def read_descriptor(client: Any, limits: Any) -> dict[str, Any]:
    """Which property answers the cluster's security descriptor on this node and its ACEs
    (type, mask, SID): the open question IT.9.9-4. The bytes themselves are never kept."""
    from netmon.infra.winrm import cluster_access as ca
    from netmon.infra.winrm import wql, wsman

    for prop in SD_PROPERTIES:
        try:
            rows, _ = await client.enumerate(
                ca.NAMESPACE, wql.select("MSCluster_Cluster", ["Name", prop]), limits
            )
        except wsman.WsmanError as exc:
            if exc.status == "error" and exc.wmi_code == 0x80041017:
                continue
            return {"property": prop, "readable": False, "status": exc.status, "aces": []}
        raw = rows[0].get(prop) if rows else None
        if raw is None:
            return {"property": prop, "readable": False, "status": "empty", "aces": []}
        try:
            aces = ca.parse(raw if isinstance(raw, list) else [raw])
        except ca.SdError:
            return {"property": prop, "readable": False, "status": "unparsable", "aces": []}
        return {"property": prop, "readable": True, "status": "ok",
                "aces": [{"type": "allow" if a.type == ca.ACCESS_ALLOWED else "deny",
                          "mask": f"0x{a.mask:08X}", "sid": a.sid} for a in aces]}  # fmt: skip
    return {"property": None, "readable": False, "status": "no_property", "aces": []}


async def _node_names(session: Any, ctx: Any) -> list[str] | None:
    """The node's own computer name(s) as `server_names`, or None when the node does not answer
    at all (connect / TLS / authentication / timeout); a WMI-level refusal is an answer."""
    from netmon.infra.winrm import session as ws
    from netmon.infra.winrm import wql, wsman

    try:
        client = await session.ensure(ctx)
        rows, _t = await client.enumerate(
            "root/cimv2", wql.select("Win32_OperatingSystem", ["CSName"]), ws.limits(ctx, 30)
        )
    except wsman.WsmanError as exc:
        return [] if exc.status in ("denied", "not_present") or exc.wmi_code else None
    except Exception:  # noqa: BLE001 - a session that cannot be built: no answer
        return None
    return [str(r["CSName"]) for r in rows if r.get("CSName")]


async def _node_queries(session: Any, queries: list[Any], ctx: Any) -> list[dict[str, Any]]:
    from netmon.infra import kinds

    prep = getattr(session, "prepare_job", None)
    if prep is not None:
        await prep(queries, ctx)
    out = []
    for q in queries:
        res = await kinds.get(q.kind).execute(session, q, ctx)  # type: ignore[union-attr]
        out.append({"id": q.query_id, "kind": q.kind, "status": res.status,
                    "rows": len(res.rows) if res.status == "ok" else 0})  # fmt: skip
    return out


async def capture_cluster(
    nodes: list[tuple[str, Any]],
    queries: list[Any],
    each_node: Iterable[str],
    ctx: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    accounts: Iterable[str] = (),
    skipped: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The capture of a cluster binding from its member nodes' open `WinrmSession`s
    (`(node device name, session)`, in collection order). The ordinary queries run on the first
    node whose answers can be read (the collection node; a node that does not answer at all is
    passed over), the `each_node` queries on every node; the security descriptor's property and
    ACEs are read on the collection node (bytes dropped). `hosts`: the cluster device's and every
    node device's name and host; `accounts`: the credentials' user names. Sessions are not
    closed here."""
    from netmon.infra.winrm import session as ws

    each = set(each_node)
    ordinary = [q for q in queries if q.query_id not in each]
    per_node = [q for q in queries if q.query_id in each]
    names = list(hosts)
    recs: list[tuple[str, Recorder, list[dict[str, Any]], str]] = []
    collection: str | None = None
    descriptor: dict[str, Any] | None = None
    failed: dict[str, str] = dict(skipped or {})
    for name, sess in nodes:
        own = await _node_names(sess, ctx)
        if own is None:
            failed[name] = "the node did not answer"
            continue
        names += own
        rec = Recorder()
        orig = sess.ensure
        record_winrm(sess, rec)
        run = list(per_node)
        role = "member"
        if collection is None and ordinary:
            run = [*ordinary, *per_node]
            role = "collection"
            collection = name
            descriptor = await read_descriptor(await orig(ctx), ws.limits(ctx, 30))
        recs.append((name, rec, await _node_queries(sess, run, ctx), role))
    if not recs:
        detail = "; ".join(f"{n}: {why}" for n, why in failed.items())
        raise CaptureError(f"no member node answered ({detail})")
    built = [(name, *winrm_fixtures(rec.calls), qs, role) for name, rec, qs, role in recs]
    s = ClusterSanitizer(keep_text=keep_text)
    for h in names:
        if h and not _is_addr(h):
            s._add(s.hosts, h, lambda n: f"HOST-{n}", "computer")
    for a in accounts:
        s._account(a)
    for _n, classes, _r, _q, _role in built:
        s.collect_cluster(classes.get("root/MSCluster", {}))
    for _n, classes, _r, _q, _role in built:
        s.collect(classes)
    s.compile()
    out_nodes = []
    for name, classes, registry, qs, role in built:
        clean = s.apply(classes)
        reg = s.registry(registry)
        if role == "collection" and descriptor is not None and descriptor["property"]:
            c = clean.setdefault("root/MSCluster", {}).get("MSCluster_Cluster")
            if c is not None:  # the property exists on this version; its bytes are dropped
                if descriptor["property"] not in c["properties"]:
                    c["properties"].append(descriptor["property"])
                for r in c["instances"]:
                    r[descriptor["property"]] = None
        os_rows = clean.get("root/cimv2", {}).get("Win32_OperatingSystem", {}).get("instances")
        about = {k: (os_rows or [{}])[0].get(k) for k in ("Caption", "Version", "ProductType")}
        out_nodes.append({"name": s.text(name), "role": role, "about": about, "queries": qs,
                          "classes": clean, "registry": reg})  # fmt: skip
    if descriptor is not None:
        aces = [{**a, "sid": s.sid(a["sid"])} for a in descriptor["aces"]]
        descriptor = {**descriptor, "bytes": "dropped", "aces": aces}
    coll = next((n for n in out_nodes if n["role"] == "collection"), out_nodes[0])
    text_note = (
        "FREE TEXT KEPT (--keep-free-text): review it before the file leaves the site"
        if keep_text
        else "free text (event messages, descriptions, registry strings) is replaced by its "
        "length class"
    )
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding (WinRM, failover "
            f"cluster, {len(out_nodes)} node(s)), collection node Windows "
            f"{coll['about'].get('Version') or 'unknown'}, captured {today}. Cluster, node, "
            "role, resource, network, computer, domain and account names, SIDs, GUIDs, "
            "addresses and paths are replaced by placeholders, the same on every node; the "
            f"security descriptor's bytes are dropped; {text_note}; no request, header, "
            "credential or host. Serve it with tests/sim/winrm/cluster/cluster_sim.py --capture "
            "FILE."
        ),
        "format": FORMAT,
        "source": CLUSTER_SOURCE,
        "free_text": "kept" if keep_text else "redacted",
        "release": coll["about"].get("Version"),
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "each_node": sorted(each),
        "security_descriptor": descriptor,
        "skipped": {s.text(n): s.text(why) for n, why in failed.items()},
        "nodes": out_nodes,
    }


async def cluster_members(session: Any, binding_id: int, cluster_device_id: int) -> list[Any]:
    """The binding's member node devices in collection order (as the collector plans them:
    `node_order`, then the other `member_of` / `winrm` devices; enabled only; never the
    cluster device) with why each one may not serve (`blocked`, or unaccepted excess rights
    while the protection is ON; runtime rule 3). Read-only."""
    from sqlalchemy import select, text

    from netmon.infra.collector.cluster import collection_order
    from netmon.models import Device
    from netmon.services import settings as settings_svc

    rows = (
        await session.execute(
            text(
                "SELECT cs.node_order, r.from_device_id AS node FROM template_bindings b "
                "LEFT JOIN infra_cluster_sources cs ON cs.binding_id = b.id "
                "LEFT JOIN infra_relations r ON r.binding_id = b.id AND r.kind = 'member_of' "
                "AND r.source = 'winrm' AND r.to_device_id = b.device_id WHERE b.id = :id"
            ),
            {"id": binding_id},
        )
    ).all()
    order: list[int] = []
    members: set[int] = set()
    for r in rows:
        raw = json.loads(r.node_order) if isinstance(r.node_order, str) else r.node_order
        order = [int(x) for x in raw or [] if isinstance(x, int)]
        members.update(order)
        if r.node is not None:
            members.add(int(r.node))
    members.discard(cluster_device_id)
    if not members:
        return []
    devs = {
        d.id: d
        for d in (await session.execute(select(Device).where(Device.id.in_(sorted(members)))))
        .scalars()
        .all()
        if d.enabled
    }
    protect = bool(await settings_svc.get(session, "infra_winrm_block_excess_privileges"))
    why: dict[int, str] = {}
    for r in await session.execute(
        text(
            "SELECT d.id, cs.state, cs.error, h.privilege_state, "
            "h.risk_accepted_digest IS NOT DISTINCT FROM h.privileges_digest AS accepted "
            "FROM devices d LEFT JOIN infra_collection_state cs ON cs.device_id = d.id "
            "AND cs.source = 'winrm' LEFT JOIN infra_winrm_hosts h ON h.device_id = d.id "
            "WHERE d.id = ANY(:ids)"
        ),
        {"ids": sorted(devs)},
    ):
        if r.state == "blocked":
            why[r.id] = r.error or "blocked: the account has excess rights"
        elif protect and r.privilege_state == "excess" and not r.accepted:
            why[r.id] = "blocked: the account has excess rights"
    ids = collection_order(order, devs, {d: devs[d].name for d in devs})
    return [(devs[d], why.get(d)) for d in ids]


# ------------------------------------------------------------------ [infra-S5] S5-Q4 SQL Server
# A `db` binding (`mssql_instance`): each shipped `sql_query` statement runs once through the normal
# session (one connection per query, our session batch, the checker before the send) and its rows
# are kept per query id with the result column names — the TDS stub's table format
# (`tests/sim/tds/tds_stub.py --capture FILE`). NL-3: the file names statements by query id only
# (never a statement text), and holds no credential, connection string or host. Names are replaced:
# databases (system databases kept) → `db-n`, servers / replicas / listeners / the machine →
# `HOST-n`, named instances → `INST-n`, Agent jobs → `job-n`, availability groups → `ag-n`, logins
# → `login-n`, GUIDs → placeholders; a string column with no known meaning → its length class.
DB_SOURCE = "db"
SQL_SYSTEM_DBS = {"master", "tempdb", "model", "msdb"}
SQL_DEFAULT_INSTANCE = "MSSQLSERVER"
# result column → name class (per query where the same column means something else)
SQL_NAME_COLS: dict[str, str] = {
    "database_name": "db",
    "machine_name": "host",
    "replica_server_name": "host",
    "dns_name": "host",
    "host_name": "host",
    "instance_name": "instance",
    "ag_name": "ag",
    "login_name": "login",
    "job_id": "guid",
}
SQL_QUERY_NAME_COLS = {("databases", "name"): "db", ("jobs", "name"): "job"}
# kept as they are: enumerations, versions, numbers in text, times
SQL_SAFE_COLS = {
    "product_version", "product_level", "edition", "state_desc", "recovery_model_desc",
    "log_reuse_wait_desc", "wait_type", "role_desc", "synchronization_health_desc",
    "connected_state_desc", "synchronization_state_desc", "status_desc", "startup_type_desc",
    "host_platform", "host_distribution", "host_release", "transaction_id",
}  # fmt: skip
ISO_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?$")
SQL_PLACEHOLDER_RE = re.compile(r"^(?:db|job|ag|login|INST|HOST)-\d+$")
_SQL_PLACEHOLDER_IN = re.compile(r"(?:db|job|ag|login|INST|HOST)-\d+")
# what may remain of a value once its names are placeholders: separators, or the service form
# `SQL Server (INSTANCE)` / `SQL Server Agent (INSTANCE)`; anything else is free text
_SQL_COMPOSITE_REST = re.compile(r"^(?:SQL Server(?: Agent| Launchpad| Browser)?|[\s/\\._:()-])*$")


@dataclass
class SqlSanitizer:
    """Name maps shared by every query of one capture (a name gets one placeholder everywhere)."""

    keep_text: bool = False
    maps: dict[str, dict[str, str]] = field(
        default_factory=lambda: {
            k: {} for k in ("db", "host", "instance", "ag", "login", "job", "guid")
        }
    )

    def _add(self, cls: str, v: Any) -> None:
        if not isinstance(v, str) or not v.strip():
            return
        v = v.strip()
        if SQL_PLACEHOLDER_RE.match(v) or PLAIN_VALUE_RE.match(v):
            return
        if cls == "db" and v.lower() in SQL_SYSTEM_DBS:
            return
        if cls == "instance" and v.upper() == SQL_DEFAULT_INSTANCE:
            return
        table = self.maps[cls]
        fqdn = None
        if cls == "host" and not _is_addr(v) and "." in v:
            fqdn, v = v.lower().rstrip("."), v.split(".", 1)[0]
        if v.lower() not in table:
            n = len({p for p in table.values()}) + 1
            table[v.lower()] = {
                "db": f"db-{n}", "host": f"HOST-{n}", "instance": f"INST-{n}", "ag": f"ag-{n}",
                "login": f"login-{n}", "job": f"job-{n}", "guid": _uuid(n),
            }[cls]  # fmt: skip
        if fqdn is not None:  # the whole DNS name → the same placeholder (no suffix left behind)
            table.setdefault(fqdn, table[v.lower()])

    def collect(
        self, tables: Mapping[str, Any], hosts: Iterable[str], logins: Iterable[str]
    ) -> None:
        for h in hosts:
            if h and not _is_addr(h):
                self._add("host", h)
        for u in logins:
            self._add("login", u.split("\\")[-1] if u else u)
        for qid, t in tables.items():
            for row in t["rows"]:
                for col, v in row.items():
                    cls = SQL_QUERY_NAME_COLS.get((qid, col)) or SQL_NAME_COLS.get(col)
                    if cls:
                        self._add(cls, v)

    def _known(self) -> list[tuple[str, str]]:
        pairs = [(k, v) for cls, t in self.maps.items() if cls != "guid" for k, v in t.items()]
        return sorted(pairs, key=lambda kv: -len(kv[0]))

    def text(self, v: str) -> str:
        """Every known name inside a text replaced (case-insensitive, longest first)."""
        for k, rep in self._known():
            if len(k) >= MIN_NAME:
                v = re.sub(re.escape(k), rep, v, flags=re.I)
        return v

    def value(self, qid: str, col: str, v: Any) -> Any:
        if not isinstance(v, str):
            return v
        cls = SQL_QUERY_NAME_COLS.get((qid, col)) or SQL_NAME_COLS.get(col)
        if cls:
            key = v.strip()
            if cls == "host" and not _is_addr(key):
                key = key.split(".", 1)[0]
            return self.maps[cls].get(key.lower(), v)
        if col in SQL_SAFE_COLS or ISO_TIME_RE.match(v) or PLAIN_VALUE_RE.match(v):
            return v
        out = self.text(v)
        rest = _SQL_PLACEHOLDER_IN.sub("", out).replace(SQL_DEFAULT_INSTANCE, "")
        if _SQL_COMPOSITE_REST.match(rest):
            return out  # a composite of names (e.g. `ag/replica`, `SQL Server (INSTANCE)`)
        if self.keep_text:
            return out  # known names replaced, the rest kept (reviewed before it leaves the site)
        return v if PLAIN_VALUE_RE.match(v) else _redacted(v)

    def apply(self, tables: Mapping[str, Any]) -> dict[str, Any]:
        return {
            qid: {
                **t,
                "rows": [{c: self.value(qid, c, v) for c, v in r.items()} for r in t["rows"]],
            }
            for qid, t in tables.items()
        }


def sql_types(rows: list[Mapping[str, Any]], columns: list[str]) -> dict[str, str]:
    """Columns whose every value is an ISO time (the stub serves them as DATETIME)."""
    out = {}
    for c in columns:
        vals = [r.get(c) for r in rows if r.get(c) is not None]
        if vals and all(isinstance(v, str) and ISO_TIME_RE.match(v) for v in vals):
            out[c] = "datetime"
    return out


def db_document(
    tables: Mapping[str, Any],
    queries: list[dict[str, Any]],
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    logins: Iterable[str] = (),
) -> dict[str, Any]:
    """The capture file of a `db` binding (served by tests/sim/tds/tds_stub.py --capture)."""
    s = SqlSanitizer(keep_text=keep_text)
    s.collect(tables, hosts, logins)
    clean = s.apply(tables)
    about_rows = (clean.get("about") or {}).get("rows") or [{}]
    about = {
        k: about_rows[0].get(k)
        for k in ("product_version", "product_level", "edition", "engine_edition")
    }
    text_note = (
        "FREE TEXT KEPT (--keep-free-text): review it before the file leaves the site"
        if keep_text
        else "text columns with no known meaning are replaced by their length class"
    )
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding (SQL Server), "
            f"{about.get('product_version') or 'unknown'} {about.get('edition') or ''}, captured "
            f"{today}. Database, server, instance, job, availability-group and login names and "
            f"GUIDs are replaced by placeholders (system databases kept); {text_note}; statements "
            "are named by query id only; no credential, connection string or host. Serve it with "
            "tests/sim/tds/tds_stub.py --capture FILE."
        ),
        "format": FORMAT,
        "source": DB_SOURCE,
        "free_text": "kept" if keep_text else "redacted",
        "release": about.get("product_version"),
        "about": about,
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "queries": [{k: q.get(k) for k in ("id", "kind", "status", "rows")} for q in queries],
        "tables": clean,
    }


async def capture_db(
    session: Any,
    queries: list[Any],
    ctx: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    logins: Iterable[str] = (),
) -> dict[str, Any]:
    """Runs each `sql_query` `ResolvedQuery` once on an open `SqlSession` (the kind's executor, as
    a collection) and returns the capture document. The session is not closed here."""
    from netmon.infra import kinds

    prep = getattr(session, "prepare_job", None)
    if prep is not None:
        await prep(queries, ctx)
    tables: dict[str, Any] = {}
    out = []
    for q in queries:
        spec = kinds.get(q.kind)
        res = await spec.execute(session, q, ctx)  # type: ignore[union-attr]
        out.append({"id": q.query_id, "kind": q.kind, "status": res.status,
                    "rows": len(res.rows) if res.status == "ok" else 0})  # fmt: skip
        if res.status != "ok":
            continue
        cmap = dict(q.fields.get("columns") or {})  # row field → result column
        cols = list(cmap.values())
        rows = [{cmap.get(f, f): v for f, v in r.items()} for r in res.rows]
        tables[q.query_id] = {"columns": cols, "types": sql_types(rows, cols), "rows": rows}
    return db_document(
        tables, out, template=template, today=today, keep_text=keep_text, hosts=hosts,
        logins=logins,
    )  # fmt: skip


# ------------------------------------------------------------------ [infra-S6] S6-Q4 Exchange
# An `ldap` binding (`exchange_org`): each `ldap_read` query runs once through the normal LDAP
# session (the credential's own DCs, LDAPS / StartTLS, search only) and each option-B `mgmt_cmdlet`
# query — only while both toggles and the organisation's opt-in are ON — once through the normal
# PSRP session (one runspace pool on the first answering member server, closed after the pass).
# The rows are kept per query id exactly as the kinds return them (LDAP: the attributes and the
# relative `dn`, the deny-list already applied; PSRP: the allow-listed properties of the reduced
# CLIXML, plus `server` for a per-member query). NL-3: queries are named by id, a cmdlet by its
# allow-list ref; no filter text, no credential, no host, no address of a DC. Names are replaced
# consistently across both parts: the organisation → `org-n`, Exchange servers → `HOST-n` (DNS
# names `host-n.example.invalid`), DAGs → `dag-n`, databases → `db-n`, users → `user-n`, AD sites
# → `site-n`, certificate subjects / issuers → `CN=cert-n`, thumbprints, GUIDs, addresses,
# other DNS names and the domain's DN as the S2 sanitiser; text with no known meaning → its
# length class unless `--keep-free-text`. Served by the fake AD (`directory`: fake_ad.py
# `--capture FILE`) and the PSRP stub (`cmdlets`: stub.py `--capture FILE`).
LDAP_SOURCE = "ldap"
LDAP_KINDS = ("ldap_read", "mgmt_cmdlet")
# LDAP object class → the name class of its `name` / `cn` and of the first RDN of its `dn`
EXCH_LDAP_CLASS = {
    "msexchorganizationcontainer": "org",
    "msexchexchangeserver": "server",
    "server": "server",
    "computer": "server",
    "msexchmdbavailabilitygroup": "dag",
    "msexchprivatemdb": "db",
    "msexchpublicmdb": "db",
    "msexchmdb": "db",
    "msexchmdbcopy": "server",
}
# allow-list ref (or "*") → property → name class; `server+` = a server's DNS name
EXCH_PSRP_NAME_COLS: dict[tuple[str, str], str] = {
    ("exchange.servers", "Name"): "server",
    ("exchange.servers", "Fqdn"): "server+",
    ("exchange.database_status", "Name"): "db",
    ("exchange.database_status", "Server"): "server",
    ("exchange.database_status", "MountedOnServer"): "server+",
    ("exchange.database_status", "MasterServerOrAvailabilityGroup"): "dag_or_server",
    ("exchange.dag_status", "Name"): "dag",
    ("exchange.dag_status", "Servers"): "server",
    ("exchange.dag_status", "OperationalServers"): "server",
    ("exchange.dag_status", "PrimaryActiveManager"): "server",
    ("exchange.copy_status", "DatabaseName"): "db",
    ("exchange.copy_status", "MailboxServer"): "server",
    ("exchange.copy_status", "ActiveDatabaseCopy"): "server",
    ("exchange.certificates", "Subject"): "cert",
    ("exchange.certificates", "Issuer"): "cert",
    ("exchange.certificates", "Thumbprint"): "thumb",
    ("*", "server"): "server",
}
# kept as they are (enumerations, versions, counts, times, component names)
EXCH_SAFE_COLS = {
    "serialnumber", "msexchcurrentserverroles", "msexchactivationpreference", "objectclass",
    "admindisplayversion", "edition", "serverrole", "status", "state", "component",
    "contentindexstate", "deliverytype", "witnessshareinuse", "services", "mounted",
    "isselfsigned", "activationpreference", "messagecount", "copyqueuelength",
    "replayqueuelength", "databasesize", "availablenewmailboxspace",
}  # fmt: skip
# the configuration NC's own container names (Exchange's and AD's): never replaced
EXCH_BUILTIN_RDNS = {
    "configuration", "services", "microsoft exchange", "administrative groups",
    "exchange administrative group (fydibohf23spdlt)", "servers", "databases",
    "database availability groups", "sites", "default-first-site-name", "schema",
    "microsoft exchange autodiscover", "information store", "protocols",
}  # fmt: skip
# an RDN's class by its parent container (the configuration NC's Exchange layout)
_EXCH_DN_NAMES = [
    (cls, re.compile(rf"CN=((?:\\.|[^,])+),\s*CN={parent}(?=,|$)", re.I))
    for cls, parent in (
        ("org", r"Microsoft Exchange,\s*CN=Services"),
        ("server", r"Servers,\s*CN=Exchange Administrative Group"),
        ("db", r"Databases"),
        ("dag", r"Database Availability Groups"),
    )
]
_EXCH_BUILTIN_IN = re.compile(
    "|".join(re.escape(r) for r in sorted(EXCH_BUILTIN_RDNS, key=len, reverse=True)), re.I
)
EXCH_PLACEHOLDER_RE = re.compile(
    r"^(?:(?:org|dag|db|site|user|name|cert)-\d+|HOST-\d+|host-\d+\.example\.invalid|CN=cert-\d+|"
    r"0{32}[0-9A-F]{8})$"
)
_EXCH_PLACEHOLDER_IN = re.compile(
    r"(?:org|dag|db|site|user|name)-\d+|HOST-\d+|host-\d+\.example\.invalid|cert-\d+|"
    r"domain-\d+\.invalid|DC=example|DC=invalid"
)
# a DC value is words separated by spaces ([^,\s]+ / \s+ are disjoint), so it never overlaps the
# \s* around the commas: linear, no catastrophic backtracking (CodeQL py/redos)
_DC_VALUE = r"DC=[^,\s]+(?:\s+[^,\s]+)*"
_DC_SUFFIX_RE = re.compile(rf"(?:(?<=,)|^)\s*{_DC_VALUE}(?:\s*,\s*{_DC_VALUE})*\s*$", re.I)
# what may remain of a value once its names are placeholders: DN / address syntax, the queue
# words Exchange uses, Exchange's container names, version text
_EXCH_COMPOSITE_REST = re.compile(
    r"^(?:CN=|OU=|DC=|ncacn_ip_tcp:|ncacn_np:|ncacn_spx:|ncacn_vns_spp:|ncalrpc:|netbios:|"
    r"Version|Build|Submission|Poison|Message|Shadow|Unreachable|Domain|Configuration|Sites?|"
    r"Services|Microsoft|Exchange|Administrative|Groups?|FYDIBOHF23SPDLT|Servers|Databases|"
    r"Database|Availability|Default-First-Site-Name|[\s,\\/:._()\[\]\d-])*$",
    re.I,
)
EXCH_DOMAIN = "example.invalid"
EXCH_BASE_DN = "DC=example,DC=invalid"
NC_RELATIVE = {"configuration": "CN=Configuration", "schema": "CN=Schema,CN=Configuration",
               "domain": "", "rootdse": ""}  # fmt: skip


@dataclass
class ExchangeSanitizer:
    """Name maps shared by the LDAP rows and the cmdlet rows of one capture."""

    keep_text: bool = False
    base: Sanitizer = field(default_factory=Sanitizer)
    maps: dict[str, dict[str, str]] = field(
        default_factory=lambda: {
            k: {} for k in ("org", "server", "dag", "db", "user", "site", "cert", "thumb", "domain")
        }
    )
    _re: re.Pattern[str] | None = None
    _table: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.base.keep_text = self.keep_text

    # ---- pass 1
    def add(self, cls: str, v: Any) -> None:
        if not isinstance(v, str) or not v.strip():
            return
        v = v.strip()
        if EXCH_PLACEHOLDER_RE.match(v) or PLAIN_VALUE_RE.match(v) or _is_addr(v):
            return
        if cls == "dag_or_server":
            cls = "server" if v.lower() in self.maps["server"] else "dag"
        if cls == "server+" or (cls == "server" and "." in v and FQDN_RE.fullmatch(v)):
            short, _, dom = v.partition(".")
            if dom:
                self.add("domain", dom)
            self.add("server", short)
            if dom:  # the whole DNS name → the server's DNS placeholder
                self.maps["server"][v.lower()] = self._fqdn(short)
            return
        if cls == "cert":
            cn = re.match(r"^\s*CN=([^,]+)", v, re.I)
            key = v.lower()
            if key not in self.maps["cert"]:
                self.maps["cert"][key] = f"CN=cert-{self.base._next('cert')}"
            if cn and cn.group(1).lower() not in self.maps["cert"] and "." in cn.group(1):
                self.add("domain", cn.group(1).split(".", 1)[1])
            return
        if cls == "thumb":
            if v.lower() not in self.maps["thumb"]:
                self.maps["thumb"][v.lower()] = f"{self.base._next('thumb'):040X}"
            return
        if cls == "user":
            user, _, realm = v.partition("@")
            if "\\" in user:
                user = user.split("\\")[-1]
            if realm:
                self.add("domain", realm.lower())
            v = user
        if cls == "domain":
            v = v.lower().rstrip(".")
            if v.endswith(".invalid") or "." not in v:
                return
        table = self.maps[cls]
        if v.lower() not in table:
            n = self.base._next(cls)
            table[v.lower()] = {
                "org": f"org-{n}", "server": f"HOST-{n}", "dag": f"dag-{n}", "db": f"db-{n}",
                "user": f"user-{n}", "site": f"site-{n}", "domain": f"domain-{n}.invalid",
            }[cls]  # fmt: skip

    def _fqdn(self, short: str) -> str:
        return f"{self.maps['server'][short.lower()].lower()}.{EXCH_DOMAIN}"

    def collect_ldap(self, queries: Mapping[str, Any]) -> None:
        for t in queries.values():
            cls = EXCH_LDAP_CLASS.get(str(t.get("object_class") or "").lower())
            for row in t["rows"]:
                if cls:
                    for col in ("name", "cn"):
                        self.add(cls, row.get(col))
                    rdn = re.match(r"^\s*CN=((?:\\.|[^,])+)", str(row.get("dn") or ""), re.I)
                    if rdn:
                        self.add(cls, rdn.group(1))
                for v in _items(row.get("networkAddress")):
                    m = re.match(r"^ncacn_ip_tcp:(.+)$", str(v))
                    if m:
                        self.add("server+", m.group(1))
                for v in row.values():  # names by their place in any DN (dn, links)
                    for x in _items(v):
                        if isinstance(x, str) and "CN=" in x.upper():
                            for cls, rx in _EXCH_DN_NAMES:
                                for m in rx.finditer(x):
                                    self.add(cls, m.group(1))

    def collect_psrp(self, queries: Mapping[str, Any]) -> None:
        for t in queries.values():
            ref = t.get("ref") or ""
            for row in t["rows"]:
                for col, v in row.items():
                    cls = EXCH_PSRP_NAME_COLS.get((ref, col)) or EXCH_PSRP_NAME_COLS.get(("*", col))
                    if not cls:
                        continue
                    for x in _items(v):
                        self.add(cls, x)
                site = row.get("Site")
                if isinstance(site, str) and "/" in site:
                    dom, *_, last = site.split("/")
                    self.add("domain", dom)
                    if last.lower() not in EXCH_BUILTIN_RDNS:
                        self.add("site", last)
                for x in _items(row.get("CertificateDomains")):
                    if isinstance(x, str) and "." in x:
                        self.base._host(x)

    # ---- pass 2
    def compile(self) -> None:
        table: dict[str, str] = {}
        for cls in ("site", "user", "cert", "thumb", "dag", "db", "org", "domain", "server"):
            table.update({k: v for k, v in self.maps[cls].items() if v})
        self._table = table
        # certificate subjects / thumbprints match whole values only (a subject `CN=EX01` is not
        # the server's RDN inside a DN)
        whole_only = {*self.maps["cert"], *self.maps["thumb"]}
        names = sorted((n for n in table if len(n) >= MIN_NAME and n not in whole_only),
                       key=len, reverse=True)  # fmt: skip
        self._re = (
            re.compile(
                "|".join(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])" for n in names),
                re.I,
            )
            if names
            else None
        )

    def text(self, s: str) -> str:
        if self._re is not None:
            s = self._re.sub(lambda m: self._table[m.group(0).lower()], s)
        s = _DC_SUFFIX_RE.sub(EXCH_BASE_DN, s)
        return self.base.text(s)

    def value(self, col: str, v: Any) -> Any:
        if v is None or isinstance(v, bool | int | float):
            return v
        if not isinstance(v, str):
            return v
        if v.startswith("[") and v.endswith("]"):
            try:
                items = json.loads(v)
            except ValueError:
                items = None
            if isinstance(items, list):
                return json.dumps([self.value(col, x) for x in items], ensure_ascii=False)
        key = v.strip().lower()
        if key in self._table:
            return self._table[key]
        if UUID_RE.fullmatch(v.strip()):
            return self.base.text(v)
        if _is_addr(v.strip()):
            return self.base.text(v)
        if FQDN_RE.fullmatch(v.strip()) and not v.strip().lower().endswith(".invalid"):
            return self.base._host(v.strip())  # a whole DNS name → one host placeholder
        low = col.lower()
        if ISO_TIME_RE.match(v) or PLAIN_VALUE_RE.match(v):
            return v
        out = self.text(v)
        if low in EXCH_SAFE_COLS:  # an enumeration / version / count: kept, names in it replaced
            return out
        rest = _EXCH_BUILTIN_IN.sub("", _EXCH_PLACEHOLDER_IN.sub("", out))
        if _EXCH_COMPOSITE_REST.match(rest):
            return out  # a composite of names (a DN, `db-1\\HOST-2`, `ncacn_ip_tcp:host-…`)
        if self.keep_text:
            return out
        return _redacted(v)

    def rows(self, rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [{c: self.value(c, v) for c, v in r.items()} for r in rows]

    def originals(self) -> list[str]:
        return [k for t in self.maps.values() for k in t] + self.base.originals()


def _items(v: Any) -> list[Any]:
    """A cell's values: a JSON list (multi-valued attribute, list property) or one value."""
    if isinstance(v, str) and v.startswith("[") and v.endswith("]"):
        try:
            items = json.loads(v)
        except ValueError:
            return [v]
        return items if isinstance(items, list) else [v]
    return [] if v is None else [v]


def exchange_directory(ldap: Mapping[str, Any]) -> dict[str, Any]:
    """The sanitised LDAP rows as a fake-AD directory (`tests/sim/ldap/fake_ad.py` `objects:`):
    each row an object under its naming context, its query's object class added, GUIDs binary,
    multi-valued cells as lists. The bind user is the test's own."""
    objects: dict[str, dict[str, Any]] = {}
    for t in ldap.values():
        nc = NC_RELATIVE.get(str(t.get("naming_context") or ""), "")
        oc = t.get("object_class")
        for row in t["rows"]:
            dn = str(row.get("dn") or "")
            rel = ",".join(x for x in (dn, nc) if x)
            if not rel:
                continue
            o = objects.setdefault(rel.lower(), {"dn": rel, "attrs": {}})
            attrs = o["attrs"]
            classes = attrs.setdefault("objectClass", ["top"])
            if oc and oc not in classes:
                classes.append(oc)
            for col, v in row.items():
                if col == "dn" or v is None:
                    continue
                vals = _items(v)
                if col.lower().endswith("guid"):
                    vals = [
                        {"guid": x} for x in vals if isinstance(x, str) and UUID_RE.fullmatch(x)
                    ]
                elif col.lower() == "objectclass":
                    for x in vals:
                        if x not in classes:
                            classes.append(x)
                    continue
                else:
                    vals = [("TRUE" if x else "FALSE") if isinstance(x, bool) else x for x in vals]
                attrs[col] = vals if len(vals) != 1 else vals[0]
    return {"domain": EXCH_DOMAIN, "base_dn": EXCH_BASE_DN, "objects": list(objects.values())}


def exchange_document(
    ldap: Mapping[str, Any],
    cmdlets: Mapping[str, Any],
    queries: list[dict[str, Any]],
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    users: Iterable[str] = (),
) -> dict[str, Any]:
    """The capture file of an `ldap` binding (served by tests/sim/ldap/fake_ad.py --capture and
    tests/sim/psrp/stub.py --capture)."""
    s = ExchangeSanitizer(keep_text=keep_text)
    for u in users:
        s.add("user", u)
    s.collect_ldap(ldap)
    s.collect_psrp(cmdlets)
    for h in hosts:  # the organisation device's own name / host
        if h and not _is_addr(h):
            s.add("server+" if "." in h else "org", h)
    s.compile()
    clean_ldap = {qid: {**t, "base": [[a, s.value("base", v)] for a, v in t.get("base") or []],
                        "rows": s.rows(t["rows"])} for qid, t in ldap.items()}  # fmt: skip
    clean_psrp = {qid: {**t, "rows": s.rows(t["rows"])} for qid, t in cmdlets.items()}
    versions = sorted(
        {str(r.get("serialNumber")) for t in clean_ldap.values() for r in t["rows"]
         if r.get("serialNumber")}
        | {str(r.get("AdminDisplayVersion")) for t in clean_psrp.values() for r in t["rows"]
           if r.get("AdminDisplayVersion")}
    )  # fmt: skip
    text_note = (
        "FREE TEXT KEPT (--keep-free-text): review it before the file leaves the site"
        if keep_text
        else "text with no known meaning is replaced by its length class"
    )
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding (Exchange "
            f"organisation: LDAP{' and management cmdlets' if clean_psrp else ''}), captured "
            f"{today}. Organisation, server, DAG, database, site and user names, certificate "
            f"subjects, thumbprints, GUIDs, addresses and the domain are replaced by placeholders; "
            f"{text_note}; queries are named by id and cmdlets by allow-list ref only; no filter, "
            "credential, host or directory server. Serve it with tests/sim/ldap/fake_ad.py "
            "--capture FILE (and tests/sim/psrp/stub.py --capture FILE)."
        ),
        "format": FORMAT,
        "source": LDAP_SOURCE,
        "free_text": "kept" if keep_text else "redacted",
        "release": versions[-1] if versions else None,
        "versions": versions,
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "queries": [{k: q.get(k) for k in ("id", "kind", "status", "rows")} for q in queries],
        "ldap": clean_ldap,
        "cmdlets": clean_psrp,
        "directory": exchange_directory(clean_ldap),
    }


async def capture_exchange(
    ldap_session: Any,
    psrp_session: Any | None,
    queries: list[Any],
    ctx: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    hosts: Iterable[str] = (),
    users: Iterable[str] = (),
) -> dict[str, Any]:
    """Runs each `ldap_read` `ResolvedQuery` once on an open `LdapSession` and, with a
    `psrp_session` (its member servers already bound, `bind_job`), each `mgmt_cmdlet` query once
    in one pass; returns the capture document. The PSRP pass is always closed here; the sessions
    themselves are not."""
    from netmon.infra import kinds
    from netmon.infra.psrp import catalog

    by_kind = {
        k: [q for q in queries if q.kind == k] for k in LDAP_KINDS
    }  # ldap_read first: the cmdlets' identifiers come from the same organisation
    ldap: dict[str, Any] = {}
    cmdlets: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    for kind, session in (("ldap_read", ldap_session), ("mgmt_cmdlet", psrp_session)):
        qs = by_kind[kind]
        if not qs:
            continue
        if session is None:
            out += [{"id": q.query_id, "kind": kind, "status": "skipped", "rows": 0} for q in qs]
            continue
        try:
            prep = getattr(session, "prepare_job", None)
            if prep is not None:
                await prep(qs, ctx)
            spec = kinds.get(kind)
            for q in qs:
                res = await spec.execute(session, q, ctx)  # type: ignore[union-attr]
                out.append({"id": q.query_id, "kind": kind, "status": res.status,
                            "rows": len(res.rows) if res.status == "ok" else 0})  # fmt: skip
                if res.status != "ok":
                    continue
                if kind == "ldap_read":
                    f = q.fields
                    ldap[q.query_id] = {
                        "naming_context": f.get("naming_context"),
                        "base": [list(x) for x in f.get("base") or []],
                        "scope": f.get("scope"),
                        "object_class": f.get("object_class"),
                        "attributes": list(f.get("attributes") or []),
                        "rows": [dict(r) for r in res.rows],
                    }
                else:
                    ref = str(q.fields.get("ref"))
                    entry = catalog.CATALOG.get(ref)
                    cmdlets[q.query_id] = {
                        "ref": ref,
                        "cmdlet": entry.cmdlet if entry is not None else None,
                        "for_each_member": bool(q.fields.get("for_each_member")),
                        "rows": [dict(r) for r in res.rows],
                    }
        finally:
            end = getattr(session, "end_pass", None) if kind == "mgmt_cmdlet" else None
            if end is not None:
                await end()  # the runspace pool is closed after the pass, also on error
    return exchange_document(
        ldap, cmdlets, out, template=template, today=today, keep_text=keep_text, hosts=hosts,
        users=users,
    )  # fmt: skip


# ------------------------------------------------------------------ [infra-S7] S7-Q5 SharePoint
# `sharepoint_server` (winrm): the S3 capture with `SharePointWinrmSanitizer`. `sharepoint_farm`
# (http): every `web_app` / `web_app_cert` query once on the farm device, every `each_member` query
# once on each member device (no credential, the runtime's rule NL-1); the request's status, its
# allow-listed response headers and TLS fields, the certificate fields; sanitised by ONE
# `SharePointHttpSanitizer`. The document is also a sites file of tests/sim/sharepoint_http.py.
SP_SERVER_TEMPLATE = "sharepoint_server"
SP_FARM_TEMPLATE = "sharepoint_farm"
SP_HTTP_SOURCE = "sharepoint_http"
SP_HTTP_KINDS = ("http_get", "probe")
SP_FARM_NAME = "farm-1"  # the mock's farm name of a capture (one farm per file)
# an IIS site of a SharePoint web application: `SharePoint - intranet.example.com443`
SP_SITE_RE = re.compile(
    r"^SharePoint - (?P<host>(?:[A-Za-z0-9-]+\.)+[A-Za-z][A-Za-z0-9-]*?)(?P<port>\d{1,5})?$"
)
SP_W3SVC_RE = re.compile(r"^Win32_Perf(?:Formatted|Raw)Data_W3SVC_WebService$")
# the registry.sharepoint_setup values kept (version text, MinRole name, the farm GUID replaced)
SP_REG_VALUES = {"version", "serverrole", "id"}
SP_REG_KEY_RE = re.compile(r"\\Web Server Extensions\\\d+\.0(?:\\WSS|\\Secure\\ConfigDb)?$", re.I)
SP_APP_PLACEHOLDER_RE = re.compile(r"^webapp[-_](\d+)(?:\.example\.invalid)?$", re.I)
# first labels that name nothing (not replaced as a web application's short name)
SP_GENERIC_LABELS = {"www", "sharepoint", "sites", "web", "portal-0"}
SP_MIN_LABEL = 3
SP_CERT_FIELDS = ("subject_cn", "issuer_cn", "not_after", "days_left", "san", "sha256",
                  "chain_ok", "name_ok")  # fmt: skip
SP_ROW_FIELDS = ("alive", "status_code", "tls_ok", "tls_error", "keyword")
SP_EXPIRING_DAYS = 30  # a certificate this close to its end replays as the mock's `expiring`


@dataclass
class SpApps:
    """The farm's web applications: host → n (`webapp-n.example.invalid`), item id → n
    (`webapp_n`), first label → n (`webapp-n`); replaced inside any text (a host followed by a
    port's digits too)."""

    hosts: dict[str, int] = field(default_factory=dict)
    ids: dict[str, int] = field(default_factory=dict)
    labels: dict[str, int] = field(default_factory=dict)
    keywords: dict[str, int] = field(default_factory=dict)
    n: int = 0
    _re: re.Pattern[str] | None = None
    _table: dict[str, str] = field(default_factory=dict)

    def _num(self, v: str) -> int | None:
        m = SP_APP_PLACEHOLDER_RE.match(v)
        if m:
            self.n = max(self.n, int(m.group(1)))
            return int(m.group(1))
        return None

    def add(self, host: Any, item_id: Any = None) -> int | None:
        """The web application's number (a placeholder keeps its own)."""
        h = str(host or "").strip().lower().rstrip(".")
        if not h:
            return None
        n = self._num(h)
        if n is None:
            if h not in self.hosts:
                self.n += 1
                self.hosts[h] = self.n
            n = self.hosts[h]
            label = h.split(".", 1)[0]
            if (
                "." in h
                and len(label) >= SP_MIN_LABEL
                and label not in SP_GENERIC_LABELS
                and label not in self.labels
            ):
                self.labels[label] = n
        if isinstance(item_id, str) and item_id and self._num(item_id) is None:
            self.ids.setdefault(item_id, n)
        self._re = None
        return n

    def keyword(self, text_: Any, n: int | None) -> str:
        """An item's keyword → `keyword-<n>` (config text that may name the site)."""
        if not isinstance(text_, str) or not text_:
            return ""
        if re.match(r"^keyword-\d+$", text_):
            return text_
        if text_ not in self.keywords:
            self.keywords[text_] = n or (len(self.keywords) + 1)
        return f"keyword-{self.keywords[text_]}"

    def host(self, h: Any) -> str:
        v = str(h or "").strip().lower().rstrip(".")
        n = self._num(v)
        if n is None:
            n = self.add(v)
        return f"webapp-{n}.example.invalid"

    def item(self, item_id: str) -> str:
        """An item id → `webapp_<n>` (the param's id grammar has no `-`)."""
        n = self._num(item_id)
        if n is None:
            n = self.ids.get(item_id)
        if n is None:
            self.n += 1
            n = self.ids[item_id] = self.n
        return f"webapp_{n}"

    def compile(self) -> None:
        table = {h: f"webapp-{n}.example.invalid" for h, n in self.hosts.items()}
        short = {x: f"webapp-{n}" for x, n in self.labels.items()}
        short.update({x.lower(): f"webapp-{n}" for x, n in self.ids.items() if len(x) >= MIN_NAME})
        parts = [rf"(?<![A-Za-z0-9_.-]){re.escape(h)}(?![A-Za-z_.-])"
                 for h in sorted(table, key=len, reverse=True)]  # fmt: skip
        parts += [rf"(?<![A-Za-z0-9_]){re.escape(x)}(?![A-Za-z0-9_])"
                  for x in sorted(short, key=len, reverse=True)]  # fmt: skip
        # a placeholder stays itself (a capture captured again), also with a port's digits after it
        parts.append(r"(?<![A-Za-z0-9_.-])webapp-\d+\.example\.invalid(?![A-Za-z_.-])")
        self._table = {**short, **table}
        self._re = re.compile("|".join(parts), re.I)

    def protect(self, s: str) -> tuple[str, list[str]]:
        """`s` with every web-application name as a token (`\\x01n\\x01`), and the tokens."""
        if self._re is None:
            self.compile()
        assert self._re is not None
        toks: list[str] = []

        def tok(m: re.Match[str]) -> str:
            toks.append(self._table.get(m.group(0).lower(), m.group(0)))
            return f"\x01{len(toks) - 1}\x01"

        return self._re.sub(tok, s), toks

    @staticmethod
    def restore(s: str, toks: list[str]) -> str:
        return re.sub("\x01(\\d+)\x01", lambda m: toks[int(m.group(1))], s) if toks else s

    def originals(self) -> list[str]:
        return [*self.hosts, *self.ids, *self.labels, *self.keywords]


@dataclass
class SharePointWinrmSanitizer(WinrmSanitizer):
    """[infra-S7] a `sharepoint_server` capture: the S3 sanitiser, plus the farm's web
    applications (from the IIS site instances) and the `registry.sharepoint_setup` values."""

    apps: SpApps = field(default_factory=SpApps)

    def collect(self, classes: Mapping[str, Any]) -> None:
        super().collect(classes)
        for ns in sorted(classes):
            for cls in sorted(classes[ns]):
                if not SP_W3SVC_RE.match(cls):
                    continue
                for r in classes[ns][cls]["instances"]:
                    m = SP_SITE_RE.match(str(r.get("Name") or ""))
                    if m:
                        self.apps.add(m["host"])

    def text(self, s: str) -> str:
        s, toks = self.apps.protect(s)
        return self.apps.restore(super().text(s), toks)

    def _reg_value(self, key: str, name: str, x: Any) -> Any:
        if (
            isinstance(x, str)
            and x
            and name.lower() in SP_REG_VALUES
            and SP_REG_KEY_RE.search(key)
            and not PLAIN_VALUE_RE.match(x)
        ):
            return self.text(x)  # version text, MinRole name, the farm GUID → its placeholder
        return super()._reg_value(key, name, x)

    def originals(self) -> list[str]:
        return [*super().originals(), *self.apps.originals()]


@dataclass
class SpRequest:
    """One web-application request (`http_get`) or certificate read (`probe` `tls_cert`) as
    the kind saw it: the HTTP status and allow-listed headers (from the recorded answer), the
    row's TLS fields; `cert` the certificate fields."""

    query: str
    kind: str
    via: str
    vhost: str | None
    scheme: str | None
    path: str | None
    status: str
    status_code: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    row: dict[str, Any] = field(default_factory=dict)
    cert: dict[str, Any] | None = None


class _HttpTap:
    """Records the allow-listed answer headers of the vhost GETs (`http_get._send`) while a
    capture runs; nothing else of the answer (no body, no other header)."""

    def __init__(self) -> None:
        self.answers: list[tuple[int, dict[str, str]]] = []

    @contextlib.contextmanager
    def installed(self) -> Iterator[None]:
        from netmon.infra import denylist
        from netmon.infra.kinds import http_get

        orig = http_get._send  # noqa: SLF001

        async def send(*a: Any, **kw: Any) -> Any:
            ans = await orig(*a, **kw)
            hdrs: dict[str, str] = {}
            for k in ans.headers.keys():  # noqa: SIM118 - httpx.Headers
                canon = denylist.http_response_header(k)
                if canon is not None and canon not in hdrs:
                    v = http_get.header_value(ans.headers, canon)
                    if v is not None:
                        hdrs[canon] = v
            self.answers.append((int(ans.status), hdrs))
            return ans

        http_get._send = send  # noqa: SLF001
        try:
            yield
        finally:
            http_get._send = orig  # noqa: SLF001


def _sp_item(query_id: str) -> tuple[str, str | None]:
    base, sep, item = query_id.partition("__")
    return base, (item if sep else None)


@dataclass
class SharePointHttpSanitizer:
    """One map per name class for a `sharepoint_farm` capture: member servers → `HOST-n` (DNS
    `host-n.example.invalid`), the farm device → `farm-n`, web applications → `webapp-n`, other
    DNS names → `name-n.example.invalid`, issuers → `issuer-n`, fingerprints → hex placeholders;
    GUIDs and addresses as the S2 sanitiser."""

    keep_text: bool = False
    base: Sanitizer = field(default_factory=Sanitizer)
    apps: SpApps = field(default_factory=SpApps)
    servers: dict[str, str] = field(default_factory=dict)
    farms: dict[str, str] = field(default_factory=dict)
    others: dict[str, str] = field(default_factory=dict)
    issuers: dict[str, str] = field(default_factory=dict)
    thumbs: dict[str, str] = field(default_factory=dict)
    _re: re.Pattern[str] | None = None
    _table: dict[str, str] = field(default_factory=dict)

    def _next(self, prefix: str) -> int:
        return self.base._next(prefix)  # noqa: SLF001

    def server(self, name: Any) -> None:
        """A member server's name (a DNS name: its short name and the whole name)."""
        v = str(name or "").strip().rstrip(".")
        if not v or _is_addr(v) or re.match(r"^HOST-\d+$", v):
            return
        short = v.split(".", 1)[0].lower() if FQDN_RE.fullmatch(v) else v.lower()
        if short not in self.servers:
            self.servers[short] = f"HOST-{self._next('server')}"
        if "." in v and FQDN_RE.fullmatch(v):
            self.servers[v.lower()] = f"{self.servers[short].lower()}.example.invalid"

    def farm(self, name: Any) -> None:
        v = str(name or "").strip().rstrip(".")
        if not v or _is_addr(v) or re.match(r"^farm-\d+$", v) or v.lower() in self.farms:
            return
        n = self._next("farm")
        self.farms[v.lower()] = f"farm-{n}"
        if FQDN_RE.fullmatch(v) and not v.lower().endswith(".invalid"):
            self.farms[v.lower()] = f"farm-{n}.example.invalid"
            self.farms.setdefault(v.split(".", 1)[0].lower(), f"farm-{n}")

    def compile(self) -> None:
        self.apps.compile()
        self._table = {**self.farms, **self.servers}
        names = sorted((n for n in self._table if len(n) >= MIN_NAME), key=len, reverse=True)
        self._re = (
            re.compile(
                "|".join(rf"(?<![A-Za-z0-9_.-]){re.escape(n)}(?![A-Za-z0-9_-])" for n in names),
                re.I,
            )
            if names
            else None
        )

    def _other(self, v: str) -> str:
        if v.lower().endswith(".invalid"):
            return v
        key = v.lower()
        if key not in self.others:
            self.others[key] = f"name-{self._next('other')}.example.invalid"
        return self.others[key]

    def text(self, s: str) -> str:
        s, toks = self.apps.protect(s)
        if self._re is not None:
            s = self._re.sub(lambda m: self._table[m.group(0).lower()], s)
        s = UUID_RE.sub(self.base._uuid, s)  # noqa: SLF001
        s = IPV4_RE.sub(self.base._v4, s)  # noqa: SLF001
        s = IPV6_RE.sub(self.base._v6, s)  # noqa: SLF001
        s = EMAIL_RE.sub("user@example.invalid", s)
        s = FQDN_RE.sub(lambda m: self._other(m.group(0)), s)
        return self.apps.restore(s, toks)

    def member(self, v: str) -> str:
        """A member device's placeholder: always the short `HOST-n`."""
        if re.match(r"^HOST-\d+$", v):
            return v
        short = (
            v.strip().rstrip(".").split(".", 1)[0].lower() if FQDN_RE.fullmatch(v) else v.lower()
        )
        return self.servers.get(short) or str(self.text(v))

    def name(self, v: Any) -> Any:
        """A device name or host (a member's or the farm's) as one value."""
        if not isinstance(v, str) or not v:
            return v
        key = v.strip().rstrip(".").lower()
        if key in self._table:
            return self._table[key]
        return self.text(v)

    def query_id(self, qid: str) -> str:
        base, item = _sp_item(qid)
        return f"{base}__{self.apps.item(item)}" if item else qid

    def issuer(self, v: Any) -> Any:
        if not isinstance(v, str) or not v:
            return v
        if re.match(r"^issuer-\d+$", v) or v.lower() in self.servers or v.lower() in self.farms:
            return self.name(v)
        if v not in self.issuers:
            self.issuers[v] = f"issuer-{self._next('issuer')}"
        return self.issuers[v]

    def thumb(self, v: Any) -> Any:
        if not isinstance(v, str) or not v:
            return v
        key = v.lower().replace(":", "")
        if re.match(r"^0{40}[0-9a-f]{24}$", key):
            return key
        if key not in self.thumbs:
            self.thumbs[key] = f"{self._next('thumb'):064x}"
        return self.thumbs[key]

    def cert(self, c: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: c.get(k) for k in SP_CERT_FIELDS}
        for k in ("subject_cn", "san"):
            out[k] = self.text(out[k]) if isinstance(out[k], str) else out[k]
        out["issuer_cn"] = self.issuer(out["issuer_cn"])
        out["sha256"] = self.thumb(out["sha256"])
        return out

    def originals(self) -> list[str]:
        return [*self.servers, *self.farms, *self.others, *self.issuers, *self.thumbs,
                *self.apps.originals(), *self.base.originals()]  # fmt: skip


def _cert_variant(cert: Mapping[str, Any] | None, tls_error: Any) -> str:
    """The mock's certificate variant that replays what was seen."""
    if cert:
        days = cert.get("days_left")
        if cert.get("chain_ok") in (0, False):
            return "expired" if isinstance(days, int | float) and days < 0 else "self_signed"
        if cert.get("name_ok") in (0, False):
            return "wrong_name"
        if isinstance(days, int | float):
            return "expired" if days < 0 else "expiring" if days <= SP_EXPIRING_DAYS else "valid"
        return "valid"
    return {"chain": "self_signed", "name": "wrong_name", "expired": "expired"}.get(
        str(tls_error), "valid"
    )


def _int_header(h: Mapping[str, str], name: str) -> int | None:
    v = h.get(name)
    try:
        return int(str(v)) if v is not None else None
    except ValueError:
        return None


def sharepoint_sites(
    requests: list[dict[str, Any]],
    params: Mapping[str, Any],
    members: list[str],
    farm_host: str,
    farm_id: str | None,
) -> dict[str, Any]:
    """The sanitised requests as the HTTP mock's farm (`http_sites.json` format): per vhost the
    farm address's answer (status, health score, server time, certificate variant, keyword) and
    each member's where it differs."""
    by_item = {w["id"]: w for w in params.get("web_apps") or []}
    vhosts: dict[str, Any] = {}
    headers: dict[str, str] = {}
    health_on: set[int] = set()
    for r in requests:
        if r["kind"] != "http_get" or r.get("status_code") is None:
            continue
        h = r["headers"]
        if "MicrosoftSharePointTeamServices" in h:
            headers.setdefault(
                "MicrosoftSharePointTeamServices", h["MicrosoftSharePointTeamServices"]
            )
        if "X-SharePointHealthScore" in h:
            health_on.add(int(r["status_code"]))
    for item_id, w in by_item.items():
        mine = [r for r in requests if _sp_item(r["query"])[1] == item_id]
        cert = next((r.get("cert") for r in mine if r["kind"] == "probe" and r.get("cert")), None)
        gets = [r for r in mine if r["kind"] == "http_get"]
        farm = next((r for r in gets if r["via"] == "farm" and r.get("status_code")), None)
        first = farm or next((r for r in gets if r.get("status_code")), None)
        tls_error = next((r["row"].get("tls_error") for r in gets if r["row"].get("tls_error")),
                         None)  # fmt: skip

        def answer(r: Mapping[str, Any]) -> dict[str, Any]:
            return {"status": r["status_code"],
                    "health": _int_header(r["headers"], "X-SharePointHealthScore"),
                    "duration_ms": _int_header(r["headers"], "SPRequestDuration") or 0}  # fmt: skip

        main = answer(first) if first else {"status": 200, "health": None, "duration_ms": 0}
        per_server = {}
        for r in gets:
            if r["via"] != "farm" and r.get("status_code") is not None:
                a = answer(r)
                if a != main:
                    per_server[r["via"]] = a
        kw = w.get("keyword") or None
        found = any(r["row"].get("keyword") == 1 for r in gets)
        vhosts[w["host"]] = {
            "id": item_id,
            "scheme": w.get("scheme") or "https",
            "cert": _cert_variant(cert, tls_error)
            if (w.get("scheme") or "https") == "https"
            else None,
            **main,
            "keyword": kw if found else None,
            "per_server": per_server,
        }
    return {
        "version": "captured",
        "farm_id": farm_id,
        "lb": farm_host,
        "servers": {m: f"{m.lower()}.example.invalid" for m in members},
        "headers": {"Server": "Microsoft-IIS/10.0", **headers},
        "health_on": sorted(health_on),
        "vhosts": vhosts,
    }


def sharepoint_farm_document(
    requests: list[SpRequest],
    queries: list[dict[str, Any]],
    fields: Mapping[str, Mapping[str, Any]],
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    farm: tuple[str, str] = ("", ""),
    members: Sequence[tuple[str, str]] = (),
    farm_id: str | None = None,
) -> dict[str, Any]:
    """The capture file of a `sharepoint_farm` binding. `fields`: query id → its resolved fields
    (vhost, scheme, path, expect_status, the keyword of `extract`); `farm` / `members`: (name,
    host) of the farm device and of each member device."""
    s = SharePointHttpSanitizer(keep_text=keep_text)
    items: dict[str, dict[str, Any]] = {}
    for qid, f in fields.items():
        base, item = _sp_item(qid)
        if item is None:
            continue
        n = s.apps.add(f.get("vhost"), item)
        w = items.setdefault(item, {"host": f.get("vhost"), "n": n, "via_farm": False,
                                    "via_members": False, "cert": False})  # fmt: skip
        if base == "web_app":
            w["via_farm"] = True
        elif base == "web_app_members":
            w["via_members"] = True
        elif base == "web_app_cert":
            w["cert"] = True
        if base in ("web_app", "web_app_members"):
            w.setdefault("scheme", f.get("scheme") or "https")
            w.setdefault("path", f.get("path") or "/")
            w.setdefault("expect_status", [str(x) for x in f.get("expect_status") or []])
            kw = next((e.get("contains") for e in f.get("extract") or [] if "contains" in e), "")
            w.setdefault("keyword", kw if isinstance(kw, str) else "")
    s.farm(farm[0])
    s.farm(farm[1])
    for name, host in members:
        s.server(name)
        s.server(host)
    s.compile()
    if farm_id:
        s.base.text(farm_id)  # the farm GUID first: `…-000000000001`
    params = {"web_apps": [
        {"id": s.apps.item(i), "host": s.apps.host(w["host"]), "scheme": w.get("scheme", "https"),
         "path": s.text(str(w.get("path", "/"))), "expect_status": w.get("expect_status") or [],
         "keyword": s.apps.keyword(w.get("keyword"), w["n"]), "via_farm": w["via_farm"],
         "via_members": w["via_members"], "cert": w["cert"]}
        for i, w in items.items()
    ]}  # fmt: skip
    clean: list[dict[str, Any]] = []
    for r in requests:
        row = {k: r.row.get(k) for k in SP_ROW_FIELDS if k in r.row}
        clean.append({
            "query": s.query_id(r.query),
            "kind": r.kind,
            "via": "farm" if r.via == "farm" else s.member(r.via),
            "vhost": s.apps.host(r.vhost) if r.vhost else None,
            "scheme": r.scheme,
            "path": s.text(r.path) if r.path else r.path,
            "status": r.status,
            "status_code": r.status_code,
            "headers": {k: s.text(v) for k, v in sorted(r.headers.items())},
            "row": row,
            "cert": s.cert(r.cert) if r.cert else None,
        })  # fmt: skip
    farm_ph = str(s.name(farm[0]) or SP_FARM_NAME)
    member_ph = [s.member(n) for n, _h in members]
    fid = s.base.text(farm_id) if farm_id else None
    sites = sharepoint_sites(clean, params, member_ph, f"{farm_ph.split('.')[0]}.example.invalid",
                             fid)  # fmt: skip
    return {
        "_comment": (
            f"NetworkMonitor infra-capture of a {template.get('id')} binding (SharePoint web "
            f"applications over HTTP), captured {today}. Server, farm and web-application host "
            "names, item ids, keywords, the farm id and other GUIDs, addresses, other DNS names, "
            "certificate issuers and fingerprints are replaced by placeholders; only the HTTP "
            "status, allow-listed response headers, TLS and certificate fields are kept; no body, "
            "request header, credential, port or address. Serve it with "
            f"tests/sim/sharepoint_http.py --sites FILE --farm {SP_FARM_NAME}."
        ),
        "format": FORMAT,
        "source": SP_HTTP_SOURCE,
        "free_text": "kept" if keep_text else "redacted",
        "captured_at": today,
        "template": {"id": template.get("id"), "version": template.get("version")},
        "queries": [
            {
                **{k: q.get(k) for k in ("id", "kind", "status", "rows")},
                "id": s.query_id(str(q.get("id"))),
            }
            for q in queries
        ],  # fmt: skip
        "farm": {"name": farm_ph, "farm_id": fid, "members": member_ph},
        "params": params,
        "requests": clean,
        "farms": {SP_FARM_NAME: sites},
    }


async def capture_sharepoint_farm(
    farm_session: Any,
    members: list[tuple[str, Any]],
    queries: list[Any],
    each_member: set[str],
    ctx: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool = False,
    farm: tuple[str, str] = ("", ""),
    member_hosts: Mapping[str, str] | None = None,
    farm_id: str | None = None,
) -> dict[str, Any]:
    """Runs each `http_get` / `probe` `ResolvedQuery` of a farm binding once: an `each_member`
    query on every open member session (`members`: (device name, session), no credential), the
    others on `farm_session`; returns the capture document. The sessions are not closed here."""
    from netmon.infra import kinds

    tap = _HttpTap()
    reqs: list[SpRequest] = []
    out: list[dict[str, Any]] = []
    with tap.installed():
        for q in queries:
            targets = members if q.query_id in each_member else [("farm", farm_session)]
            if not targets:
                out.append({"id": q.query_id, "kind": q.kind, "status": "skipped", "rows": 0})
                continue
            n_rows, statuses = 0, []
            for via, sess in targets:
                before = len(tap.answers)
                res = await kinds.get(q.kind).execute(sess, q, ctx)  # type: ignore[union-attr]
                statuses.append(res.status)
                n_rows += len(res.rows) if res.status == "ok" else 0
                row = dict(res.rows[0]) if res.status == "ok" and res.rows else {}
                ans = tap.answers[before:]
                f = q.fields
                r = SpRequest(query=q.query_id, kind=q.kind, via=via, vhost=f.get("vhost"),
                              scheme=(f.get("scheme") or "https") if q.kind == "http_get" else None,
                              path=f.get("path") if q.kind == "http_get" else None,
                              status=res.status)  # fmt: skip
                if q.kind == "http_get":
                    r.status_code = ans[-1][0] if ans else None
                    r.headers = dict(ans[-1][1]) if ans else {}
                    r.row = row
                elif row:
                    r.cert = {k: row.get(k) for k in SP_CERT_FIELDS}
                reqs.append(r)
            status = "ok" if "ok" in statuses else (statuses[0] if statuses else "skipped")
            out.append({"id": q.query_id, "kind": q.kind, "status": status, "rows": n_rows})
    hosts = dict(member_hosts or {})
    return sharepoint_farm_document(
        reqs, out, {q.query_id: dict(q.fields) for q in queries}, template=template, today=today,
        keep_text=keep_text, farm=farm,
        members=[(name, hosts.get(name, "")) for name, _s in members], farm_id=farm_id,
    )  # fmt: skip


async def _capture_sharepoint_farm_binding(
    session: Any,
    binding_id: int,
    device: Any,
    snap: Mapping[str, Any],
    queries: list[Any],
    ctx: Any,
    make: Callable[..., Any],
    opener: Any,
    handles: Any,
    blocked: Any,
    *,
    today: str,
    keep_text: bool,
) -> dict[str, Any]:
    """[infra-S7] the farm device's runner (its `http_api` credential: trust only, a vhost never
    sends a credential) and one runner per member device with **no** credential (NL-1), the
    members as the runtime takes them (`member_of` through this binding, enabled, by name; the
    cap `infra_each_member_requests_max` on the member requests)."""
    from sqlalchemy import text as sa_text

    from netmon.infra import kinds
    from netmon.infra.collector.interface import DeviceRef
    from netmon.infra.sharepoint import checks
    from netmon.services import settings as settings_svc

    ms = (await checks.members_of(session, {binding_id: device.id})).get(binding_id, [])
    cap = int(await settings_svc.get(session, checks.CAP_SETTING))
    fid = (
        await session.execute(
            sa_text(
                "SELECT CAST(farm_id AS text) FROM infra_sharepoint_farms WHERE binding_id = :b"
            ),
            {"b": binding_id},
        )
    ).scalar_one_or_none()
    each = {q["id"] for q in snap.get("queries") or [] if q.get("each_member")}
    member_keys = [(binding_id, q.query_id) for q in queries if q.query_id in each]
    per_member, _skipped = checks.plan_requests(member_keys, {binding_id: ms}, cap)
    runners: list[Any] = []
    try:
        farm_runner = make(
            device, ctx, credentials=handles, open_credential=opener, blocked=blocked
        )
        runners.append(farm_runner)
        if "http" in farm_runner.blocked:
            raise CaptureError(f"the HTTP credential is paused: {farm_runner.blocked['http']}")
        spec = kinds.get("http_get")
        farm_sess = await farm_runner._session("http", spec)  # noqa: SLF001
        members: list[tuple[str, Any]] = []
        for m in ms:
            if not per_member.get(m.id):
                continue
            r = make(DeviceRef(m.id, m.name, m.host, "server"), ctx, credentials={},
                     open_credential=None, blocked={})  # fmt: skip
            runners.append(r)
            members.append((m.name, await r._session("http", spec)))  # noqa: SLF001
        try:
            return await capture_sharepoint_farm(
                farm_sess, members, queries, each, ctx, template=snap.get("template") or {},
                today=today, keep_text=keep_text, farm=(device.name, device.host),
                member_hosts={m.name: m.host for m in ms}, farm_id=fid,
            )  # fmt: skip
        except CaptureError:
            raise
        except Exception as exc:  # noqa: BLE001 - the CLI reports it (no secret in it, NL-3)
            raise CaptureError(
                f"the SharePoint farm capture failed: {type(exc).__name__}"
            ) from None
    finally:
        for r in runners:
            await r.close()


# ------------------------------------------------------------------ the binding (database)
async def capture_binding(
    sessionmaker: Any,
    binding_id: int,
    *,
    today: str | None = None,
    runner_factory: Callable[..., Any] | None = None,
    keep_text: bool = False,
) -> dict[str, Any]:
    """Runs the binding's `rest_get` queries (or, for a `winrm` binding, its WinRM queries; for a
    `sharepoint_farm` binding, its web-application queries on the farm and its members) once and
    returns the capture document."""

    from netmon.infra import credentials as cr
    from netmon.infra.bindings import preview as pv
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.infra.collector.interface import (
        DeviceRef,
        ExecCtx,
        ResolvedQuery,
        with_ctx_timeout,
    )
    from netmon.models import Device
    from netmon.models.infra import TemplateBinding
    from netmon.services import features as feat
    from netmon.services import settings as settings_svc
    from netmon.templates.schema2 import QUERY_TIMEOUT_DEFAULT_S

    async with sessionmaker() as session:
        b = await session.get(TemplateBinding, binding_id)
        if b is None:
            raise CaptureError(f"binding {binding_id} not found")
        snap = dict(b.resolved or {})
        values = await settings_svc.get_all(session)
        features = {n: bool(values.get(feat.setting_key(n), False)) for n in feat.FEATURES}
        why = refusal(snap, features)
        if why:
            raise CaptureError(why)
        dev = await session.get(Device, b.device_id)
        if dev is None:
            raise CaptureError(f"device {b.device_id} of binding {binding_id} not found")
        source = source_of(snap)
        lim = {
            "response_max_bytes": "infra_response_max_bytes",
            "query_max_rows": "infra_query_max_rows",
        }
        if source == DB_SOURCE:  # [infra-S5] the session's limits (ExecCtx sql_* fields)
            lim.update(
                sql_statement_timeout_s="infra_sql_statement_timeout_s",
                sql_lock_timeout_ms="infra_sql_lock_timeout_ms",
                sql_privilege_db_batch="infra_sql_privilege_db_batch",
                winrm_ntlm_allowed="infra_ntlm_allowed",
            )
        cmdlets_on = False
        psrp_servers: list[dict[str, Any]] = []
        if source == LDAP_SOURCE:  # [infra-S6] the LDAP / PSRP session limits (ExecCtx fields)
            lim.update(
                ldap_page_size="infra_ldap_page_size",
                ldap_timeout_s="infra_ldap_timeout_s",
                psrp_operation_timeout_s="infra_psrp_operation_timeout_s",
                psrp_max_objects="infra_psrp_max_objects",
                exchange_psrp_https_only="infra_exchange_psrp_https_only",
            )
            # option B only as the runtime runs it: both toggles and the organisation's opt-in ON
            if features.get("infra_mgmt_cmdlets"):
                from sqlalchemy import text as sa_text

                cmdlets_on = bool(
                    (
                        await session.execute(
                            sa_text(
                                "SELECT cmdlets_opt_in FROM infra_exchange_orgs "
                                "WHERE binding_id = :b"
                            ),
                            {"b": binding_id},
                        )
                    ).scalar_one_or_none()
                )
            if cmdlets_on:  # NL-1: the organisation's enabled member servers, in its order
                rows = await cr.psrp_members(session, dev.id)
                psrp_servers = [
                    {"device_id": int(m.id), "name": m.name, "host": m.host}
                    for m in rows
                    if getattr(await session.get(Device, int(m.id)), "enabled", False)
                ]
        if source == "winrm":
            lim.update(
                winrm_max_envelope_bytes="infra_winrm_max_envelope_bytes",
                winrm_max_elements="infra_winrm_max_elements",
                eventlog_lookback_s="infra_eventlog_lookback_s",
                winrm_perf_timeout_s="infra_winrm_perf_timeout_s",  # [win-preview]
                winrm_https_only="infra_winrm_https_only",
                winrm_ntlm_allowed="infra_ntlm_allowed",
            )
        ctx = ExecCtx(**{k: await svc.setting(session, key) for k, key in lim.items()})
        if source == DB_SOURCE:  # owner item 40: a text rule (not a number limit)
            import dataclasses

            rule = await settings_svc.get(session, "infra_sql_privilege_skip_dbs")
            ctx = dataclasses.replace(ctx, sql_privilege_skip_dbs=str(rule or ""))
        choice = dict(b.variant_choice or {})
        release = b.detected_version
        device = DeviceRef(id=dev.id, name=dev.name, host=dev.host, infra_kind=dev.infra_kind)
        members = None
        if source == "winrm" and snap.get("members"):  # [infra-S4] through the member nodes
            members = []
            for nd, why_not in await cluster_members(session, binding_id, dev.id):
                h, bl = await cr.runner_credentials(session, nd, resolve.sources(snap))
                ref = DeviceRef(id=nd.id, name=nd.name, host=nd.host, infra_kind=nd.infra_kind)
                members.append((ref, h, bl, why_not))
            handles, blocked = {}, {}
        else:
            handles, blocked = await cr.runner_credentials(session, dev, resolve.sources(snap))
    wanted = (
        set(WINRM_KINDS)
        if source == "winrm"
        else {"sql_query"}
        if source == DB_SOURCE
        else ({"ldap_read", "mgmt_cmdlet"} if cmdlets_on else {"ldap_read"})
        if source == LDAP_SOURCE
        else set(SP_HTTP_KINDS)
        if source == SP_HTTP_SOURCE
        else {"rest_get"}
    )
    queries = []
    for q in snap.get("queries") or []:
        eff = resolve.effective(q, choice.get(q["id"]) if q.get("variants") else None)
        if eff is None or eff["kind"] not in wanted:
            continue
        queries.append(
            with_ctx_timeout(  # [win-preview] as the collection: the perf timeout floor
                ResolvedQuery(
                    binding_id=binding_id,
                    query_id=q["id"],
                    kind=eff["kind"],
                    fields=dict(eff["fields"] or {}),
                    variant=choice.get(q["id"]) if q.get("variants") else None,
                    timeout_s=float(q.get("timeout_s") or QUERY_TIMEOUT_DEFAULT_S),
                ),
                ctx,
            )
        )
    if not queries:
        kind = {"winrm": "winrm", DB_SOURCE: "sql_query", LDAP_SOURCE: "ldap_read",
                SP_HTTP_SOURCE: "web application"}.get(source or "", "rest_get")  # fmt: skip
        raise CaptureError(f"no {kind} query applies to the binding's detected version")

    class _Rt:  # `credentials.opener` needs only a sessionmaker
        pass

    rt = _Rt()
    rt.sessionmaker = sessionmaker  # type: ignore[attr-defined]
    make = runner_factory or recording_runner(pv.Runner)
    if source == SP_HTTP_SOURCE:  # [infra-S7] the farm device and its member servers
        async with sessionmaker() as session:
            return await _capture_sharepoint_farm_binding(
                session, binding_id, device, snap, queries, ctx, make, cr.opener(rt), handles,
                blocked, today=today or datetime.now(UTC).strftime("%Y-%m-%d"),
                keep_text=keep_text,
            )  # fmt: skip
    if members is not None:
        each = {q["id"] for q in snap.get("queries") or [] if q.get("each_node")}
        return await _capture_cluster_binding(
            members, queries, each, ctx, make, cr.opener(rt), device,
            template=snap.get("template") or {},
            today=today or datetime.now(UTC).strftime("%Y-%m-%d"), keep_text=keep_text,
        )  # fmt: skip
    runner = make(device, ctx, credentials=handles, open_credential=cr.opener(rt), blocked=blocked)
    if source == DB_SOURCE:
        from netmon.infra import kinds

        if DB_SOURCE in runner.blocked:
            await runner.close()
            raise CaptureError(f"the database credential is paused: {runner.blocked[DB_SOURCE]}")
        try:
            sess = await runner._session(DB_SOURCE, kinds.get("sql_query"))  # noqa: SLF001
            login = str(getattr(sess, "login", None) or "")  # the login name, never the password
            doc = await capture_db(
                sess, queries, ctx, template=snap.get("template") or {},
                today=today or datetime.now(UTC).strftime("%Y-%m-%d"), keep_text=keep_text,
                hosts=[device.name, device.host], logins=[login] if login else [],
            )  # fmt: skip
        except CaptureError:
            raise
        except Exception as exc:  # noqa: BLE001 - the CLI reports it (no secret in it, NL-3)
            raise CaptureError(f"the SQL Server capture failed: {type(exc).__name__}") from None
        finally:
            await runner.close()
        if not doc["tables"]:
            detail = "; ".join(f"{r['id']}: {r['status']}" for r in doc["queries"])
            raise CaptureError(f"no answer could be captured ({detail})")
        return doc
    if source == LDAP_SOURCE:  # [infra-S6] the Exchange organisation
        return await _capture_ldap_binding(
            runner, queries, ctx, psrp_servers if cmdlets_on else None,
            template=snap.get("template") or {},
            today=today or datetime.now(UTC).strftime("%Y-%m-%d"), keep_text=keep_text,
            hosts=[device.name, device.host],
        )  # fmt: skip
    if source == "winrm":
        from netmon.infra import kinds

        if "winrm" in runner.blocked:
            await runner.close()
            raise CaptureError(f"the WinRM credential is paused: {runner.blocked['winrm']}")
        try:
            sess = await runner._session("winrm", kinds.get(queries[0].kind))  # noqa: SLF001
            user = str(getattr(sess, "_secret", {}).get("username") or "")  # never the password
            doc = await capture_winrm(
                sess, queries, ctx, template=snap.get("template") or {},
                today=today or datetime.now(UTC).strftime("%Y-%m-%d"), keep_text=keep_text,
                hosts=[device.name, device.host], accounts=[user] if user else [],
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - the CLI reports it
            raise CaptureError(f"the WinRM capture failed: {type(exc).__name__}: {exc}") from None
        finally:
            await runner.close()
        if not doc["classes"] and not doc["registry"]:
            detail = "; ".join(f"{r['id']}: {r['status']}" for r in doc["queries"])
            raise CaptureError(f"no answer could be captured ({detail})")
        return doc
    results = await run_queries(queries, runner)
    endpoints = endpoints_of(runner.recorder.pages)
    if not endpoints:
        detail = "; ".join(f"{r['id']}: {r['status']}" for r in results)
        raise CaptureError(f"no answer could be captured ({detail})")
    return document(
        endpoints,
        results,
        release=release,
        template=snap.get("template") or {},
        today=today or datetime.now(UTC).strftime("%Y-%m-%d"),
        keep_text=keep_text,
    )


async def _capture_ldap_binding(
    runner: Any,
    queries: list[Any],
    ctx: Any,
    psrp_servers: list[dict[str, Any]] | None,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool,
    hosts: list[str],
) -> dict[str, Any]:
    """[infra-S6] the LDAP session (the organisation's `ldap` credential) and, with option B ON,
    the PSRP session on the member servers (`psrp_servers`, as the runtime binds them)."""
    from netmon.infra import kinds

    try:
        if LDAP_SOURCE in runner.blocked:
            raise CaptureError(f"the LDAP credential is paused: {runner.blocked[LDAP_SOURCE]}")
        try:
            ldap_sess = await runner._session(LDAP_SOURCE, kinds.get("ldap_read"))  # noqa: SLF001
            psrp_sess = None
            if psrp_servers is not None and any(q.kind == "mgmt_cmdlet" for q in queries):
                if "psrp" in runner.blocked:
                    raise CaptureError(f"the PSRP credential is paused: {runner.blocked['psrp']}")
                psrp_sess = await runner._session("psrp", kinds.get("mgmt_cmdlet"))  # noqa: SLF001
                job = type("Job", (), {})()
                job.previous_facts = {"psrp": {"servers": psrp_servers}}
                job.queries = [q for q in queries if q.kind == "mgmt_cmdlet"]
                psrp_sess.bind_job(job)
            users = [
                str(getattr(s, "_secret", {}).get("username") or "")
                for s in (ldap_sess, psrp_sess)
                if s is not None
            ]  # the account names, never a password
            doc = await capture_exchange(
                ldap_sess, psrp_sess, queries, ctx, template=template, today=today,
                keep_text=keep_text, hosts=hosts, users=[u for u in users if u],
            )  # fmt: skip
        except CaptureError:
            raise
        except Exception as exc:  # noqa: BLE001 - the CLI reports it (no secret in it, NL-3)
            raise CaptureError(f"the Exchange capture failed: {type(exc).__name__}") from None
    finally:
        await runner.close()
    if not doc["ldap"] and not doc["cmdlets"]:
        detail = "; ".join(f"{r['id']}: {r['status']}" for r in doc["queries"])
        raise CaptureError(f"no answer could be captured ({detail})")
    return doc


async def _capture_cluster_binding(
    members: list[Any],
    queries: list[Any],
    each: set[str],
    ctx: Any,
    make: Callable[..., Any],
    opener: Any,
    cluster: Any,
    *,
    template: Mapping[str, Any],
    today: str,
    keep_text: bool,
) -> dict[str, Any]:
    """[infra-S4] one runner per member node (its own credential; a node that may not serve,
    or whose credential is paused, is skipped and named); never a session on the cluster's own
    device."""
    from netmon.infra import kinds

    if not members:
        raise CaptureError("the cluster has no member node device (link or create its nodes)")
    runners: list[Any] = []
    nodes: list[tuple[str, Any]] = []
    skipped: dict[str, str] = {}
    hosts: list[str] = [cluster.name, cluster.host]
    users: list[str] = []
    try:
        for ref, handles, blocked, why_not in members:
            hosts += [ref.name, ref.host]
            if why_not:
                skipped[ref.name] = why_not
                continue
            runner = make(ref, ctx, credentials=handles, open_credential=opener, blocked=blocked)
            runners.append(runner)
            if "winrm" in runner.blocked:
                skipped[ref.name] = f"the WinRM credential is paused: {runner.blocked['winrm']}"
                continue
            try:
                sess = await runner._session("winrm", kinds.get(queries[0].kind))  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 - the node is named, the capture goes on
                skipped[ref.name] = f"{type(exc).__name__}: {exc}"
                continue
            user = str(getattr(sess, "_secret", {}).get("username") or "")  # never the password
            if user:
                users.append(user)
            nodes.append((ref.name, sess))
        try:
            return await capture_cluster(
                nodes, queries, each, ctx, template=template, today=today, keep_text=keep_text,
                hosts=hosts, accounts=users, skipped=skipped,
            )  # fmt: skip
        except CaptureError:
            raise
        except Exception as exc:  # noqa: BLE001 - the CLI reports it
            raise CaptureError(f"the WinRM capture failed: {type(exc).__name__}: {exc}") from None
    finally:
        for r in runners:
            await r.close()


# ------------------------------------------------------------------ CLI
def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "infra-capture",
        help="[infra-S2/S3/S5/S6/S7] sanitised capture of a binding's REST, WinRM, SQL Server, "
        "Exchange organisation (LDAP, management cmdlets) or SharePoint farm (HTTP) answers as "
        "simulator fixtures",
        description="Runs the binding's rest_get queries (NetApp), WinRM queries (Windows) or "
        "sql_query statements (SQL Server) once through the normal collector path and writes the "
        "answers as one JSON file for tests/sim/ontap/server.py --capture, "
        "tests/sim/winrm/server.py --capture (a failover cluster: through its member nodes, for "
        "tests/sim/winrm/cluster/cluster_sim.py --capture) or tests/sim/tds/tds_stub.py "
        "--capture (statements named by query id only, never their text) or, for an Exchange "
        "organisation, tests/sim/ldap/fake_ad.py --capture and tests/sim/psrp/stub.py --capture "
        "(cmdlets named by allow-list ref only) or, for a SharePoint farm, "
        "tests/sim/sharepoint_http.py --sites FILE --farm farm-1 (HTTP status, allow-listed "
        "headers and TLS fields only), with names "
        "(computers, domains, accounts, databases, jobs, availability groups, logins), SIDs, "
        "addresses, serial numbers and UUIDs / GUIDs "
        "replaced by placeholders and free text (event messages, descriptions) replaced by its "
        "length. Refused when the template's feature is off.",
    )
    p.add_argument("--binding", type=int, required=True, help="the binding id")
    p.add_argument("--out", required=True, help="the file to write (not overwritten)")
    p.add_argument(
        "--keep-free-text",
        action="store_true",
        help="keep free text (event messages, comments, descriptions, registry strings) instead "
        "of its length class; only known names, SIDs and addresses are replaced in it. Review "
        "the file before it leaves the site.",
    )


KEEP_TEXT_WARNING = (
    "WARNING: --keep-free-text: event messages, comments and descriptions are kept; only known "
    "names, host names and addresses in them are replaced. They may still hold site details: "
    "review the file before it leaves the site."
)


async def _main(binding_id: int, out: Path, keep_text: bool = False) -> int:
    from netmon.cli import _existing_secret_key  # the server's key, never created here
    from netmon.config import load_settings
    from netmon.db.engine import make_engine, make_sessionmaker, wait_for_db
    from netmon.services import secretbox

    settings = load_settings()
    key = _existing_secret_key(settings)
    if not key:
        print(f"error: {settings.data_dir / 'secret.key'} not found", file=sys.stderr)
        return 1
    saved = secretbox.state()
    secretbox.configure(key)
    engine = make_engine(settings.async_database_url)
    try:
        await wait_for_db(engine, timeout_s=10)
        if keep_text:
            print(KEEP_TEXT_WARNING, file=sys.stderr)
        doc = await capture_binding(make_sessionmaker(engine), binding_id, keep_text=keep_text)
    except CaptureError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
        secretbox.restore(saved)
    data = json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        with out.open("x", encoding="utf-8") as f:
            f.write(data)
    except FileExistsError:
        print(f"error: {out} exists (not overwritten)", file=sys.stderr)
        return 1
    if doc.get("source") == CLUSTER_SOURCE:
        n = sum(len(c["instances"]) for nd in doc["nodes"] for ns in nd["classes"].values()
                for c in ns.values())  # fmt: skip
        print(f"captured {len(doc['nodes'])} cluster nodes, {n} instances -> {out}")
        return 0
    if doc.get("source") == LDAP_SOURCE:
        n = sum(len(t["rows"]) for t in doc["ldap"].values())
        m = sum(len(t["rows"]) for t in doc["cmdlets"].values())
        print(f"captured {len(doc['ldap'])} LDAP queries ({n} entries), {len(doc['cmdlets'])} "
              f"cmdlet queries ({m} objects) -> {out}")  # fmt: skip
        return 0
    if doc.get("source") == SP_HTTP_SOURCE:
        print(f"captured {len(doc['requests'])} web-application requests of "
              f"{len(doc['farm']['members'])} member servers -> {out}")  # fmt: skip
        return 0
    if doc.get("source") == DB_SOURCE:
        n = sum(len(t["rows"]) for t in doc["tables"].values())
        print(f"captured {len(doc['tables'])} queries, {n} rows -> {out}")
        return 0
    if doc.get("source") == "winrm":
        n = sum(len(c["instances"]) for ns in doc["classes"].values() for c in ns.values())
        nc = sum(len(ns) for ns in doc["classes"].values())
        print(
            f"captured {nc} classes, {n} instances, {len(doc['registry'])} registry keys -> {out}"
        )
        return 0
    n = sum(len(d.get("records", [None])) for d in doc["endpoints"].values())
    print(f"captured {len(doc['endpoints'])} paths, {n} records -> {out}")
    return 0


def main(args: argparse.Namespace) -> int:
    return asyncio.run(_main(int(args.binding), Path(args.out), bool(args.keep_free_text)))
