"""[infra-S1] S1-09 the runtime's privilege gate (`InfraCollector._vsphere_gate` and its use in
`_collect`) — the enforcement point of owner decision 4: a blocked source gets a check-only job
(no queries) at the check interval or when forced, and between checks the blocked result
without any remote call; an accepted digest gives a normal job; a withdrawal blocks again at
once; with the protection OFF the job is normal (the mark stays). The job's
`previous_facts["privileges"]` carries what the collector needs to apply the block."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import CollectJob, CollectResult, DeviceRef, ResolvedQuery
from netmon.infra.collector.runtime import InfraCollector, Unit
from netmon.infra.vsphere import privileges
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db

EXCESS = ["Host.Config.Maintenance", "VirtualMachine.Interact.PowerOff"]
DIGEST = privileges.digest(EXCESS)


class Lab:
    def __init__(self, coll: InfraCollector, device_id: int, binding_id: int) -> None:
        self.coll = coll
        self.device_id = device_id
        self.binding_id = binding_id
        self.jobs: list[CollectJob] = []


@pytest.fixture
async def lab(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[Lab]:
    d = await make_device(admin, name="vc-gate")
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_vsphere_sources (binding_id, privilege_state, "
                "privileges_excess, privileges_digest) VALUES (:b, 'excess', CAST(:x AS jsonb), :g)"
            ),
            {
                "b": b,
                "x": '[{"privilege": "Host.Config.Maintenance", "entities": [], "more": 0}, '
                '{"privilege": "VirtualMachine.Interact.PowerOff", "entities": [], "more": 0}]',
                "g": DIGEST,
            },
        )
        await s.commit()
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.now = now  # type: ignore[attr-defined]
    c.plan.devices[d["id"]] = DeviceRef(d["id"], "vc-gate", "127.0.0.1")
    out = Lab(c, d["id"], int(b))

    async def run_job(job: CollectJob, ctx: Any, opener: Any = None) -> CollectResult:
        out.jobs.append(job)
        return CollectResult(job.job_id, job.source, job.device.id, "t", "t", "ok")

    async def no_credential(gk: Any) -> Any:
        return None

    async def not_paused(gk: Any, handle: Any) -> Any:
        return None

    c.pool.run_job = run_job  # type: ignore[method-assign]
    c.resolve_credential = no_credential  # type: ignore[method-assign]
    c._blocked = not_paused  # type: ignore[method-assign]  # noqa: SLF001
    yield out


async def _state(rt: Runtime, device_id: int, state: str) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state, error_class, "
                "error) VALUES (:d, 'vsphere', :st, 'excess_privileges', 'Collection blocked: x') "
                "ON CONFLICT (device_id, source) DO UPDATE SET state = EXCLUDED.state"
            ),
            {"d": device_id, "st": state},
        )
        await s.commit()


async def _collect(lab: Lab) -> CollectResult:
    q = ResolvedQuery(lab.binding_id, "about", "vsphere", {"mode": "about"})
    unit = Unit(("u",), lab.device_id, "vsphere", lab.binding_id, q, 60, "availability", [])
    return await lab.coll._collect((lab.device_id, "vsphere"), [unit])  # noqa: SLF001


def _facts(job: CollectJob) -> dict[str, Any]:
    return dict((job.previous_facts or {})["privileges"])


async def test_blocked_source_check_only_then_no_remote_call(rt: Runtime, lab: Lab) -> None:
    await _state(rt, lab.device_id, "blocked")
    res = await _collect(lab)  # due: a check-only job, no queries
    assert res.outcome == "ok" and len(lab.jobs) == 1
    job = lab.jobs[0]
    assert job.queries == []
    f = _facts(job)
    assert f["force"] is True and f["check_only"] is True and f["block"] is True
    assert f["accepted_digest"] is None and f["interval_s"] == 86_400 and f["batch"] == 200
    assert job.deadline_s >= 120
    # between checks: the blocked result, no job at all (no remote call)
    lab.coll.now[0] += 60  # type: ignore[attr-defined]
    res = await _collect(lab)
    assert len(lab.jobs) == 1
    assert res.outcome == "failed" and res.error is not None
    assert (res.error.step, res.error.cls) == ("privileges", "excess_privileges")
    assert res.error.message == "Collection blocked: x"
    # forced (an admin's check, an acceptance): a check-only job at once
    lab.coll.force_privilege_check(lab.device_id)
    await _collect(lab)
    assert len(lab.jobs) == 2 and lab.jobs[1].queries == []
    # the check interval passed: the next check-only job
    lab.coll.now[0] += 86_400  # type: ignore[attr-defined]
    await _collect(lab)
    assert len(lab.jobs) == 3 and lab.jobs[2].queries == []


async def test_accepted_normal_job_withdrawn_blocked_again(
    rt: Runtime, admin: httpx.AsyncClient, lab: Lab
) -> None:
    await _state(rt, lab.device_id, "ok")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_vsphere_sources SET risk_accepted_digest = :g"), {"g": DIGEST}
        )
        await s.commit()
    await _collect(lab)
    job = lab.jobs[-1]
    assert [q.query_id for q in job.queries] == ["about"]  # a normal job
    f = _facts(job)
    assert f["accepted_digest"] == DIGEST and f["block"] is True and f["force"] is False
    assert "check_only" not in f
    # withdrawn: the endpoint blocks at once; the gate then serves the blocked state
    rt.features.values["infra_virtualization"] = True
    try:
        r = await admin.delete(f"/api/infra/vsphere/{lab.binding_id}/privileges/accept")
        assert r.status_code == 200, r.text
        assert r.json()["privileges"]["blocking"] is True
    finally:
        rt.features.values.pop("infra_virtualization", None)
    n = len(lab.jobs)
    lab.coll._privilege_due[lab.device_id] = lab.coll.now[0] + 3600  # type: ignore[attr-defined]  # noqa: SLF001
    res = await _collect(lab)
    assert len(lab.jobs) == n  # no job: blocked between checks
    assert res.error is not None and res.error.cls == "excess_privileges"


async def test_protection_off_normal_job_with_the_mark(
    rt: Runtime, admin: httpx.AsyncClient, lab: Lab
) -> None:
    await _state(rt, lab.device_id, "ok")
    await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
    rt.features.values["infra_virtualization"] = True
    try:
        await _collect(lab)
        job = lab.jobs[-1]
        assert job.queries and _facts(job)["block"] is False
        # the collector then does not block (warning only); the device keeps the mark
        rep = {"state": "excess", "digest": DIGEST, "excess": [{"privilege": p} for p in EXCESS]}
        assert not privileges.blocking(rep, _facts(job)["accepted_digest"], _facts(job)["block"])
        got = (await admin.get(f"/api/devices/{lab.device_id}")).json()
        assert got["infra_warnings"] == ["excess_privileges"]
    finally:
        rt.features.values.pop("infra_virtualization", None)
        await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": True})


async def test_other_sources_untouched(rt: Runtime, lab: Lab) -> None:
    q = ResolvedQuery(lab.binding_id, "x", "http_get", {"path": "/"})
    unit = Unit(("h",), lab.device_id, "http", lab.binding_id, q, 60, "availability", [])
    await lab.coll._collect((lab.device_id, "http"), [unit])  # noqa: SLF001
    assert lab.jobs[-1].previous_facts is None
