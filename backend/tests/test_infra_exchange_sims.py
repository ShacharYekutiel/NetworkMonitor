"""[infra-S6] S6-Q0 — the Exchange fixtures of the simulators answer the templates' reads
(architecture § IT.11.8 / IT.11.15). No database.

- LDAP: tests/sim/ldap/exchange.yaml in the fake AD over LDAPS — the organisation, servers, DAGs,
  databases and copies of the `exchange_org` queries, consistent with tests/sim/psrp/org.py;
- WS-Man: the Exchange-server overlays (tests/sim/winrm/exchange) per version — services, the
  counter classes (2016 without Active Manager: the fallback), the Setup registry key, the
  Application-log records;
- SMTP sink: banner, EHLO, STARTTLS, QUIT logged by verb; MAIL / RCPT / DATA refused and recorded
  with --no-mail;
- HTTP target --exchange: OWA 302 / EWS 401 / autodiscover 401 without authentication; a followed
  redirect, an Authorization header or another method recorded as violations.
Every generator's committed output is current.
"""

from __future__ import annotations

import http.client
import json
import secrets
import smtplib
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.winrm import wql, wsman
from tests.conftest_winrm import WinrmSim

REPO = Path(__file__).resolve().parents[2]
SIM = REPO / "tests" / "sim"
for _p in (SIM / "ldap", SIM / "psrp"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import org as O  # noqa: E402

CONFIG = f"CN=Configuration,{O.BASE_DN}"
EXCH = f"CN=Microsoft Exchange,CN=Services,{CONFIG}"
HKLM = 0x80000002
SETUP = r"SOFTWARE\Microsoft\ExchangeServer\v15\Setup"
L = wsman.Limits(max_elements=50)
CLS = {
    "queues": "Win32_PerfFormattedData_MSExchangeTransportQueues_MSExchangeTransportQueues",
    "repl": "Win32_PerfFormattedData_MSExchangeReplication_MSExchangeReplication",
    "am": "Win32_PerfFormattedData_MSExchangeActiveManager_MSExchangeActiveManager",
    "store": "Win32_PerfFormattedData_MSExchangeIS_MSExchangeISStore",
}


@pytest.mark.parametrize(
    "script",
    [
        "tests/sim/ldap/build_exchange.py",
        "tests/sim/winrm/exchange/build_exchange.py",
        "tests/sim/psrp/build_clixml.py",
    ],
)
def test_generated_fixtures_are_current(script: str) -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / script), "--check"], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr


