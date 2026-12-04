"""[infra-S6] S6-Q5 — the PSRP stub (tests/sim/psrp) on its own, through the reference client
(tests/sim/psrp/ref_client.py). No database.

Covers: start-up; every allow-listed cmdlet per version with its typed parameters; the stub
refuses and logs a script / AddScript / a second command / an off-list cmdlet / an off-schema or
malformed parameter / a WinRS command line; the RBAC profiles (exact / excess / partial / missing)
and their switch; the faults (PublicKeyRequest, hang, drop, auth refused, broken pool, cmdlet
error, object changes); Kerberos over HTTPS and over HTTP with message encryption, NTLM and Basic
refused; several servers on one port; fixture hygiene; the stub's allow-list = the product's.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest_psrp import PSRP_DIR, PsrpKdc, PsrpStub

sys.path.insert(0, str(PSRP_DIR))
import build_clixml as bf  # noqa: E402
import org as O  # noqa: E402

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("psrpcore") is None, reason="psrpcore not installed"
)


def cmd(name: str, *params: tuple[str, Any], script: bool = False) -> dict[str, Any]:
    return {"name": name, "params": [list(p) for p in params], "script": script}


def one(*commands: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"commands": list(commands), **kw}


def names(res: dict[str, Any], prop: str = "Name") -> list[Any]:
    return [o["props"].get(prop) for o in res["objects"]]


ALLOWED_RUNS = [
    one(cmd("Get-ExchangeServer")),
    one(cmd("Get-MailboxDatabase", ("Status", True))),
    one(cmd("Get-DatabaseAvailabilityGroup", ("Status", True))),
    one(cmd("Get-MailboxDatabaseCopyStatus", ("Server", "QA-EXSE-01"))),
    one(cmd("Get-MailboxDatabaseCopyStatus", ("Identity", "DB-SE-02"))),
    one(cmd("Get-ServerComponentState", ("Identity", "QA-EXSE-02"))),
    one(cmd("Get-Queue", ("Server", "QA-EXSE-01"))),
    one(cmd("Get-ExchangeCertificate", ("Server", "QA-EXSE-01"))),
    one(cmd("Get-Command")),
]


# ------------------------------------------------------------------ start-up, hygiene
def test_starts_fast_and_ready_line_has_no_password(psrp_stub: PsrpStub) -> None:
    assert psrp_stub.started_s < 5.0
    info = json.dumps(psrp_stub.info)
    assert psrp_stub.password not in info
    assert (
        psrp_stub.info["resource_uri"]
        == "http://schemas.microsoft.com/powershell/Microsoft.Exchange"
    )
    assert psrp_stub.info["path"] == "/PowerShell/"
    assert psrp_stub.server()["name"] == "QA-EXSE-01"
    assert psrp_stub.server()["fqdn"] == "qa-exse-01.example.test"
    assert re.fullmatch(r"[0-9a-f]{64}", psrp_stub.cert_sha256)


def test_fixtures_are_current_and_synthetic() -> None:
    r = subprocess.run(
        [sys.executable, str(PSRP_DIR / "build_clixml.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    for f in sorted((PSRP_DIR / "fixtures").rglob("*.xml")):
        text = f.read_text(encoding="utf-8").replace(
            "http://schemas.microsoft.com/powershell/2004/04", ""
        )
        assert text.startswith("<!-- SYNTHETIC CLIXML"), f
        assert "<!DOCTYPE" not in text and "<!ENTITY" not in text, f
        assert "<TNRef" not in text and "<Ref " not in text, f  # each object is self-contained
        # the only addresses are TEST-NET-1; the only domains are example.*
        for ip in re.findall(r"(?<!Version=\")\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
            assert ip.startswith("192.0.2."), (f, ip)
        for dom in re.findall(r"\b[a-z0-9-]+\.(?:com|net|org|test|local)\b", text.lower()):
            assert (
                dom.startswith("example.")
                or ".example." in f".{dom}"
                or dom.endswith((".example.test", ".example.net", ".example.org"))
            ), (f, dom)
    assert {s.name for s in O.ORGANISATION.servers} == {
        "QA-EXSE-01",
        "QA-EXSE-02",
        "QA-EX19-01",
        "QA-EX19-02",
        "QA-EX16-01",
    }


def test_the_stub_allow_list_is_the_product_allow_list() -> None:
    catalog = pytest.importorskip("netmon.infra.psrp.catalog")
    assert set(bf.ALLOWED) | {"Get-Command"} == set(catalog.ALLOWED_CMDLETS)
    assert set(bf.PROXY) == set(catalog.PROXY_COMMANDS)


def test_per_version_shape_of_byte_quantified_size() -> None:
    se = (PSRP_DIR / "fixtures" / "se" / "Get-MailboxDatabase.xml").read_text(encoding="utf-8")
    v19 = (PSRP_DIR / "fixtures" / "2019" / "Get-MailboxDatabase.xml").read_text(encoding="utf-8")
    assert '<Obj N="DatabaseSize"' in se and '<S N="DatabaseSize">' not in se
    assert '<S N="DatabaseSize">' in v19 and '<Obj N="DatabaseSize"' not in v19


# ------------------------------------------------------------------ the allow-listed cmdlets
@pytest.mark.parametrize("version", ["se", "2019"])
def test_each_allow_listed_cmdlet_answers(
    psrp_stub_factory: Callable[..., PsrpStub], version: str
) -> None:
    stub = psrp_stub_factory(version=version, allow_basic=True)
    res = stub.run(ALLOWED_RUNS)
    assert res["opened"] and res["error"] is None, res
    p = res["pipelines"]
    assert all(x["state"] == "Completed" for x in p), [x["state"] for x in p]
    servers, dbs, dags, copies01, copies_db, comps, queues, certs, gc = p
    assert names(servers) == ["QA-EXSE-01", "QA-EXSE-02", "QA-EX19-01", "QA-EX19-02", "QA-EX16-01"]
    assert servers["objects"][0]["types"][0].startswith("Deserialized.Microsoft.Exchange.")
    assert servers["objects"][0]["props"]["AdminDisplayVersion"] == "Version 15.2 (Build 2562.17)"
    assert names(dbs) == ["DB-SE-01", "DB-SE-02", "DB19-01", "DB19-02", "DB16-01"]
    db2 = dbs["objects"][1]["props"]
    assert db2["MountedOnServer"] == "qa-exse-01.example.test"
    assert db2["ActivationPreference"] == [
        "[QA-EXSE-02, 1]",
        "[QA-EXSE-01, 2]",
    ]  # not on its preferred server
    assert names(dags) == ["QA-DAG-SE", "QA-DAG-19"]
    assert dags["objects"][0]["props"]["OperationalServers"] == ["QA-EXSE-01"]
    assert sorted(names(copies01)) == ["DB-SE-01\\QA-EXSE-01", "DB-SE-02\\QA-EXSE-01"]
    assert {o["props"]["MailboxServer"] for o in copies_db["objects"]} == {
        "QA-EXSE-01",
        "QA-EXSE-02",
    }
    state = {o["props"]["Component"]: o["to_string"] for o in comps["objects"]}
    assert len(comps["objects"]) == len(O.COMPONENTS)
    assert {
        o["props"]["Component"] for o in comps["objects"] if o["props"]["State"] == "Inactive"
    } == {
        "ServerWideOffline",
        "HubTransport",
        "HighAvailability",
    }  # QA-EXSE-02 is in maintenance
    assert state  # the component rows of QA-EXSE-02 only
    assert all(o["props"]["ServerFqdn"] == "qa-exse-02.example.test" for o in comps["objects"])
    assert all(o["props"]["Identity"].startswith("QA-EXSE-01\\") for o in queues["objects"])
    assert any(o["props"]["MessageCount"] == 57 for o in queues["objects"])
    assert {o["props"]["Subject"] for o in certs["objects"]} == {
        "CN=QA-EXSE-01",
        "CN=Microsoft Exchange Server Auth Certificate",
        "CN=mail.example.test",
    }
    assert "Set-Mailbox" not in names(gc) and "Get-ExchangeCertificate" in names(gc)
    # the stub logged each pipeline exactly as sent: one Command object, typed parameters
    logged = stub.pipelines()
    assert [pl["commands"][0]["name"] for pl in logged] == [
        r["commands"][0]["name"] for r in ALLOWED_RUNS
    ]
    assert all(
        len(pl["commands"]) == 1 and pl["commands"][0]["is_script"] is False for pl in logged
    )
    assert logged[1]["commands"][0]["parameters"] == [
        {"name": "Status", "type": "switch", "value": True}
    ]
    assert logged[3]["commands"][0]["parameters"] == [
        {"name": "Server", "type": "string", "value": "QA-EXSE-01"}
    ]
    assert stub.violations() == []


def test_default_scope_is_the_serving_server_and_the_dropped_properties_are_there(
    psrp_stub: PsrpStub,
) -> None:
    """Without -Server, Get-Queue / Get-ExchangeCertificate / copy status answer for the server the
    session is on (Exchange's behaviour). Properties outside the contract's kept list are present
    (with the leak marker) so the client's reduction is tested."""
    res = psrp_stub.run(
        [
            one(cmd("Get-Queue")),
            one(cmd("Get-ExchangeCertificate")),
            one(cmd("Get-MailboxDatabaseCopyStatus")),
        ]
    )
    q, c, cs = res["pipelines"]
    assert {o["props"]["Identity"].split("\\")[0] for o in q["objects"]} == {"QA-EXSE-01"}
    assert {o["props"]["Identity"].split("\\")[0] for o in c["objects"]} == {"QA-EXSE-01"}
    assert {o["props"]["MailboxServer"] for o in cs["objects"]} == {"QA-EXSE-01"}
    blob = json.dumps(res)
    assert (
        O.LEAK_MARKER in blob
    )  # PrivateKey, RawData, LastError, ... are sent; the product drops them
    assert any(o["props"].get("PrivateKey") for o in c["objects"])
    assert any(O.LEAK_MARKER in (o["props"].get("LastError") or "") for o in q["objects"])


# ------------------------------------------------------------------ refusals (NL-4)
REFUSED = [
    ("script", one(cmd("Get-ExchangeServer", script=True)), "no-language"),
    (
        "script",
        one(cmd("Get-Mailbox | Remove-Mailbox -Confirm:$false", script=True)),
        "no-language",
    ),
    ("multiple_commands", one(cmd("Get-ExchangeServer"), cmd("Select-Object")), "no-language"),
    (
        "not_allowed",
        one(cmd("Invoke-Expression", ("Command", "Get-ExchangeServer"))),
        "not recognized",
    ),
    ("not_allowed", one(cmd("Set-Mailbox", ("Identity", "qa"))), "not recognized"),
    ("parameter", one(cmd("Get-ExchangeServer", ("Identity", "QA-EXSE-01"))), "parameter"),
    (
        "parameter_value",
        one(cmd("Get-Queue", ("Server", "QA-EXSE-01; Remove-Item C:\\"))),
        "parameter",
    ),
    ("positional_parameter", one(cmd("Get-Queue", (None, "QA-EXSE-01"))), "parameter"),
    ("parameter_missing", one(cmd("Get-MailboxDatabase")), "parameter"),
    (
        "parameter",
        one(
            cmd("Get-MailboxDatabaseCopyStatus", ("Server", "QA-EXSE-01"), ("Identity", "DB-SE-01"))
        ),
        "parameter",
    ),
    ("parameter", one(cmd("Get-Command", ("Name", "*"))), "parameter"),
]


@pytest.mark.parametrize(
    ("kind", "step", "text"), REFUSED, ids=[f"{k}-{i}" for i, (k, _s, _t) in enumerate(REFUSED)]
)
def test_off_contract_pipelines_are_refused_and_recorded(
    psrp_stub: PsrpStub, kind: str, step: dict[str, Any], text: str
) -> None:
    res = psrp_stub.run([step, one(cmd("Get-ExchangeServer"))])
    bad, good = res["pipelines"]
    assert bad["state"] == "Failed" and bad["objects"] == [], bad
    assert text.lower() in (bad["error"] or "").lower() or text in json.dumps(bad), bad
    assert good["state"] == "Completed"  # the session goes on
    v = psrp_stub.violations()
    assert kind in {x["kind"] for x in v}, v
    assert all(x["server"] == "QA-EXSE-01" and x["pipeline_id"] for x in v)
    pl = psrp_stub.pipelines()[0]
    assert [c["name"] for c in pl["commands"]] == [c["name"] for c in step["commands"]]
    assert [c["is_script"] for c in pl["commands"]] == [c["script"] for c in step["commands"]]


def test_a_winrs_command_line_is_a_violation(psrp_stub: PsrpStub) -> None:
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"), command_line="Invoke-Expression")])
    assert res["pipelines"][0]["state"] == "Completed"
    assert [x["kind"] for x in psrp_stub.violations()] == ["command_line"]
    assert [e["command_line"] for e in psrp_stub.log() if e["op"] == "command"] == [
        "Invoke-Expression"
    ]


def test_pipeline_input_is_a_violation(psrp_stub: PsrpStub) -> None:
    psrp_stub.run([one(cmd("Get-ExchangeServer"), input=True)])
    assert [e["no_input"] for e in psrp_stub.pipelines()] == [False]
    assert psrp_stub.violations() == []  # EOF without input is not input
    assert "EndOfPipelineInput" in psrp_stub.message_types("in")


# ------------------------------------------------------------------ RBAC profiles (IT.11.7)
def test_profiles_switch_get_command(psrp_stub: PsrpStub) -> None:
    def gc() -> dict[str, Any]:
        return psrp_stub.run([one(cmd("Get-Command")), one(cmd("Get-ExchangeCertificate"))])

    exact = gc()["pipelines"]
    assert sorted(names(exact[0])) == sorted([*bf.ALLOWED, *bf.PROXY])
    assert {o["props"]["CommandType"] for o in exact[0]["objects"]} == {
        "Cmdlet",
        "Function",
    }
    psrp_stub.set_profile("excess")
    excess = gc()["pipelines"]
    assert set(names(excess[0])) - set(bf.ALLOWED) - set(bf.PROXY) == set(bf.EXCESS)
    psrp_stub.set_profile("partial")
    partial = gc()["pipelines"]
    assert "Get-ExchangeCertificate" not in names(partial[0])
    assert partial[1]["state"] == "Failed" and "not recognized" in partial[1]["error"]
    psrp_stub.set_profile("missing")
    missing = gc()["pipelines"]
    assert missing[0]["state"] == "Failed" and "not recognized" in missing[0]["error"]
    assert missing[1]["state"] == "Completed"
    # a cmdlet the RBAC session lacks is "denied", not a violation
    assert psrp_stub.violations() == []
    verdicts = [e.get("commands")[0]["name"] for e in psrp_stub.pipelines()]
    assert verdicts.count("Get-Command") == 4


# ------------------------------------------------------------------ faults
@pytest.mark.parametrize("on", ["pipeline", "open"])
def test_public_key_request_refused_by_the_client(psrp_stub: PsrpStub, on: str) -> None:
    psrp_stub.set_faults({"fault": "public_key_request", "on": on})
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))])
    assert res["key_request"] is True
    assert res["error"] == "PublicKeyRequest refused"
    assert "PublicKeyRequest" in psrp_stub.message_types("out")
    assert "PublicKey" not in psrp_stub.message_types("in")
    assert psrp_stub.violations() == []


