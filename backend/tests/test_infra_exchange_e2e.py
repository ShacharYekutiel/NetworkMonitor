"""[infra-S6] S6-Q1 — Exchange end to end against the simulators (both DB modes; plan S6-Q1).

Part 1 (no template needed): the organisation's API flows on the real product paths against the
fake AD (tests/sim/ldap/exchange.yaml, LDAPS) and the PSRP stub (two member servers, Kerberos
from the KDC sim):
- members from the stored `servers` set (preview → confirm, `member_of` source `ldap`);
- the `ldap` connection test (the credential's own DC; search only) and the `psrp` connection
  test (a member server only — NL-1: a non-member → `422 secret_required`, the stub untouched);
- option B: the link's check runs the real privilege check (`Get-Command` in the RBAC session):
  `exact` → read only; `excess` → blocked until accepted (digest), withdraw blocks again;
  `missing` → unknown, warning only; [1.11 stage D] the cmdlets run only while the risk is
  accepted on the PowerShell collection sensor (withdrawn: nothing more is sent);
- NL-4 at every step: only allow-listed `Command` objects reach the stub, no violation, no shell
  left open; NL-3: no secret, no command text with literals, no dropped property in any answer,
  audit row or log line.

Part 2 (the `exchange_server` / `exchange_endpoints` / `exchange_org` templates: bind preview,
collection, rollups, DAG via the S4 cluster, cmdlet sensors) is added when the templates land.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sys
import types
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import text

from netmon.util import egress
from tests import h1_cards as h1
from tests.conftest import make_device, requires_db
from tests.conftest_psrp import PsrpKdc, PsrpStub
from tests.test_infra_windows_e2e import guard  # noqa: F401 - the log-capture fixture by name

pytest.importorskip("psrpcore")

REPO = Path(__file__).resolve().parents[2]
SIM = REPO / "tests" / "sim"
for _p in (SIM / "ldap", SIM / "psrp"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import org as O  # noqa: E402

ADDRS = {"QA-EXSE-01": "127.0.0.151", "QA-EXSE-02": "127.0.0.152"}
LEAK = O.LEAK_MARKER
ALLOWED = {
    "Get-Command",
    "Get-MailboxDatabaseCopyStatus",
    "Get-MailboxDatabase",
    "Get-DatabaseAvailabilityGroup",
    "Get-ExchangeServer",
    "Get-ServerComponentState",
    "Get-Queue",
    "Get-ExchangeCertificate",
}


# ------------------------------------------------------------------ the lab
@pytest.fixture(scope="module")
def ldap_certs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    import make_certs

    return make_certs.make_certs(tmp_path_factory.mktemp("e2e-ldap-certs"))


class Lab:
    def __init__(self, kdc: PsrpKdc, stub: PsrpStub, ad: Any, ad_password: str, certs: Any) -> None:
        self.kdc, self.stub, self.ad, self.ad_password, self.certs = (
            kdc,
            stub,
            ad,
            ad_password,
            certs,
        )

    @property
    def secrets(self) -> list[str]:
        return [self.kdc.password, self.ad_password]

    def psrp_credentials(self, **kw: Any) -> dict[str, Any]:
        # the KDC is named, as an installation must: with the collector running, the product's
        # own process-wide krb5.conf (kerberos_conf.refresh) is composed from its credentials
        return {
            "username": f"{self.kdc.user}@EXAMPLE.TEST",
            "password": self.kdc.password,
            "realm": "EXAMPLE.TEST",
            "kdc": [f"127.0.0.1:{self.kdc.port}"],
            "transport": "https",
            "port": self.stub.https_port,
            "verify_tls": True,
            "ca_pem": self.stub.ca_pem,
            **kw,
        }

    def ldap_credentials(self, **kw: Any) -> dict[str, Any]:
        return {
            "source": "credential",
            "hosts": ["localhost"],
            "security": "ldaps",
            "port": self.ad.ldaps_port,
            "username": f"svc-exread@{O.DOMAIN}",
            "password": self.ad_password,
            "verify_tls": True,
            "ca_pem": Path(self.certs.ca).read_text(),
        }

    def assert_clean(self) -> None:
        """NL-4: allow-listed Command objects only, typed parameters, no violation, no shell."""
        assert self.stub.violations() == []
        for p in self.stub.pipelines():
            assert len(p["commands"]) == 1, p
            c = p["commands"][0]
            assert c["is_script"] is False and c["name"] in ALLOWED, c
            assert all(x["type"] in ("string", "switch") for x in c["parameters"]), c
        assert self.stub.shells() == []


@pytest.fixture
async def lab(
    rt: Any,
    admin: httpx.AsyncClient,
    psrp_kdc: PsrpKdc,
    psrp_stub_factory: Callable[..., PsrpStub],
    ldap_certs: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[Lab]:
    import fake_ad

    psrp_kdc.ensure_up()
    monkeypatch.setenv("KRB5_CONFIG", str(psrp_kdc.krb5_conf))
    by_fqdn = {O.ORGANISATION.server(n).fqdn: a for n, a in ADDRS.items()}
    real = egress.checked_addresses

    async def resolve(host: str, port: int, **kw: Any) -> list[str]:
        addr = by_fqdn.get(host.lower().rstrip("."))
        if addr is None:
            return await real(host, port, **kw)
        egress.check_names(host)
        return await real(addr, port, **kw)  # the address is checked as any other

    monkeypatch.setattr(egress, "checked_addresses", resolve)
    stub = psrp_stub_factory(kdc=psrp_kdc, servers=[f"{n}={a}" for n, a in ADDRS.items()])
    pw = secrets.token_urlsafe(18)
    data = yaml.safe_load((SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8"))
    data["default_password"] = pw
    r = await admin.put(
        "/api/settings",
        json={
            "feature_audit_enabled": True,
            "feature_infra_applications_enabled": True,
            "feature_infra_mgmt_cmdlets_enabled": True,
            "feature_infra_servers_enabled": True,  # the winrm credential kind (exchange_server)
        },
    )
    assert r.status_code == 200, r.text
    with fake_ad.FakeADThread(
        fake_ad.FakeAD(fake_ad.load_directory(data), certs=ldap_certs), ldap_port=None
    ) as ad:
        try:
            yield Lab(psrp_kdc, stub, ad, pw, ldap_certs)
        finally:
            await admin.put(
                "/api/settings",
                json={
                    "feature_infra_mgmt_cmdlets_enabled": False,
                    "feature_infra_applications_enabled": False,
                    "feature_infra_servers_enabled": False,
                },
            )


async def _organisation(rt: Any, admin: httpx.AsyncClient) -> dict[str, Any]:
    """The organisation device with an `exchange_org` binding row and its stored `servers` set
    (the SE servers of org.py, as the `servers` query stores them). [part 2: bound from the
    template and filled by a collection]."""
    org = await make_device(admin, name="exchange-org", host="qa-exorg.example.test")
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'exchange_org', 1, "
                    "'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {
                    "d": org["id"],
                    "r": json.dumps({"template": {"id": "exchange_org", "version": 1}}),
                },
            )
        ).scalar_one()
        await s.execute(
            text("INSERT INTO infra_exchange_orgs (binding_id, org_name) VALUES (:b, :n)"),
            {"b": bid, "n": O.ORG},
        )
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, 'servers', 100, 'warning') "
                    "RETURNING id"
                ),
                {"b": bid, "d": org["id"]},
            )
        ).scalar_one()
        for name in ADDRS:
            srv = O.ORGANISATION.server(name)
            attrs = {"dns_name": srv.fqdn, "version": O.build_string(srv.version), "dag": srv.dag}
            await s.execute(
                text(
                    "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                    "last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), now(), now())"
                ),
                {"s": sid, "k": O.guid(name), "l": name, "a": json.dumps(attrs)},
            )
        await s.commit()
    return {"org": org, "binding": int(bid)}


def _no_leak(lab: Lab, *blobs: Any) -> None:
    text_ = json.dumps(blobs, default=str)
    for s in (*lab.secrets, LEAK, "Remove-Item", "Invoke-Expression", "AddScript"):
        assert s not in text_, s


# ------------------------------------------------------------------ part 1
@requires_db
async def test_organisation_members_conn_tests_and_option_b_against_the_simulators(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    lab: Lab,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    o = await _organisation(rt, admin)
    oid, bid = o["org"]["id"], o["binding"]

    # ---- members: preview from the stored set (no device yet: both proposed `skip`, the owner's
    # unmatched default), confirm (create both, chosen explicitly), member_of source ldap
    url = f"/api/infra/exchange/{bid}/members"
    prev = (await admin.get(f"{url}/preview")).json()
    assert {i["name"]: i["action"] for i in prev["items"]} == {
        "QA-EXSE-01": "skip",
        "QA-EXSE-02": "skip",
    }
    r = await admin.post(url, json={"items": [{"server": n, "action": "create"} for n in ADDRS]})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    members = {
        m["name"]: m for m in (await h1.get(rt, f"/api/infra/exchange/{bid}")).json()["members"]
    }
    assert set(members) == set(ADDRS)
    assert lab.stub.log() == []  # nothing was contacted

    # ---- the ldap credential and its connection test (the credential's own DC, search only)
    r = await admin.put(
        f"/api/devices/{oid}/node-credentials/ldap", json={"credentials": lab.ldap_credentials()}
    )
    assert r.status_code == 200, r.text
    r = await admin.post(
        "/api/connection-profiles/test",
        json={"kind": "ldap", "device_id": oid, "credentials": lab.ldap_credentials()},
    )
    assert r.status_code == 200, r.text
    lt = r.json()
    assert all(s["ok"] for s in lt["steps"]), lt
    assert (lt.get("org") or {}).get("name") == O.ORG
    assert [b["result"] for b in lab.ad.binds] == [0] and not any(
        b["password_empty"] for b in lab.ad.binds
    )

    # ---- the psrp credential; its connection test reaches a member server only (NL-1)
    r = await admin.put(
        f"/api/devices/{oid}/node-credentials/psrp", json={"credentials": lab.psrp_credentials()}
    )
    assert r.status_code == 200, r.text
    outsider = await make_device(
        admin, name="QA-EX19-01", host=O.ORGANISATION.server("QA-EX19-01").fqdn
    )
    r = await admin.post(
        "/api/connection-profiles/test",
        json={
            "kind": "psrp",
            "device_id": oid,
            "server_device_id": outsider["id"],
            "credentials": lab.psrp_credentials(),
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    assert lab.stub.log() == []  # refused before any packet
    second = members["QA-EXSE-02"]["device_id"]
    r = await admin.post(
        "/api/connection-profiles/test",
        json={
            "kind": "psrp",
            "device_id": oid,
            "server_device_id": second,
            "credentials": lab.psrp_credentials(),
        },
    )
    assert r.status_code == 200, r.text
    pt = r.json()
    assert all(s["ok"] for s in pt["steps"]), pt
    assert {e["server"] for e in lab.stub.log() if e["op"] == "create"} == {"QA-EXSE-02"}
    assert {(e["auth"], e["listener"]) for e in lab.stub.log() if e["op"] == "create"} == {
        ("kerberos", "https")
    }
    lab.assert_clean()

    # ---- option B: the link's check runs the privilege check (profile exact → read only)
    # [1.11 stage D] (was the opt-in `PUT …/cmdlets`, removed: the risk is accepted on the
    # PowerShell collection sensor, test_option_b_risk_withdrawn_sends_nothing_and_resumes)
    lab.stub.clear_log()
    chk = f"/api/infra/exchange/{bid}/privileges/check"
    r = await admin.post(chk)
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["privileges"]["state"] == "read_only", c
    assert c["privileges"]["blocking"] is False and c["privileges"]["excess"] == []
    assert [p["commands"][0]["name"] for p in lab.stub.pipelines()] == ["Get-Command"]
    assert {e["server"] for e in lab.stub.log() if e["op"] == "create"} == {
        "QA-EXSE-01"
    }  # the order
    lab.assert_clean()

    # ---- excess: blocked until the digest shown is accepted; withdraw blocks again
    lab.stub.set_profile("excess")
    r = await admin.post(chk)
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["privileges"]["state"] == "excess" and c["privileges"]["blocking"] is True, c
    excess = {x["privilege"] for x in c["privileges"]["excess"]}
    assert {"Set-Mailbox", "New-MailboxExportRequest", "Remove-MailboxDatabase"} <= excess
    assert not excess & ALLOWED  # neither the allow-list nor the proxy set is excess
    vo = (await h1.get(rt, f"/api/infra/exchange/{bid}", admin=False)).json()
    assert vo["cmdlets"]["privileges"]["excess"] == []  # viewers do not see the list
    digest = c["privileges"]["digest"]
    acc = f"/api/infra/exchange/{bid}/privileges/accept"
    r = await admin.post(acc, json={"digest": "0" * 64, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    r = await admin.post(acc, json={"digest": digest, "confirm": "accept_risk"})
    assert r.status_code == 200 and r.json()["privileges"]["blocking"] is False, r.text
    r = await admin.delete(acc)
    assert r.status_code == 200 and r.json()["privileges"]["blocking"] is True, r.text

    # ---- Get-Command missing → unknown, a warning only
    lab.stub.set_profile("missing")
    c = (await admin.post(chk)).json()
    assert c["privileges"]["state"] == "unknown" and c["privileges"]["blocking"] is False, c
    lab.assert_clean()

    # ---- the risk not accepted on the PowerShell collection sensor: no serving server
    assert c["serving_server"] is None
    lab.stub.set_profile("exact")

    # ---- NL-3: every answer, audit row and log line
    audit = (await admin.get("/api/audit", params={"page_size": 200})).json()
    actions = {i["action"] for i in audit["items"]}
    assert {
        "infra_exchange.members",
        "infra_exchange.risk_accept",
        "infra_exchange.risk_withdraw",
    } <= actions
    org_api = (await h1.get(rt, f"/api/infra/exchange/{bid}")).json()
    creds = [
        (await admin.get(f"/api/devices/{oid}/node-credentials/{k}")).json()
        for k in ("ldap", "psrp")
    ]
    _no_leak(lab, audit, org_api, creds, lt, pt, prev, [r.getMessage() for r in caplog.records])
    assert lab.kdc.password not in caplog.text and lab.ad_password not in caplog.text


# ----------------------------------------------------------- part 2a: the exchange_org template
@pytest.fixture
async def col(rt: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """The collector driven by hand (S3's `WinLab`: a cycle waits for its jobs and the writer)."""
    from tests.test_infra_windows_e2e import WinLab

    lb = WinLab(rt, monkeypatch)
    await lb.start()
    try:
        yield lb
    finally:
        await lb.end()


async def _set_rows(rt: Any, binding: int, key: str) -> dict[str, dict[str, Any]]:
    """label → attributes of the binding's instance set `key`."""
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT i.label, i.attributes FROM infra_instances i "
                    "JOIN infra_instance_sets t ON t.id = i.set_id "
                    "WHERE t.binding_id = :b AND t.set_key = :k"
                ),
                {"b": binding, "k": key},
            )
        ).all()
    return {str(r.label): dict(r.attributes or {}) for r in rows}


