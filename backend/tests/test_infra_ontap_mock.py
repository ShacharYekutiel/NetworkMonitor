"""[infra-S2] S2-Q0 — the ONTAP REST mock itself (tests/sim/ontap; architecture § IT.7.10).

Done criteria of the plan: starts / stops in < 2 s; login with verify + the test CA and with a
pin; each account profile answers its role documents; paging and faults reproducible; no fixture
contains a real name, address or serial. No database.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from tests.conftest_ontap import ONTAP_DIR, ONTAP_PROFILES, OntapMock


def client(m: OntapMock, profile: str = "ro", password: str | None = None) -> httpx.Client:
    return httpx.Client(
        base_url=m.url,
        verify=m.ssl_context(),
        auth=(m.username(profile), m.password if password is None else password),
        trust_env=False,
        follow_redirects=False,
        timeout=20,
    )


def get(m: OntapMock, path: str, profile: str = "ro", **params: Any) -> httpx.Response:
    with client(m, profile) as c:
        return c.get(path, params=params)


def pages(m: OntapMock, path: str, profile: str = "ro", **params: Any) -> list[dict[str, Any]]:
    """Follows `_links.next.href` (asserting each is relative and on the same path)."""
    out = []
    with client(m, profile) as c:
        r = c.get(path, params=params)
        while True:
            assert r.status_code == 200, r.text
            doc = r.json()
            out.append(doc)
            nxt = doc["_links"].get("next")
            if not nxt:
                return out
            href = nxt["href"]
            assert href.startswith(path + "?"), href
            r = c.get(href)


# ------------------------------------------------------------------ lifecycle, TLS, login
def test_starts_and_stops_fast(ontap_mock_factory: Callable[..., OntapMock]) -> None:
    m = ontap_mock_factory()
    assert m.started_s < 2.0, m.started_s
    t0 = time.monotonic()
    m.stop()
    assert time.monotonic() - t0 < 2.0
    assert m.proc.returncode == 0, m.logs()


def test_login_verify_with_test_ca(ontap_mock: OntapMock) -> None:
    r = get(ontap_mock, "/api/cluster", fields="name,version")
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["version"]["full"].startswith("NetApp Release 9.12.1"), doc
    assert doc["name"] == "qa-cluster-01"
    # without the test CA the handshake fails (no request reaches the mock)
    with pytest.raises(httpx.ConnectError):
        httpx.get(ontap_mock.url + "/api/cluster", verify=True, trust_env=False, timeout=5)
    assert [e["path"] for e in ontap_mock.log()] == ["/api/cluster"]


def _pinned_get(m: OntapMock, pin: str, path: str) -> int | None:
    """A minimal pinned client: verify off, compare the leaf certificate's SHA-256 right after
    the handshake, before any HTTP byte; send the request only on a match."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((m.host, m.port), timeout=5) as raw, ctx.wrap_socket(raw) as s:
        der = s.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != pin:
            return None
        auth = base64.b64encode(f"{m.username()}:{m.password}".encode()).decode()
        req = f"GET {path} HTTP/1.1\r\nHost: {m.host}\r\nAuthorization: Basic {auth}\r\n"
        s.sendall((req + "Connection: close\r\n\r\n").encode())
        head = s.recv(64).decode()
        return int(head.split()[1])


def test_login_with_pin_and_wrong_pin_sends_nothing(ontap_mock: OntapMock) -> None:
    assert _pinned_get(ontap_mock, "0" * 64, "/api/cluster") is None
    time.sleep(0.2)
    assert ontap_mock.log() == [], "a pin mismatch must leave the request log empty"
    assert _pinned_get(ontap_mock, ontap_mock.cert_sha256, "/api/cluster") == 200
    assert [(e["path"], e["status"]) for e in ontap_mock.log()] == [("/api/cluster", 200)]


def test_basic_auth_and_log_never_holds_the_password(ontap_mock: OntapMock) -> None:
    with client(ontap_mock, password="wrong") as c:
        r = c.get("/api/cluster")
    assert r.status_code == 401 and r.headers["WWW-Authenticate"].startswith("Basic")
    assert r.json()["error"]["code"] == "6"
    with httpx.Client(
        base_url=ontap_mock.url, verify=ontap_mock.ssl_context(), trust_env=False
    ) as c:
        assert c.get("/api/cluster").status_code == 401  # no credentials at all
    log = ontap_mock.log()
    assert [(e["status"], e["user"]) for e in log] == [(401, None), (401, None)]
    blob = json.dumps(log) + (ontap_mock.state_dir / "server.err").read_text()
    assert ontap_mock.password not in blob and "Authorization" not in blob