def test_fixtures_are_synthetic() -> None:
    texts = [(SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8")]
    texts += [
        p.read_text(encoding="utf-8") for p in sorted((SIM / "winrm" / "exchange").glob("*.json"))
    ]
    for t in texts:
        assert (
            "password:" not in t.lower() and '"password"' not in t.lower()
        )  # no password value anywhere
        for ip in __import__("re").findall(r"(?<!version: )\b\d{1,3}(?:\.\d{1,3}){3}\b", t):
            assert ip.startswith("192.0.2."), ip


# ------------------------------------------------------------------ LDAP
@pytest.fixture(scope="module")
def ldap_certs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    import make_certs

    return make_certs.make_certs(tmp_path_factory.mktemp("exch-ldap-certs"))


@pytest.fixture
def exch_ad(ldap_certs: Any) -> Iterator[tuple[Any, str]]:
    import fake_ad
    import yaml

    data = yaml.safe_load((SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8"))
    pw = secrets.token_urlsafe(18)  # per run
    data["default_password"] = pw
    ad = fake_ad.FakeAD(fake_ad.load_directory(data), certs=ldap_certs)
    with fake_ad.FakeADThread(ad, ldap_port=None) as running:
        yield running, pw


def _search(
    ad: Any, pw: str, ca: Path, base: str, scope: str, flt: str, attrs: list[str]
) -> list[Any]:
    import ldap3

    tls = ldap3.Tls(
        ca_certs_file=str(ca), validate=ssl.CERT_REQUIRED, version=ssl.PROTOCOL_TLS_CLIENT
    )
    # by name: ldap3's hostname check does not match the certificate's IP address entry
    server = ldap3.Server(
        "localhost", port=ad.ldaps_port, use_ssl=True, tls=tls, get_info=ldap3.NONE
    )
    conn = ldap3.Connection(
        server, user=f"svc-exread@{O.DOMAIN}", password=pw, auto_bind=True, read_only=True
    )
    try:
        scopes = {"base": ldap3.BASE, "one": ldap3.LEVEL, "sub": ldap3.SUBTREE}
        conn.search(base, flt, scopes[scope], attributes=attrs, paged_size=2)
        out = list(conn.entries)
        cookie = (
            conn.result.get("controls", {})
            .get("1.2.840.113556.1.4.319", {})
            .get("value", {})
            .get("cookie")
        )
        assert not cookie  # the fake AD answers in one page
        return out
    finally:
        conn.unbind()


def test_ldap_exchange_org_reads(exch_ad: tuple[Any, str], ldap_certs: Any) -> None:
    ad, pw = exch_ad
    ca = ldap_certs.ca

    def q(base: str, scope: str, flt: str, attrs: list[str]) -> list[Any]:
        return _search(ad, pw, ca, base, scope, flt, attrs)

    org = q(EXCH, "one", "(objectClass=msExchOrganizationContainer)", ["name", "objectGUID"])
    assert [str(e.name) for e in org] == [O.ORG]
    servers = q(
        CONFIG,
        "sub",
        "(objectClass=msExchExchangeServer)",
        [
            "name",
            "networkAddress",
            "serialNumber",
            "msExchCurrentServerRoles",
            "objectGUID",
            "msExchMDBAvailabilityGroupLink",
        ],
    )
    by = {str(e.name): e for e in servers}
    assert sorted(by) == sorted(s.name for s in O.ORGANISATION.servers)
    se1 = by["QA-EXSE-01"]
    assert f"ncacn_ip_tcp:{O.ORGANISATION.server('QA-EXSE-01').fqdn}" in se1.networkAddress.values
    assert str(se1.serialNumber) == "Version 15.2 (Build 32562.17)"
    assert str(by["QA-EX16-01"].serialNumber) == "Version 15.1 (Build 32507.6)"
    assert str(se1.msExchMDBAvailabilityGroupLink).startswith("CN=QA-DAG-SE,")
    assert not by["QA-EX16-01"].msExchMDBAvailabilityGroupLink.values
    assert len(se1.objectGUID.raw_values[0]) == 16
    dags = q(
        CONFIG,
        "sub",
        "(objectClass=msExchMDBAvailabilityGroup)",
        ["name", "msExchMDBAvailabilityGroupIPv4Addresses", "objectGUID"],
    )
    ips = {str(e.name): list(e.msExchMDBAvailabilityGroupIPv4Addresses.values) for e in dags}
    assert ips == {"QA-DAG-SE": ["192.0.2.50"], "QA-DAG-19": []}
    dbs = q(
        CONFIG,
        "sub",
        "(objectClass=msExchPrivateMDB)",
        ["name", "msExchOwningServer", "msExchMasterServerOrAvailabilityGroup", "objectGUID"],
    )
    master = {str(e.name): str(e.msExchMasterServerOrAvailabilityGroup).split(",")[0] for e in dbs}
    assert master == {
        "DB-SE-01": "CN=QA-DAG-SE",
        "DB-SE-02": "CN=QA-DAG-SE",
        "DB19-01": "CN=QA-DAG-19",
        "DB19-02": "CN=QA-DAG-19",
        "DB16-01": "CN=QA-EX16-01",
    }
    copies = q(
        CONFIG,
        "sub",
        "(objectClass=msExchMDBCopy)",
        ["name", "msExchHostServerLink", "msExchActivationPreference"],
    )
    prefs = {
        (e.entry_dn.split(",")[1][3:], str(e.name)): int(str(e.msExchActivationPreference))
        for e in copies
    }
    assert prefs[("DB-SE-02", "QA-EXSE-02")] == 1 and prefs[("DB-SE-02", "QA-EXSE-01")] == 2
    assert len(prefs) == sum(len(d.copies) for d in O.ORGANISATION.databases)
    # a one-level read of a copy's parent database (the "parent database" of db_copies)
    one = q(
        f"CN=DB-SE-02,CN=Databases,{str(se1.entry_dn).split(',CN=Servers,', 1)[1]}",
        "one",
        "(objectClass=msExchMDBCopy)",
        ["name"],
    )
    assert sorted(str(e.name) for e in one) == ["QA-EXSE-01", "QA-EXSE-02"]
    assert {s["base"] for s in ad.searches} <= {EXCH, CONFIG, one[0].entry_dn.split(",", 1)[1]}


def test_ldap_names_match_the_psrp_clixml() -> None:
    clixml = (SIM / "psrp" / "fixtures" / "se" / "Get-MailboxDatabase.xml").read_text(
        encoding="utf-8"
    )
    yaml_text = (SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8")
    for d in O.ORGANISATION.databases:
        assert f'<S N="Name">{d.name}</S>' in clixml and f"name: {d.name}" in yaml_text


# ------------------------------------------------------------------ WS-Man
async def _wsman(sim: WinrmSim, fn: Callable[[Any], Any]) -> Any:
    h = httpx.AsyncClient(verify=sim.ssl_context(), trust_env=False, follow_redirects=False)
    c = wsman.WsmanClient(
        h, sim.https_url, httpx.BasicAuth(sim.username("nonadmin"), sim.password), [sim.password]
    )
    try:
        return await fn(c)
    finally:
        await h.aclose()


def _run(sim: WinrmSim, fn: Callable[[Any], Any]) -> Any:
    import asyncio

    return asyncio.run(_wsman(sim, fn))


@pytest.mark.parametrize(
    ("server", "os_version", "build", "has_am", "um"),
    [
        ("QA-EXSE-01", "2025", (15, 2, 2562, 17), True, False),
        ("QA-EX19-01", "2022", (15, 2, 1748, 10), True, False),
        ("QA-EX16-01", "2016", (15, 1, 2507, 6), False, True),
    ],
)
def test_wsman_exchange_server_reads(
    winrm_sim_factory: Callable[..., WinrmSim],
    server: str,
    os_version: str,
    build: tuple[int, ...],
    has_am: bool,
    um: bool,
) -> None:
    overlay = json.loads(
        (SIM / "winrm" / "exchange" / f"{server}.json").read_text(encoding="utf-8")
    )
    assert overlay["os_fixture"] == os_version
    sim = winrm_sim_factory(version=os_version, exchange=server)
    assert sim.info["exchange"] == {
        "server": server,
        "fqdn": O.ORGANISATION.server(server).fqdn,
        "version": overlay["version"],
        "build": ".".join(map(str, build)),
    }
    # services (service_state reads Win32_Service by name)
    rows, _ = _run(
        sim,
        lambda c: c.enumerate(
            "root/cimv2", wql.select("Win32_Service", ["Name", "State", "StartMode"]), L
        ),
    )
    names = {r["Name"]: r for r in rows}
    assert (
        names["MSExchangeIS"]["State"] == "Running"
        and names["MSExchangeTransport"]["StartMode"] == "Auto"
    )
    assert ("MSExchangeUM" in names) is um and ("MSExchangeNotificationsBroker" in names) is not um
    assert "W32Time" in names  # the OS fixture's services stay
    # counters (perf_counter → Win32_PerfFormattedData_<provider>_<object>)
    q_rows, _ = _run(
        sim,
        lambda c: c.enumerate(
            "root/cimv2",
            wql.select(
                CLS["queues"],
                [
                    "Name",
                    "PoisonQueueLength",
                    "AggregateDeliveryQueueLengthAllQueues",
                    "SubmissionQueueLength",
                    "RetryMailboxDeliveryQueueLength",
                    "UnreachableQueueLength",
                ],
            ),
            L,
        ),
    )
    assert [r["Name"] for r in q_rows] == ["_total"]
    assert int(q_rows[0]["PoisonQueueLength"]) == (2 if server == "QA-EX19-01" else 0)
    repl, _ = _run(
        sim,
        lambda c: c.enumerate(
            "root/cimv2",
            wql.select(CLS["repl"], ["Name", "CopyQueueLength", "ReplayQueueLength"]),
            L,
        ),
    )
    if server == "QA-EX19-01":
        assert [
            (r["Name"], int(r["CopyQueueLength"]), int(r["ReplayQueueLength"])) for r in repl
        ] == [("db19-02", 12, 140)]
    store, _ = _run(sim, lambda c: c.enumerate("root/cimv2", wql.select(CLS["store"], ["Name"]), L))
    mounted = sorted(d.name.lower() for d in O.ORGANISATION.databases if d.mounted_on == server)
    assert sorted(r["Name"] for r in store if r["Name"] != "_total") == mounted
    am_q = wql.select(CLS["am"], ["Name", "DatabaseMounted"])
    if has_am:
        am, _ = _run(sim, lambda c: c.enumerate("root/cimv2", am_q, L))
        assert sorted(r["Name"] for r in am if int(r["DatabaseMounted"]) == 1) == mounted
    else:  # 2016 (synthetic): no Active Manager class → the template's fallback variant
        with pytest.raises(wsman.WsmanError) as e:
            _run(sim, lambda c: c.enumerate("root/cimv2", am_q, L))
        assert "0x80041010" in str(e.value)
    # the Setup key (wmi_method_read registry.exchange_setup)
    vals = []
    for v in ("MsiProductMajor", "MsiProductMinor", "MsiBuildMajor", "MsiBuildMinor"):
        out = _run(
            sim,
            lambda c, v=v: c.invoke(
                "root/default",
                "StdRegProv",
                "GetDWORDValue",
                {"hDefKey": HKLM, "sSubKeyName": SETUP, "sValueName": v},
                L,
            ),
        )
        vals.append(int(out["uValue"]))
    assert tuple(vals) == build
    # Application log: Exchange records next to the OS fixture's, with this server's name
    ev, _ = _run(
        sim,
        lambda c: c.enumerate(
            "root/cimv2",
            wql.select(
                "Win32_NTLogEvent",
                ["Logfile", "RecordNumber", "SourceName", "EventType", "ComputerName"],
                [{"property": "Logfile", "op": "eq", "value": "Application"}],
            ),
            L,
        ),
    )
    exch = [r for r in ev if str(r["SourceName"]).startswith("MSExchange")]
    assert exch and all(r["ComputerName"] == server for r in exch)
    assert any(int(r["EventType"]) in (1, 2) for r in exch)
    nums = [int(r["RecordNumber"]) for r in ev]
    assert len(nums) == len(set(nums))
    assert any(
        r["SourceName"] == "Application Error" for r in ev
    )  # filtered by the template's source list


def test_wsman_without_exchange_is_unchanged(winrm_sim: WinrmSim) -> None:
    assert winrm_sim.info["exchange"] is None
    rows, _ = _run(
        winrm_sim, lambda c: c.enumerate("root/cimv2", wql.select("Win32_Service", ["Name"]), L)
    )
    assert not any(str(r["Name"]).startswith("MSExchange") for r in rows)


# ------------------------------------------------------------------ SMTP sink
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _start(cmd: list[str], ready: str) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if line.startswith(ready):
            return proc, line.strip()
        if not line and proc.poll() is not None:
            break
    proc.kill()
    raise RuntimeError(f"{cmd[1]} did not start")


@pytest.fixture
def smtp_sink(ldap_certs: Any) -> Iterator[tuple[int, int]]:
    smtp_port, http_port = _free_port(), _free_port()
    proc, _ = _start(
        [
            sys.executable,
            str(SIM / "smtp_sink.py"),
            "--smtp-port",
            str(smtp_port),
            "--http-port",
            str(http_port),
            "--no-mail",
            "--tls-cert",
            str(ldap_certs.server),
            "--tls-key",
            str(ldap_certs.server_key),
            "--banner",
            "QA Exchange ESMTP",
        ],
        "READY",
    )
    yield smtp_port, http_port
    proc.terminate()
    proc.wait(10)


def _delete(port: int, path: str) -> None:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("DELETE", path)
    c.getresponse().read()


def _get(port: int, path: str) -> Any:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path)
    r = c.getresponse()
    return json.loads(r.read())


def test_smtp_sink_ehlo_starttls_and_no_mail(smtp_sink: tuple[int, int], ldap_certs: Any) -> None:
    smtp_port, http_port = smtp_sink
    with socket.create_connection(("127.0.0.1", smtp_port), timeout=10) as raw:
        greeting = raw.recv(512)
    assert greeting.startswith(b"220 ") and b"QA Exchange ESMTP" in greeting
    _delete(http_port, "/commands")
    ctx = ssl.create_default_context(cafile=str(ldap_certs.ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    with smtplib.SMTP(
        "127.0.0.1", smtp_port, local_hostname="netmon-probe.example.test", timeout=10
    ) as s:
        code, banner = s.ehlo()
        assert code == 250 and s.has_extn("starttls")
        s.starttls(context=ctx)
        code, _ = s.ehlo()
        assert code == 250
    cmds = _get(http_port, "/commands")
    assert [(c["verb"], c["tls"]) for c in cmds] == [
        ("EHLO", False),
        ("STARTTLS", False),
        ("EHLO", True),
        ("QUIT", True),
    ]
    assert cmds[0]["arg"] == "netmon-probe.example.test"
    assert _get(http_port, "/violations") == []
    with smtplib.SMTP("127.0.0.1", smtp_port, timeout=10) as s:
        s.ehlo()
        code, _ = s.mail("qa@example.test")
        assert code == 550
    v = _get(http_port, "/violations")
    assert [(x["verb"], x["kind"]) for x in v] == [("MAIL", "mail_command")]
    assert all(x["arg"] is None for x in v)  # addresses are never logged
    assert _get(http_port, "/messages") == []


# ----------------------------------------------------- HTTP target (OWA, EWS, autodiscover)
@pytest.fixture
def exch_http(ldap_certs: Any) -> Iterator[int]:
    proc, line = _start(
        [
            sys.executable,
            str(SIM / "http_target.py"),
            "--port",
            "0",
            "--exchange",
            "--tls-cert",
            str(ldap_certs.server),
            "--tls-key",
            str(ldap_certs.server_key),
        ],
        "http_target listening",
    )
    assert line.startswith("http_target listening on https://")
    yield int(line.rsplit(":", 1)[1])
    proc.terminate()
    proc.wait(10)


def test_http_target_exchange_endpoints(exch_http: int, ldap_certs: Any) -> None:
    ctx = ssl.create_default_context(cafile=str(ldap_certs.ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False

    def req(
        method: str, path: str, headers: dict[str, str] | None = None
    ) -> http.client.HTTPResponse:
        c = http.client.HTTPSConnection("127.0.0.1", exch_http, context=ctx, timeout=10)
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        r.read()
        c.close()
        return r

    r = req("GET", "/owa/")
    assert r.status == 302 and r.getheader("Location", "").startswith("/owa/auth/logon.aspx")
    r = req("GET", "/EWS/Exchange.asmx")
    assert r.status == 401 and "Negotiate" in (r.getheader("WWW-Authenticate") or "")
    assert req("GET", "/autodiscover/autodiscover.xml").status == 401
    c = http.client.HTTPSConnection("127.0.0.1", exch_http, context=ctx, timeout=10)
    c.request("GET", "/exchange/violations")
    assert json.loads(c.getresponse().read()) == []
    req("GET", "/owa/auth/logon.aspx")  # a client that followed the redirect
    req("GET", "/EWS/Exchange.asmx", {"Authorization": "Basic eDp5"})
    req("POST", "/autodiscover/autodiscover.xml")
    c = http.client.HTTPSConnection("127.0.0.1", exch_http, context=ctx, timeout=10)
    c.request("GET", "/exchange/violations")
    kinds = [v["kind"] for v in json.loads(c.getresponse().read())]
    assert kinds == ["redirect_followed", "authenticated", "method"]
    c = http.client.HTTPSConnection("127.0.0.1", exch_http, context=ctx, timeout=10)
    c.request("POST", "/exchange/status?path=/owa/&status=503")
    c.getresponse().read()
    assert req("GET", "/owa/").status == 503