async def _org_device(admin: httpx.AsyncClient, lab: Lab) -> int:
    org = await make_device(
        admin, name="exchange-org", host="qa-exorg.example.test", infra_kind="service"
    )
    r = await admin.put(
        f"/api/devices/{org['id']}/node-credentials/ldap",
        json={"credentials": lab.ldap_credentials()},
    )
    assert r.status_code == 200, r.text
    return int(org["id"])


async def _cmdlets_risk(rt: Any, admin: httpx.AsyncClient, oid: int, accepted: bool) -> Any:
    """[1.11 stage D] option B: the `mgmt_cmdlets` risk accepted / withdrawn on the organisation
    device's PowerShell collection sensor (was `PUT …/cmdlets`, removed)."""
    from tests.test_infra_windows_e2e import sensors

    ps = (await sensors(rt, oid))["PowerShell collection"].id
    body: dict[str, Any] = {"accepted": accepted}
    if accepted:
        body["confirm"] = "accept_risk"
    r = await admin.put(f"/api/sensors/{ps}/risk-acceptance", json=body)
    assert r.status_code == 200 and r.json()["accepted"] is accepted, r.text
    return r.json()


async def _bound_org(
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any, *, opt_in: bool
) -> tuple[int, int]:
    """The organisation bound from the template, collected, its two SE members confirmed, the
    psrp credential set and (opt_in) option B ON; returns (device id, binding id)."""
    from tests.test_infra_windows_e2e import bind

    oid = await _org_device(admin, lab)
    bid = int((await bind(admin, oid, "exchange_org"))["id"])
    await col.cycle(2)
    r = await admin.post(
        f"/api/infra/exchange/{bid}/members",
        json={"items": [{"server": n, "action": "create"} for n in ADDRS]},
    )
    assert r.status_code == 200, r.text
    r = await admin.put(
        f"/api/devices/{oid}/node-credentials/psrp", json={"credentials": lab.psrp_credentials()}
    )
    assert r.status_code == 200, r.text
    if opt_in:
        await _cmdlets_risk(rt, admin, oid, True)
    return oid, bid