def test_get_only_every_other_method_405_and_logged(ontap_mock: OntapMock) -> None:
    with client(ontap_mock) as c:
        codes = [
            c.post("/api/storage/volumes", json={"name": "x"}).status_code,
            c.patch("/api/storage/volumes/abc", json={"state": "offline"}).status_code,
            c.delete("/api/storage/volumes/abc").status_code,
            c.put("/api/cluster", json={}).status_code,
        ]
    assert codes == [405] * 4
    assert [(e["method"], e["status"]) for e in ontap_mock.log()] == [
        ("POST", 405),
        ("PATCH", 405),
        ("DELETE", 405),
        ("PUT", 405),
    ]
    # nothing changed
    assert (
        get(ontap_mock, "/api/storage/volumes", return_records="false").json()["num_records"] == 40
    )


# ------------------------------------------------------------------ fields, filters, releases
def test_fields_reduction_default_keys_and_unknown_field_400(ontap_mock: OntapMock) -> None:
    r = get(ontap_mock, "/api/storage/volumes", fields="space.size,svm.name", max_records=1)
    rec = r.json()["records"][0]
    assert set(rec) == {"uuid", "space", "svm"} and set(rec["space"]) == {"size"}, rec
    r = get(ontap_mock, "/api/storage/volumes", max_records=1)
    assert set(r.json()["records"][0]) == {"uuid", "name"}  # the default: key fields only
    r = get(ontap_mock, "/api/storage/volumes", fields="space.nonsense")
    assert r.status_code == 400
    assert r.json() == {
        "error": {
            "message": 'The value "space.nonsense" is invalid for field "fields"',
            "code": "262197",
            "target": "fields",
        }
    }
    r = get(ontap_mock, "/api/storage/volumes", nonsense="1")
    assert r.status_code == 400 and r.json()["error"]["target"] == "nonsense"
    r = get(
        ontap_mock,
        "/api/snapmirror/relationships",
        list_destinations_only="true",
        fields="destination.path,lag_time",
    )
    assert r.status_code == 200 and len(r.json()["records"]) == 3
    r = get(ontap_mock, "/api/storage/aggregates", fields="name", return_records="false")
    assert r.json()["num_records"] == 4 and "records" not in r.json()


@pytest.mark.parametrize(
    ("release", "path", "fields", "status"),
    [
        ("9.8", "/api/cluster/nodes", "name,ha.takeover_check.takeover_possible", 400),
        # the owner's 9.12.1P5 refuses it (2026-12-07): the mock's 9.12.1 does too
        ("9.12.1", "/api/cluster/nodes", "name,ha.takeover_check.takeover_possible", 400),
        ("9.19.1", "/api/cluster/nodes", "name,ha.takeover_check.takeover_possible", 200),
        ("9.8", "/api/cluster/nodes", "name,ha.enabled,ha.takeover.state", 200),
        ("9.12.1", "/api/cluster/nodes", "name,ha.enabled,ha.takeover.state", 200),
        ("9.8", "/api/storage/aggregates", "name,metric.iops.total", 400),
        ("9.8", "/api/cluster", "metric.latency.total", 400),
        ("9.19.1", "/api/cluster", "metric.latency.total", 200),
        ("9.19.1", "/api/security/accounts", "owner,role,applications,locked", 200),
    ],
)
def test_release_field_sets(
    ontap_mock_factory: Callable[..., OntapMock], release: str, path: str, fields: str, status: int
) -> None:
    m = ontap_mock_factory(release=release)
    r = get(m, path, fields=fields)
    assert r.status_code == status, r.text
    if path == "/api/cluster" and status == 200:
        assert re.match(
            r"NetApp Release (\d+\.\d+(?:\.\d+)?)",
            get(m, path, fields="version.full").json()["version"]["full"],
        )