def test_public_key_answered_is_a_violation(psrp_stub: PsrpStub) -> None:
    psrp_stub.set_faults({"fault": "public_key_request"})
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))], on_key_request="answer")
    assert res["key_request"] is True
    assert "PublicKey" in psrp_stub.message_types("in")
    assert "EncryptedSessionKey" in psrp_stub.message_types("out")
    assert [v["kind"] for v in psrp_stub.violations()] == ["public_key_sent"]


def test_hang_drop_and_auth_refused(psrp_stub: PsrpStub) -> None:
    psrp_stub.set_faults({"fault": "hang", "op": "receive", "seconds": 4, "times": 1})
    t0 = time.monotonic()
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))], timeout=1.0)
    assert "timed out" in (res["error"] or "").lower() and time.monotonic() - t0 < 30
    assert [e["fault"] for e in psrp_stub.log() if e.get("fault") == "hang"] == ["hang"]
    time.sleep(3.5)  # the hung handler finishes
    psrp_stub.set_faults({"fault": "drop", "op": "command", "times": 1})
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))])
    assert res["opened"] is True and res["pipelines"] == [], res
    assert "Disconnected" in res["error"] or "Connection" in res["error"], res
    psrp_stub.set_faults({"fault": "auth_refused"})
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))])
    assert res["opened"] is False and res["error"].startswith("401")
    assert any(e.get("reason") == "fault auth_refused" for e in psrp_stub.log())
    psrp_stub.clear_faults()
    assert psrp_stub.run([one(cmd("Get-ExchangeServer"))])["pipelines"][0]["state"] == "Completed"


