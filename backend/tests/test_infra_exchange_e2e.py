"""[infra-S6] S6-Q1 — Exchange end to end against the simulators (both DB modes; plan S6-Q1).

Part 1 (no template needed): the organisation's API flows on the real product paths against the
fake AD (tests/sim/ldap/exchange.yaml, LDAPS) and the PSRP stub (two member servers, Kerberos
from the KDC sim):
- members from the stored `servers` set (preview → confirm, `member_of` source `ldap`);
- the `ldap` connection test (the credential's own DC; search only) and the `psrp` connection
  test (a member server only — NL-1: a non-member → `422 secret_required`, the stub untouched);
- option B: the opt-in runs the real privilege check (`Get-Command` in the RBAC session):
  `exact` → read only; `excess` → blocked until accepted (digest), withdraw blocks again;
  `missing` → unknown, warning only; turning it off sends nothing more;
- NL-4 at every step: only allow-listed `Command` objects reach the stub, no violation, no shell
  left open; NL-3: no secret, no command text with literals, no dropped property in any answer,
  audit row or log line.

Part 2 (the `exchange_server` / `exchange_endpoints` / `exchange_org` templates: bind preview,
collection, rollups, DAG via the S4 cluster, cmdlet sensors) is added when the templates land.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import text

from netmon.util import egress
from tests.conftest import make_device, requires_db
from tests.conftest_psrp import PsrpKdc, PsrpStub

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
        return {
            "username": f"{self.kdc.user}@EXAMPLE.TEST",
            "password": self.kdc.password,
            "realm": "EXAMPLE.TEST",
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

    # ---- members: preview from the stored set, confirm (create both), member_of source ldap
    url = f"/api/infra/exchange/{bid}/members"
    prev = (await admin.get(f"{url}/preview")).json()
    assert {i["name"]: i["action"] for i in prev["items"]} == {
        "QA-EXSE-01": "create",
        "QA-EXSE-02": "create",
    }
    r = await admin.post(url, json={"items": [{"server": n, "action": "create"} for n in ADDRS]})
    assert r.status_code == 200 and r.json()["created"] == 2, r.text
    members = {
        m["name"]: m for m in (await admin.get(f"/api/infra/exchange/{bid}")).json()["members"]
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

    # ---- option B: the opt-in runs the privilege check (profile exact → read only)
    lab.stub.clear_log()
    cm = f"/api/infra/exchange/{bid}/cmdlets"
    r = await admin.put(cm, json={"enabled": True, "confirm": "enable_cmdlets"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["opt_in"] is True and c["privileges"]["state"] == "read_only", c
    assert c["privileges"]["blocking"] is False and c["privileges"]["excess"] == []
    assert [p["commands"][0]["name"] for p in lab.stub.pipelines()] == ["Get-Command"]
    assert {e["server"] for e in lab.stub.log() if e["op"] == "create"} == {
        "QA-EXSE-01"
    }  # the order
    lab.assert_clean()

    # ---- excess: blocked until the digest shown is accepted; withdraw blocks again
    lab.stub.set_profile("excess")
    chk = f"/api/infra/exchange/{bid}/privileges/check"
    r = await admin.post(chk)
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["privileges"]["state"] == "excess" and c["privileges"]["blocking"] is True, c
    excess = {x["privilege"] for x in c["privileges"]["excess"]}
    assert {"Set-Mailbox", "New-MailboxExportRequest", "Remove-MailboxDatabase"} <= excess
    assert not excess & ALLOWED  # neither the allow-list nor the proxy set is excess
    vo = (await viewer.get(f"/api/infra/exchange/{bid}")).json()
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

    # ---- off: no confirm needed, nothing is sent any more
    lab.stub.set_profile("exact")
    lab.stub.clear_log()
    r = await admin.put(cm, json={"enabled": False})
    assert (
        r.status_code == 200 and r.json()["opt_in"] is False and r.json()["serving_server"] is None
    )
    assert lab.stub.log() == []  # turning option B off contacts no server

    # ---- NL-3: every answer, audit row and log line
    audit = (await admin.get("/api/audit", params={"page_size": 200})).json()
    actions = {i["action"] for i in audit["items"]}
    assert {
        "infra_exchange.members",
        "infra_exchange.cmdlets_on",
        "infra_exchange.cmdlets_off",
        "infra_exchange.risk_accept",
        "infra_exchange.risk_withdraw",
    } <= actions
    org_api = (await admin.get(f"/api/infra/exchange/{bid}")).json()
    creds = [
        (await admin.get(f"/api/devices/{oid}/node-credentials/{k}")).json()
        for k in ("ldap", "psrp")
    ]
    _no_leak(lab, audit, org_api, creds, lt, pt, prev, [r.getMessage() for r in caplog.records])
    assert lab.kdc.password not in caplog.text and lab.ad_password not in caplog.text