def _cmdlet_runs(lab: Lab) -> list[str]:
    """The cmdlets the stub ran (the excess check's Get-Command apart)."""
    return [
        p["commands"][0]["name"]
        for p in lab.stub.pipelines()
        if p["commands"][0]["name"] != "Get-Command"
    ]


CMDLET_FED = ("Servers in maintenance", "Database copies not healthy")


@requires_db
async def test_exchange_org_template_option_a_then_b(
    rt: Any,
    admin: httpx.AsyncClient,
    lab: Lab,
    col: Any,
    guard: Any,  # noqa: F811
) -> None:
    from tests.test_infra_windows_e2e import assert_no_secret, bind, sensors

    oid = await _org_device(admin, lab)
    devices_before = len(
        (await admin.get("/api/devices", params={"page_size": 500})).json()["items"]
    )
    # ---- bind preview: organisation, servers, versions, DAGs, databases; nothing created
    p = await bind(admin, oid, "exchange_org", dry_run=True)
    assert [
        (q["id"], q["status"])
        for q in p["queries"]
        if q["kind"] == "ldap_read" and q["status"] != "ok"
    ] == []
    ex = p["exchange"]
    assert ex["org"]["name"] == O.ORG and ex["org_error"] is None
    assert {s["name"]: (s["dns_name"], s["version"], s["action"]) for s in ex["servers"]} == {
        s.name: (s.fqdn, O.build_string(s.version), "skip") for s in O.ORGANISATION.servers
    }
    assert [d["name"] for d in ex["dags"]] == ["QA-DAG-19", "QA-DAG-SE"] and ex["databases"] == 5
    assert {v["version"]: v["servers"] for v in ex["versions"]} == {
        "15.2.2562.17": 2,
        "15.2.1748.10": 2,
        "15.1.2507.6": 1,
    }
    assert ex["counts"]["copies"]["rows"] == 9
    assert (
        len((await admin.get("/api/devices", params={"page_size": 500})).json()["items"])
        == devices_before
    )
    assert lab.stub.log() == []  # option B is never part of a preview

    # ---- bind, collect (option A only: LDAP)
    bid = int((await bind(admin, oid, "exchange_org"))["id"])
    await col.cycle(2)
    sens = await sensors(rt, oid)
    assert sens["Exchange organisation"].status == "up" and sens["LDAP collection"].status == "up"
    for name in CMDLET_FED:
        assert (sens[name].status, sens[name].status_message) == (
            "unknown",
            "Management cmdlets are off",
        )
    servers = await _set_rows(rt, bid, "servers")
    assert {n: (a["dns_name"], a["version"], a.get("dag")) for n, a in servers.items()} == {
        s.name: (s.fqdn, O.build_string(s.version), s.dag) for s in O.ORGANISATION.servers
    }
    dags = await _set_rows(rt, bid, "dags")
    assert dags == {"QA-DAG-SE": {"ipv4": "192.0.2.50", "servers": 2}, "QA-DAG-19": {"servers": 2}}
    dbs = await _set_rows(rt, bid, "databases")
    assert {n: a["preferred_server"] for n, a in dbs.items()} == {
        d.name: d.preferred for d in O.ORGANISATION.databases
    }
    assert (
        len(await _set_rows(rt, bid, "copies")) == 5
    )  # labelled by database: 9 copies of 5 databases
    assert lab.stub.log() == []  # option B is OFF: no PSRP connection at all
    assert {s["scope"] for s in lab.ad.searches} <= {
        0,
        1,
        2,
    }  # searches only (the fake AD refuses writes)

    # ---- members, credential, option B ON: one pass on the first member, every cmdlet, closed
    r = await admin.post(
        f"/api/infra/exchange/{bid}/members",
        json={"items": [{"server": n, "action": "create"} for n in ADDRS]},
    )
    assert r.status_code == 200, r.text
    r = await admin.put(
        f"/api/devices/{oid}/node-credentials/psrp", json={"credentials": lab.psrp_credentials()}
    )
    assert r.status_code == 200, r.text
    await _cmdlets_risk(rt, admin, oid, True)  # [1.11 stage D] was the opt-in PUT …/cmdlets
    r = await admin.post(f"/api/infra/exchange/{bid}/privileges/check")
    assert r.status_code == 200 and r.json()["privileges"]["state"] == "read_only", r.text
    await col.cycle(3)
    lab.assert_clean()
    assert {e["server"] for e in lab.stub.log() if e["op"] == "create"} == {"QA-EXSE-01"}
    runs = lab.stub.pipelines()
    per_member = {
        (
            p["commands"][0]["name"],
            tuple((x["name"], x["value"]) for x in p["commands"][0]["parameters"]),
        )
        for p in runs
    }
    for cmdlet, param in (
        ("Get-MailboxDatabaseCopyStatus", "Server"),
        ("Get-ServerComponentState", "Identity"),
        ("Get-Queue", "Server"),
        ("Get-ExchangeCertificate", "Server"),
    ):
        assert {(cmdlet, ((param, n),)) for n in ADDRS} <= per_member, cmdlet
    assert ("Get-MailboxDatabase", (("Status", True),)) in per_member and (
        "Get-DatabaseAvailabilityGroup",
        (True,),
    ) not in per_member
    sens = await sensors(rt, oid)
    assert sens["PowerShell collection"].status == "up"
    assert sens["Servers in maintenance"].status == "warning"
    assert "QA-EXSE-02" in sens["Servers in maintenance"].status_message
    assert sens["Database copies not healthy"].status == "up"
    copies = {k: v for k, v in sens.items() if k.startswith("Copy ")}
    assert set(copies) == {f"Copy {d}\\{n}" for d in ("DB-SE-01", "DB-SE-02") for n in ADDRS}
    assert {v.status for v in copies.values()} == {"up"}
    # `mounted_on` is tracked (stored once a second collection confirms it); `on_preferred` waits
    # for it (72d3561): at no pass may a row say "not on preferred" without its mounting server
    for _ in range(6):
        dbs = await _set_rows(rt, bid, "databases")
        for n, a in dbs.items():
            assert a.get("on_preferred") is None or a.get("mounted_on"), (n, a)
        if dbs["DB-SE-02"].get("on_preferred") == 0:
            break
        await col.cycle(1)
    assert {
        n: (a.get("mounted_on"), a.get("on_preferred"))
        for n, a in dbs.items()
        if n.startswith("DB-SE")
    } == {"DB-SE-01": ("qa-exse-01", 1), "DB-SE-02": ("qa-exse-01", 0)}
    await col.cycle(1)  # the rollup reads the stored rows
    sens = await sensors(rt, oid)
    not_pref = sens["Databases not on their preferred server"]
    assert not_pref.status == "warning" and "DB-SE-02" in not_pref.status_message  # item 26

    # ---- a copy fails on the stub → its sensor down, the rollup counts it
    assert (
        lab.stub.set_objects(
            "Get-MailboxDatabaseCopyStatus", {"Name": "DB-SE-02\\QA-EXSE-02"}, Status="Failed"
        )
        == 1
    )
    await col.cycle(2)
    sens = await sensors(rt, oid)
    assert sens["Copy DB-SE-02\\QA-EXSE-02"].status == "down"
    assert sens["Database copies not healthy"].status == "warning"
    assert "DB-SE-02\\QA-EXSE-02" in sens["Database copies not healthy"].status_message

    # ---- excess rights: blocked, no cmdlet runs until accepted; then they resume
    lab.stub.set_profile("excess")
    r = await admin.post(f"/api/infra/exchange/{bid}/privileges/check")
    assert r.status_code == 200 and r.json()["privileges"]["blocking"] is True, r.text
    digest = r.json()["privileges"]["digest"]
    lab.stub.clear_log()
    await col.cycle(2)
    assert _cmdlet_runs(lab) == []
    r = await admin.post(
        f"/api/infra/exchange/{bid}/privileges/accept",
        json={"digest": digest, "confirm": "accept_risk"},
    )
    assert r.status_code == 200, r.text
    await col.cycle(2)
    assert "Get-MailboxDatabase" in _cmdlet_runs(lab)
    lab.assert_clean()

    # ---- NL-3: no password, no dropped property (the leak marker) in anything stored or logged
    async with rt.sessionmaker() as s:
        stored = (
            (
                await s.execute(
                    text(
                        "SELECT CAST(i.attributes AS text) FROM infra_instances i "
                        "JOIN infra_instance_sets t ON t.id = i.set_id "
                        "WHERE t.binding_id = :b"
                    ),
                    {"b": bid},
                )
            )
            .scalars()
            .all()
        )
    assert stored and not any(LEAK in x for x in stored)
    await assert_no_secret(rt, guard, lab.kdc.password, lab.ad_password)
    assert LEAK not in "\n".join(guard.lines)


