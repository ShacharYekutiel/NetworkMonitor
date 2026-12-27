"""[infra-S3] S3-09 the bind of a winrm template: the dry run's `winrm` block (`WinrmPreview`:
about / about_error, privileges, the live services list of windows_app_generic capped at
`infra_query_max_rows`, set counts; nothing stored) and the apply body `winrm`
(`accept_risk_digest`: a fresh check, a stale digest → 409 and nothing created; an acceptance is
stored with its audit row)."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import QueryResult
from netmon.infra.servers import bind as sb
from tests.conftest import make_device, requires_db

D1 = "c" * 64
EXCESS = {"state": "excess", "method": "check_access", "excess": [{"privilege": "Administrators"}],
          "digest": D1, "notes": ["uac_filtered"]}  # fmt: skip


def _ok(rows: list[dict[str, Any]], truncated: bool = False) -> QueryResult:
    return QueryResult("q", 0, "ok", rows=rows, truncated=truncated)


def test_about_and_services() -> None:
    about, err = sb.about_of(_ok([{"Caption": "Microsoft Windows Server 2022 Standard",
                                    "Version": "10.0.20348", "ProductType": "3"}]))  # fmt: skip
    assert err is None and about == {"caption": "Microsoft Windows Server 2022 Standard",
                                     "version": "10.0.20348", "product_type": 3}  # fmt: skip
    about, err = sb.about_of(QueryResult("os", 0, "denied", message="access denied"))
    assert about is None and err is not None and err["reason"] == "denied"
    assert sb.about_of(None)[1]["step"] == "connect"  # type: ignore[index]
    rows = [{"Name": n, "DisplayName": n.upper(), "StartMode": "Auto", "State": "Running"}
            for n in ("w3svc", "Spooler", "bits")]  # fmt: skip
    svcs, capped = sb.services_of(_ok(rows), 2)
    assert [s["name"] for s in svcs or []] == ["bits", "Spooler"] and capped is True
    assert sb.services_of(_ok(rows, truncated=True), 10)[1] is True
    assert sb.services_of(_ok(rows), 10)[1] is False
    assert sb.services_of(QueryResult("s", 0, "failed"), 10) == (None, False)


class _Runner:
    def __init__(self, services: QueryResult) -> None:
        self.sessions = {"winrm": SimpleNamespace()}
        self.ctx = SimpleNamespace(query_max_rows=2)
        self.services = services
        self.ran: list[Any] = []

    async def run(self, q: Any, timeout_s: float) -> QueryResult:
        self.ran.append(q)
        return self.services


def test_preview_block(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.infra.privileges import check

    async def checker(_s: Any) -> dict[str, Any]:
        return dict(EXCESS)

    monkeypatch.setattr(check, "winrm_checker", lambda: checker)
    snap = {"template": {"id": "windows_app_generic", "requires": {"source": "winrm"}},
            "instance_sets": []}  # fmt: skip
    facts = sb.PreviewFacts("windows_app_generic", True, 500, snap)
    rows = [{"Name": f"s{i}", "DisplayName": "x", "StartMode": "Auto", "State": "Running"}
            for i in range(3)]  # fmt: skip
    runner = _Runner(_ok(rows))
    os_row = _ok([{"Caption": "Windows", "Version": "10.0.20348", "ProductType": 3}])

    async def go(results: dict[str, Any], tid: str = "windows_app_generic") -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        f = sb.PreviewFacts(tid, True, 500, snap)
        return await sb.preview_block(f, runner, loop.time() + 30, results)

    out = asyncio.run(go({"os": os_row}))
    assert out["about"]["version"] == "10.0.20348" and out["about_error"] is None
    assert out["privileges"]["state"] == "excess" and out["privileges"]["blocking"] is True
    assert out["privileges"]["notes"] == ["uac_filtered"]
    assert len(out["services"]) == 2 and "services_capped" not in out
    assert out["counts"]["services"] == {
        "rows": 2, "with_sensor": 0, "capped": True,
        "cap": {"set": "services", "set_id": None, "limit": "query_rows", "matching": None,
                "max_instances": 2, "ceiling": 2, "setting": "infra_query_max_rows"}}  # fmt: skip
    assert runner.ran[0].kind == "service_state" and runner.ran[0].fields == {}  # unfiltered
    assert "warnings" not in out
    # windows_server: no picker; an unreadable server: about_error + warning, nothing checked
    out = asyncio.run(go({"os": os_row}, "windows_server"))
    assert out["services"] is None
    out = asyncio.run(go({"os": QueryResult("os", 0, "timeout", message="no answer")}))
    assert out["about"] is None and out["privileges"]["state"] == "not_checked"
    assert out["warnings"][0].startswith("The Windows server could not be read")
    assert facts.template_id == "windows_app_generic"


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_apply_body(
    rt: Any, servers: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra import kinds
    from netmon.infra.privileges import check

    admin = servers
    d = await make_device(admin, name="srv-bind", host="192.0.2.50", infra_kind="server")
    url = f"/api/devices/{d['id']}/bindings"
    # the dry run carries a winrm block (the server does not answer: about_error); stores nothing
    r = await admin.post(url, json={"template_id": "windows_server", "dry_run": True})
    assert r.status_code == 200, r.text
    assert r.json()["winrm"]["about"] is None and r.json()["winrm"]["about_error"] is not None
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM infra_winrm_hosts"))).scalar_one() == 0
    # `winrm` on a template of another source
    rt.features.values["infra_storage"] = True
    try:
        r = await admin.post(url, json={"template_id": "netapp_ontap", "winrm": {}})
    finally:
        rt.features.values.pop("infra_storage", None)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "winrm"]

    class Sess:
        async def open(self, ref: Any, secret: Any) -> None:
            pass

        async def close(self) -> None:
            pass

    report = dict(EXCESS)

    async def checker(_s: Any) -> dict[str, Any]:
        return dict(report)

    real_get = kinds.get
    monkeypatch.setattr(
        kinds, "get",
        lambda k: dataclasses.replace(real_get(k), session_factory=Sess)
        if k == "wmi_class" else real_get(k),
    )  # fmt: skip
    monkeypatch.setattr(check, "winrm_checker", lambda: checker)
    body = {"template_id": "windows_server", "winrm": {"accept_risk_digest": "d" * 64}}
    r = await admin.post(url, json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM template_bindings"))).scalar_one() == 0
    r = await admin.post(url, json={**body, "winrm": {"accept_risk_digest": D1}})
    assert r.status_code == 201, r.text
    h = (await admin.get(f"/api/infra/servers/{d['id']}")).json()
    assert h["risk"]["accepted"] is True and h["risk"]["digest"] == D1
    assert h["privileges"]["blocking"] is False
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(
                text("SELECT count(*) FROM audit_log WHERE action = 'infra_servers.risk_accept'")
            )
        ).scalar_one()
    assert n == 1


# ------------------------------------------------------------------ owner BLOCKER (Server 2025)
# HTTPS-only protection OFF, a credential over HTTP 5985 (message encryption): the preview worked
# but "Bind" with the accepted digest (and "check now") answered `502 Privilege check failed at
# connect` — their own short session was opened without the installation's settings
# (`apply_ctx`), so the default policy (HTTPS only) refused HTTP at connect.
@requires_db
async def test_https_only_off_reaches_bind_and_check_now(
    rt: Any, servers: httpx.AsyncClient, winrm_sim: Any
) -> None:
    from urllib.parse import urlsplit

    admin = servers
    r = await admin.put(
        "/api/settings", json={"infra_encrypted_transport_only": False, "infra_ntlm_allowed": True}
    )
    assert r.status_code == 200, r.text
    try:
        d = await make_device(admin, name="srv-2025", host=winrm_sim.host, infra_kind="server")
        cred = {"auth": "ntlm", "username": winrm_sim.username("domain_admin"),
                "password": winrm_sim.password, "transport": "http",
                "port": urlsplit(winrm_sim.http_url).port}  # fmt: skip
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/winrm", json={"credentials": cred}
        )
        assert r.status_code == 200, r.text
        url = f"/api/devices/{d['id']}/bindings"
        r = await admin.post(url, json={"template_id": "windows_server", "dry_run": True})
        assert r.status_code == 200, r.text
        pv = r.json()["winrm"]["privileges"]
        assert pv["state"] == "excess" and pv["digest"], pv
        # the bind's fresh check connects over HTTP: created, the acceptance stored
        body = {"template_id": "windows_server", "winrm": {"accept_risk_digest": pv["digest"]}}
        r = await admin.post(url, json=body)
        assert r.status_code == 201, r.text
        async with rt.sessionmaker() as s:
            got = (
                await s.execute(
                    text("SELECT risk_accepted_digest FROM infra_winrm_hosts WHERE device_id = :d"),
                    {"d": d["id"]},
                )
            ).scalar_one()
        assert got == pv["digest"]
        # "check now" too
        r = await admin.post(f"/api/infra/servers/{d['id']}/privileges/check")
        assert r.status_code == 200, r.text
        assert r.json()["privileges"]["state"] == "excess"
        # HTTPS only back ON: still refused at connect, with the step said in en / he
        r = await admin.put("/api/settings", json={"infra_encrypted_transport_only": True})
        assert r.status_code == 200, r.text
        r = await admin.post(f"/api/infra/servers/{d['id']}/privileges/check")
        assert r.status_code == 502, r.text
        err = r.json()["error"]
        assert err["code"] == "winrm_error" and err["details"][0]["step"] == "connect", err
        # the step and the cause in words, en / he (never a raw key)
        l10n = err["details"][0]["message_l10n"]
        assert l10n["en"].startswith("The privilege check failed at the step “connection”:"), l10n
        assert "infra_encrypted_transport_only" in l10n["en"] and "HTTPS" in l10n["en"]
        assert l10n["he"].startswith("בדיקת ההרשאות נכשלה בשלב „חיבור”:"), l10n
        assert "infra_encrypted_transport_only" in l10n["he"]
    finally:
        await admin.put(
            "/api/settings",
            json={"infra_encrypted_transport_only": True, "infra_ntlm_allowed": False},
        )


def test_privilege_check_error_texts() -> None:
    from netmon.infra.collector.interface import CollectFailure

    # a reason the session knows (IT.8.7): its en / he text
    cf = CollectFailure("refused", step="auth", cls="protocol")
    cf.reason = "ntlm_disabled"  # type: ignore[attr-defined]
    e = sb.privilege_check_error(cf)
    d = e.details[0]
    assert (e.status, e.code, e.message) == (502, "winrm_error", "Privilege check failed at auth")
    assert (d["step"], d["reason"]) == ("auth", "protocol")
    assert d["message_l10n"]["en"] == (
        "The privilege check failed at the step “sign-in”: NTLM is turned off in the settings "
        "(infra_ntlm_allowed): use Kerberos, or turn NTLM on"
    )
    assert d["message_l10n"]["he"].startswith("בדיקת ההרשאות נכשלה בשלב „כניסה”: ")
    # the class is a reason (timeout); an unknown step is said as it is, the message kept
    d = sb.privilege_check_error(CollectFailure("no answer", step="query", cls="timeout")).details[
        0
    ]
    assert d["message_l10n"]["en"] == (
        "The privilege check failed at the step “request”: The server did not answer in time"
    )
    d = sb.privilege_check_error(CollectFailure("boom", step="odd", cls="internal")).details[0]
    assert d["message_l10n"] == {
        "en": "The privilege check failed at the step “odd”: boom",
        "he": "בדיקת ההרשאות נכשלה בשלב „odd”: boom",
    }
