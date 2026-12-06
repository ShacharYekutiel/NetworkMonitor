"""[infra-S6] S6-07 / S6-08 the product's PSRP collector against QA's PSRP stub (tests/sim/psrp,
S6-Q5): Exchange's `/PowerShell/` endpoint (Microsoft.Exchange) on psrpcore's server side, with
**Kerberos from the KDC sim** (HTTPS, and HTTP with MS-WSMV encryption), several member servers
on 127.0.0.x, the SE / 2019 CLIXML fixtures, RBAC profiles and faults. The stub logs every
pipeline (command, parameters with their types, `is_script`) and every violation.

The product path is the real one: `psrp.session.open_transport` (S3's Kerberos and framing,
tlspin, the egress guard), `transport.Transport`, `client.Runspace`, the F0 session pool.
Member servers are addressed by their DNS names; the egress check maps each name to the stub's
address (and still checks it)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("psrpcore")

from netmon.infra.collector.interface import (  # noqa: E402
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.collector.sessions import SessionPool  # noqa: E402
from netmon.infra.kinds import mgmt_cmdlet  # noqa: E402
from netmon.infra.psrp import catalog, conntest  # noqa: E402
from netmon.infra.psrp import session as psession  # noqa: E402
from netmon.util import egress  # noqa: E402
from tests.conftest_psrp import PsrpKdc, PsrpStub  # noqa: E402

LEAK = "QA-LEAK-MARKER"
ADDRS = {"QA-EXSE-01": "127.0.0.151", "QA-EXSE-02": "127.0.0.152"}
MEMBERS = [
    {"device_id": 21, "name": "QA-EXSE-01", "host": "qa-exse-01.example.test"},
    {"device_id": 22, "name": "QA-EXSE-02", "host": "qa-exse-02.example.test"},
]
REFS = [
    ("servers", "exchange.servers", False),
    ("dbs", "exchange.database_status", False),
    ("dags", "exchange.dag_status", False),
    ("copies", "exchange.copy_status", True),
    ("components", "exchange.component_state", True),
    ("queues", "exchange.queues", True),
    ("certs", "exchange.certificates", True),
]


@pytest.fixture
def org(
    psrp_kdc: PsrpKdc,
    psrp_stub_factory: Callable[..., PsrpStub],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Callable[..., PsrpStub]:
    """`org(version="se", profile="exact")` → a two-server stub with Kerberos, the krb5
    environment of this process pointed at the KDC sim, the member names resolvable."""
    psrp_kdc.ensure_up()
    monkeypatch.setenv("KRB5_CONFIG", str(psrp_kdc.krb5_conf))
    monkeypatch.setenv("NETMON_DATA_DIR", str(tmp_path / "data"))
    real = egress.checked_addresses
    by_fqdn = {m["host"]: ADDRS[m["name"]] for m in MEMBERS}

    async def names(host: str, port: int, **kw: Any) -> list[str]:
        addr = by_fqdn.get(host.lower().rstrip("."))
        if addr is None:
            return await real(host, port, **kw)
        egress.check_names(host)
        return await real(addr, port, **kw)  # the address is checked as any other

    monkeypatch.setattr(egress, "checked_addresses", names)

    def start(version: str = "se", profile: str = "exact") -> PsrpStub:
        return psrp_stub_factory(
            version=version,
            profile=profile,
            kdc=psrp_kdc,
            servers=[f"{n}={a}" for n, a in ADDRS.items()],
        )

    return start


def _secret(kdc: PsrpKdc, stub: PsrpStub, **kw: Any) -> dict[str, Any]:
    s = {
        "username": kdc.user,
        "password": kdc.password,
        "realm": "EXAMPLE.TEST",
        "transport": "https",
        "port": stub.https_port,
        "verify_tls": True,
        "ca_pem": stub.ca_pem,
    }
    s.update(kw)
    return s


def _queries(refs: list[tuple[str, str, bool]] = REFS) -> list[ResolvedQuery]:
    out = []
    for qid, ref, each in refs:
        fields = {**mgmt_cmdlet.validate_fields({"ref": ref}, "q").fields, "for_each_member": each}
        out.append(ResolvedQuery(9, qid, "mgmt_cmdlet", fields, timeout_s=60))
    return out


async def _job(
    secret: dict[str, Any],
    queries: list[ResolvedQuery],
    *,
    members: list[dict[str, Any]] = MEMBERS,
    privileges: dict[str, Any] | None = None,
    ctx: ExecCtx | None = None,
) -> Any:
    facts: dict[str, Any] = {"psrp": {"servers": members}}
    if privileges is not None:
        facts["privileges"] = privileges
    job = CollectJob(
        job_id=CollectJob.new_id(), source="psrp",
        device=DeviceRef(id=1, name="exchange-org", host="org-display-only.example.test"),
        binding_ids=[9], queries=queries, credential=CredentialHandle("psrp", "node:3"),
        deadline_s=120, previous_facts=facts,
    )  # fmt: skip
    pool = SessionPool()

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    try:
        return await pool.run_job(job, ctx or ExecCtx(), open_credential)
    finally:
        await pool.close()


def _assert_clean(stub: PsrpStub) -> None:
    """Only allow-listed Command objects with typed parameters; no violation; no shell left."""
    assert stub.violations() == []
    for p in stub.pipelines():
        assert len(p["commands"]) == 1
        c = p["commands"][0]
        assert c["is_script"] is False and c["name"] in catalog.ALLOWED_CMDLETS
        for prm in c["parameters"]:
            assert prm["type"] in ("string", "switch", "bool"), prm
    assert stub.shells() == []  # the runspace is closed after each job


# ------------------------------------------------------------------ the whole option-B pass
@pytest.mark.parametrize("version", ["se", "2019"])
async def test_every_allow_listed_cmdlet_kerberos_https(
    org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc, version: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)  # NL-3: nothing of the exchange is logged, even at DEBUG
    stub = org(version=version)
    secret = _secret(psrp_kdc, stub)
    res = await _job(secret, _queries(), privileges={"force": True, "block": True})
    assert res.outcome == "ok", res
    assert res.facts["privileges"]["state"] == "read_only"
    _assert_clean(stub)
    names = [p["commands"][0]["name"] for p in stub.pipelines()]
    assert names[0] == "Get-Command"  # the excess check first, in the same runspace
    assert {p["server"] for p in stub.pipelines()} == {"QA-EXSE-01"}  # one serving member
    by = {r.query_id: r for r in res.results}
    assert all(r.status == "ok" for r in res.results), [
        (r.query_id, r.message) for r in res.results
    ]
    assert {r["server"] for r in by["queues"].rows} == {"QA-EXSE-01", "QA-EXSE-02"}
    assert set(by["certs"].rows[0]) == {*catalog.properties("exchange.certificates"), "server"}
    sizes = [r["DatabaseSize"] for r in by["dbs"].rows]
    assert sizes and all(isinstance(s, int) and s > 0 for s in sizes)  # both shapes → bytes
    assert all(
        isinstance(r["Status"], str) and not r["Status"].isdigit() for r in by["copies"].rows
    )
    blob = json.dumps(to_dict(res)) + caplog.text
    assert LEAK not in blob and psrp_kdc.password not in blob
    for marker in ("Get-MailboxDatabaseCopyStatus", "<Obj", "qa-exse-02.example.test"):
        assert marker not in caplog.text, marker


async def test_http_with_kerberos_message_encryption(
    org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc
) -> None:
    stub = org()
    secret = _secret(psrp_kdc, stub, transport="http", port=stub.http_port)
    refused = await _job(secret, _queries(REFS[:1]))
    assert (refused.error.step, refused.error.cls) == ("tls", "https_required")
    assert stub.pipelines() == []
    res = await _job(secret, _queries(REFS[:2]), ctx=ExecCtx(exchange_psrp_https_only=False))
    assert res.outcome == "ok", res
    creates = [e for e in stub.log() if e.get("op") == "create"]
    assert creates and all(e.get("encrypted") for e in creates)
    _assert_clean(stub)


async def test_failover_and_wrong_password(org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc) -> None:
    stub = org()
    stub.set_faults({"fault": "drop", "op": "create", "server": "QA-EXSE-01"})
    res = await _job(_secret(psrp_kdc, stub), _queries(REFS[:1]))
    assert res.outcome == "ok", res
    assert {p["server"] for p in stub.pipelines()} == {"QA-EXSE-02"}
    stub.clear_faults()
    stub.clear_log()
    bad = await _job(_secret(psrp_kdc, stub, password="wrong-" + psrp_kdc.password),
                     _queries(REFS[:1]))  # fmt: skip
    assert bad.outcome == "failed" and bad.auth_failed
    assert stub.pipelines() == [] and psrp_kdc.password not in json.dumps(to_dict(bad))


# ------------------------------------------------------------------ RBAC profiles (S6-08)
async def test_excess_profile_blocks_before_any_query(
    org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc
) -> None:
    stub = org(profile="excess")
    res = await _job(_secret(psrp_kdc, stub), _queries(), privileges={"force": True, "block": True})
    assert (res.error.step, res.error.cls) == ("privileges", "excess_privileges")
    excess = [e["privilege"] for e in res.facts["privileges"]["excess"]]
    assert "Set-Mailbox" in excess and "Remove-MailboxDatabase" in excess
    assert [p["commands"][0]["name"] for p in stub.pipelines()] == ["Get-Command"]
    _assert_clean(stub)


async def test_partial_and_missing_profiles(
    org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc
) -> None:
    stub = org(profile="partial")
    res = await _job(_secret(psrp_kdc, stub), _queries(), privileges={"force": True, "block": True})
    assert res.facts["privileges"]["notes"] == ["missing: Get-ExchangeCertificate"]
    by = {r.query_id: r for r in res.results}
    assert by["certs"].status == "denied" and by["servers"].status == "ok"
    stub.set_profile("missing")
    res = await _job(_secret(psrp_kdc, stub), _queries(REFS[:1]),
                     privileges={"force": True, "block": True})  # fmt: skip
    assert res.outcome == "ok" and res.facts["privileges"]["state"] == "unknown"
    _assert_clean(stub)


async def test_connection_test(org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc) -> None:
    stub = org(profile="excess")
    server = psession.Server(21, "QA-EXSE-01", "qa-exse-01.example.test")
    out = await conntest.run(_secret(psrp_kdc, stub), server)
    assert [s["step"] for s in out["steps"]] == list(conntest.STEPS)
    assert out["steps"][-1]["detail"] == "more than the approved commands"
    assert stub.shells() == []


# ------------------------------------------------------------------ faults (NL-3 / NL-4)
async def test_public_key_request_refused(org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc) -> None:
    stub = org()
    stub.set_faults({"fault": "public_key_request", "on": "open"})
    res = await _job(_secret(psrp_kdc, stub), _queries(REFS[:1]))
    assert res.outcome == "failed"
    assert not [v for v in stub.violations() if v["kind"] == "public_key_sent"]
    assert stub.shells() == []


@pytest.mark.parametrize("fault", ["doctype", "cmdlet_error", "oversized"])
async def test_hostile_answers(org: Callable[..., PsrpStub], psrp_kdc: PsrpKdc, fault: str) -> None:
    stub = org()
    f: dict[str, Any] = {"fault": fault, "cmdlet": "Get-Queue"}
    if fault == "oversized":
        f["bytes"] = 200_000
    stub.set_faults(f)
    res = await _job(_secret(psrp_kdc, stub), _queries([("queues", "exchange.queues", False)]),
                     ctx=ExecCtx(response_max_bytes=100_000))  # fmt: skip
    r = res.results[0]
    blob = json.dumps(to_dict(res))
    assert LEAK not in blob
    if fault == "doctype":
        assert r.status == "error"
    if fault == "cmdlet_error" and r.message:
        assert "'" not in r.message  # literals cut
    assert stub.shells() == [] and stub.violations() == []