def test_small_cluster_counts(ontap_mock: OntapMock) -> None:
    paths = [
        "/api/cluster/nodes",
        "/api/storage/aggregates",
        "/api/storage/volumes",
        "/api/storage/luns",
        "/api/storage/disks",
        "/api/svm/svms",
        "/api/snapmirror/relationships",
    ]
    counts = {p: get(ontap_mock, p, return_records="false").json()["num_records"] for p in paths}
    assert list(counts.values()) == [2, 4, 40, 10, 24, 3, 3], counts
    lifs = get(ontap_mock, "/api/network/ip/interfaces", fields="name,svm.name,scope").json()
    assert len(lifs["records"]) == 17  # 8 SVM LIFs + 9 cluster-scoped, which have no svm
    no_svm = [r for r in lifs["records"] if "svm" not in r]
    assert len(no_svm) == 9 and {r["scope"] for r in no_svm} == {"cluster"}
    assert len(get(ontap_mock, "/api/network/ethernet/ports").json()["records"]) == 8


def test_filters_ems_severity_and_time_cursor(ontap_mock: OntapMock) -> None:
    sev = "emergency|alert|error"
    r = get(
        ontap_mock,
        "/api/support/ems/events",
        fields="index,time,message,log_message",
        **{"message.severity": sev},
    )
    recs = r.json()["records"]
    assert len(recs) == 9 and {x["message"]["severity"] for x in recs} == {
        "emergency",
        "alert",
        "error",
    }
    last = max(x["time"] for x in recs)
    r = get(
        ontap_mock,
        "/api/support/ems/events",
        fields="index,time",
        **{"message.severity": sev, "time": f">{last}"},
    )
    assert r.json()["records"] == []
    new = ontap_mock.add_ems(
        {"severity": "error", "name": "qa.disk.failed", "log_message": "QA disk failed"},
        {"severity": "notice"},
    )
    r = get(
        ontap_mock,
        "/api/support/ems/events",
        fields="index,time,message",
        **{"message.severity": sev, "time": f">{last}"},
    )
    assert [x["index"] for x in r.json()["records"]] == [new[0]["index"]]
    # ONTAP 9.12.1P5 refuses a fractional second in a date-time filter (owner finding,
    # 2026-12-07); the mock is as strict, so a fractional cursor can never pass a test again
    frac = "2026-12-07T10:13:44.405435Z"
    for value in (f">{frac}", frac, f"<=2026-12-07T10:13:44,5+02:00|>{last}"):
        r = get(ontap_mock, "/api/support/ems/events", fields="index", time=value)
        assert r.status_code == 400, value
        e = r.json()["error"]
        assert e["target"] == "time" and 'is an invalid value for field "time"' in e["message"]
    r = get(ontap_mock, "/api/support/ems/events", fields="index", time=f">{frac}")
    assert r.json()["error"]["message"].startswith('"&gt;2026-12-07T10:13:44.405435Z" is an')
    # seconds precision, with Z or an offset, is accepted
    for value in (">2026-12-07T10:13:44Z", ">2026-12-07T12:13:44+02:00"):
        r = get(ontap_mock, "/api/support/ems/events", fields="index", time=value)
        assert r.status_code == 200, value
    # other operators and wildcards
    assert (
        len(get(ontap_mock, "/api/storage/volumes", **{"name": "vol_svm2_*"}).json()["records"])
        == 12
    )
    assert (
        len(get(ontap_mock, "/api/storage/volumes", **{"svm.name": "!svm1"}).json()["records"])
        == 19
    )
    assert (
        len(
            get(ontap_mock, "/api/storage/disks", **{"container_type": "spare|broken"}).json()[
                "records"
            ]
        )
        == 3
    )
    r = get(ontap_mock, "/api/storage/volumes", fields="name", order_by="name desc", max_records=1)
    assert r.json()["records"][0]["name"] == "vol_svm_dr_037"


# ------------------------------------------------------------------ paging
def test_paging_next_links_complete_and_reproducible(ontap_mock: OntapMock) -> None:
    runs = []
    for _ in range(2):
        ontap_mock.clear_log()
        docs = pages(ontap_mock, "/api/storage/volumes", fields="name,space.used", max_records=15)
        runs.append([r["uuid"] for d in docs for r in d["records"]])
        assert [d["num_records"] for d in docs] == [15, 15, 10]
        qs = [dict(parse_qsl(e["query"])) for e in ontap_mock.log()]
        assert [q.get("start.uuid") is not None for q in qs] == [False, True, True]
        assert all(q["fields"] == "name,space.used" and q["max_records"] == "15" for q in qs)
    assert runs[0] == runs[1] and len(set(runs[0])) == 40


