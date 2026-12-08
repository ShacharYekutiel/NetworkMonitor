# ruff: noqa: E501  (the volume rows read best one per line)
"""Owner findings from a real bind preview (Windows Server 2025 running Exchange, WinRM over
HTTP + Kerberos, 10 of 11 queries OK), replayed against the shipped `windows_server` template
through `bindings.preview.run_preview` and the real kinds over a WS-Man fake:

1. the `cpu` query timed out after 30 s while `os` / `memory_perf` / `nics` answered at once —
   the first query of a job that reads a `Win32_PerfFormattedData_*` class pays the WMI
   performance provider's cold start (the provider loads every performance library on the
   server; an Exchange server has hundreds), and `cpu` is that first query. A slow fake answers
   the first perf class late (scaled time: 1 s of the template = `SCALE` s here).
2. `eventlog_system` returned 0 rows while `eventlog_application` returned 17: the two queries
   are the same but for the log name (no provider, level or window difference) — 0 rows is
   what a System log without errors in the look-back gives."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import resolve
from netmon.infra.collector.interface import DeviceRef, ExecCtx
from tests.schema2_cases import load
from tests.test_infra_windows_templates import _handler
from tests.test_infra_winrm_kinds import Endpoint, FakeSession

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"
SCALE = 0.01  # 1 template second = 10 ms here
COLD_START_S = 40.0  # the perf provider's first answer on the owner's Exchange server (> 30 s)


def _tpl(tid: str = "windows_server") -> dict[str, Any]:
    return load(yaml.safe_load((LIB / f"{tid}.yaml").read_text(encoding="utf-8")), "shipped")


def _defaults(t: dict[str, Any], **over: Any) -> dict[str, Any]:
    p = {x["key"]: x.get("default") for x in t["params"]}
    p.update(over)
    return p


class _SlowPerf:
    """A WS-Man endpoint whose first `Win32_PerfFormattedData_*` enumeration answers after the
    (scaled) cold start; every later one at once (the provider is warm)."""

    def __init__(self, handler: Any, cold_s: float) -> None:
        self.ep = Endpoint(handler)
        self.cold_s = cold_s
        self.warm = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if b"Win32_PerfFormattedData_" in request.content and not self.warm:
            await asyncio.sleep(self.cold_s * SCALE)
            self.warm = True
        return self.ep(request)


class _ScaledRunner(pv.Runner):
    """The preview's own runner (kind registry, per-query `asyncio.wait_for`) on scaled time:
    a query's `timeout_s` (`min(template timeout, time left)`; the time left stays far above
    the template's on this fast fake) is `SCALE` times shorter."""

    async def run(self, q: Any, timeout_s: float) -> Any:
        return await super().run(q, timeout_s * SCALE)


async def _preview(
    endpoint: Any, *, tid: str = "windows_server", lang: str = "en", **params: Any
) -> dict[str, Any]:
    t = _tpl(tid)
    snap = resolve.resolve(t, _defaults(t, **params))
    dev = DeviceRef(1, "exch01", "exch01.corp.example", "server")
    runner = _ScaledRunner(dev, ExecCtx())
    runner.sessions["winrm"] = FakeSession(endpoint)  # already open: no credential needed
    inp = pv.PreviewInput(
        snapshot=snap,
        device=dev,
        device_infra_kind="server",
        lang=lang,
        set_max_instances=500,
        collection_status_sensor=True,
    )  # the 60 s overall deadline stays real: it only caps, the runner scales
    return await pv.run_preview(inp, runner)


# ------------------------------------------------------------------ finding 1: cpu timed out
async def test_cpu_survives_the_perf_provider_cold_start() -> None:
    seen: list[str] = []
    p = await _preview(_SlowPerf(_handler(seen), COLD_START_S))
    q = {x["id"]: x for x in p["queries"]}
    assert q["cpu"]["status"] == "ok", q["cpu"]
    assert q["cpu"]["rows"] == 1
    assert {k: v["status"] for k, v in q.items()} == dict.fromkeys(q, "ok"), q
    # the cheap query stays: _Total only, never every per-core instance
    assert any(
        'FROM Win32_PerfFormattedData_PerfOS_Processor WHERE Name = "_Total"' in x for x in seen
    ), seen


