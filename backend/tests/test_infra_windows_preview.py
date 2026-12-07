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