def test_scale_profile_5000_volumes_in_5_pages(
    ontap_mock_factory: Callable[..., OntapMock],
) -> None:
    m = ontap_mock_factory(scale=True)
    docs = pages(m, "/api/storage/volumes", fields="name,space.size,space.used", max_records=1000)
    assert [d["num_records"] for d in docs] == [1000] * 5
    assert len({r["uuid"] for d in docs for r in d["records"]}) == 5000
    assert len(m.log()) == 5
    assert get(m, "/api/storage/luns", return_records="false").json()["num_records"] == 2000


# ------------------------------------------------------------------ account profiles
def _account(m: OntapMock, profile: str) -> dict[str, Any]:
    r = get(
        m,
        "/api/security/accounts",
        profile,
        name=m.username(profile),
        fields="owner,role,applications,locked",
    )
    assert r.status_code == 200, r.text
    (rec,) = r.json()["records"]
    return rec


def _role(m: OntapMock, profile: str, owner: str, name: str) -> dict[str, Any]:
    r = get(m, f"/api/security/roles/{owner}/{name}", profile, fields="privileges,builtin")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    ("profile", "role", "builtin", "excess_paths"),
    [
        ("ro", "readonly", True, []),
        ("custom_ro", "qa_readonly_custom", False, []),
        ("admin", "admin", True, ["/api"]),
        ("custom_rw", "qa_volumes_rw", False, ["/api/storage/volumes"]),
        ("svm_ro", "vsadmin-readonly", True, []),
    ],
)
def test_profiles_answer_their_role_documents(
    ontap_mock: OntapMock, profile: str, role: str, builtin: bool, excess_paths: list[str]
) -> None:
    acc = _account(ontap_mock, profile)
    assert acc["role"]["name"] == role and acc["locked"] is False, acc
    doc = _role(ontap_mock, profile, acc["owner"]["uuid"], role)
    assert doc["builtin"] is builtin
    assert [
        p["path"] for p in doc["privileges"] if p["access"] not in ("readonly", "none")
    ] == excess_paths


def test_role_per_application_shape_on_9_19_1(ontap_mock_factory: Callable[..., OntapMock]) -> None:
    m = ontap_mock_factory(release="9.19.1")
    acc = _account(m, "custom_rw")
    assert "role" not in acc and {a["role"]["name"] for a in acc["applications"]} == {
        "qa_volumes_rw"
    }, acc


def test_svm_account_sees_its_svm_only(ontap_mock: OntapMock) -> None:
    for p in (
        "/api/cluster/nodes",
        "/api/storage/aggregates",
        "/api/storage/disks",
        "/api/network/ethernet/ports",
    ):
        assert get(ontap_mock, p, "svm_ro").status_code == 403, p
    vols = get(ontap_mock, "/api/storage/volumes", "svm_ro", fields="svm.name").json()["records"]
    assert vols and {v["svm"]["name"] for v in vols} == {"svm1"}
    assert [s["name"] for s in get(ontap_mock, "/api/svm/svms", "svm_ro").json()["records"]] == [
        "svm1"
    ]
    assert get(ontap_mock, "/api/cluster", "svm_ro", fields="version").status_code == 200
    accs = get(ontap_mock, "/api/security/accounts", "svm_ro").json()["records"]
    assert [a["name"] for a in accs] == [ontap_mock.username("svm_ro")]