@pytest.mark.parametrize("qid", ["cpu", "memory_perf", "nics"])
def test_perf_queries_budget_the_cold_start(qid: str) -> None:
    """Whichever performance query of a job runs first pays the provider's cold start: every
    `perf_counter` query of the template allows 60 s (the template's own `timeout_s`, which is
    where the "30 s" came from — not a constant in the code)."""
    q = next(x for x in _tpl()["queries"] if x["id"] == qid)
    assert q["variants"][0]["kind"] == "perf_counter"
    assert q["timeout_s"] >= 60


def test_resolved_timeout_is_the_templates() -> None:
    t = _tpl()
    snap = resolve.resolve(t, _defaults(t))
    for q in snap["queries"]:
        rq = pv._resolved(q, 0 if q.get("variants") else None, 0)
        assert rq is not None and rq.timeout_s == float(q["timeout_s"]), q["id"]


# ------------------------------------------------------------------ finding 2: System 0 rows
def _ntlog(seen: list[str], logs: dict[str, list[dict[str, Any]]]) -> Any:
    """Win32_NTLogEvent answered per `Logfile = "…"`; every other class as the recorded rows."""
    from tests.test_infra_winrm_kinds import _items

    inner = _handler(seen)

    def handle(action: str, text: str, body: bytes) -> bytes:
        if "FROM Win32_NTLogEvent" not in text:
            return inner(action, text, body)
        seen.append(text)
        log = text.split('Logfile = "', 1)[1].split('"', 1)[0]
        return _items(*logs.get(log, []))

    return handle


def _event(rec: int, code: int, source: str) -> dict[str, Any]:
    return {
        "RecordNumber": str(rec),
        "TimeWritten": "20261207090000.000000+000",
        "EventCode": str(code),
        "EventType": "1",
        "SourceName": source,
        "Message": "x",
    }


async def test_system_and_application_event_queries_differ_only_by_log() -> None:
    """The two queries read the same class with the same filter — error type only, the same
    look-back (`infra_eventlog_lookback_s`, 900 s), no source / event-id filter — and differ
    only by `Logfile`; the WMI log name `System` is the right one. A System log with errors in
    the window gives its rows: 0 rows on the owner's server is a System log without an error
    in the last 15 minutes, not a filter that can never match."""
    seen: list[str] = []
    logs = {"Application": [_event(i, 2002, "MSExchangeRepl") for i in range(1, 18)]}
    p = await _preview(Endpoint(_ntlog(seen, logs)))
    q = {x["id"]: x for x in p["queries"]}
    assert (q["eventlog_system"]["status"], q["eventlog_system"]["rows"]) == ("ok", 0)
    assert (q["eventlog_application"]["status"], q["eventlog_application"]["rows"]) == ("ok", 17)
    sys_wql = next(x for x in seen if 'Logfile = "System"' in x)
    app_wql = next(x for x in seen if 'Logfile = "Application"' in x)

    # the look-back start is taken per query (now − 900 s): equal but for the microseconds
    def same(x: str) -> str:
        return re.sub(r'TimeWritten >= "[0-9.+]+"', 'TimeWritten >= "T"', x)

    assert same(sys_wql.replace('"System"', '"Application"')) == same(app_wql)
    assert "EventType = 1" in sys_wql and "TimeWritten >= " in sys_wql
    assert "SourceName" not in sys_wql.split(" WHERE ", 1)[1]  # no provider filter
    assert "EventCode" not in sys_wql.split(" WHERE ", 1)[1]
    # the template declarations agree too: same types, same events mapping but the prefix
    t = _tpl()
    qs = {x["id"]: x for x in t["queries"]}
    s_f = qs["eventlog_system"]["variants"][0]["fields"]
    a_f = qs["eventlog_application"]["variants"][0]["fields"]
    assert {**s_f, "log": "-", "cursor": None} == {**a_f, "log": "-", "cursor": None}
    s_ev = dict(qs["eventlog_system"]["events"], prefix="-")
    assert s_ev == dict(qs["eventlog_application"]["events"], prefix="-")
    # a System error (a service crash, Service Control Manager 7031) is read as one row
    seen.clear()
    logs["System"] = [_event(9, 7031, "Service Control Manager")]
    p = await _preview(Endpoint(_ntlog(seen, logs)))
    q = {x["id"]: x for x in p["queries"]}
    assert (q["eventlog_system"]["status"], q["eventlog_system"]["rows"]) == ("ok", 1)