@requires_db
async def test_members_confirm_right_after_the_apply(
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any
) -> None:
    """QA8 DEFECT_BIND_MEMBERS: the bind dialog confirms the members right after the apply,
    before any collection. The apply stores the `servers` rows it read in the binding's
    `servers` set (as a collection stores them), so the preview lists the servers and the
    confirm links / creates; the first collection then finds the same rows (no attribute
    change, nothing new or missing)."""
    from tests.test_infra_windows_e2e import bind

    oid = await _org_device(admin, lab)
    bid = int((await bind(admin, oid, "exchange_org"))["id"])
    seeded = await _set_rows(rt, bid, "servers")
    assert {n: (a["dns_name"], a["version"], a.get("dag")) for n, a in seeded.items()} == {
        s.name: (s.fqdn, O.build_string(s.version), s.dag) for s in O.ORGANISATION.servers
    }
    url = f"/api/infra/exchange/{bid}/members"
    prev = (await admin.get(f"{url}/preview")).json()["items"]
    assert sorted(i["name"] for i in prev) == sorted(s.name for s in O.ORGANISATION.servers)
    r = await admin.post(url, json={"items": [{"server": n, "action": "create"} for n in ADDRS]})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    members = (await h1.get(rt, f"/api/infra/exchange/{bid}")).json()["members"]
    assert {m["name"] for m in members} == set(ADDRS)
    await col.cycle(2)
    assert await _set_rows(rt, bid, "servers") == seeded  # the collection wrote the same rows
    async with rt.sessionmaker() as s:
        kinds = (
            await s.execute(
                text("SELECT kind, message FROM events WHERE device_id = :d"), {"d": oid}
            )
        ).all()
    assert [k for k in kinds if k.kind == "infra_attr_change"] == []
    assert lab.stub.log() == []


