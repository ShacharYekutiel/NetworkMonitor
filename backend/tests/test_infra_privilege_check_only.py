"""[infra-S3] QA2 defect on S3-08: the check-only job of a blocked source (no queries) is driven
by the `PrivilegeSource` registry — every source with a privilege state opens its own session
kind (`session_kind`) and runs its check — so a blocked Windows server is re-checked and stays
`blocked` / `excess_privileges` (never `failed` / "unknown kind"); a narrowed account
unblocks."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from netmon.infra import kinds
from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.privileges import check
from netmon.infra.privileges import state as pstate

D1 = "e" * 64


def test_every_source_names_its_session_kind() -> None:
    for src in pstate.SOURCES.values():
        assert src.session_kind and kinds.get(src.session_kind) is not None, src.source


@pytest.mark.parametrize("source", sorted(pstate.SOURCES))
def test_check_only_job_runs_the_check(source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class Sess:
        async def open(self, ref: Any, secret: Any) -> None:
            calls.append("open")

        async def close(self) -> None:
            calls.append("close")

    reports = [
        {"state": "excess", "method": "check_access", "digest": D1,
         "excess": [{"privilege": "Administrators"}]},
        {"state": "read_only", "method": "check_access", "digest": None, "excess": []},
    ]  # fmt: skip

    async def checker(_s: Any) -> dict[str, Any]:
        calls.append("check")
        return reports.pop(0)

    kind = pstate.SOURCES[source].session_kind
    real_get = kinds.get
    monkeypatch.setattr(
        kinds,
        "get",
        lambda k: (
            dataclasses.replace(real_get(k), session_factory=Sess) if k == kind else real_get(k)
        ),
    )
    monkeypatch.setattr(check, "winrm_checker", lambda: checker)
    monkeypatch.setattr(check, "storage_checker", lambda: checker)
    monkeypatch.setattr(check, "sql_checker", lambda: checker)  # [infra-S5]
    monkeypatch.setattr(check, "psrp_checker", lambda: checker)  # [infra-S6]
    if source == "vsphere":
        from netmon.infra.collector import sessions as cs

        async def vs_hook(sess: Any, job: Any, ctx: Any, extra: dict) -> Any:
            return await cs._storage_privileges(sess, job, ctx, extra)  # noqa: SLF001

        monkeypatch.setattr(cs, "_vsphere_privileges", vs_hook)

    def job() -> CollectJob:
        return CollectJob(
            job_id=CollectJob.new_id(),
            source=source,
            device=DeviceRef(7, "srv", "192.0.2.9", "server"),
            binding_ids=[1],
            queries=[],
            credential=CredentialHandle(source, "node:1"),
            deadline_s=30.0,
            previous_facts={"privileges": {"force": True, "check_only": True, "block": True,
                                           "accepted_digest": None, "interval_s": 3600}},
        )  # fmt: skip

    async def secret(_h: Any) -> dict[str, Any]:
        return {"username": "u", "password": "p"}

    async def go() -> list[Any]:
        pool = SessionPool()
        out = [await pool.run_job(job(), ExecCtx(), secret) for _ in range(2)]
        await pool.close()
        return out

    first, second = asyncio.run(go())
    assert first.outcome == "failed"
    assert (first.error.step, first.error.cls) == ("privileges", "excess_privileges")
    assert first.facts["privileges"]["state"] == "excess"
    assert second.outcome == "ok" and second.facts["privileges"]["state"] == "read_only"
    assert calls.count("check") == 2 and calls[0] == "open"
