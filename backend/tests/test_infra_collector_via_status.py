"""ESXi finding 2: the "vSphere collection" (collection-status) sensor of a host collected through
its vCenter (a via-binding) read "unknown" forever. The host's units run in the vCenter's job,
whose group key is (vCenter device, "vsphere"), so only the vCenter's status sensor was fed.
Each job now also feeds the status sensor of every host it collects through its vCenter,
restricted to that host's own binding."""

from __future__ import annotations

from typing import Any

from netmon.infra.bindings.service import build_status_sensor
from netmon.infra.collector.interface import CollectError, CollectResult, QueryResult
from netmon.infra.collector.runtime import InfraCollector, Plan, Unit
from netmon.infra.collector.writer import Target, WriteItem, evaluate_target

VC, HOST_A, HOST_B = 10, 20, 30
VC_BIND, VIA_A, VIA_B = 1, 2, 3


class _Writer:
    def __init__(self) -> None:
        self.items: list[WriteItem] = []

    async def put(self, item: WriteItem) -> None:
        self.items.append(item)


def _unit(binding_id: int, qid: str) -> Unit:
    return Unit(
        key=(binding_id, qid),
        device_id=VC,
        source="vsphere",
        binding_id=binding_id,
        query=None,  # type: ignore[arg-type]  # not read by _enqueue
        interval_s=60,
        priority_class="availability",
        targets=[Target(100 + binding_id, "sensor", qid, binding_id)],
    )


def _collector(plan: Plan) -> tuple[InfraCollector, _Writer]:
    c = InfraCollector.__new__(InfraCollector)
    w = _Writer()
    c.plan, c.writer, c._job_creds, c._creds = plan, w, {}, {}  # noqa: SLF001
    return c, w


def _result(outcome: str = "ok", results: list[QueryResult] | None = None) -> CollectResult:
    err = (
        CollectError("connect", "timeout", "vCenter did not answer")
        if outcome == "failed"
        else None
    )
    return CollectResult(
        job_id="j",
        source="vsphere",
        device_id=VC,
        started_at="2026-12-07T11:04:00+00:00",
        finished_at="2026-12-07T11:04:01+00:00",
        outcome=outcome,  # type: ignore[arg-type]
        error=err,
        results=results or [],
    )


def _plan() -> Plan:
    plan = Plan()
    plan.status_sensors = {(VC, "vsphere"): 500, (HOST_A, "vsphere"): 501, (HOST_B, "vsphere"): 502}
    plan.via_devices = {VIA_A: HOST_A, VIA_B: HOST_B}
    return plan


async def test_a_vcenter_job_feeds_each_via_host_status_sensor() -> None:
    c, w = _collector(_plan())
    units = [
        _unit(VC_BIND, "inv"),
        _unit(VIA_A, "state"),
        _unit(VIA_A, "perf"),
        _unit(VIA_B, "state"),
    ]
    await c._enqueue((VC, "vsphere"), units, _result())  # noqa: SLF001
    status = [(t.sensor_id, t.binding_id) for t in w.items[0].targets if t.kind == "status"]
    assert status == [(500, 0), (501, VIA_A), (502, VIA_B)]


async def test_a_host_without_a_status_sensor_adds_nothing() -> None:
    plan = _plan()
    del plan.status_sensors[(HOST_B, "vsphere")]
    c, w = _collector(plan)
    await c._enqueue((VC, "vsphere"), [_unit(VIA_B, "state")], _result())  # noqa: SLF001
    assert [t.sensor_id for t in w.items[0].targets if t.kind == "status"] == [500]


def _eval(t: Target, res: CollectResult) -> Any:
    rows = build_status_sensor(HOST_A, "vsphere", True).channels  # the sensor's own channels
    return evaluate_target(t, WriteItem(res, [t], None, None), rows, {})


def test_the_host_status_is_up_with_a_check_time_after_a_success() -> None:
    ev = _eval(Target(501, "status", None, VIA_A), _result())
    assert ev.status == "up"
    assert ev.checked_at is not None
    assert {c.key: c.value for c in ev.channels}["ok"] == 1.0


def test_the_host_status_is_down_when_the_vcenter_job_fails() -> None:
    ev = _eval(Target(501, "status", None, VIA_A), _result("failed"))
    assert ev.status == "down"
    assert ev.message == "vCenter did not answer"


def test_the_host_status_names_only_its_own_failed_queries() -> None:
    res = _result(
        "partial",
        [
            QueryResult("alarms", VC_BIND, "timeout"),
            QueryResult("state", VIA_A, "ok"),
            QueryResult("perf", VIA_B, "error"),
        ],
    )
    assert _eval(Target(501, "status", None, VIA_A), res).message == ""
    assert _eval(Target(502, "status", None, VIA_B), res).message == "Some queries failed: perf"
    whole = _eval(Target(500, "status", None), res).message
    assert whole == "Some queries failed: alarms, perf"