# ------------------------------------------------------------------ finding 4: GUID volume names
GUID_RECOVERY = "\\\\?\\Volume{0bb8a1c2-0000-0000-0000-100000000000}\\"
GUID_EFI = "\\\\?\\Volume{227f3d4e-0000-0000-0000-100000000000}\\"
VOLUMES = [
    {"DeviceID": "\\\\?\\Volume{0f1e2d3c-0000-0000-0000-000000000001}\\", "Name": "C:\\", "Label": "System",
     "FileSystem": "NTFS", "Capacity": "107374182400", "FreeSpace": "21474836480"},
    {"DeviceID": "\\\\?\\Volume{0f1e2d3c-0000-0000-0000-000000000002}\\", "Name": "D:\\Mounts\\Data\\", "Label": "",
     "FileSystem": "NTFS", "Capacity": "53687091200", "FreeSpace": "21474836480"},
    {"DeviceID": GUID_RECOVERY, "Name": GUID_RECOVERY, "Label": "Recovery", "FileSystem": "NTFS",
     "Capacity": "643825664", "FreeSpace": "98304000"},
    {"DeviceID": GUID_EFI, "Name": GUID_EFI, "Label": None, "FileSystem": "FAT32",
     "Capacity": "104857600", "FreeSpace": "70254592"},
]  # fmt: skip


def _volumes(seen: list[str]) -> Any:
    from tests.test_infra_winrm_kinds import _items

    inner = _handler(seen)

    def handle(action: str, text: str, body: bytes) -> bytes:
        if "FROM Win32_Volume" in text:
            seen.append(text)
            return _items(*VOLUMES)
        return inner(action, text, body)

    return handle


def _set(p: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in p["sets"] if s["set"] == sid)


async def test_volumes_without_a_letter_are_left_out_by_default() -> None:
    """Default (`include_volumes_without_letter` off): a volume with neither a drive letter nor
    a mount folder (its Name is its GUID path) is excluded; a mount folder is kept."""
    p = await _preview(Endpoint(_volumes([])))
    v = _set(p, "volumes")
    assert (v["rows"], v["dropped"]["excluded"], v["instances"], v["with_sensor"]) == (4, 2, 2, 2)
    assert sorted(x["label"] for x in v["sample"]) == ["C:\\", "D:\\Mounts\\Data\\"]
    assert not any("Volume{" in x["label"] for x in v["sample"])


@pytest.mark.parametrize(
    ("lang", "recovery", "efi"),
    [("en", "Recovery (614 MB)", "without a letter (100 MB)"),
     ("he", "Recovery (614 MB)", "ללא אות (100 MB)")],
)  # fmt: skip
async def test_volumes_without_a_letter_on_request_get_readable_names(
    lang: str, recovery: str, efi: str
) -> None:
    from netmon.infra.sets import sync

    p = await _preview(Endpoint(_volumes([])), lang=lang, include_volumes_without_letter=True)
    v = _set(p, "volumes")
    assert (v["rows"], v["dropped"]["excluded"], v["instances"], v["with_sensor"]) == (4, 0, 4, 4)
    by_key = {x["key"]: x["label"] for x in v["sample"]}
    assert by_key[GUID_RECOVERY] == recovery and by_key[GUID_EFI] == efi  # the key stays the GUID
    assert by_key["\\\\?\\Volume{0f1e2d3c-0000-0000-0000-000000000001}\\"] == "C:\\"
    spec = next(s for s in resolve.resolve(_tpl(), _defaults(_tpl()))["instance_sets"]
                if s["id"] == "volumes")  # fmt: skip
    want = {"en": f"Volume {efi}", "he": f"כונן {efi}"}[lang]
    assert sync.sensor_name(spec, efi, lang) == want


