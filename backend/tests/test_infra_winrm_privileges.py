"""[infra-S3] S3-04 the WinRM privilege check and the `winrm` connection test (architecture §
IT.8.6 / IT.8.7; api.md § [infra-S3] Endpoints), against the WS-Man simulator's profiles:

- `nonadmin` → read_only; `local_admin` → excess (member of Administrators) + note
  `uac_filtered`; `domain_admin` → excess (registry write, both keys); `no_wmi_acl` → unknown
  (method none); the digest is stable across checks; only CheckAccess / Win32_Group /
  Win32_GroupUser / Win32_OperatingSystem are asked (read-only);
- the pure report rules (digest, notes, account kind, member matching);
- the connection test: 200 steps / about / privileges (blocking with the protection ON), 502
  reasons at their steps (ntlm_disabled, http_not_allowed, basic_needs_https,
  ip_address_kerberos, kdc_required_with_sso, auth_failed, access_denied, wmi_access_denied,
  unreachable) with en / he texts; never a secret in any text;
- through the API: 200 / 502 `winrm_error`, nothing stored, the 1.8.1 stored-secret rule."""

# ruff: noqa: E501  (tables read best one case per line)
from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import texts
from netmon.infra.collector.interface import DeviceRef
from netmon.infra.winrm import auth, conntest, privileges, session
from tests.conftest import requires_db

OPEN = auth.Policy(https_only=False, ntlm_allowed=True)
WRONG = "Wr0ng-" + secrets.token_hex(6)