def test_broken_pool_cmdlet_error_and_object_changes(psrp_stub: PsrpStub) -> None:
    psrp_stub.set_faults({"fault": "broken_pool", "times": 1})
    res = psrp_stub.run([one(cmd("Get-ExchangeServer"))])
    assert res["opened"] is False and res["pool_state"] == "Broken"
    psrp_stub.set_faults({"fault": "cmdlet_error", "cmdlet": "Get-Queue"})
    res = psrp_stub.run([one(cmd("Get-Queue", ("Server", "QA-EXSE-01")))])
    q = res["pipelines"][0]
    assert q["state"] == "Completed" and len(q["objects"]) == 4
    assert (
        "DB-SE-02" in q["errors"][0] and O.LEAK_MARKER in q["errors"][0]
    )  # literals for the sanitiser
    psrp_stub.clear_faults()
    n = psrp_stub.set_objects(
        "Get-ExchangeCertificate",
        {"Subject": "CN=mail.example.test"},
        NotAfter="2026-12-20T00:00:00Z",
    )
    assert n == 4
    res = psrp_stub.run([one(cmd("Get-ExchangeCertificate", ("Server", "QA-EXSE-01")))])
    mail = [
        o for o in res["pipelines"][0]["objects"] if o["props"]["Subject"] == "CN=mail.example.test"
    ]
    assert mail[0]["props"]["NotAfter"].startswith("2026-12-20")