def test_existing_guid_instances_follow_the_missing_policy() -> None:
    """An existing binding upgraded to v3 keeps the default (off): its GUID-named instances are
    excluded rows from then on — marked missing (`present = false`), their sensors follow the
    set's `missing_policy` (`warning`), nothing deleted. Turning the param on brings them back:
    present again, renamed (the sensor too, when it still has the template's name)."""
    from datetime import UTC, datetime

    from netmon.infra.sets import attrs, plan, sync

    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    rows = [{k: v for k, v in r.items()} for r in VOLUMES]
    stored = {
        r["DeviceID"]: attrs.StoredInstance(i + 1, r["DeviceID"], r["Name"], {}, True, now, sensor_id=100 + i)
        for i, r in enumerate(VOLUMES)
    }  # fmt: skip

    def spec_of(**params: Any) -> dict[str, Any]:
        t = _tpl()
        snap = resolve.resolve(t, _defaults(t, **params))
        return next(s for s in snap["instance_sets"] if s["id"] == "volumes")

    off = spec_of()
    assert off["missing_policy"] == "warning"
    policy = sync.SyncPolicy(has_sensor=True, auto_add_on=True, auto_add=off["auto_add"],
                             exclude=off["exclude"], max_instances=64, missing_policy="warning",
                             missing_days=7)  # fmt: skip
    pl = sync.plan_sync(off, stored, rows, policy, now)
    assert sorted(pl.missing) == [3, 4] and pl.purge == [] and pl.insert == []
    on = spec_of(include_volumes_without_letter=True)
    assert on.get("exclude") in (None, [])
    _d, kept = plan.classify(on, rows, lang="en")
    ups, _evs = attrs.refresh_plan(1, on, stored, kept, now, 3600)
    labels = {u.id: (u.old_label, u.label) for u in ups if u.old_label != u.label}
    assert labels == {
        3: (GUID_RECOVERY, "Recovery (614 MB)"),
        4: (GUID_EFI, "without a letter (100 MB)"),
    }


# ------------------------------------------------------------------ the schema additions
def _ws_data() -> dict[str, Any]:
    return yaml.safe_load((LIB / "windows_server.yaml").read_text(encoding="utf-8"))


def _vol(d: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in d["instance_sets"] if s["id"] == "volumes")


@pytest.mark.parametrize(
    ("edit", "path", "message"),
    [
        (lambda v: v["exclude"][0].update(unless={"param": "critical_services"}),
         "instance_sets[0].exclude[0].unless", "boolean"),
        (lambda v: v["exclude"][0].update(unless=True),
         "instance_sets[0].exclude[0].unless", "must be {param: <a boolean param>}"),
        (lambda v: v["label_alt"][0].update(label={"en": "{Nope}", "he": "{Nope}"}),
         "instance_sets[0].label_alt[0].label.en", "unknown field: Nope"),
        (lambda v: v["label_alt"][0].update(label={"en": "{Capacity:gb}", "he": "x"}),
         "instance_sets[0].label_alt[0].label.en", "unknown format: gb"),
        (lambda v: v["label_alt"][0].update(when=[]),
         "instance_sets[0].label_alt[0].when", "at least one rule"),
        (lambda v: v.update(label_alt=[v["label_alt"][0]] * 5),
         "instance_sets[0].label_alt", "1-4 entries"),
    ],
)  # fmt: skip
def test_label_alt_and_unless_are_checked(edit: Any, path: str, message: str) -> None:
    from tests.schema2_cases import error_of

    d = _ws_data()
    edit(_vol(d))
    got_path, got_msg = error_of(d, "user")
    assert got_path == path and message in got_msg, (got_path, got_msg)


def test_templates_without_the_new_keys_are_unchanged() -> None:
    """`label_alt` / `unless` appear in the normalised form only where declared (the other
    shipped templates' digests are the golden ones, test_template_object_list)."""
    t = _tpl()
    others = [s for s in t["instance_sets"] if s["id"] != "volumes"]
    assert others and all("label_alt" not in s for s in others)
    assert _vol(t)["exclude"][0]["unless"] == {"param": "include_volumes_without_letter"}