def _basic(sim: Any, profile: str = "nonadmin", **kw: Any) -> dict[str, Any]:
    return {"auth": "basic", "username": sim.username(profile), "password": sim.password,
            "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem, **kw}  # fmt: skip


async def _check(sim: Any, profile: str) -> dict[str, Any]:
    s = session.WinrmSession()
    await s.open(DeviceRef(1, "srv", sim.host), _basic(sim, profile))
    try:
        return await privileges.check(s)
    finally:
        await s.close()


# ------------------------------------------------------------------ the check, per profile
@pytest.mark.parametrize(
    ("profile", "state", "method", "excess", "notes"),
    [
        ("nonadmin", "read_only", "check_access", [], []),
        ("local_admin", "excess", "check_access", ["member of Administrators"], ["uac_filtered"]),
        ("domain_admin", "excess", "check_access",
         ["registry write: HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run",
          "registry write: HKLM\\SYSTEM\\CurrentControlSet\\Services"], []),
        ("no_wmi_acl", "unknown", "none", [], []),
        # owner (Server 2025): the SCM refuses the service list → a warning note, still read-only
        ("no_scm", "read_only", "check_access", [], ["services_denied"]),
        # third-party services listed without StartMode (their own descriptors)
        ("no_svc_config", "read_only", "check_access", [],
         ["services_start_mode_unknown: qa-app-svc", "services_start_mode_unknown: qa-batch-svc"]),
    ],
)  # fmt: skip
async def test_profiles(
    winrm_sim: Any, profile: str, state: str, method: str, excess: list[str], notes: list[str]
) -> None:
    winrm_sim.clear_log()
    rep = await _check(winrm_sim, profile)
    assert (rep["state"], rep["method"], [e["privilege"] for e in rep["excess"]], rep["notes"]) == (
        state,
        method,
        excess,
        notes,
    )
    assert rep["account"] == {"kind": "local"}
    if state == "excess":
        assert rep["digest"] == privileges.digest(excess)
        again = await _check(winrm_sim, profile)
        assert again["digest"] == rep["digest"]  # stable
    else:
        assert rep["digest"] is None
    if profile != "no_wmi_acl":
        assert rep["about"] == {
            "caption": "Microsoft Windows Server 2022 Standard",
            "version": "10.0.20348",
            "product_type": 3,
        }
    log = winrm_sim.log()
    assert {e.get("wmi_method") for e in log if e.get("op") == "invoke"} <= {"CheckAccess"}
    classes = {e.get("class") for e in log if e.get("op") == "enumerate" and e.get("class")}
    # [infra-S4] S4-02: MSCluster_Cluster too (not a cluster node here: no note, no entry)
    assert classes <= {
        "Win32_OperatingSystem",
        "Win32_Group",
        "Win32_GroupUser",
        "MSCluster_Cluster",
        "Win32_Service",  # the service-list probe (Name, StartMode)
    }, classes
    assert winrm_sim.password not in json.dumps(rep)


async def test_a_closed_session_is_unknown() -> None:
    rep = await privileges.check(session.WinrmSession())
    assert (rep["state"], rep["method"], rep["detail"]) == (
        "unknown",
        "none",
        "the WinRM session is not open",
    )


# ------------------------------------------------------------------ pure rules
@pytest.mark.parametrize(
    ("secret", "want"),
    [
        ({"auth": "kerberos", "username": "svc"}, (None, "svc", "domain")),
        ({"auth": "basic", "username": "svc"}, (None, "svc", "local")),
        ({"auth": "ntlm", "username": "CORP\\svc"}, ("CORP", "svc", "domain")),
        ({"auth": "ntlm", "username": ".\\svc"}, (".", "svc", "local")),
        ({"auth": "kerberos", "username": "svc@CORP.EXAMPLE"}, (None, "svc", "domain")),
        ({"auth": "service_identity"}, (None, "", "service")),
    ],
)
def test_account_of(secret: dict[str, Any], want: tuple[Any, ...]) -> None:
    assert privileges.account_of(secret) == want


def test_report_rules_and_member_matching() -> None:
    rep = privileges.report(
        {k: False for k in privileges.KEYS}, ["Administrators", "Backup Operators"]
    )
    assert [e["privilege"] for e in rep["excess"]] == [
        "member of Administrators",
        "member of Backup Operators",
    ]
    assert rep["notes"] == ["uac_filtered"] and rep["excess"][0] == {
        "privilege": "member of Administrators",
        "entities": [],
        "more": 0,
    }
    assert (
        privileges.report(None, ["Administrators"])["notes"] == []
    )  # CheckAccess unreadable: no note
    assert privileges.report({k: False for k in privileges.KEYS}, None)["state"] == "read_only"
    assert privileges.report(None, None)["state"] == "unknown"
    # the digest ignores order
    a = privileges.report({privileges.KEYS[0]: True, privileges.KEYS[1]: True}, ["Administrators"])
    b = privileges.report({privileges.KEYS[1]: True, privileges.KEYS[0]: True}, ["Administrators"])
    assert a["digest"] == b["digest"] and a["notes"] == []
    rows = [{"PartComponent": '\\\\H\\root\\cimv2:Win32_UserAccount.Domain="CORP",Name="svc"'},
            {"PartComponent": '\\\\H\\root\\cimv2:Win32_Group.Domain="CORP",Name="Domain Admins"'}]  # fmt: skip
    m = privileges.members(rows)
    assert m == [("CORP", "svc"), ("CORP", "Domain Admins")]
    assert privileges.is_account(m[0], None, "SVC", "H") and privileges.is_account(
        m[0], "corp", "svc", "H"
    )
    assert not privileges.is_account(m[0], "OTHER", "svc", "H") and not privileges.is_account(
        m[0], ".", "svc", "H"
    )
    assert (
        privileges.group_path("H", "H", 'A"b')
        == '\\\\H\\root\\cimv2:Win32_Group.Domain="H",Name="A\\"b"'
    )


# ------------------------------------------------------------------ the connection test
async def test_conntest_200(winrm_sim: Any) -> None:
    ok, body = await conntest.run(winrm_sim.host, _basic(winrm_sim), auth.Policy())
    assert ok, body
    assert [(s["step"], s["ok"]) for s in body["steps"]] == [(s, True) for s in conntest.STEPS]
    # api.md / IT.8.7: `about` = {caption, version, product_type} (the bind preview's names; owner
    # finding on Server 2025: the WMI names left the UI's product type undefined)
    assert body["about"] == {
        "caption": "Microsoft Windows Server 2022 Standard",
        "version": "10.0.20348",
        "product_type": 3,
    }
    assert body["privileges"]["state"] == "read_only" and body["privileges"]["blocking"] is False
    assert (
        body["certificate_sha256"] and body["kind"] == "winrm" and "about" not in body["privileges"]
    )
    ok, body = await conntest.run(winrm_sim.host, _basic(winrm_sim, "domain_admin"), auth.Policy())
    assert ok and body["privileges"]["state"] == "excess" and body["privileges"]["blocking"] is True
    ok, body = await conntest.run(
        winrm_sim.host, _basic(winrm_sim, "domain_admin"), auth.Policy(), protection_on=False
    )
    assert ok and body["privileges"]["blocking"] is False
    # NTLM over HTTP (allowed): the tls step is not used
    http = {"auth": "ntlm", "username": winrm_sim.username(), "password": winrm_sim.password,
            "transport": "http", "port": urlsplit(winrm_sim.http_url).port}  # fmt: skip
    ok, body = await conntest.run(winrm_sim.host, http, OPEN)
    assert ok, body
    assert body["certificate_sha256"] is None and body["steps"][2]["detail"].startswith("not used")


@pytest.mark.parametrize(
    ("case", "step", "reason"),
    [
        ("ntlm_off", "auth", "ntlm_disabled"),
        ("http_off", "connect", "http_not_allowed"),
        ("basic_http", "connect", "basic_needs_https"),
        ("kerberos_ip", "resolve", "ip_address_kerberos"),
        ("kdc_sso", "auth", "kdc_required_with_sso"),
        ("wrong_password", "auth", "auth_failed"),
        ("no_rmu", "auth", "access_denied"),
        ("no_wmi_acl", "query", "wmi_access_denied"),
        ("closed_port", "connect", "unreachable"),
    ],
)
async def test_conntest_reasons(winrm_sim: Any, case: str, step: str, reason: str) -> None:
    host, policy, kdc_sso = winrm_sim.host, auth.Policy(), False
    s = _basic(winrm_sim)
    if case == "ntlm_off":
        s = {**s, "auth": "ntlm"}
    elif case == "http_off":
        s = {**s, "auth": "ntlm", "transport": "http", "port": urlsplit(winrm_sim.http_url).port}
    elif case == "basic_http":
        s, policy = {**s, "transport": "http", "port": urlsplit(winrm_sim.http_url).port}, OPEN
    elif case == "kerberos_ip":
        s, host = {"auth": "kerberos", "username": "svc-read", "password": WRONG}, "127.0.0.1"
    elif case == "kdc_sso":
        s, host, kdc_sso = (
            {"auth": "kerberos", "username": "svc-read", "password": WRONG},
            "winrm.example.test",
            True,
        )
    elif case == "wrong_password":
        s = {**s, "password": WRONG}
    elif case in ("no_rmu", "no_wmi_acl"):
        s = _basic(winrm_sim, case)
    elif case == "closed_port":
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        s = {**s, "port": free}
    ok, body = await conntest.run(host, s, policy, kdc_required_with_sso=kdc_sso)
    assert not ok
    assert (body["step"], body["reason"]) == (step, reason), body
    assert body["message_l10n"] == texts.WINRM_REASONS[reason]
    steps = [x["step"] for x in body["steps"]]
    assert steps == list(conntest.STEPS), steps
    assert next(x for x in body["steps"] if x["step"] == step)["ok"] is False
    dumped = json.dumps(body)
    assert winrm_sim.password not in dumped and WRONG not in dumped


def test_every_reason_has_both_texts() -> None:
    want = {"ip_address_kerberos", "kdc_unreachable", "clock_skew", "kdc_required_with_sso", "spn_unknown", "realm_unknown",
            "ntlm_disabled", "http_not_allowed", "basic_needs_https", "auth_failed", "access_denied", "wmi_access_denied",
            "envelope_too_large", "tls", "unreachable", "timeout"}  # fmt: skip
    assert set(texts.WINRM_REASONS) == want
    assert all(t["en"] and t["he"] for t in texts.WINRM_REASONS.values())
    assert texts.winrm_reason(None) is None and texts.winrm_reason("nope") is None


# ------------------------------------------------------------------ through the API
@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _counts(rt: Any) -> tuple[int, ...]:
    out = []
    async with rt.sessionmaker() as s:
        for t in ("connection_profiles", "infra_winrm_hosts", "devices"):
            out.append((await s.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one())  # noqa: S608
    return tuple(out)


@requires_db
async def test_api_test_200_502_nothing_stored(
    rt: Any, servers: httpx.AsyncClient, winrm_sim: Any
) -> None:
    from tests.conftest import make_device

    creds = {k: v for k, v in _basic(winrm_sim, "domain_admin").items()}
    before = await _counts(rt)
    r = await servers.post(
        "/api/connection-profiles/test",
        json={"kind": "winrm", "host": winrm_sim.host, "credentials": creds},
    )
    assert r.status_code == 200, r.text
    b = r.json()
    assert (
        b["kind"] == "winrm"
        and b["privileges"]["state"] == "excess"
        and b["privileges"]["blocking"] is True
    )
    assert [e["privilege"] for e in b["privileges"]["excess"]][0].startswith("registry write")
    assert b["privileges"]["message_l10n"]["en"] and b["about"]["product_type"] == 3
    assert set(b["about"]) == {"caption", "version", "product_type"}  # api.md names, not WMI ones
    assert await _counts(rt) == before  # nothing stored
    r = await servers.post(
        "/api/connection-profiles/test",
        json={"kind": "winrm", "host": winrm_sim.host, "credentials": {**creds, "password": WRONG}},
    )
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert (
        err["code"] == "winrm_error"
        and err["details"][0]["reason"] == "auth_failed"
        and err["details"][0]["step"] == "auth"
    )
    assert set(err["details"][0]) == {
        "step",
        "steps",
        "certificate_sha256",
        "reason",
        "message_l10n",
        "kerberos",  # [infra-owner §8] additive: null for Basic
    }
    assert err["details"][0]["kerberos"] is None
    assert WRONG not in r.text and winrm_sim.password not in r.text
    # the 1.8.1 stored-secret rule: a saved profile's password goes only to a device using it
    r = await servers.post(
        "/api/connection-profiles",
        json={"kind": "winrm", "name": "win ro", "credentials": _basic(winrm_sim)},
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    url = f"/api/connection-profiles/{pid}/test"
    winrm_sim.clear_log()
    r = await servers.post(url, json={"host": winrm_sim.host})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    d = await make_device(servers, name="win-uses", host=winrm_sim.host)
    r = await servers.put(
        f"/api/devices/{d['id']}/node-credentials/winrm", json={"profile_id": pid}
    )
    assert r.status_code == 200, r.text
    other = await make_device(servers, name="win-other", host=winrm_sim.host)
    r = await servers.post(url, json={"device_id": other["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    assert winrm_sim.log() == []  # nothing reached the server
    r = await servers.post(url, json={"device_id": d["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["privileges"]["state"] == "read_only"
    r = await servers.post(
        url, json={"host": winrm_sim.host, "credentials": {"password": winrm_sim.password}}
    )
    assert r.status_code == 200, r.text


async def test_collection_refuses_kerberos_without_kdc_under_sso(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon import kerberos_conf
    from netmon.infra.collector.interface import CollectFailure

    monkeypatch.setattr(kerberos_conf, "sso_active", lambda: True)
    s = session.WinrmSession()
    with pytest.raises(CollectFailure) as e:
        await s.open(
            DeviceRef(1, "srv", "winrm.example.test"),
            {"auth": "kerberos", "username": "svc", "password": WRONG},
        )
    assert (e.value.step, e.value.error_class) == ("auth", "protocol")
    assert "kdc_required_with_sso" in str(e.value) and WRONG not in str(e.value)
    # a KDC named in the credential: not refused for this reason
    assert not kerberos_conf.kdc_required_with_sso(
        {"auth": "kerberos", "kdc": ["kdc1.example.test"]}
    )


# ------------------------------------------------------------------ unsaved values over a stored secret
@requires_db
async def test_unsaved_values_never_weaken_the_stored_secret(
    rt: Any, servers: httpx.AsyncClient, winrm_sim: Any
) -> None:
    """Network lead's condition on the device test: unsaved values merged over the device's
    stored credential that change where or how its secret travels → 422 secret_required, and
    nothing reaches the server; equal values (or the secret typed) → the test runs."""
    from tests.conftest import make_device

    r = await servers.put(
        "/api/settings", json={"infra_ntlm_allowed": True, "infra_encrypted_transport_only": False}
    )
    assert r.status_code == 200, r.text
    stored = {"auth": "ntlm", "username": winrm_sim.username(), "password": winrm_sim.password,
              "port": urlsplit(winrm_sim.https_url).port, "ca_pem": winrm_sim.ca_pem}  # fmt: skip
    r = await servers.post(
        "/api/connection-profiles",
        json={"kind": "winrm", "name": "win ntlm", "credentials": stored},
    )
    assert r.status_code == 201, r.text
    d = await make_device(servers, name="win-merge", host=winrm_sim.host)
    r = await servers.put(
        f"/api/devices/{d['id']}/node-credentials/winrm", json={"profile_id": r.json()["id"]}
    )
    assert r.status_code == 200, r.text
    url = "/api/connection-profiles/test"
    weakening = {
        "https_to_http": {"transport": "http", "port": urlsplit(winrm_sim.http_url).port},
        "tls_check_off": {"verify_tls": False, "pinned_sha256": "ab" * 32},
        "other_ca": {"ca_pem": None},
        "other_pin": {"pinned_sha256": "cd" * 32},
        "auth_to_basic": {"auth": "basic"},
        "auth_to_kerberos": {"auth": "kerberos"},
        "other_port": {"port": 5999},
        "other_realm": {"realm": "OTHER.EXAMPLE"},
        "other_kdc": {"kdc": ["kdc.other.example"]},
        "other_spn_host": {"spn_host": "other.example"},
        "other_username": {"username": "svc@OTHER.EXAMPLE"},
    }
    winrm_sim.clear_log()
    for case, change in weakening.items():
        r = await servers.post(
            url, json={"kind": "winrm", "device_id": d["id"], "credentials": change}
        )
        assert r.status_code == 422, (case, r.text)
        err = r.json()["error"]
        assert err["code"] == "secret_required", (case, err)
        assert err["details"] == [
            {"loc": ["body", "credentials", "password"], "msg": "required for these values"}
        ], case
        assert winrm_sim.password not in r.text
    assert winrm_sim.log() == []  # nothing was sent for any of them
    # allowed: unsaved values equal to the stored ones → the stored secret is used
    same = {"auth": "ntlm", "username": winrm_sim.username(), "transport": "https"}
    r = await servers.post(url, json={"kind": "winrm", "device_id": d["id"], "credentials": same})
    assert r.status_code == 200, r.text
    # the secret typed: any values (here HTTPS → HTTP with message encryption)
    typed = {**weakening["https_to_http"], "password": winrm_sim.password}
    r = await servers.post(
        url, json={"kind": "winrm", "device_id": d["id"], "credentials": {**stored, **typed}}
    )
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------ owner: Server 2025 `about`
@pytest.mark.parametrize(
    ("row", "want"),
    [
        # Windows Server 2025 Standard (owner's real test): build 26100, ProductType 3
        (
            {
                "Caption": "Microsoft Windows Server 2025 Standard",
                "Version": "10.0.26100",
                "ProductType": "3",
            },
            {
                "caption": "Microsoft Windows Server 2025 Standard",
                "version": "10.0.26100",
                "product_type": 3,
            },
        ),
        (
            {
                "Caption": "Microsoft Windows Server 2025 Datacenter",
                "Version": "10.0.26100",
                "ProductType": 2,
            },
            {
                "caption": "Microsoft Windows Server 2025 Datacenter",
                "version": "10.0.26100",
                "product_type": 2,
            },
        ),
        # missing / unknown ProductType → null, never a guess
        (
            {"Caption": "Microsoft Windows Server 2025 Standard", "Version": "10.0.26100"},
            {
                "caption": "Microsoft Windows Server 2025 Standard",
                "version": "10.0.26100",
                "product_type": None,
            },
        ),
        (
            {"Caption": "x", "Version": "10.0.1", "ProductType": "7"},
            {"caption": "x", "version": "10.0.1", "product_type": None},
        ),
        ({"ProductType": "abc"}, {"caption": None, "version": None, "product_type": None}),
        ({}, {"caption": None, "version": None, "product_type": None}),
    ],
)
def test_conntest_about_of_row_api_names(row: dict[str, Any], want: dict[str, Any]) -> None:
    from netmon.infra.winrm.conntest import about_of_row

    assert about_of_row(row) == want
