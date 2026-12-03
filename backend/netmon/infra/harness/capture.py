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
`rest_get` query. `tests/sim/ontap/server.py --capture FILE` serves a capture.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import re
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FORMAT = "netmon-capture/1"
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
    kinds = set()
    for q in snapshot.get("queries") or []:
        for v in q.get("variants") or [q]:
            kinds.add(v.get("kind"))
    if "rest_get" not in kinds:
        return f"template {meta.get('id')} has no rest_get query"
    return None


# ------------------------------------------------------------------ recording
@dataclass
class Page:
    path: str
    status: int
    body: bytes


@dataclass
class Recorder:
    pages: list[Page] = field(default_factory=list)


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


def recording_runner(runner_cls: type) -> type:
    """A `preview.Runner` subclass whose sessions record what their httpx client reads."""

    class _Recording(runner_cls):  # type: ignore[misc, valid-type]
        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            self.recorder = Recorder()

        async def _session(self, source: str, spec: Any) -> Any:
            sess = await super()._session(source, spec)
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


# ------------------------------------------------------------------ the binding (database)
async def capture_binding(
    sessionmaker: Any,
    binding_id: int,
    *,
    today: str | None = None,
    runner_factory: Callable[..., Any] | None = None,
    keep_text: bool = False,
) -> dict[str, Any]:
    """Runs the binding's `rest_get` queries once and returns the capture document."""

    from netmon.infra import credentials as cr
    from netmon.infra.bindings import preview as pv
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
    from netmon.models import Device
    from netmon.models.infra import TemplateBinding
    from netmon.services import features as feat
    from netmon.services import settings as settings_svc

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
        ctx = ExecCtx(
            response_max_bytes=await svc.setting(session, "infra_response_max_bytes"),
            query_max_rows=await svc.setting(session, "infra_query_max_rows"),
        )
        handles, blocked = await cr.runner_credentials(session, dev, resolve.sources(snap))
        device = DeviceRef(id=dev.id, name=dev.name, host=dev.host, infra_kind=dev.infra_kind)
        choice = dict(b.variant_choice or {})
        release = b.detected_version
    queries = []
    for q in snap.get("queries") or []:
        eff = resolve.effective(q, choice.get(q["id"]) if q.get("variants") else None)
        if eff is None or eff["kind"] != "rest_get":
            continue
        queries.append(
            ResolvedQuery(
                binding_id=binding_id,
                query_id=q["id"],
                kind="rest_get",
                fields=dict(eff["fields"] or {}),
                variant=choice.get(q["id"]) if q.get("variants") else None,
                timeout_s=float(q.get("timeout_s") or 30),
            )
        )
    if not queries:
        raise CaptureError("no rest_get query applies to the binding's detected version")

    class _Rt:  # `credentials.opener` needs only a sessionmaker
        pass

    rt = _Rt()
    rt.sessionmaker = sessionmaker  # type: ignore[attr-defined]
    make = runner_factory or recording_runner(pv.Runner)
    runner = make(device, ctx, credentials=handles, open_credential=cr.opener(rt), blocked=blocked)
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


# ------------------------------------------------------------------ CLI
def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "infra-capture",
        help="[infra-S2] sanitised capture of a binding's REST answers as ONTAP-mock fixtures",
        description="Runs the binding's rest_get queries once through the normal collector path "
        "and writes the answers as one JSON file for tests/sim/ontap/server.py --capture, with "
        "names, addresses, serial numbers and UUIDs replaced by placeholders. Refused when the "
        "template's feature is off.",
    )
    p.add_argument("--binding", type=int, required=True, help="the binding id")
    p.add_argument("--out", required=True, help="the file to write (not overwritten)")
    p.add_argument(
        "--keep-free-text",
        action="store_true",
        help="keep free text (event messages, comments, descriptions) instead of its length "
        "class; only known names and addresses are replaced in it. Review the file before it "
        "leaves the site.",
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
    n = sum(len(d.get("records", [None])) for d in doc["endpoints"].values())
    print(f"captured {len(doc['endpoints'])} paths, {n} records -> {out}")
    return 0


def main(args: argparse.Namespace) -> int:
    return asyncio.run(_main(int(args.binding), Path(args.out), bool(args.keep_free_text)))