@pytest.mark.parametrize(
    ("value", "text"),
    [("104857600", "100 MB"), ("643825664", "614 MB"), (1610612736, "1.5 GB"),
     ("107374182400", "100 GB"), ("1099511627776", "1 TB"), ("512", "512 B"),
     (None, "?"), ("x", "?"), (True, "?")],
)  # fmt: skip
def test_human_size(value: Any, text: str) -> None:
    from netmon.infra.sets.plan import human_size

    assert human_size(value) == text


# ------------------------------------------------------------------ the perf timeout setting
async def _preview_ctx(endpoint: Any, ctx: ExecCtx, **params: Any) -> dict[str, Any]:
    t = _tpl()
    snap = resolve.resolve(t, _defaults(t, **params))
    dev = DeviceRef(1, "exch01", "exch01.corp.example", "server")
    runner = _ScaledRunner(dev, ctx)
    runner.sessions["winrm"] = FakeSession(endpoint)
    inp = pv.PreviewInput(
        snapshot=snap, device=dev, device_infra_kind="server", lang="en",
        set_max_instances=500, collection_status_sensor=True,
    )  # fmt: skip
    return await pv.run_preview(inp, runner)


@pytest.mark.parametrize(
    ("template_s", "setting", "status"),
    [(30, 30, "timeout"), (30, 60, "ok"), (30, 120, "ok"), (60, 30, "ok")],
)
async def test_perf_timeout_floor_is_the_installation_setting(
    monkeypatch: pytest.MonkeyPatch, template_s: int, setting: int, status: str
) -> None:
    """[win-preview] no hard-coded ceiling: a perf_counter query runs with at least the setting
    `infra_winrm_perf_timeout_s` (default 60, 10-120) — a floor over the template's
    `timeout_s`, which is kept when larger — the preview as the collection
    (`with_ctx_timeout`; the collector's `build_job`). The template's perf queries are set to
    `template_s` here (v2's 30, v3's 60)."""
    real = resolve.resolve

    def with_template_timeout(t: Any, params: Any) -> Any:
        snap = real(t, params)
        for q in snap["queries"]:
            if (q.get("variants") or [q])[0]["kind"] == "perf_counter":
                q["timeout_s"] = template_s
        return snap

    monkeypatch.setattr(resolve, "resolve", with_template_timeout)
    ctx = ExecCtx(winrm_perf_timeout_s=setting)
    p = await _preview_ctx(Endpoint(_SlowPerf(_handler([]), COLD_START_S).ep.handler), ctx)
    q = {x["id"]: x for x in p["queries"]}
    assert q["cpu"]["status"] == "ok"  # the plain endpoint: no cold start
    p = await _preview_ctx(_SlowPerf(_handler([]), COLD_START_S), ctx)
    q = {x["id"]: x for x in p["queries"]}
    assert q["cpu"]["status"] == status, q["cpu"]
    if status == "timeout":
        assert q["cpu"]["message"] == f"timed out after {max(template_s, setting) * SCALE:g} s"


def test_with_ctx_timeout_only_perf_queries() -> None:
    from netmon.infra.collector.interface import ResolvedQuery, query_timeout, with_ctx_timeout

    ctx = ExecCtx(winrm_perf_timeout_s=90)
    perf = ResolvedQuery(1, "cpu", "perf_counter", {}, timeout_s=30)
    wmi = ResolvedQuery(1, "os", "wmi_class", {}, timeout_s=30)
    assert with_ctx_timeout(perf, ctx).timeout_s == 90 == query_timeout(perf, ctx)
    assert with_ctx_timeout(wmi, ctx) is wmi and query_timeout(wmi, ctx) == 30
    # a floor: a template's (or a user copy's) larger value is kept, never lowered
    long = ResolvedQuery(1, "queues", "perf_counter", {}, timeout_s=120)
    assert with_ctx_timeout(long, ctx) is long and query_timeout(long, ctx) == 120
    assert query_timeout(perf, None) == 30  # no installation context: the template's
    assert ExecCtx().winrm_perf_timeout_s == 60