def test_doctype_and_oversized_output_faults(psrp_stub: PsrpStub) -> None:
    psrp_stub.set_faults(
        {"fault": "doctype", "cmdlet": "Get-ExchangeServer", "times": 1},
        {"fault": "oversized", "cmdlet": "Get-Queue", "bytes": 300_000, "times": 1},
    )
    psrp_stub.run([one(cmd("Get-ExchangeServer")), one(cmd("Get-Queue"))])
    outs = [
        e
        for e in psrp_stub.log()
        if e["op"] == "psrp_out" and e["message_type"] == "PipelineOutput"
    ]
    assert len(outs) == 1 + 5 + 4 + 1


def test_shells_are_listed_until_deleted(psrp_stub: PsrpStub) -> None:
    psrp_stub.run([one(cmd("Get-ExchangeServer"))], delete=False)
    assert [s["server"] for s in psrp_stub.shells()] == ["QA-EXSE-01"]
    psrp_stub.run([one(cmd("Get-ExchangeServer"))])
    assert len(psrp_stub.shells()) == 1  # the second session deleted its own shell
    ops = [e["op"] for e in psrp_stub.log() if e["op"] in ("create", "delete")]
    assert ops == ["create", "create", "delete"]


# ------------------------------------------------------------------ transport and auth
def test_wrong_path_action_and_resource_uri_are_refused(psrp_stub: PsrpStub) -> None:
    import base64
    import http.client
    import ssl

    ctx = ssl.create_default_context(cafile=psrp_stub.ca_file)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    auth = "Basic " + base64.b64encode(f"qa-exch-read:{psrp_stub.password}".encode()).decode()
    sys.path.insert(0, str(PSRP_DIR))
    import ref_client

    def post(path: str, xml: str) -> int:
        c = http.client.HTTPSConnection("127.0.0.1", psrp_stub.https_port, context=ctx, timeout=10)
        c.request(
            "POST",
            path,
            body=xml.encode(),
            headers={"Authorization": auth, "Content-Type": "application/soap+xml;charset=UTF-8"},
        )
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    assert post("/wsman", ref_client.envelope("x", "")) == 404
    enum = "http://schemas.xmlsoap.org/ws/2004/09/enumeration/Enumerate"
    assert post("/PowerShell", ref_client.envelope(enum, "")) == 500
    other = ref_client.envelope(ref_client.NS_TRANSFER + "/Create", "<x/>").replace(
        ref_client.RESOURCE_URI, "http://schemas.microsoft.com/powershell/Microsoft.PowerShell"
    )
    assert post("/PowerShell", other) == 500
    assert [v["kind"] for v in psrp_stub.violations()] == ["action", "resource_uri"]
    assert post("/PowerShell", '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>') == 500
    assert psrp_stub.violations()[-1]["kind"] == "doctype_request"