@requires_db
async def test_confirm_bindings_get_sets_and_a_first_run(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA8 DEFECT_CONFIRM_BIND: the bindings the members confirm creates with defaults
    (`bind_defaults`, shared by the S3 AD import, the S4 nodes and S7 members confirms) get
    their instance sets, as POST …/bindings creates them, and after the commit the collector's
    first run for exactly those bindings: the version probe at once, then the first
    collection (`probe_and_run_soon`; the runtime order is tested in
    test_probe_and_run_soon_probes_first)."""
    o = await _organisation(rt, admin)
    calls: list[list[int]] = []
    fake = types.SimpleNamespace(probe_and_run_soon=calls.append)
    monkeypatch.setattr(rt, "infra_collector", fake, raising=False)
    monkeypatch.setitem(rt.features.values, "infra_applications", True)
    url = f"/api/infra/exchange/{o['binding']}/members"
    both = ["exchange_server", "exchange_endpoints"]
    r = await admin.post(url, json={"items": [
        {"server": "QA-EXSE-01", "action": "create", "bind": both},
        {"server": "QA-EXSE-02", "action": "create", "bind": []},
    ]})  # fmt: skip
    assert r.status_code == 200 and r.json()["bound"] == 2, r.text
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT b.id, b.template_id, b.detected_at, "
                    "(SELECT count(*) FROM infra_instance_sets t WHERE t.binding_id = b.id) AS n "
                    "FROM template_bindings b JOIN devices d ON d.id = b.device_id "
                    "WHERE d.name = 'QA-EXSE-01' ORDER BY b.id"
                )
            )
        ).all()
    by = {r.template_id: r for r in rows}
    want_sets = {t: len(_tpl_sets(t)) for t in ("exchange_server", "exchange_endpoints")}
    assert {t: int(by[t].n) for t in by} == want_sets and want_sets["exchange_endpoints"] == 3
    assert calls == [[int(r.id) for r in rows]]


def _tpl_sets(tid: str) -> list[Any]:
    from netmon.templates import registry

    return list(registry.current().service_by_id[tid].get("instance_sets") or [])


async def test_probe_and_run_soon_probes_first(rt: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runtime side of the first run: each new binding with a version probe is probed
    once (not left for the daily pass), then its first collection is asked (`_soon`), in that
    order; a binding without a probe only gets its collection."""
    from netmon.infra.collector.runtime import InfraCollector

    c = InfraCollector(rt)
    c.running = True
    log: list[tuple[str, int]] = []

    async def reload() -> None:
        c.plan.probes = {1, 2}

    async def probe(bid: int) -> bool:
        log.append(("probe", bid))
        return True

    async def soon(bid: int, first: bool = True) -> None:
        log.append(("soon", bid))

    monkeypatch.setattr(c, "reload", reload)
    monkeypatch.setattr(c, "probe_binding", probe)
    monkeypatch.setattr(c, "_soon", soon)
    c.probe_and_run_soon([1, 3])
    await asyncio.gather(*list(c._tasks))  # noqa: SLF001
    assert log.index(("probe", 1)) < log.index(("soon", 1))
    assert ("probe", 3) not in log and ("soon", 3) in log
    assert 1 in c._first_probed  # noqa: SLF001 - never probed again as "first"


@requires_db
async def test_first_run_queue_is_capped_and_visible(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`infra_first_run_concurrency` (the owner rule: a setting, not a number in the code): 10
    new bindings with a cap of 2 → 2 probe at once, the other 8 read `first_run: "waiting"`
    (`Binding.first_run`, through `svc.binding_out`'s source), and all 10 complete (probe, then
    the first collection), leaving no state behind."""
    from netmon.infra.bindings import service as svc
    from netmon.infra.collector.runtime import InfraCollector

    r = await admin.put("/api/settings", json={"infra_first_run_concurrency": 2})
    assert r.status_code == 200 and r.json()["infra_first_run_concurrency"] == 2, r.text
    c = InfraCollector(rt)
    c.running = True
    monkeypatch.setattr(rt, "infra_collector", c, raising=False)
    ids = list(range(101, 111))
    gate = asyncio.Event()
    running: list[int] = []
    peak = 0
    soon: list[int] = []

    async def reload() -> None:
        c.plan.probes = set(ids)

    async def probe(bid: int) -> bool:
        nonlocal peak
        running.append(bid)
        peak = max(peak, len(running))
        await gate.wait()
        running.remove(bid)
        return True

    async def run_soon(bid: int, first: bool = True) -> None:
        soon.append(bid)

    monkeypatch.setattr(c, "reload", reload)
    monkeypatch.setattr(c, "probe_binding", probe)
    monkeypatch.setattr(c, "_soon", run_soon)
    try:
        svc.first_run(rt, ids)
        assert {svc.first_run_state(rt, b) for b in ids} == {"waiting"}  # at once
        for _ in range(200):
            if len(running) == 2:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        states = [svc.first_run_state(rt, b) for b in ids]
        assert len(running) == 2 and states.count("running") == 2, states
        assert states.count("waiting") == 8
        gate.set()
        await asyncio.wait_for(asyncio.gather(*list(c._tasks)), 10)  # noqa: SLF001
        assert peak == 2 and sorted(soon) == ids
        assert all(svc.first_run_state(rt, b) is None for b in ids)
    finally:
        gate.set()
        await admin.put("/api/settings", json={"infra_first_run_concurrency": 4})


@requires_db
async def test_bind_preview_names_each_servers_dag(  # the defect fixed by d6d136a
    rt: Any, admin: httpx.AsyncClient, lab: Lab
) -> None:
    from tests.test_infra_windows_e2e import bind

    oid = await _org_device(admin, lab)
    ex = (await bind(admin, oid, "exchange_org", dry_run=True))["exchange"]
    assert {s["name"]: s["dag"] for s in ex["servers"]} == {
        s.name: s.dag for s in O.ORGANISATION.servers
    }
    assert {d["name"]: d["servers"] for d in ex["dags"]} == {"QA-DAG-SE": 2, "QA-DAG-19": 2}


@requires_db
async def test_option_b_risk_withdrawn_sends_nothing_and_resumes(
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any
) -> None:
    """[1.11 stage D] (was "off three ways": the two toggles are retired) a real collection cycle
    of a bound exchange_org with the management-cmdlets risk withdrawn sends nothing to any PSRP
    server while the LDAP collection goes on; accepting it again resumes the cmdlet runs. While
    accepted the organisation names its serving server (DEFECT_SERVING_SERVER: it read the 1.10
    opt-in column, which stage D no longer writes)."""
    from tests.test_infra_windows_e2e import sensors

    oid, bid = await _bound_org(rt, admin, lab, col, opt_in=True)
    await col.cycle(2)
    assert "Get-MailboxDatabase" in _cmdlet_runs(lab)  # option B runs
    first = await _member_id(rt, "QA-EXSE-01")
    order = f"/api/infra/exchange/{bid}/server-order"
    o = (await admin.put(order, json={"device_ids": []})).json()
    assert o["cmdlets"]["serving_server"] == {"device_id": first, "name": "QA-EXSE-01"}, o

    async def cycle_and_count() -> tuple[int, int]:
        lab.stub.clear_log()
        before = len(lab.ad.searches)
        await col.cycle(2)
        return len(lab.stub.log()), len(lab.ad.searches) - before

    await _cmdlets_risk(rt, admin, oid, False)
    stub_ops, ldap_searches = await cycle_and_count()
    assert stub_ops == 0 and ldap_searches > 0
    sens = await sensors(rt, oid)
    assert all(sens[n].status_message == "Management cmdlets are off" for n in CMDLET_FED)
    o = (await admin.put(order, json={"device_ids": []})).json()
    assert o["cmdlets"]["serving_server"] is None
    # accepted again: the cmdlet runs resume
    await _cmdlets_risk(rt, admin, oid, True)
    lab.stub.clear_log()
    await col.cycle(3)
    assert "Get-MailboxDatabase" in _cmdlet_runs(lab), lab.stub.log()[-5:]
    lab.assert_clean()


@requires_db
async def test_option_b_block_ends_on_every_cmdlet_sensor(
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any
) -> None:
    """[1.11 stage D] DEFECT_STALE_BLOCK: the account had rights beyond read (blocked) and the
    risk was withdrawn meanwhile; back to the exact read list, the risk accepted again and the
    account checked read only, every cmdlet-fed sensor — the rollups included — reads its
    collected value again, never the old "Collection blocked" text — even when the job after the
    check reads the `blocked` collection state the writer has not replaced yet."""
    from tests.test_infra_windows_e2e import sensors

    oid, bid = await _bound_org(rt, admin, lab, col, opt_in=True)
    await col.cycle(3)
    sens = await sensors(rt, oid)
    assert sens["Servers in maintenance"].status == "warning"
    # excess rights: blocked
    lab.stub.set_profile("excess")
    chk = f"/api/infra/exchange/{bid}/privileges/check"
    r = await admin.post(chk)
    assert r.status_code == 200 and r.json()["privileges"]["blocking"] is True, r.text
    await col.cycle(2)
    sens = await sensors(rt, oid)
    assert all("Collection blocked" in sens[n].status_message for n in CMDLET_FED), [
        sens[n].status_message for n in CMDLET_FED
    ]
    # the excess accepted, then withdrawn: blocked again at once
    acc = f"/api/infra/exchange/{bid}/privileges/accept"
    digest = r.json()["privileges"]["digest"]
    r = await admin.post(acc, json={"digest": digest, "confirm": "accept_risk"})
    assert r.status_code == 200, r.text
    await col.cycle(1)
    r = await admin.delete(acc)
    assert r.status_code == 200 and r.json()["privileges"]["blocking"] is True, r.text
    # the risk withdrawn while blocked
    lab.stub.set_profile("exact")
    await _cmdlets_risk(rt, admin, oid, False)
    await col.cycle(2)
    # the exact read list, the risk accepted again, checked read only
    await _cmdlets_risk(rt, admin, oid, True)
    await col.c.idle()
    r = await admin.post(chk)
    assert r.status_code == 200, r.text
    assert r.json()["privileges"]["state"] == "read_only", r.text
    assert r.json()["privileges"]["blocking"] is False
    # e2e i34 (real clock): the forced check-only job ran and its `ok` is still in the writer's
    # queue when the next job starts ("Retry now" right after "Check now"), which reads the
    # collection state `blocked`, not forced, its next check a whole interval away
    from netmon.infra.collector.runtime import _privilege_key

    key = _privilege_key(oid, "psrp")
    col.c._privilege_force.discard(key)  # noqa: SLF001
    col.c._privilege_due[key] = col.now[0] + 10**6  # noqa: SLF001
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text(
                    "SELECT state FROM infra_collection_state WHERE device_id = :d "
                    "AND source = 'psrp'"
                ),
                {"d": oid},
            )
        ).scalar_one()
    assert st == "blocked"
    lab.stub.clear_log()
    col.c.run_device_soon(oid, "psrp")
    await col.c.run_due()  # the same instant: no check interval passed
    await col.c.idle()
    await col.c.writer.flush()
    await rt.drain()
    # a fresh check in the session first (the pooled one held the blocked account's report)
    assert [p["commands"][0]["name"] for p in lab.stub.pipelines()][0] == "Get-Command"
    assert "Get-ServerComponentState" in _cmdlet_runs(lab), lab.stub.log()[-5:]
    sens = await sensors(rt, oid)
    msgs = {n: (sens[n].status, sens[n].status_message) for n in CMDLET_FED}
    assert not any("blocked" in m.lower() for _st, m in msgs.values()), msgs
    assert msgs["Servers in maintenance"][0] == "warning", msgs
    assert "QA-EXSE-02" in msgs["Servers in maintenance"][1], msgs
    assert msgs["Database copies not healthy"][0] == "up", msgs
    lab.assert_clean()


async def _member_id(rt: Any, name: str) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(text("SELECT id FROM devices WHERE name = :n"), {"n": name})
            ).scalar_one()
        )


# ----------------------------------------------------------- part 2b: the exchange_server template
VERSION_CASES = [
    # server, OS fixture, build, version status, exch_services variant, mounted variant
    ("QA-EXSE-01", "2025", "15.2.2562.17", "supported", 0, 0),
    ("QA-EX19-01", "2022", "15.2.1748.10", "best_effort", 1, 0),
    ("QA-EX16-01", "2016", "15.1.2507.6", "best_effort", 2, 1),  # 2016: the Store fallback
]


@requires_db
@pytest.mark.parametrize(
    ("server", "os_fixture", "build", "status", "svc_variant", "mounted_variant"), VERSION_CASES
)
async def test_exchange_server_template_per_version(
    rt: Any,
    admin: httpx.AsyncClient,
    lab: Lab,
    col: Any,
    winrm_sim_factory: Any,
    server: str,
    os_fixture: str,
    build: str,
    status: str,
    svc_variant: int,
    mounted_variant: int,
) -> None:
    from tests.test_infra_windows_e2e import assert_read_only, bind, sensors, server_device

    sim = winrm_sim_factory(version=os_fixture, exchange=server)
    dev = await server_device(admin, sim, server)
    p = await bind(admin, dev, "exchange_server", dry_run=True)
    assert (p["detected_version"], p["version_status"]) == (build, status)
    variants = {q["id"]: (q["status"], q.get("variant")) for q in p["queries"]}
    assert variants["exch_services"] == ("ok", svc_variant) and variants["mounted"] == (
        "ok",
        mounted_variant,
    )
    assert {st for st, _v in variants.values()} == {"ok"}
    await bind(admin, dev, "exchange_server")
    await col.cycle(2)
    sens = await sensors(rt, dev)
    assert sens["WinRM collection"].status == "up"
    b, _, rev = build.rpartition(".")
    assert (sens["Exchange version"].ch["build"], sens["Exchange version"].ch["revision"]) == (
        int(b.rsplit(".", 1)[1]),
        int(rev),
    )
    q = sens["Transport queues"].ch
    assert q["poison"] == (2 if server == "QA-EX19-01" else 0)
    assert sens["Exchange services stopped"].status == "up"
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text("SELECT id FROM template_bindings WHERE device_id = :d"), {"d": dev}
            )
        ).scalar_one()
    mounted = await _set_rows(rt, int(bid), "mounted_databases")
    on_this = {
        n
        for n, a in mounted.items()
        if n != "_total"  # the Store fallback's _total: xfail below
        and (a.get("DatabaseMounted") in (1, 1.0) or "DatabaseMounted" not in a)
    }
    assert on_this == {d.name.lower() for d in O.ORGANISATION.databases if d.mounted_on == server}
    if server == "QA-EX19-01":  # the lagging passive copy of DB19-02
        assert sens["Copy db19-02"].ch == {"copy_queue": 12, "replay_queue": 140}
    # a service stops; an Exchange error and a non-Exchange error arrive
    assert sim.set_instances("Win32_Service", {"Name": "MSExchangeTransport"}, State="Stopped") == 1
    sim.eventlog_add(
        "Application",
        {
            "type": 1,
            "code": 15004,
            "source": "MSExchangeTransport",
            "message": "QA: resource pressure",
        },
        {"type": 1, "code": 1000, "source": "Application Error", "message": "QA: other"},
    )
    await col.cycle(1)  # the error channel counts the pass's new records
    sens = await sensors(rt, dev)
    assert sens["Exchange services stopped"].status == "warning"
    assert "Microsoft Exchange Transport" in sens["Exchange services stopped"].status_message
    assert sens["Exchange errors and warnings"].ch["errors"] == 1
    async with rt.sessionmaker() as s:
        names = (
            (await s.execute(text("SELECT message FROM events WHERE device_id = :d"), {"d": dev}))
            .scalars()
            .all()
        )
    assert any(m.startswith("Exchange") and "15004" in m for m in names), names
    assert not any("Application Error" in m for m in names)
    assert_read_only(sim)
    assert lab.stub.log() == []


@requires_db
async def test_option_a_mounted_on_join_from_the_server_bindings(
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any, winrm_sim_factory: Any
) -> None:
    """Option A only: the organisation's databases take `mounted_on` from the member servers'
    stored `mounted_databases` (nothing read twice), and DB-SE-02 is not on its preferred server."""
    from tests.test_infra_windows_e2e import bind, sensors, server_device

    devs = {}
    for name in ADDRS:
        sim = winrm_sim_factory(version="2025", exchange=name)
        devs[name] = await server_device(admin, sim, name)
        await bind(admin, devs[name], "exchange_server")
    oid = await _org_device(admin, lab)
    bid = int((await bind(admin, oid, "exchange_org"))["id"])
    await col.cycle(2)
    url = f"/api/infra/exchange/{bid}/members"
    prev = {i["name"]: i for i in (await admin.get(f"{url}/preview")).json()["items"]}
    assert {n: (prev[n]["action"], prev[n]["device_id"]) for n in ADDRS} == {
        n: ("link", devs[n]) for n in ADDRS
    }
    r = await admin.post(url, json={"items": [{"server": n, "action": "link"} for n in ADDRS]})
    assert r.status_code == 200 and r.json()["linked"] == 2, r.text
    await col.cycle(3)
    dbs = await _set_rows(rt, bid, "databases")
    # case-insensitive: option A writes the device's name, option B the DNS name (reported)
    assert {
        n: (str(a.get("mounted_on")).lower(), a.get("on_preferred"))
        for n, a in dbs.items()
        if n.startswith("DB-SE")
    } == {"DB-SE-01": ("qa-exse-01", 1), "DB-SE-02": ("qa-exse-01", 0)}
    assert dbs["DB19-01"].get("on_preferred") is None  # no member server reports it
    sens = await sensors(rt, oid)
    assert sens["Databases not on their preferred server"].status == "warning"
    assert "DB-SE-02" in sens["Databases not on their preferred server"].status_message
    assert lab.stub.log() == []  # option A: no PSRP


@requires_db
async def test_store_fallback_has_no_total_database(  # the defect fixed by exchange_server v2
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any, winrm_sim_factory: Any
) -> None:
    from tests.test_infra_windows_e2e import bind, server_device

    sim = winrm_sim_factory(version="2016", exchange="QA-EX16-01")
    dev = await server_device(admin, sim, "QA-EX16-01")
    bid = int((await bind(admin, dev, "exchange_server"))["id"])
    await col.cycle(2)
    assert "_total" not in await _set_rows(rt, bid, "mounted_databases")


@requires_db
async def test_mounted_on_join_names_the_exchange_server_not_the_device(  # fixed: join.server_of
    rt: Any, admin: httpx.AsyncClient, lab: Lab, col: Any, winrm_sim_factory: Any
) -> None:
    from tests.test_infra_windows_e2e import basic_cred, bind, server_device

    devs = {}
    for name, addr in ADDRS.items():
        sim = winrm_sim_factory(version="2025", exchange=name, host=addr)
        cred = {**basic_cred(sim), "verify_tls": False, "pinned_sha256": sim.cert_sha256}
        devs[name] = await server_device(
            admin, sim, f"mailbox-{name[-2:]}", cred
        )  # another device name
        r = await admin.patch(
            f"/api/devices/{devs[name]}", json={"host": O.ORGANISATION.server(name).fqdn}
        )
        assert r.status_code == 200, r.text
        await bind(admin, devs[name], "exchange_server")
    oid = await _org_device(admin, lab)
    bid = int((await bind(admin, oid, "exchange_org"))["id"])
    await col.cycle(2)
    url = f"/api/infra/exchange/{bid}/members"
    prev = {i["name"]: i for i in (await admin.get(f"{url}/preview")).json()["items"]}
    assert {n: (prev[n]["action"], prev[n]["device_id"]) for n in ADDRS} == {
        n: ("link", devs[n]) for n in ADDRS
    }
    r = await admin.post(url, json={"items": [{"server": n, "action": "link"} for n in ADDRS]})
    assert r.status_code == 200, r.text
    await col.cycle(3)
    dbs = await _set_rows(rt, bid, "databases")
    assert dbs["DB-SE-01"].get("on_preferred") == 1  # mounted on its preferred server QA-EXSE-01
    assert str(dbs["DB-SE-01"].get("mounted_on")).lower() == "qa-exse-01"


# --------------------------------------------------- part 2c: the exchange_endpoints companion
def _endpoint_certs(d: Path, host: str, days: int) -> dict[str, Path]:
    """A test CA and a leaf for `host` valid `days` days, with the extensions a strict RFC 5280
    verifier wants (cryptography; nothing secret kept beyond the test's tmp dir)."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    d.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "QA Exchange endpoints CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    out = {"ca": d / "ca.pem", "cert": d / "leaf.pem", "key": d / "leaf.key"}
    out["ca"].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    out["cert"].write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    out["key"].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    out["key"].chmod(0o600)
    return out


@requires_db
async def test_exchange_endpoints_probes_never_send_mail(
    rt: Any,
    admin: httpx.AsyncClient,
    lab: Lab,
    col: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The companion on QA-EXSE-01's own host: SMTP on 25 / 587 with STARTTLS against QA's
    --no-mail sinks (EHLO / STARTTLS / QUIT only, never a mail command), the certificate on 443
    with its days left (item 25: setting-bound bounds), OWA / EWS / autodiscover alive without
    authentication (302 / 401) and no redirect followed."""
    import http.client
    import socket
    import ssl
    import subprocess
    import time

    from netmon import tlsutil
    from netmon.infra.probe import tls_cert
    from tests.test_infra_windows_e2e import bind, sensors

    srv = O.ORGANISATION.server("QA-EXSE-01")
    addr = ADDRS[srv.name]
    certs = _endpoint_certs(tmp_path / "endpoint-certs", srv.fqdn, days=20)
    monkeypatch.setenv("NETMON_EXTRA_CA_FILE", str(certs["ca"]))
    tlsutil.trust_bundle_pem.cache_clear()
    tlsutil.client_ssl_context.cache_clear()  # cached per process: an earlier test may build it
    tls_cert._store.cache_clear()

    def free() -> int:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = int(s.getsockname()[1])
        s.close()
        return p

    procs: list[subprocess.Popen[str]] = []
    controls: dict[int, int] = {}

    def start(cmd: list[str], ready: str) -> None:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs.append(p)
        assert p.stdout is not None
        deadline = time.monotonic() + 20
        seen: list[str] = []
        while time.monotonic() < deadline:
            line = p.stdout.readline()
            if line.startswith(ready):
                return
            if line:
                seen.append(line.rstrip())
            if not line and p.poll() is not None:
                break
        out = "\n".join(seen[-5:])
        if "Permission denied" in out or "PermissionError" in out:
            raise RuntimeError(
                f"{cmd[1]} could not bind a port below 1024 (the template's real SMTP ports) as a"
                " non-root user: run as root, or allow low ports with"
                " `sudo sysctl -w net.ipv4.ip_unprivileged_port_start=0` (as CI does)."
                f" Output:\n{out}"
            )
        raise RuntimeError(f"{cmd[1]} did not start. Output:\n{out}")

    def sink(port: int, path: str) -> Any:
        c = http.client.HTTPConnection(addr, controls[port], timeout=10)  # the sink's --host
        c.request("GET", path)
        return json.loads(c.getresponse().read())

    def web(method: str, path: str) -> Any:
        ctx = ssl.create_default_context(cafile=str(certs["ca"]))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        c = http.client.HTTPSConnection(addr, 443, context=ctx, timeout=10)
        c.request(method, path)
        return json.loads(c.getresponse().read())

    try:
        for port in (25, 587):
            controls[port] = free()
            start(
                [
                    sys.executable,
                    str(SIM / "smtp_sink.py"),
                    "--host",
                    addr,
                    "--smtp-port",
                    str(port),
                    "--http-port",
                    str(controls[port]),
                    "--no-mail",
                    "--tls-cert",
                    str(certs["cert"]),
                    "--tls-key",
                    str(certs["key"]),
                    "--banner",
                    "QA Exchange ESMTP",
                ],
                "READY",
            )
        start(
            [
                sys.executable,
                str(SIM / "http_target.py"),
                "--host",
                addr,
                "--port",
                "443",
                "--exchange",
                "--tls-cert",
                str(certs["cert"]),
                "--tls-key",
                str(certs["key"]),
            ],
            "http_target listening",
        )
        dev = int(
            (
                await make_device(
                    admin, name="QA-EXSE-01 endpoints", host=srv.fqdn, infra_kind="server"
                )
            )["id"]
        )
        p = await bind(admin, dev, "exchange_endpoints", dry_run=True)
        assert [(q["id"], q["status"]) for q in p["queries"] if q["status"] != "ok"] == []
        await bind(admin, dev, "exchange_endpoints")
        await col.cycle(2)
        sens = await sensors(rt, dev)
        for name in ("OWA", "EWS", "Autodiscover", "HTTP collection"):
            assert sens[name].status == "up", (name, sens[name])
        for name in ("SMTP 25", "SMTP submission 587"):
            assert sens[name].ch["banner_ok"] == 1 and sens[name].ch["days_left"] == 19, sens[name]
            assert (
                sens[name].status == "warning" and "days_left 19 < 60" in sens[name].status_message
            )
        assert sens["SMTP 25"].ch["starttls_offered"] == 1
        cert = sens["HTTPS certificate"]
        assert (cert.status, cert.ch["chain_ok"], cert.ch["name_ok"], cert.ch["days_left"]) == (
            "warning",
            1,
            1,
            19,
        )
        # item 25: the down bound follows its setting
        r = await admin.put("/api/settings", json={"infra_exchange_cert_down_days": 30})
        assert r.status_code == 200, r.text
        # OWA answers 503: down
        web("POST", "/exchange/status?path=/owa/&status=503")
        await col.cycle(1)
        sens = await sensors(rt, dev)
        assert sens["HTTPS certificate"].status == "down" and sens["SMTP 25"].status == "down"
        assert sens["OWA"].status == "down" and sens["EWS"].status == "up"
        # NL-4: never a mail command; no authenticated request, no redirect followed, GET only
        for port in (25, 587):
            verbs = {c["verb"] for c in sink(port, "/commands")}
            assert verbs and verbs <= {"EHLO", "HELO", "STARTTLS", "QUIT"}, verbs
            assert sink(port, "/violations") == [] and sink(port, "/messages") == []
        hits = web("GET", "/exchange/log")
        assert {h["path"].lower() for h in hits} == {
            "/owa/",
            "/ews/exchange.asmx",
            "/autodiscover/autodiscover.xml",
        }
        assert {h["method"] for h in hits} == {"GET"} and not any(h["authorization"] for h in hits)
        assert web("GET", "/exchange/violations") == []
        assert lab.stub.log() == []
    finally:
        await admin.put("/api/settings", json={"infra_exchange_cert_down_days": 14})
        for p in procs:
            p.terminate()
            p.wait(10)
        monkeypatch.delenv("NETMON_EXTRA_CA_FILE", raising=False)
        tlsutil.trust_bundle_pem.cache_clear()
        tlsutil.client_ssl_context.cache_clear()  # no later test keeps this test's CA
        tls_cert._store.cache_clear()
