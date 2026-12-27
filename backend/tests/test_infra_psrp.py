"""[infra-S6] S6-07 the PSRP collector end to end over the real WS-Man shell transport
(`psrp.transport.Transport` / `ShellClient`) against an httpx mock of Exchange's `/PowerShell/`
endpoint driven by psrpcore's server side (tests/fakes_psrp.py). Kerberos itself is S3's code
(`gss.py`, tested there and with the KDC sim by QA's PSRP stub, S6-Q5): here the client runs
without a connection-bound context.

Checked: one runspace per pass on the first member that answers (failover), every query in it,
`Delete` of our shell always; only the Exchange resource URI and the six shell operations;
`for_each_member` rows; RBAC-missing cmdlet → denied; https_required before any request; the
answer size cap before XML parsing; the job's device (the organisation) never contacted."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import mgmt_cmdlet
from netmon.infra.kinds.base import KindFieldError

pytest.importorskip("psrpcore")

from netmon.infra import kinds  # noqa: E402
from netmon.infra.psrp import session as psession  # noqa: E402
from netmon.infra.psrp import transport as tr  # noqa: E402
from netmon.infra.winrm import wsman  # noqa: E402
from tests.conftest import requires_db  # noqa: E402
from tests.fakes_psrp import FakeShell, WsmanShellMock  # noqa: E402

PKG = Path(__file__).resolve().parents[1] / "netmon" / "infra" / "psrp"
PASSWORD = "Psrp-PW-MARKER-31"  # noqa: S105 - a marker grepped for
MEMBERS = [
    {"device_id": 11, "name": "EX01", "host": "ex01.example.test"},
    {"device_id": 12, "name": "EX02", "host": "ex02.example.test"},
]
OUTPUTS = {
    "Get-ExchangeServer": [{"Name": "EX01", "Fqdn": "ex01.example.test", "Edition": "Standard"}],
    "Get-Queue": [{"Identity": "EX0x\\Submission", "MessageCount": 4, "LastError": "a@b"}],
    "Get-MailboxDatabaseCopyStatus": [{"Name": "DB01\\EX01", "Status": "Mounted"}],
}


@pytest.fixture
def mock(monkeypatch: pytest.MonkeyPatch) -> WsmanShellMock:
    m = WsmanShellMock(lambda: FakeShell(OUTPUTS))
    return _install(m, monkeypatch)


def _install(m: WsmanShellMock, monkeypatch: pytest.MonkeyPatch) -> WsmanShellMock:
    async def factory(server: psession.Server, secret: Any, limits: psession.PsrpLimits) -> Any:
        assert secret["password"] == PASSWORD  # the credential reaches only the transport
        if secret.get("transport") == "http" and limits.https_only:
            raise AssertionError("https_required must refuse before a transport exists")
        http = httpx.AsyncClient(transport=httpx.MockTransport(m))
        url = tr.endpoint_url(server.host, "https", None)
        client = tr.ShellClient(http, url, None, [PASSWORD])
        wl = wsman.Limits(response_max_bytes=limits.response_max_bytes, timeout_s=5)
        return tr.Transport(client, wl), http

    monkeypatch.setattr(psession.PsrpSession, "transport_factory", staticmethod(factory))
    return m


def _q(
    qid: str, ref: str, *, each: bool = False, members: list[dict] | None = None
) -> ResolvedQuery:
    fields = {**mgmt_cmdlet.validate_fields({"ref": ref}, "q").fields,
              "servers": members if members is not None else MEMBERS,
              "for_each_member": each}  # fmt: skip
    return ResolvedQuery(binding_id=9, query_id=qid, kind="mgmt_cmdlet", fields=fields)


async def _run(
    *queries: ResolvedQuery, secret: dict | None = None, ctx: ExecCtx | None = None
) -> Any:
    job = CollectJob(
        job_id=CollectJob.new_id(),
        source="psrp",
        device=DeviceRef(id=1, name="exchange-org", host="org-display-only.example.test"),
        binding_ids=[9],
        queries=list(queries),
        credential=CredentialHandle("psrp", "node:3"),
        deadline_s=30,
    )
    s = secret or {"username": "svc-excmd@example.test", "password": PASSWORD,
                   "realm": "EXAMPLE.TEST", "transport": "https"}  # fmt: skip
    pool = SessionPool()

    async def open_credential(_h: CredentialHandle) -> dict:
        return s

    try:
        return await pool.run_job(job, ctx or ExecCtx(), open_credential)
    finally:
        await pool.close()


# ------------------------------------------------------------------ kind
def test_kind_entry_and_fields() -> None:
    spec = kinds.REGISTRY["mgmt_cmdlet"]
    assert (spec.source, spec.safety_class, spec.user_authorable) == (
        "psrp",
        "R2",
        "reference_only",
    )
    assert kinds.kind_refusal("mgmt_cmdlet", "shipped") is None
    for src in ("user", "community"):
        assert kinds.kind_refusal("mgmt_cmdlet", src, fields={"ref": "exchange.servers"}) == (
            "mgmt_cmdlet queries are allowed only in shipped templates"
        )
    v = mgmt_cmdlet.validate_fields({"ref": "exchange.queues"}, "q")
    assert v.fields == {"ref": "exchange.queues", "args": {}}
    assert v.row_fields == ("Identity", "DeliveryType", "Status", "MessageCount", "NextHopDomain",
                            "server")  # fmt: skip
    assert mgmt_cmdlet.describe(v.fields) == "management cmdlet exchange.queues (Get-Queue)"


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [
        ({"ref": "exchange.queues", "args": {"Server": "EX01"}}, "q.args.Server",
         "argument Server is bound by code"),
        ({"ref": "exchange.copy_status", "args": {"Identity": "DB1"}}, "q.args.Identity",
         "argument Identity is bound by code"),
        ({"ref": "exchange.servers", "args": {"Filter": "x"}}, "q.args",
         "ref exchange.servers takes no argument Filter"),
        ({"ref": "Get-Mailbox"}, "q.ref", "invalid value: must be one of exchange.copy_status, "
         "exchange.database_status, exchange.dag_status, exchange.servers, "
         "exchange.component_state, exchange.queues, exchange.certificates"),
        ({"ref": "exchange.servers", "script": "Get-Date"}, "q", "unknown key: script"),
    ],
)  # fmt: skip
def test_field_errors(fields: dict, path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        mgmt_cmdlet.validate_fields(fields, "q")
    assert (e.value.path, e.value.message) == (path, message)


# ------------------------------------------------------------------ end to end
async def test_one_runspace_per_pass_and_closed(mock: WsmanShellMock) -> None:
    res = await _run(
        _q("servers", "exchange.servers"),
        _q("copies", "exchange.copy_status"),
        _q("queues", "exchange.queues", each=True),
    )
    assert res.outcome == "ok", res
    by = {r.query_id: r for r in res.results}
    assert (
        by["servers"].rows[0]["Name"] == "EX01" and by["servers"].rows[0]["Edition"] == "Standard"
    )
    assert [r["server"] for r in by["queues"].rows] == ["EX01", "EX02"]
    assert all("LastError" not in r for r in by["queues"].rows)
    shell = next(iter(mock.shells.values()))
    assert len(mock.shells) == 1  # one runspace for the pass
    assert shell.pipelines == [
        [("Get-ExchangeServer", False, [])],
        [("Get-MailboxDatabaseCopyStatus", False, [])],
        [("Get-Queue", False, [("Server", "EX01")])],
        [("Get-Queue", False, [("Server", "EX02")])],
    ]
    ops = [op for _h, op, _r in mock.log]
    assert ops[0] == "Create" and ops[-1] == "Delete" and ops.count("Delete") == 1
    assert set(ops) <= {"Create", "Command", "Send", "Receive", "Signal", "Delete"}
    assert {r for _h, _o, r in mock.log} == {tr.RESOURCE_URI}
    assert {h for h, _o, _r in mock.log} == {"ex01.example.test"}  # never the org device's host
    assert PASSWORD not in json.dumps(to_dict(res))


async def test_failover_to_the_next_member(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _install(WsmanShellMock(lambda: FakeShell(OUTPUTS), refuse_hosts=("ex01.example.test",)),
                 monkeypatch)  # fmt: skip
    res = await _run(_q("servers", "exchange.servers"))
    assert res.outcome == "ok"
    assert [h for h, op, _r in m.log if op == "Create"] == ["ex02.example.test"]
    # facts["psrp"]["server_failures"]: codes only, `at` = the job's finish time
    (f,) = res.facts["psrp"]["server_failures"]
    assert f == {"device_id": 11, "name": "EX01", "step": "connect", "reason": "refused",
                 "at": res.finished_at}  # fmt: skip
    ok = await _run(_q("servers", "exchange.servers", members=MEMBERS[1:]))
    assert ok.facts["psrp"]["server_failures"] == []


async def test_every_member_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    both = ("ex01.example.test", "ex02.example.test")
    _install(WsmanShellMock(lambda: FakeShell(OUTPUTS), refuse_hosts=both), monkeypatch)
    res = await _run(_q("servers", "exchange.servers"))
    assert res.outcome == "failed" and (res.error.step, res.error.cls) == ("connect", "refused")
    fails = res.facts["psrp"]["server_failures"]  # also on a failed job
    assert [(f["device_id"], f["reason"]) for f in fails] == [(11, "refused"), (12, "refused")]
    assert all(set(f) == {"device_id", "name", "step", "reason", "at"} for f in fails)
    assert PASSWORD not in json.dumps(fails)
    nobody = await _run(_q("servers", "exchange.servers", members=[]))
    assert nobody.outcome == "failed" and nobody.error.step == "connect"


async def test_missing_cmdlet_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    m = _install(WsmanShellMock(lambda: FakeShell(OUTPUTS, missing=("Get-Queue",))), monkeypatch)
    res = await _run(_q("servers", "exchange.servers"), _q("queues", "exchange.queues", each=True))
    by = {r.query_id: r for r in res.results}
    assert by["servers"].status == "ok" and by["queues"].status == "denied"
    assert res.outcome == "partial"
    assert [op for _h, op, _r in m.log][-1] == "Delete"


async def test_https_required_before_any_request(mock: WsmanShellMock) -> None:
    res = await _run(_q("servers", "exchange.servers"),
                     secret={"username": "u@example.test", "password": PASSWORD,
                             "transport": "http"})  # fmt: skip
    assert res.outcome == "failed" and (res.error.step, res.error.cls) == ("tls", "https_required")
    assert mock.log == []


async def test_no_credentials() -> None:
    res = await _run(_q("servers", "exchange.servers"), secret={"transport": "https"})
    assert (res.error.step, res.error.cls) == ("auth", "no_credentials")


async def test_answer_size_capped_before_parsing() -> None:
    def big(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<x>" + b"a" * 50_000 + b"</x>",
                              headers={"Content-Type": "application/soap+xml"})  # fmt: skip

    http = httpx.AsyncClient(transport=httpx.MockTransport(big))
    client = tr.ShellClient(http, "https://ex01.example.test:443/PowerShell/", None)
    t = tr.Transport(client, wsman.Limits(response_max_bytes=1000, timeout_s=5))
    with pytest.raises(wsman.WsmanError, match="larger than 1000 bytes"):
        await t.create(b"x")
    await http.aclose()


def test_shell_client_refuses_foreign_operations() -> None:
    env = tr.ShellEnvelope(
        "enumerate", "<x/>", "http://schemas.xmlsoap.org/ws/2004/09/enumeration/Enumerate"
    )
    other = tr.ShellEnvelope("create", "<x/>", tr.ACTION_CREATE)  # no Exchange resource URI
    client = tr.ShellClient(httpx.AsyncClient(), "https://ex01.example.test/PowerShell/", None)
    import asyncio

    for e in (env, other):
        with pytest.raises(wsman.WsmanError):
            asyncio.run(client.send_shell(e, wsman.Limits()))
    assert client.sent == []


def test_static_transport_uses_one_resource_and_six_actions() -> None:
    text = (PKG / "transport.py").read_text()
    uris = set(re.findall(r"http://schemas\.microsoft\.com/powershell/[\w.]+", text))
    assert uris == {tr.RESOURCE_URI}
    assert set(tr.ACTIONS) == {"create", "command", "send", "receive", "signal", "delete"}
    # nothing of WS-Transfer Put, WS-Eventing or WMI invoke
    assert "transfer/Put" not in text and "eventing" not in text.lower() and "/wmi/" not in text
    # S3's wsman.py stays read-only: no shell operations there
    s3 = (PKG.parent / "winrm" / "wsman.py").read_text()
    assert "windows/shell" not in s3 and "transfer/Create" not in s3


@requires_db
async def test_kinds_listing_lists_mgmt_cmdlet_without_a_toggle(
    rt: Any, admin: httpx.AsyncClient
) -> None:
    """[1.11 stage D] (was api.md § [infra-S6] "mgmt_cmdlet is listed only while
    infra_mgmt_cmdlets is ON"): the cmdlets toggle is removed; what decides whether a
    `mgmt_cmdlet` query runs is the `mgmt_cmdlets` risk accepted on the device's PowerShell
    collection sensor, so the kind is always listed, with its safety class unchanged (R2,
    reference-only: never user-authorable), whatever the stored 1.10 toggles say."""
    old = dict(rt.features.values)
    try:
        for stored in (False, True):
            rt.features.values["infra_applications"] = stored
            rt.features.values["infra_mgmt_cmdlets"] = stored
            items = {k["kind"]: k for k in (await admin.get("/api/infra/kinds")).json()["items"]}
            assert {"ldap_read", "probe", "mgmt_cmdlet"} <= set(items), sorted(items)
            m = items["mgmt_cmdlet"]
            assert (m["source"], m["safety_class"], m["user_authorable"], m["installed"]) == (
                "psrp", "R2", "reference_only", True,
            )  # fmt: skip
    finally:
        rt.features.values = old