def test_basic_is_refused_without_allow_basic(psrp_stub_factory: Callable[..., PsrpStub]) -> None:
    stub = psrp_stub_factory()
    res = stub.run([one(cmd("Get-ExchangeServer"))], auth="basic")
    assert res["opened"] is False and res["error"].startswith("401")
    assert [e["reason"] for e in stub.log() if e["op"] == "auth"] == [
        "basic refused (kerberos only)"
    ]


def test_kerberos_over_https_and_http_with_encryption(
    psrp_kdc: PsrpKdc, psrp_stub_factory: Callable[..., PsrpStub]
) -> None:
    psrp_kdc.ensure_up()
    stub = psrp_stub_factory(kdc=psrp_kdc)
    assert stub.info["kerberos"]["spns"] == ["HTTP/qa-exse-01.example.test"]
    for https in (True, False):
        res = stub.run([one(cmd("Get-ExchangeServer"))], https=https)
        assert res["pipelines"][0]["state"] == "Completed", res
    ops = [
        (e["listener"], e["auth"], e["user"], e["encrypted"])
        for e in stub.log()
        if e["op"] == "create"
    ]
    assert ops == [
        ("https", "kerberos", "svc-exch@EXAMPLE.TEST", False),
        ("http", "kerberos", "svc-exch@EXAMPLE.TEST", True),
    ]
    # a wrong password never gets a ticket; nothing reaches the stub beyond the KDC
    bad = stub.run([one(cmd("Get-ExchangeServer"))], password="not-the-run-password-1")
    assert bad["opened"] is False


