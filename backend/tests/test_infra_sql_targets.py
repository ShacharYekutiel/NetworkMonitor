"""[infra-S5] S5-04 several SQL Server instances on one device (lead ruling: per instance).

- The collector's privilege gate for source `db` runs **per target** (instance, port): a
  blocked instance's queries are not run, the others are; the job stops only when every target
  is blocked; `facts["privileges_by_target"]` carries each report and the store gives each
  binding its own (`store.report_for`). Other sources are unchanged (their own tests).
- NL-1 at bind (network lead's ruling and conditions): a credential that **fixes** an instance
  or a port refuses a binding naming another (`422 secret_required`); a credential that fixes
  neither may serve several instances of the same device; the bind has no host override (the
  `sql` body refuses any other key); the bind audit lists the instance / port, never the
  secret."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import sql_query
from netmon.infra.sql import session as S
from netmon.infra.sql import store
from netmon.util import egress
from tests.conftest import make_device, requires_db
from tests.test_infra_sql_conntest import sql_stub

DBS = "SELECT name, state_desc FROM sys.databases"


@pytest.fixture
def loopback() -> Iterator[None]:
    egress.override_loopback(True)
    yield
    egress.override_loopback(None)


def _q(port: int, instance: str | None = None, binding: int = 1) -> ResolvedQuery:
    f = sql_query.validate_fields(
        {"engine": "mssql", "statement": DBS, "columns": {"name": "name"},
         "instance": instance, "port": port}, "q",
    ).fields  # fmt: skip
    return ResolvedQuery(binding_id=binding, query_id="databases", kind="sql_query", fields=f)


def _pair(factory: Any) -> tuple[Any, Any]:
    """Two instances of one machine: A read-only, B sysadmin (one certificate, one login)."""
    a = sql_stub(factory, "2022")
    b = sql_stub(factory, "2019", profile="sysadmin", password=a.password)
    b.pki, b.cert_sha256 = a.pki, a.cert_sha256
    for st in (a, b):
        st.add_statement("databases", DBS, ["name", "state_desc"])
    return a, b


async def _run(a: Any, queries: list[ResolvedQuery], privileges: dict[str, Any]) -> Any:
    pool = SessionPool()

    async def cred(_h: Any) -> dict[str, Any]:
        return {
            "auth": "sql", "username": a.username, "password": a.password, "port": a.port,
            "encrypt": "mandatory", "verify_tls": False, "pinned_sha256": a.cert_sha256,
        }  # fmt: skip

    job = CollectJob(CollectJob.new_id(), "db", DeviceRef(5, "sql", a.host),
                     sorted({q.binding_id for q in queries}), queries,
                     CredentialHandle("db", "node:5"), 30,
                     previous_facts={"privileges": privileges})  # fmt: skip
    try:
        return await pool.run_job(job, ExecCtx(), cred)
    finally:
        await pool.close()


async def test_gate_per_instance(loopback: None, tds_sim_factory: Any) -> None:
    a, b = _pair(tds_sim_factory)
    qa, qb = _q(a.port, binding=1), _q(b.port, "INST2", binding=2)
    res = await _run(a, [qa, qb], {"block": True, "interval_s": 3600})
    assert res.outcome == "partial", res
    by_id = {r.binding_id: r for r in res.results}
    assert by_id[1].status == "ok"
    assert by_id[2].status == "error"
    assert by_id[2].message == "not run: blocked by excess rights"
    facts = res.facts or {}
    bt = facts["privileges_by_target"]
    assert bt[S.key_str((None, a.port))]["state"] == "read_only"
    assert bt[S.key_str(("INST2", b.port))]["state"] == "excess"
    assert all(r["checked"] is True for r in bt.values())
    assert facts["privileges"] == bt[S.key_str((None, a.port))]
    # B's catalog statement never reached it (only the privilege reads)
    assert not [e for e in b.entries("batch") if e.get("query_id") == "databases"]
    assert [e for e in a.entries("batch") if e.get("query_id") == "databases"]
    # B accepted (its digest): B runs too
    digest = bt[S.key_str(("INST2", b.port))]["digest"]
    accepted = {S.key_str(("INST2", b.port)): digest}
    res = await _run(a, [qa, qb], {"block": True, "interval_s": 3600, "by_target": accepted})
    assert res.outcome == "ok", res
    # only B: every target blocked → the job stops at the check, as the other sources
    res = await _run(a, [qb], {"block": True, "interval_s": 3600})
    assert res.outcome == "failed" and res.error is not None
    assert (res.error.step, res.error.cls) == ("privileges", "excess_privileges")
    # protection OFF: a warning only
    res = await _run(a, [qa, qb], {"block": False, "interval_s": 3600})
    assert res.outcome == "ok"
    assert a.violations == [] and b.violations == []


def test_report_for_binding() -> None:
    facts = {
        "privileges": {"state": "read_only", "checked": True},
        "privileges_by_target": {
            "|1433": {"state": "read_only", "checked": True},
            "INST2|1501": {"state": "excess", "digest": "d", "checked": True},
        },
    }
    assert store.report_for({"instance": "", "port": 1433}, facts)["state"] == "read_only"
    assert store.report_for({"instance": "INST2", "port": 1501}, facts)["state"] == "excess"
    assert store.report_for({"instance": "OTHER", "port": 9}, facts) == {}  # not in the job
    assert store.report_for({}, {"privileges": {"state": "unknown"}})["state"] == "unknown"
    assert S.binding_key({"instance": "", "port": 0}) == S.CREDENTIAL


# ------------------------------------------------------------------ NL-1 at bind
@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


async def _gate(rt: Any, device_id: int, params: dict[str, Any]) -> Any:
    from netmon.models import Device

    async with rt.sessionmaker() as session:
        d = await session.get(Device, device_id)
        return await store.check_instance_gate(session, d, params)


@requires_db
async def test_bind_gate_branches(rt: Any, apps: httpx.AsyncClient) -> None:
    from netmon.api.errors import ApiError

    async def device(name: str, **cred: Any) -> int:
        d = await make_device(apps, name=name, host=f"192.0.2.{len(name)}")
        r = await apps.put(f"/api/devices/{d['id']}/node-credentials/db",
                           json={"credentials": {"username": "u", "password": "pw-gate-1",
                                                 **cred}})  # fmt: skip
        assert r.status_code == 200, r.text
        return int(d["id"])

    # unpinned: a device-wide login → several instances of the same device are fine
    free = await device("sql-free", port=None)
    for p in ({"instance": "INST1"}, {"instance": "INST2", "port": 1501}, {"port": 1700}, {}):
        assert await _gate(rt, free, p) is None
    # a fixed port: another port, or another instance without a port → 422
    fixed_port = await device("sql-port", port=1433)
    assert await _gate(rt, fixed_port, {"port": 1433}) is None
    assert await _gate(rt, fixed_port, {"instance": "", "port": 0}) is None
    for p, loc in (({"port": 1500}, "port"), ({"instance": "INST2"}, "instance")):
        with pytest.raises(ApiError) as e:
            await _gate(rt, fixed_port, p)
        assert e.value.code == "secret_required" and e.value.status == 422
        assert e.value.details[0]["loc"] == ["body", "params", loc]
        assert "pw-gate-1" not in str(e.value.details)
    # a fixed instance: another instance → 422; the same (any case) → ok
    fixed_inst = await device("sql-inst", instance="INST1", use_browser=True)
    assert await _gate(rt, fixed_inst, {"instance": "inst1"}) is None
    with pytest.raises(ApiError) as e2:
        await _gate(rt, fixed_inst, {"instance": "INST9"})
    assert e2.value.details[0]["loc"] == ["body", "params", "instance"]


def test_bind_has_no_host_override() -> None:
    """The `sql` bind body takes only the acceptance digest: no host / address override can
    point the stored secret elsewhere (the target is the device record's own host)."""
    from netmon.schemas.infra import WinrmBindIn

    for extra in ({"host": "10.0.0.9"}, {"address": "10.0.0.9"}, {"port": 1500}):
        with pytest.raises(ValidationError):
            WinrmBindIn(**extra)
    assert WinrmBindIn(accept_risk_digest="ab" * 32).accept_risk_digest == "ab" * 32
