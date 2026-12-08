"""[infra-S1] S1-04: `QueryPerf` batching and units, the `alarms` mode, the tags reader
(architecture § IT.6.4 / IT.6.5; data-model § vCenter alarms rollup). Pure cases plus vcsim:
one `QueryPerf` per interval kind for 20 hosts, split above `infra_vsphere_perf_batch`, alarm
definitions read once, tags attached to a VM reach the delta, tags unavailable →
`tags_available: false`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    InventoryChange,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import vsphere as vkind
from netmon.infra.vsphere import alarms, mirror, perf, session, tags

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------ pure: perf
class _O:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


def _series(key: int, inst: str, values: list[int]) -> Any:
    return _O(id=_O(counterId=key, instance=inst), value=values)


def _em(ref: str, times: list[datetime], series: list[Any]) -> Any:
    return _O(entity=_O(_moId=ref), sampleInfo=[_O(timestamp=t) for t in times], value=series)


def _q(**fields: Any) -> ResolvedQuery:
    return ResolvedQuery(
        1, "p", "vsphere", vkind.validate_fields({"mode": "perf", **fields}, "q").fields
    )


def test_plan_batches_samples() -> None:
    q1 = _q(entity_type="HostSystem", counters=["cpu.usage.average"])
    q2 = _q(entity_type="HostSystem", counters=["mem.usage.average"])
    q3 = _q(entity_type="VirtualMachine", counters=["cpu.usage.average"], interval="historical")
    other = ResolvedQuery(1, "a", "vsphere", {"mode": "about"})
    p = perf.plan(
        [q1, q2, q3, other], lambda t: ["host-1", "host-2"] if t == "HostSystem" else ["vm-1"]
    )
    assert p.entities("realtime") == ["host-1", "host-2"]
    assert p.wants["realtime"]["host-1"] == {("cpu.usage.average", ""), ("mem.usage.average", "")}
    assert p.wants["historical"] == {"vm-1": {("cpu.usage.average", "")}}
    assert perf.batches([str(i) for i in range(5)], 2) == [["0", "1"], ["2", "3"], ["4"]]
    assert perf.max_samples("realtime", None) == 1
    assert perf.max_samples("realtime", 60) == 4
    assert perf.max_samples("realtime", 10**6) == 180
    assert perf.max_samples("historical", 900) == 4


def test_averages_units_and_since() -> None:
    names = {2: "cpu.usage.average", 133: "disk.maxTotalLatency.latest"}
    units = {2: "percent", 133: "millisecond"}
    times = [T0, T0 - timedelta(seconds=20), T0 - timedelta(seconds=40)]
    em = _em("host-1", times, [_series(2, "", [3279, 3000, -1]), _series(133, "", [4, 6, 8])])
    v, newest = perf.averages([em], names, units, {})
    assert v[("host-1", "cpu.usage.average", "")] == pytest.approx(31.395)  # hundredths of a %
    assert v[("host-1", "disk.maxTotalLatency.latest", "")] == 6
    assert newest == {"host-1": T0}
    # only the samples newer than the previous collection
    v, _ = perf.averages([em], names, units, {"host-1": T0 - timedelta(seconds=30)})
    assert v[("host-1", "cpu.usage.average", "")] == pytest.approx(31.395)
    assert v[("host-1", "disk.maxTotalLatency.latest", "")] == 5
    # nothing new: the latest sample; an unknown counter id is ignored
    em2 = _em("host-1", [T0], [_series(2, "", [1000]), _series(999, "", [1])])
    v, _ = perf.averages([em2], names, units, {"host-1": T0})
    assert v == {("host-1", "cpu.usage.average", ""): 10.0}


def test_perf_rows() -> None:
    f = vkind.validate_fields(
        {
            "mode": "perf",
            "entity_type": "HostSystem",
            "counters": ["net.usage.average"],
            "instance": "*",
        },
        "q",
    ).fields
    values = {
        ("host-1", "net.usage.average", ""): 10.0,
        ("host-1", "net.usage.average", "vmnic0"): 4.0,
    }
    assert perf.rows(f, ["host-1"], {"host-1": "esx1"}, values) == [
        {"moref": "host-1", "name": "esx1", "instance": "", "net_usage_average": 10.0},
        {"moref": "host-1", "name": "esx1", "instance": "vmnic0", "net_usage_average": 4.0},
    ]
    f1 = dict(f, instance="")
    assert perf.rows(f1, ["host-1", "host-2"], {"host-1": "esx1"}, values) == [
        {"moref": "host-1", "name": "esx1", "net_usage_average": 10.0},
        {"moref": "host-2", "name": None, "net_usage_average": None},
    ]


# ------------------------------------------------------------------ pure: alarms
def _state(alarm: str, entity: str, status: str, ack: bool = False) -> Any:
    return _O(
        alarm=_O(_moId=alarm),
        entity=_O(_moId=entity),
        overallStatus=status,
        time=T0,
        acknowledged=ack,
    )


def test_alarm_rows_dedupe_and_exclude() -> None:
    objs = {
        "group-d1": mirror.MObj(
            "Folder",
            {"name": "Datacenters", "triggeredAlarmState": [_state("alarm-11", "host-1", "red")]},
        ),
        "host-1": mirror.MObj(
            "HostSystem",
            {
                "name": "esx1",
                "triggeredAlarmState": [
                    _state("alarm-11", "host-1", "red"),  # the same state, propagated above
                    _state("alarm-20", "host-1", "yellow", ack=True),
                    _state("alarm-21", "host-1", "green"),  # not triggered
                ],
            },
        ),
    }
    found = alarms.states(objs)
    assert sorted(found) == ["alarm-11/host-1", "alarm-20/host-1"]
    defs = {
        "alarm-11": {"name": "Host error", "system_name": "alarm.HostErrorAlarm"},
        "alarm-20": {"name": "Custom", "system_name": None},
    }
    assert alarms.missing(found, {"alarm-11": {}}) == ["alarm-20"]
    rows = alarms.rows(found, defs, ["alarm.HostErrorAlarm"], objs, 1024)
    assert rows == [
        {
            "key": "alarm-11/host-1",
            "system_name": "alarm.HostErrorAlarm",
            "name": "Host error",
            "status": "red",
            "entity_type": "host",
            "entity_name": "esx1",
            "time": "2026-12-03T12:00:00Z",
            "acknowledged": False,
            "excluded": True,
        },
        {
            "key": "alarm-20/host-1",
            "system_name": None,
            "name": "Custom",
            "status": "yellow",
            "entity_type": "host",
            "entity_name": "esx1",
            "time": "2026-12-03T12:00:00Z",
            "acknowledged": True,
            "excluded": False,
        },
    ]
    by_name = alarms.rows(found, defs, ["Custom"], objs, 1024)
    assert [r["excluded"] for r in by_name] == [False, True]
    assert alarms.rows(found, defs, [], objs, 1024, only="host-9") == []
    assert set(rows[0]) == set(vkind.ALARM_ROW_FIELDS)


def test_tags_joined_and_set_on_the_mirror() -> None:
    assert tags.joined({"vm-1": ["b", "a", "a"]}) == {"vm-1": ["a", "b"]}
    assert len(tags.joined({"vm-1": [f"t{i:02d}" for i in range(40)]})["vm-1"]) == 32
    m = mirror.Mirror()
    t, left = m.apply([mirror.Entry("enter", "vm-1", "VirtualMachine", [("name", "assign", "a")])])
    m.delta(True, t, left)
    d = m.set_tags({"vm-1": ["prod"]})
    assert d.tags_available is True and d.changed == [InventoryChange("vm-1", {"tags": ["prod"]})]
    assert m.set_tags({"vm-1": ["prod"]}).changed == []
    assert m.set_tags({}).changed == [InventoryChange("vm-1", {"tags": []})]


# ------------------------------------------------------------------ vcsim
def _secret(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


def _job(vc: Any, queries: list[ResolvedQuery]) -> CollectJob:
    return CollectJob(
        job_id="j",
        source="vsphere",
        device=DeviceRef(1, "vc", vc.host),
        binding_ids=[1],
        queries=queries,
        credential=CredentialHandle("vsphere", "node:1"),
        deadline_s=300,
    )


@pytest.mark.vcsim
async def test_vcsim_one_queryperf_for_20_hosts_and_batch_split(vcsim_factory: Any) -> None:
    vc = vcsim_factory(args=["-host", "20", "-standalone-host", "0", "-vm", "1"])
    secret = _secret(vc)

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    q_cpu = ResolvedQuery(
        1, "cpu", "vsphere", _q(entity_type="HostSystem", counters=["cpu.usage.average"]).fields
    )
    q_mem = ResolvedQuery(
        1,
        "mem",
        "vsphere",
        _q(entity_type="HostSystem", counters=["mem.usage.average", "no.such.average"]).fields,
    )
    pool = SessionPool()
    res = await pool.run_job(_job(vc, [q_cpu, q_mem]), ExecCtx(), open_credential)
    assert res.outcome == "ok", [(r.query_id, r.message) for r in res.results]
    sess = pool._slots[(1, "vsphere")].sessions[0]  # noqa: SLF001
    assert sess.perf_calls == 1  # both queries, 20 hosts: one QueryPerf
    cpu = res.results[0].rows
    assert len(cpu) == 20 and {"moref", "name", "cpu_usage_average"} == set(cpu[0])
    # The assertion is about the unit (vSphere reports cpu.usage.average in hundredths of a
    # percent; the kind divides by 100), not the range: vcsim draws random samples, which can
    # exceed 100 % (112.09 seen on CI), so a 0..100 bound made this test flaky. Divided values
    # are non-negative with at most two decimals, and over 20 hosts at least one has a
    # fraction (an undivided raw sample is always a whole number).
    usage = [r["cpu_usage_average"] for r in cpu if r["cpu_usage_average"] is not None]
    assert usage and all(u >= 0 for u in usage), usage
    assert all(abs(u * 100 - round(u * 100)) < 1e-6 for u in usage), usage
    assert any(u != int(u) for u in usage), usage  # hundredths divided by 100
    mem = res.results[1].rows
    assert all(r["no_such_average"] is None for r in mem)
    # above the setting: several calls
    res = await pool.run_job(_job(vc, [q_cpu]), ExecCtx(vsphere_perf_batch=8), open_credential)
    assert res.outcome == "ok" and sess.perf_calls == 1 + 3
    await pool.close()


@pytest.mark.vcsim
async def test_vcsim_alarm_definitions_cached(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    ctx = ExecCtx(vsphere_update_interval_s=3600)
    await s.refresh_inventory(ctx)
    host = next(r for r, o in s.mirror.objects.items() if o.wsdl == "HostSystem")
    s.mirror.objects[host].props["triggeredAlarmState"] = [_state("alarm-11", host, "red")]
    q = ResolvedQuery(
        1,
        "alarms",
        "vsphere",
        vkind.validate_fields({"mode": "alarms", "exclude": ["alarm.HostErrorAlarm"]}, "q").fields,
    )
    calls = s.calls
    r = await vkind.execute(s, q, ctx)
    assert r.status == "ok" and s.calls == calls + 1  # the definitions, once
    assert r.rows[0]["system_name"] == "alarm.HostErrorAlarm" and r.rows[0]["name"] == "Host error"
    assert r.rows[0]["excluded"] is True and r.rows[0]["entity_type"] == "host"
    r = await vkind.execute(s, q, ctx)
    assert r.status == "ok" and s.calls == calls + 1  # cached: no call
    await s.close()


async def _rest_tag(vc: Any, vm: str) -> None:
    base = f"https://{vc.host}:{vc.port}/rest/com/vmware/cis"
    async with httpx.AsyncClient(verify=vc.ssl_context(), trust_env=False) as c:
        tok = (await c.post(f"{base}/session", auth=(vc.username, vc.password))).json()["value"]
        h = {"vmware-api-session-id": tok}
        cat = (
            await c.post(
                f"{base}/tagging/category",
                headers=h,
                json={
                    "create_spec": {
                        "name": "env",
                        "cardinality": "MULTIPLE",
                        "associable_types": [],
                        "description": "",
                    }
                },
            )
        ).json()["value"]
        tag = (
            await c.post(
                f"{base}/tagging/tag",
                headers=h,
                json={"create_spec": {"name": "prod", "category_id": cat, "description": ""}},
            )
        ).json()["value"]
        r = await c.post(
            f"{base}/tagging/tag-association/id:{tag}",
            params={"~action": "attach"},
            headers=h,
            json={"object_id": {"type": "VirtualMachine", "id": vm}},
        )
        assert r.status_code == 200, r.text
        await c.delete(f"{base}/session", headers=h)


@pytest.mark.vcsim
async def test_vcsim_tags_reach_the_delta(
    vcsim_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    vc = vcsim_factory()
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    ctx = ExecCtx(vsphere_update_interval_s=0, vsphere_tags_interval_s=0)
    await s.refresh_inventory(ctx)
    d = s.take_inventory()
    assert d is not None and d.full and d.tags_available is True
    vm = next(o.ref for o in d.added if o.type == "vm")
    await _rest_tag(vc, vm)
    await s.refresh_inventory(ctx)
    d = s.take_inventory()
    assert d is not None and d.tags_available is True
    assert InventoryChange(vm, {"tags": ["prod"]}) in d.changed

    # unavailable: never a collection error, the delta says so
    async def broken(*_a: Any) -> Any:
        raise tags.TagsUnavailable("HTTP 503")

    monkeypatch.setattr(tags, "read", broken)
    await s.refresh_inventory(ctx)
    d = s.take_inventory()
    assert d is not None and d.tags_available is False and d.changed == []
    assert s.mirror.flat[vm].attributes["tags"] == ["prod"]  # kept until tags are readable again
    await s.close()
