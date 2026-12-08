"""[infra-S6] S6-Q4 — `netmon infra-capture` of Exchange bindings (plan S6-Q4, NL-3;
backend/netmon/infra/harness/capture.py, the Exchange part).

- `exchange_org` (source `ldap`): the `ldap_read` rows and, with option B, the `mgmt_cmdlet` rows,
  captured through the product's own LDAP and PSRP sessions and sanitised by ONE
  `ExchangeSanitizer`: the organisation, servers, DAGs, databases, sites, users, certificate
  subjects, thumbprints, GUIDs, addresses and the domain are replaced consistently across both
  parts; queries named by id, cmdlets by allow-list ref; nothing the reduction dropped
  (`QA-LEAK-MARKER` properties) ever reaches the file.
- `exchange_server` (source `winrm`): the Exchange counter instances (database names) are
  replaced as well (`db-n`).
- Round trip: the fake AD (`load_capture`) and the PSRP stub (`--capture`) serve the file, and
  the same queries read back the same rows.

The binding-level path (`capture_binding` on an `exchange_org` binding, the opt-in gate) runs in
S6-Q1 once the templates are in. No database here.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.harness import capture as cap
from netmon.infra.kinds import ldap_read, mgmt_cmdlet
from netmon.util import egress
from tests.conftest_psrp import PsrpKdc, PsrpStub

REPO = Path(__file__).resolve().parents[2]
SIM = REPO / "tests" / "sim"
for _p in (SIM / "ldap", SIM / "psrp"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import org as O  # noqa: E402

LEAK = O.LEAK_MARKER
ORIGINALS = (
    O.ORG,
    "QA-EXSE-01",
    "QA-EXSE-02",
    "QA-EX19-01",
    "QA-EX19-02",
    "QA-EX16-01",
    "QA-DAG-SE",
    "QA-DAG-19",
    "DB-SE-01",
    "DB-SE-02",
    "DB19-01",
    "DB19-02",
    "DB16-01",
    "example.test",
    "mail.example.test",
    "autodiscover.example.test",
    "QA Test Issuing CA",
    "svc-exread",
    "svc-exch",
    "qa-fsw-01",
)
ADDRS = {"QA-EXSE-01": "127.0.0.151", "QA-EXSE-02": "127.0.0.152"}
LDAP_QUERIES = {
    "org": (
        "CN=Microsoft Exchange,CN=Services",
        "one",
        "msExchOrganizationContainer",
        ["name", "objectGUID"],
    ),
    "servers": (
        "CN=Microsoft Exchange,CN=Services",
        "sub",
        "msExchExchangeServer",
        [
            "name",
            "networkAddress",
            "serialNumber",
            "msExchCurrentServerRoles",
            "objectGUID",
            "msExchMDBAvailabilityGroupLink",
        ],
    ),
    "dags": (
        "CN=Microsoft Exchange,CN=Services",
        "sub",
        "msExchMDBAvailabilityGroup",
        ["name", "msExchMDBAvailabilityGroupIPv4Addresses", "objectGUID"],
    ),
    "databases": (
        "CN=Microsoft Exchange,CN=Services",
        "sub",
        "msExchPrivateMDB",
        ["name", "msExchOwningServer", "msExchMasterServerOrAvailabilityGroup", "objectGUID"],
    ),
    "db_copies": (
        "CN=Microsoft Exchange,CN=Services",
        "sub",
        "msExchMDBCopy",
        ["name", "msExchHostServerLink", "msExchActivationPreference"],
    ),
}
PSRP_REFS = [
    ("servers_b", "exchange.servers", False),
    ("db_status", "exchange.database_status", False),
    ("dag_status", "exchange.dag_status", False),
    ("copy_status", "exchange.copy_status", True),
    ("component_state", "exchange.component_state", True),
    ("queues", "exchange.queues", True),
    ("certificates", "exchange.certificates", True),
]


def _ldap_queries() -> list[ResolvedQuery]:
    out = []
    for qid, (base, scope, oc, attrs) in LDAP_QUERIES.items():
        v = ldap_read.validate_fields(
            {
                "naming_context": "configuration",
                "base": base,
                "scope": scope,
                "object_class": oc,
                "attributes": attrs,
            },
            "q",
        )
        out.append(
            ResolvedQuery(
                binding_id=7, query_id=qid, kind="ldap_read", fields=v.fields, timeout_s=30
            )
        )
    return out


def _psrp_queries() -> list[ResolvedQuery]:
    out = []
    for qid, ref, each in PSRP_REFS:
        fields = {**mgmt_cmdlet.validate_fields({"ref": ref}, "q").fields, "for_each_member": each}
        out.append(
            ResolvedQuery(
                binding_id=7, query_id=qid, kind="mgmt_cmdlet", fields=fields, timeout_s=60
            )
        )
    return out


# ------------------------------------------------------------------ the sanitiser (pure)
def _absent(names: tuple[str, ...] | list[str], text: str) -> None:
    """None of `names` in `text` (case-insensitive); a failure shows where."""
    low = text.lower()
    for o in names:
        i = low.find(o.lower())
        assert i < 0, f"{o!r} found: …{text[max(0, i - 150) : i + 80]}…"


def _same_rows(got: list[dict[str, Any]], want: list[dict[str, Any]], qid: str) -> None:
    g = sorted(json.dumps(r, sort_keys=True) for r in got)
    w = sorted(json.dumps(r, sort_keys=True) for r in want)
    assert g == w, (
        f"{qid}: read back {sorted(set(g) - set(w))[:2]} / captured {sorted(set(w) - set(g))[:2]}"
    )


def _rows() -> tuple[dict[str, Any], dict[str, Any]]:
    ldap = {
        "servers": {
            "naming_context": "configuration",
            "base": [["CN", "Microsoft Exchange"]],
            "scope": "sub",
            "object_class": "msExchExchangeServer",
            "attributes": [],
            "rows": [
                {
                    "name": "QA-EXSE-01",
                    "networkAddress": json.dumps(
                        ["ncacn_ip_tcp:qa-exse-01.example.test", "netbios:QA-EXSE-01"]
                    ),
                    "serialNumber": "Version 15.2 (Build 32562.17)",
                    "objectGUID": "6f0c9d7e-5a43-4e43-9a43-0e0e5ca1ab1e",
                    "msExchMDBAvailabilityGroupLink": "CN=QA-DAG-SE,"
                    "CN=Database Availability Groups,"
                    f"CN={O.ORG},CN=Microsoft Exchange,CN=Services,"
                    "CN=Configuration,DC=example,DC=test",
                    "dn": "CN=QA-EXSE-01,CN=Servers,"
                    "CN=Exchange Administrative Group (FYDIBOHF23SPDLT),"
                    f"CN=Administrative Groups,CN={O.ORG},CN=Microsoft Exchange,CN=Services",
                }
            ],
        },
        "dags": {
            "naming_context": "configuration",
            "base": [],
            "scope": "sub",
            "object_class": "msExchMDBAvailabilityGroup",
            "attributes": [],
            "rows": [
                {
                    "name": "QA-DAG-SE",
                    "msExchMDBAvailabilityGroupIPv4Addresses": "10.20.30.40",
                    "dn": "CN=QA-DAG-SE,CN=Database Availability Groups,"
                    f"CN={O.ORG},CN=Microsoft Exchange,"
                    "CN=Services",
                }
            ],
        },
        "databases": {
            "naming_context": "configuration",
            "base": [],
            "scope": "sub",
            "object_class": "msExchPrivateMDB",
            "attributes": [],
            "rows": [
                {
                    "name": "DB-SE-02",
                    "msExchEDBFile": "D:\\Mailbox\\Payroll team\\DB-SE-02.edb",
                    "dn": "CN=DB-SE-02,CN=Databases",
                }
            ],
        },
    }
    psrp = {
        "copy_status": {
            "ref": "exchange.copy_status",
            "cmdlet": "Get-MailboxDatabaseCopyStatus",
            "for_each_member": True,
            "rows": [
                {
                    "Name": "DB-SE-02\\QA-EXSE-01",
                    "DatabaseName": "DB-SE-02",
                    "MailboxServer": "QA-EXSE-01",
                    "Status": "Mounted",
                    "CopyQueueLength": 0,
                    "ActiveDatabaseCopy": "qa-exse-01",
                    "server": "QA-EXSE-01",
                }
            ],
        },
        "servers_b": {
            "ref": "exchange.servers",
            "cmdlet": "Get-ExchangeServer",
            "for_each_member": False,
            "rows": [
                {
                    "Name": "QA-EXSE-01",
                    "Fqdn": "qa-exse-01.example.test",
                    "AdminDisplayVersion": "Version 15.2 (Build 2562.17)",
                    "Edition": "Enterprise",
                    "Site": "example.test/Configuration/Sites/Branch-Haifa",
                }
            ],
        },
        "certificates": {
            "ref": "exchange.certificates",
            "cmdlet": "Get-ExchangeCertificate",
            "for_each_member": True,
            "rows": [
                {
                    "Thumbprint": "A" * 40,
                    "Subject": "CN=mail.example.test",
                    "Issuer": "CN=QA Test Issuing CA, DC=example, DC=test",
                    "NotAfter": "2027-01-10T00:00:00Z",
                    "Services": "IMAP, POP, IIS, SMTP",
                    "CertificateDomains": json.dumps(
                        ["mail.example.test", "autodiscover.example.test"]
                    ),
                    "server": "QA-EXSE-01",
                }
            ],
        },
        "queues": {
            "ref": "exchange.queues",
            "cmdlet": "Get-Queue",
            "for_each_member": True,
            "rows": [
                {
                    "Identity": "QA-EXSE-01\\Submission",
                    "DeliveryType": "Undefined",
                    "Status": "Ready",
                    "MessageCount": 3,
                    "NextHopDomain": "partner.example.net",
                    "server": "QA-EXSE-01",
                }
            ],
        },
    }
    return ldap, psrp


def test_sanitiser_is_consistent_across_ldap_and_cmdlets() -> None:
    ldap, psrp = _rows()
    doc = cap.exchange_document(
        ldap,
        psrp,
        [],
        template={"id": "microsoft/exchange_org", "version": 1},
        today="2026-12-04",
        users=["svc-exread@example.test"],
    )
    text = json.dumps(doc)
    _absent(
        [
            *ORIGINALS,
            "Branch-Haifa",
            "Payroll",
            "10.20.30.40",
            "A" * 40,
            "6f0c9d7e",
            "partner.example.net",
        ],
        text,
    )
    srv = doc["ldap"]["servers"]["rows"][0]
    host = srv["name"]
    assert host.startswith("HOST-")
    fqdn = f"{host.lower()}.example.invalid"
    assert json.loads(srv["networkAddress"]) == [f"ncacn_ip_tcp:{fqdn}", f"netbios:{host}"]
    assert srv["serialNumber"] == "Version 15.2 (Build 32562.17)"  # the version probe kept
    assert srv["objectGUID"].startswith("00000000-0000-4000-8000-")
    assert srv["dn"].startswith(
        f"CN={host},CN=Servers,CN=Exchange Administrative Group (FYDIBOHF23SPDLT),"
    )
    dag = doc["ldap"]["dags"]["rows"][0]["name"]
    assert dag.startswith("dag-") and srv["msExchMDBAvailabilityGroupLink"].startswith(f"CN={dag},")
    assert srv["msExchMDBAvailabilityGroupLink"].endswith(",CN=Configuration,DC=example,DC=invalid")
    assert doc["ldap"]["dags"]["rows"][0]["msExchMDBAvailabilityGroupIPv4Addresses"].startswith(
        ("192.0.2.", "198.51.100.")
    )
    db = doc["ldap"]["databases"]["rows"][0]
    assert db["name"].startswith("db-") and db["msExchEDBFile"].startswith("[text: ")
    cs = doc["cmdlets"]["copy_status"]["rows"][0]
    assert (cs["MailboxServer"], cs["server"], cs["DatabaseName"]) == (host, host, db["name"])
    assert cs["Name"] == f"{db['name']}\\{host}" and cs["ActiveDatabaseCopy"] == host
    assert cs["Status"] == "Mounted"
    sb = doc["cmdlets"]["servers_b"]["rows"][0]
    assert (sb["Name"], sb["Fqdn"], sb["Edition"]) == (host, fqdn, "Enterprise")
    assert sb["Site"].endswith("/Configuration/Sites/site-1") and sb["Site"].startswith("domain-")
    cert = doc["cmdlets"]["certificates"]["rows"][0]
    assert cert["Subject"].startswith("CN=cert-") and cert["Issuer"].startswith("CN=cert-")
    assert cert["Thumbprint"] != "A" * 40 and len(cert["Thumbprint"]) == 40
    assert cert["NotAfter"] == "2027-01-10T00:00:00Z" and cert["Services"] == "IMAP, POP, IIS, SMTP"
    assert all(d.endswith(".example.invalid") for d in json.loads(cert["CertificateDomains"]))
    q = doc["cmdlets"]["queues"]["rows"][0]
    assert q["Identity"] == f"{host}\\Submission" and q["MessageCount"] == 3
    assert q["NextHopDomain"].endswith(".example.invalid")
    assert doc["source"] == "ldap" and doc["free_text"] == "redacted"
    assert doc["release"] == "Version 15.2 (Build 32562.17)"
    objs = {o["dn"].split(",")[0]: o for o in doc["directory"]["objects"]}
    assert objs[f"CN={host}"]["attrs"]["objectClass"] == ["top", "msExchExchangeServer"]
    assert objs[f"CN={host}"]["attrs"]["objectGUID"] == {"guid": srv["objectGUID"]}


def test_keep_free_text_still_replaces_names() -> None:
    ldap, psrp = _rows()
    doc = cap.exchange_document(
        ldap, psrp, [], template={"id": "x"}, today="2026-12-04", keep_text=True
    )
    edb = doc["ldap"]["databases"]["rows"][0]["msExchEDBFile"]
    assert "Payroll team" in edb and "DB-SE-02" not in edb and doc["free_text"] == "kept"


def test_source_refusal_and_cli_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cap.source_of({"queries": [{"kind": "ldap_read"}]}) == "ldap"
    assert cap.source_of({"queries": [{"variants": [{"kind": "mgmt_cmdlet"}]}]}) == "ldap"
    assert cap.source_of({"queries": [{"kind": "perf_counter"}, {"kind": "probe"}]}) == "winrm"
    snap = {
        "template": {"id": "t", "requires": {"feature": "infra_applications"}},
        "queries": [{"kind": "probe"}],
    }
    assert "ldap_read" in str(cap.refusal(snap, {"infra_applications": True}))
    import argparse

    ap = argparse.ArgumentParser()
    cap.add_parser(ap.add_subparsers())
    with pytest.raises(SystemExit):
        ap.parse_args(["infra-capture", "--help"])
    out = capsys.readouterr().out
    assert "fake_ad.py" in out and "stub.py" in out and "Exchange" in out


def test_winrm_exchange_counter_instances_are_replaced() -> None:
    overlay = json.loads(
        (SIM / "winrm" / "exchange" / "QA-EX19-01.json").read_text(encoding="utf-8")
    )
    classes = overlay["classes"]
    clean, _reg, s = cap.sanitize_winrm(classes, overlay["registry"], hosts=["QA-EX19-01"])
    text = json.dumps(clean)
    _absent(["db19-01", "db19-02", "QA-EX19-01"], text)
    repl = clean["root/cimv2"][
        "Win32_PerfFormattedData_MSExchangeReplication_MSExchangeReplication"
    ]
    assert [r["Name"] for r in repl["instances"]] == ["db-2"] or repl["instances"][0][
        "Name"
    ].startswith("db-")
    am = clean["root/cimv2"][
        "Win32_PerfFormattedData_MSExchangeActiveManager_MSExchangeActiveManager"
    ]
    names = sorted(r["Name"] for r in am["instances"])
    assert all(n.startswith("db-") for n in names) and len(set(names)) == 2
    store = clean["root/cimv2"]["Win32_PerfFormattedData_MSExchangeIS_MSExchangeISStore"]
    assert "_total" in [r["Name"] for r in store["instances"]]
    # the same database has one placeholder in every class
    mounted = {r["Name"] for r in am["instances"] if int(r["DatabaseMounted"]) == 1}
    assert mounted == {r["Name"] for r in store["instances"] if r["Name"] != "_total"}
    assert {"db19-01", "db19-02"} <= {x.lower() for x in s.originals()}


# ---------------------------------------------- capture through the product's sessions, round trip
@pytest.fixture(scope="module")
def ldap_certs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    import make_certs

    return make_certs.make_certs(tmp_path_factory.mktemp("capture-ldap-certs"))


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """DNS name → stub address (the egress check still checks the address)."""
    table = {O.ORGANISATION.server(n).fqdn: a for n, a in ADDRS.items()}
    real = egress.checked_addresses

    async def resolve(host: str, port: int, **kw: Any) -> list[str]:
        addr = table.get(host.lower().rstrip("."))
        if addr is None:
            return await real(host, port, **kw)
        egress.check_names(host)
        return await real(addr, port, **kw)

    monkeypatch.setattr(egress, "checked_addresses", resolve)
    return table


def _ad(directory: Any, certs: Any) -> Any:
    import fake_ad

    return fake_ad.FakeADThread(fake_ad.FakeAD(directory, certs=certs), ldap_port=None)


def _ldap_secret(ad: Any, certs: Any, password: str) -> dict[str, Any]:
    return {
        "source": "credential",
        "hosts": ["localhost"],
        "domain": None,
        "security": "ldaps",
        "port": ad.ldaps_port,
        "username": "svc-exread@example.test",
        "password": password,
        "verify_tls": True,
        "ca_pem": Path(certs.ca).read_text(),
        "pinned_sha256": None,
    }


def _psrp_secret(kdc: PsrpKdc, stub: PsrpStub) -> dict[str, Any]:
    return {
        "username": kdc.user,
        "password": kdc.password,
        "realm": "EXAMPLE.TEST",
        "transport": "https",
        "port": stub.https_port,
        "verify_tls": True,
        "ca_pem": stub.ca_pem,
    }


async def _capture(
    ldap_secret: dict[str, Any],
    psrp_secret: dict[str, Any] | None,
    members: list[dict[str, Any]],
    queries: list[ResolvedQuery],
) -> dict[str, Any]:
    from netmon.infra.ldap.session import LdapSession
    from netmon.infra.psrp.session import PsrpSession

    dev = DeviceRef(id=1, name="exchange-org", host="org-display-only.example.test")
    ctx = ExecCtx(ldap_page_size=2)
    lsess = LdapSession()
    await lsess.open(dev, ldap_secret)
    psess = None
    if psrp_secret is not None:
        psess = PsrpSession()
        psess.apply_ctx(ctx)
        await psess.open(dev, psrp_secret)
        job = type("Job", (), {})()
        job.previous_facts = {"psrp": {"servers": members}}
        job.queries = [q for q in queries if q.kind == "mgmt_cmdlet"]
        psess.bind_job(job)
    try:
        return await cap.capture_exchange(
            lsess,
            psess,
            queries,
            ctx,
            template={"id": "microsoft/exchange_org", "version": 1},
            today="2026-12-04",
            hosts=["exchange-org", "org-display-only.example.test"],
            users=["svc-exread@example.test", "svc-exch"],
        )
    finally:
        await lsess.close()
        if psess is not None:
            await psess.close()


@pytest.fixture
def two_servers(
    psrp_kdc: PsrpKdc,
    psrp_stub_factory: Callable[..., PsrpStub],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    names: dict[str, str],
) -> Iterator[Callable[..., PsrpStub]]:
    pytest.importorskip("psrpcore")
    psrp_kdc.ensure_up()
    monkeypatch.setenv("KRB5_CONFIG", str(psrp_kdc.krb5_conf))
    monkeypatch.setenv("NETMON_DATA_DIR", str(tmp_path / "data"))

    def start(**kw: Any) -> PsrpStub:
        return psrp_stub_factory(kdc=psrp_kdc, servers=[f"{n}={a}" for n, a in ADDRS.items()], **kw)

    yield start


async def test_capture_through_the_sessions_and_round_trip(
    two_servers: Callable[..., PsrpStub],
    psrp_kdc: PsrpKdc,
    ldap_certs: Any,
    names: dict[str, str],
    psrp_stub_factory: Callable[..., PsrpStub],
    tmp_path: Path,
) -> None:
    import secrets

    import fake_ad

    stub = two_servers()
    members = [
        {"device_id": 20 + i, "name": n, "host": O.ORGANISATION.server(n).fqdn}
        for i, n in enumerate(ADDRS, 1)
    ]
    pw = secrets.token_urlsafe(18)
    data = yaml.safe_load((SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8"))
    data["default_password"] = pw
    queries = _ldap_queries() + _psrp_queries()
    with _ad(fake_ad.load_directory(data), ldap_certs) as ad:
        doc = await _capture(
            _ldap_secret(ad, ldap_certs, pw), _psrp_secret(psrp_kdc, stub), members, queries
        )
        writes = [s for s in ad.searches if s.get("op") not in (None, "search")]
    assert writes == []
    assert [(q["id"], q["status"]) for q in doc["queries"] if q["status"] != "ok"] == []
    text = json.dumps(doc)
    _absent([*ORIGINALS, LEAK, pw, psrp_kdc.password, str(stub.https_port), "127.0.0.15"], text)
    for frag in ("(objectClass=", "(&", "Get-", "-Server", "Status True"):
        assert frag not in json.dumps({k: v for k, v in doc.items() if k not in ("cmdlets",)}), frag
    assert {t["cmdlet"] for t in doc["cmdlets"].values()} == {
        "Get-ExchangeServer",
        "Get-MailboxDatabase",
        "Get-DatabaseAvailabilityGroup",
        "Get-MailboxDatabaseCopyStatus",
        "Get-ServerComponentState",
        "Get-Queue",
        "Get-ExchangeCertificate",
    }
    assert len(doc["ldap"]["servers"]["rows"]) == 5 and len(doc["ldap"]["db_copies"]["rows"]) == 9
    # the PSRP pass was closed, only allow-listed Command objects were sent
    assert stub.shells() == [] and stub.violations() == []
    # one placeholder per server in both parts
    ldap_hosts = {r["name"] for r in doc["ldap"]["servers"]["rows"]}
    psrp_hosts = {r["Name"] for r in doc["cmdlets"]["servers_b"]["rows"]}
    assert ldap_hosts == psrp_hosts and all(h.startswith("HOST-") for h in ldap_hosts)
    member_hosts = {r["server"] for r in doc["cmdlets"]["copy_status"]["rows"]}
    assert len(member_hosts) == 2 and member_hosts <= ldap_hosts

    # ---- round trip: the fake AD and the PSRP stub serve the file; the same queries, same rows
    path = tmp_path / "exchange-capture.json"
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    by_original = {}
    for r in doc["cmdlets"]["copy_status"]["rows"]:
        by_original.setdefault(r["server"], None)
    placeholders = sorted(member_hosts)
    capture_addrs = dict(zip(placeholders, ADDRS.values(), strict=True))
    for h, a in capture_addrs.items():
        names[f"{h.lower()}.example.invalid"] = a
    stub2 = psrp_stub_factory(
        kdc=psrp_kdc, servers=[f"{h}={a}" for h, a in capture_addrs.items()], capture=path
    )
    members2 = [
        {"device_id": 30 + i, "name": h, "host": f"{h.lower()}.example.invalid"}
        for i, h in enumerate(placeholders, 1)
    ]
    directory = fake_ad.load_capture(
        json.loads(path.read_text(encoding="utf-8")),
        {"users": data["users"], "groups": data["groups"], "default_password": pw},
    )
    with _ad(directory, ldap_certs) as ad2:
        again = await _capture(
            _ldap_secret(ad2, ldap_certs, pw), _psrp_secret(psrp_kdc, stub2), members2, queries
        )
    assert [(q["id"], q["status"]) for q in again["queries"] if q["status"] != "ok"] == []
    for qid in LDAP_QUERIES:
        _same_rows(again["ldap"][qid]["rows"], doc["ldap"][qid]["rows"], qid)
    for qid, _ref, _each in PSRP_REFS:
        _same_rows(again["cmdlets"][qid]["rows"], doc["cmdlets"][qid]["rows"], qid)
    assert stub2.violations() == [] and stub2.shells() == []


def test_dc_suffix_regex_is_linear_and_unchanged() -> None:
    """The domain-DN suffix rewrite: same results as before, and no catastrophic backtracking on
    a hostile value (CodeQL py/redos)."""
    import time

    from netmon.infra.harness import capture

    rx = capture._DC_SUFFIX_RE  # noqa: SLF001
    assert rx.sub("B", "CN=x,DC=corp,DC=example,DC=com") == "CN=x,B"
    assert rx.sub("B", "CN=a, DC=corp , dc=local ") == "CN=a,B"
    assert rx.sub("B", "CN=x,DC=corp,CN=y") == "CN=x,DC=corp,CN=y"
    assert rx.sub("B", "CN=x,DC=,DC=a") == "CN=x,DC=,B"
    started = time.monotonic()
    rx.sub("B", "dc=+,dc=" + "+ ,dc=" * 5000 + "!")
    assert time.monotonic() - started < 1.0