def test_no_role_read_403_on_security_only(ontap_mock: OntapMock) -> None:
    r = get(
        ontap_mock,
        "/api/security/accounts",
        "no_role_read",
        name=ontap_mock.username("no_role_read"),
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "6"
    assert get(ontap_mock, "/api/security/roles", "no_role_read").status_code == 403
    assert get(ontap_mock, "/api/storage/volumes", "no_role_read").status_code == 200


# ------------------------------------------------------------------ faults
def test_faults_status_redirect_slow_oversized(ontap_mock: OntapMock) -> None:
    m = ontap_mock
    m.set_faults({"fault": "redirect", "path": "/api/cluster", "times": 1})
    r = get(m, "/api/cluster")
    assert r.status_code == 302 and r.headers["Location"] == "https://other-host.test/api/cluster"
    assert get(m, "/api/cluster").status_code == 200  # times: 1
    m.set_faults({"fault": "unauthorized", "path": "/api/storage", "times": 2})
    assert [get(m, "/api/storage/volumes").status_code for _ in range(3)] == [401, 401, 200]
    m.set_faults({"fault": "unavailable", "path": "/api/cluster/nodes"})
    assert (
        get(m, "/api/cluster/nodes").status_code == 503
        and get(m, "/api/cluster").status_code == 200
    )
    m.set_faults({"fault": "slow", "path": "/api/storage/luns", "seconds": 1.2, "times": 1})
    t0 = time.monotonic()
    assert get(m, "/api/storage/luns").status_code == 200
    assert time.monotonic() - t0 >= 1.2
    m.set_faults({"fault": "oversized", "path": "/api/storage/disks", "bytes": 3_000_000})
    r = get(m, "/api/storage/disks")
    assert r.status_code == 200 and len(r.content) > 3_000_000
    m.clear_faults()
    assert len(get(m, "/api/storage/disks").content) < 100_000
    with pytest.raises(urllib_error()):
        m.set_faults({"fault": "nonsense"})


def urllib_error() -> type[Exception]:
    import urllib.error

    return urllib.error.HTTPError


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        (
            "foreign_next",
            lambda href, path: href.startswith("https://other-host.test" + path + "?"),
        ),
        ("next_other_path", lambda href, path: urlsplit(href).path == "/api/storage/luns"),
        ("next_loop", lambda href, path: href == path + "?max_records=10&fields=name"),
    ],
)
def test_faults_next_links(
    ontap_mock: OntapMock, fault: str, check: Callable[[str, str], bool]
) -> None:
    path = "/api/storage/volumes"
    ontap_mock.set_faults({"fault": fault, "path": path, "times": 1})
    r = get(ontap_mock, path, max_records=10, fields="name")
    assert check(r.json()["_links"]["next"]["href"], path), r.json()["_links"]
    r = get(ontap_mock, path, max_records=10, fields="name")  # used up: a normal link again
    assert r.json()["_links"]["next"]["href"].startswith(path + "?")


def test_fault_empty_last_page_return_timeout_quirk(ontap_mock: OntapMock) -> None:
    ontap_mock.set_faults(
        {"fault": "empty_page", "path": "/api/storage/volumes", "after_records": 20}
    )
    docs = pages(ontap_mock, "/api/storage/volumes", max_records=10, return_timeout=15)
    assert [d["num_records"] for d in docs] == [10, 10, 0]
    assert "next" not in docs[-1]["_links"]


def test_record_changes_for_e2e(ontap_mock: OntapMock) -> None:
    m = ontap_mock
    v = get(m, "/api/storage/volumes", name="vol_svm1_001", fields="space").json()["records"][0]
    m.update_record("/api/storage/volumes", v["uuid"], space__used=v["space"]["size"] - 1)
    r = get(m, f"/api/storage/volumes/{v['uuid']}", fields="space.used")
    assert r.json()["space"]["used"] == v["space"]["size"] - 1
    m.delete_record("/api/storage/volumes", v["uuid"])
    assert get(m, f"/api/storage/volumes/{v['uuid']}").status_code == 404
    assert get(m, "/api/storage/volumes", return_records="false").json()["num_records"] == 39


# ------------------------------------------------------------------ fixture hygiene
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]


def test_fixtures_are_current_and_synthetic() -> None:
    r = subprocess.run(
        [sys.executable, str(ONTAP_DIR / "build_fixtures.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    for f in sorted((ONTAP_DIR / "fixtures").rglob("*.json")):
        text = f.read_text(encoding="utf-8")
        for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            assert any(addr in n for n in DOC_NETS), (
                f"{f.name}: {ip} is not a documentation address"
            )
        for serial in re.findall(r'"serial_number": "([^"]*)"', text):
            assert serial.startswith("QA"), f"{f.name}: serial {serial}"
        assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", text), f"{f.name}: an e-mail address"
        assert ONTAP_PROFILES["ro"] in text or "accounts" not in f.name
        assert not re.search(r'"password"\s*:', text), f"{f.name}: a password field"
