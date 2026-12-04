"""[infra-S6] S6-08 the cmdlet account's excess check (architecture § IT.11.7) and the `psrp`
connection test, over the real shell transport and psrpcore's server side
(tests/fakes_psrp.py). `Get-Command` profiles: exact, excess (a `Set-*`), missing."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("psrpcore")

from netmon.infra.collector.interface import (  # noqa: E402
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool  # noqa: E402
from netmon.infra.kinds import mgmt_cmdlet  # noqa: E402
from netmon.infra.psrp import catalog, conntest, privileges  # noqa: E402
from netmon.infra.psrp import session as psession  # noqa: E402
from tests.fakes_psrp import FakeShell, WsmanShellMock  # noqa: E402
from tests.test_infra_psrp import MEMBERS, PASSWORD, _install  # noqa: E402

EXACT = sorted({e.cmdlet for e in catalog.ENTRIES} | {"Get-Command", "Get-Help", "Select-Object"})
EXCESS = [*EXACT, "Set-Mailbox", "Remove-MailboxDatabase"]
MISSING = [n for n in EXACT if n != "Get-Queue"]
SERVERS = [{"Name": "EX01", "Fqdn": "ex01.example.test"}]


def _cmds(names: list[str]) -> list[dict[str, Any]]:
    return [{"Name": n, "CommandType": "Function"} for n in names]


def _shell(names: list[str] | None, **kw: Any) -> Any:
    out = {"Get-ExchangeServer": SERVERS}
    if names is not None:
        out["Get-Command"] = _cmds(names)
    return lambda: FakeShell(out, **kw)


def test_classify() -> None:
    assert privileges.classify(EXACT)["state"] == "read_only"
    assert privileges.classify(EXACT)["notes"] == []
    ex = privileges.classify(EXCESS)
    assert ex["state"] == "excess" and ex["method"] == "exchange_rbac"
    assert [e["privilege"] for e in ex["excess"]] == ["Remove-MailboxDatabase", "Set-Mailbox"]
    assert ex["digest"] == privileges.digest(["Remove-MailboxDatabase", "Set-Mailbox"])
    miss = privileges.classify(MISSING)
    assert miss["state"] == "read_only" and miss["notes"] == ["missing: Get-Queue"]
    assert privileges.classify([n.lower() for n in EXACT])["state"] == "read_only"


async def _job(queries: list[ResolvedQuery], facts: dict[str, Any]) -> Any:
    job = CollectJob(
        job_id=CollectJob.new_id(), source="psrp",
        device=DeviceRef(id=1, name="exchange-org", host="org-display-only.example.test"),
        binding_ids=[9], queries=queries, credential=CredentialHandle("psrp", "node:3"),
        deadline_s=30, previous_facts=facts,
    )  # fmt: skip
    pool = SessionPool()

    async def open_credential(_h: CredentialHandle) -> dict:
        return {"username": "svc-excmd@example.test", "password": PASSWORD, "transport": "https"}

    try:
        return await pool.run_job(job, ExecCtx(), open_credential)
    finally:
        await pool.close()


def _q() -> ResolvedQuery:
    fields = mgmt_cmdlet.validate_fields({"ref": "exchange.servers"}, "q").fields
    return ResolvedQuery(9, "servers", "mgmt_cmdlet", dict(fields))


FACTS = {"privileges": {"force": True, "block": True}, "psrp": {"servers": MEMBERS}}


async def test_exact_profile_read_only_one_runspace(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _install(WsmanShellMock(_shell(EXACT)), monkeypatch)
    res = await _job([_q()], FACTS)
    assert res.outcome == "ok", res
    assert res.facts["privileges"]["state"] == "read_only"
    shell = next(iter(m.shells.values()))
    assert len(m.shells) == 1  # the check and the queries share the pass's runspace
    assert [p[0][0] for p in shell.pipelines] == ["Get-Command", "Get-ExchangeServer"]
    assert shell.pipelines[0] == [("Get-Command", False, [])]
    assert [op for _h, op, _r in m.log][-1] == "Delete"


async def test_excess_blocks_before_any_query(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _install(WsmanShellMock(_shell(EXCESS)), monkeypatch)
    res = await _job([_q()], FACTS)
    assert res.outcome == "failed" and (res.error.step, res.error.cls) == (
        "privileges", "excess_privileges",
    )  # fmt: skip
    assert res.facts["privileges"]["state"] == "excess"
    shell = next(iter(m.shells.values()))
    assert [p[0][0] for p in shell.pipelines] == ["Get-Command"]  # nothing else was sent
    assert [op for _h, op, _r in m.log][-1] == "Delete"
    # accepted: runs
    m2 = _install(WsmanShellMock(_shell(EXCESS)), monkeypatch)
    digest = res.facts["privileges"]["digest"]
    ok = await _job([_q()], {**FACTS, "privileges": {"force": True, "block": True,
                                                     "accepted_digest": digest}})  # fmt: skip
    assert ok.outcome == "ok"
    assert [p[0][0] for p in next(iter(m2.shells.values())).pipelines] == [
        "Get-Command", "Get-ExchangeServer",
    ]  # fmt: skip


async def test_get_command_missing_is_unknown_and_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(WsmanShellMock(_shell(None, missing=("Get-Command",))), monkeypatch)
    res = await _job([_q()], FACTS)
    assert res.outcome == "ok" and res.facts["privileges"]["state"] == "unknown"


async def test_check_only_job_closes_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _install(WsmanShellMock(_shell(EXACT)), monkeypatch)
    res = await _job([], FACTS)
    assert res.outcome == "ok" and res.facts["privileges"]["state"] == "read_only"
    assert [op for _h, op, _r in m.log][-1] == "Delete"


async def test_connection_test(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.util import egress

    async def resolves(host: str, port: int, **kw: Any) -> list[str]:
        return ["192.0.2.21"]

    monkeypatch.setattr(egress, "checked_addresses", resolves)
    _install(WsmanShellMock(_shell(EXCESS)), monkeypatch)
    secret = {"username": "svc-excmd@example.test", "password": PASSWORD, "transport": "https"}
    out = await conntest.run(secret, psession.Server(11, "EX01", "ex01.example.test"))
    assert out["ok"] and out["kind"] == "psrp" and out["server"] == "EX01"
    assert [s["step"] for s in out["steps"]] == list(conntest.STEPS)
    assert out["steps"][-1]["detail"] == "more than the approved commands"
    assert out["privileges"]["state"] == "excess"
    with pytest.raises(conntest.PsrpTestError) as e:
        await conntest.run({**secret, "transport": "http"}, psession.Server(11, "EX01", "x"))
    assert e.value.reason == "https_required"
    _install(WsmanShellMock(_shell(EXACT), refuse_hosts=("ex01.example.test",)), monkeypatch)
    with pytest.raises(conntest.PsrpTestError) as e:
        await conntest.run(secret, psession.Server(11, "EX01", "ex01.example.test"))
    assert (e.value.step, e.value.reason) == ("connect", "refused")
    assert [s["step"] for s in e.value.steps] == ["resolve", "connect"]
    assert PASSWORD not in str(e.value.detail())