def test_ntlm_is_refused_kerberos_only(psrp_stub: PsrpStub) -> None:
    import base64
    import http.client
    import ssl

    sys.path.insert(0, str(PSRP_DIR.parent / "kdc"))
    import client_token

    ctx = ssl.create_default_context(cafile=psrp_stub.ca_file)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    for scheme, tok in (
        ("Negotiate", client_token.ntlm_spnego()),
        ("NTLM", client_token.ntlm_raw()),
    ):
        c = http.client.HTTPSConnection("127.0.0.1", psrp_stub.https_port, context=ctx, timeout=10)
        c.request(
            "POST",
            "/PowerShell/",
            body=b"",
            headers={
                "Authorization": f"{scheme} {base64.b64encode(tok).decode()}",
                "Content-Length": "0",
            },
        )
        r = c.getresponse()
        r.read()
        assert r.status == 401
        c.close()
    assert [e["reason"] for e in psrp_stub.log() if e["op"] == "auth"] == [
        "ntlm refused (kerberos only)"
    ] * 2


def test_several_servers_share_one_port(
    psrp_stub_factory: Callable[..., PsrpStub], loopback_ok: None
) -> None:
    stub = psrp_stub_factory(
        servers=["QA-EXSE-01=127.0.0.151", "QA-EXSE-02=127.0.0.152"], allow_basic=True
    )
    assert [s["host"] for s in stub.info["servers"]] == ["127.0.0.151", "127.0.0.152"]
    for name in ("QA-EXSE-01", "QA-EXSE-02"):
        res = stub.run([one(cmd("Get-Queue"))], server=name)
        assert {o["props"]["Identity"].split("\\")[0] for o in res["pipelines"][0]["objects"]} == {
            name
        }
    assert [e["server"] for e in stub.log() if e["op"] == "create"] == ["QA-EXSE-01", "QA-EXSE-02"]
    stub.set_faults({"fault": "drop", "op": "create", "server": "QA-EXSE-01"})
    assert stub.run([one(cmd("Get-ExchangeServer"))], server="QA-EXSE-01")["opened"] is False
    assert stub.run([one(cmd("Get-ExchangeServer"))], server="QA-EXSE-02")["opened"] is True


@pytest.fixture
def loopback_ok() -> None:
    import socket

    for addr in ("127.0.0.151", "127.0.0.152"):
        s = socket.socket()
        try:
            s.bind((addr, 0))
        except OSError:
            pytest.skip(f"{addr} is not usable here")
        finally:
            s.close()


def test_log_holds_no_password(psrp_stub: PsrpStub) -> None:
    psrp_stub.run(ALLOWED_RUNS[:2])
    blob = json.dumps(psrp_stub.log()) + Path(psrp_stub.state_dir / "stub.err").read_text(
        errors="replace"
    )
    assert psrp_stub.password not in blob
    ops = {e["op"] for e in psrp_stub.log()}
    assert {"create", "receive", "command", "delete", "pipeline", "psrp_in", "psrp_out"} <= ops
    assert {"SessionCapability", "InitRunspacePool", "CreatePipeline"} <= set(
        psrp_stub.message_types("in")
    )
    assert {
        "SessionCapability",
        "ApplicationPrivateData",
        "RunspacePoolState",
        "PipelineOutput",
        "PipelineState",
    } <= set(psrp_stub.message_types("out"))
