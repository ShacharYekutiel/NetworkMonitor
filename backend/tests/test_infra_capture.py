"""[infra-S2] S2-Q4 — `netmon infra-capture`: sanitised capture of a binding's REST answers as
ONTAP-mock fixtures (netmon/infra/harness/capture.py).

Done criteria of the plan: a capture of the mock round-trips through the mock unchanged except
the placeholders; no original name / address / serial / password string in the output
(asserted); a binding whose feature is OFF is refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.harness import capture as cap
from tests.conftest import requires_db
from tests.conftest_ontap import ONTAP_DIR, OntapMock

FIX = ONTAP_DIR / "fixtures" / "9.12.1"


def _fixture(name: str) -> Any:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ sanitising (pure)
SAMPLE: dict[str, Any] = {
    "/api/cluster": {
        "name": "acme-prod-cl1",
        "uuid": "3f1c2a7e-1111-4a2b-9c3d-0123456789ab",
        "contact": "storage-team@acme.example",
        "location": "Building 7, rack 12",
        "management_interfaces": [{"name": "cluster_mgmt", "ip": {"address": "10.20.30.40"}}],
        "version": {"full": "NetApp Release 9.12.1P3: Mon Jan 01 00:00:00 UTC 2024"},
    },
    "/api/storage/volumes": {
        "records": [
            {
                "uuid": "aaaaaaaa-0000-4000-8000-000000000001",
                "name": "payroll_db",
                "svm": {"name": "svm_finance", "uuid": "bbbbbbbb-0000-4000-8000-000000000002"},
                "state": "online",
                "space": {"size": 1000, "used": 400},
                "aggregates": [{"name": "aggr_ssd_01"}],
                "nas": {"path": "/payroll_db"},
            }
        ]
    },
    "/api/storage/luns": {
        "records": [
            {
                "uuid": "cccccccc-0000-4000-8000-000000000003",
                "name": "/vol/payroll_db/lun0",
                "svm": {"name": "svm_finance"},
                "serial_number": "wDDz9]Q3abcd",
                "location": {"volume": {"name": "payroll_db"}},
            }
        ]
    },
    "/api/network/ethernet/ports": {
        "records": [
            {
                "uuid": "dddddddd-0000-4000-8000-000000000004",
                "name": "e0a",
                "mac_address": "00:a0:98:12:34:56",
                "node": {"name": "acme-prod-cl1-01"},
            }
        ]
    },  # fmt: skip
    "/api/snapmirror/relationships": {
        "records": [
            {
                "uuid": "eeeeeeee-0000-4000-8000-000000000005",
                "source": {"path": "svm_finance:payroll_db", "svm": {"name": "svm_finance"}},
                "destination": {"path": "svm_dr:payroll_db_dst", "svm": {"name": "svm_dr"}},
                "lag_time": "PT1H",
            }
        ]
    },
    "/api/support/ems/events": {
        "records": [
            {
                "index": 7,
                "node": {"name": "acme-prod-cl1-01"},
                "message": {"name": "wafl.vol.full", "severity": "error"},
                "log_message": "Volume payroll_db@vserver:svm_finance is full; LIF at 10.20.30.41 "
                "and fe80::1ff:fe23:4567:890a; contact admin@acme.example; SMB server "
                "FILESRV07 (filesrv07.corp.acme-intra.example) is not responding",
            }
        ]
    },
}


def test_sanitize_replaces_names_addresses_serials_uuids_everywhere() -> None:
    clean, s = cap.sanitize(SAMPLE)
    text = json.dumps(clean)
    for original in (
        "acme",
        "FILESRV07",
        "filesrv07",
        "corp.",
        "payroll_db",
        "svm_finance",
        "svm_dr",
        "aggr_ssd_01",
        "10.20.30.40",
        "10.20.30.41",
        "fe80::1ff:fe23:4567:890a",
        "00:a0:98:12:34:56",
        "wDDz9]Q3abcd",
        "Building 7",
        "3f1c2a7e-1111-4a2b-9c3d-0123456789ab",
    ):
        assert original not in text, original
    assert all(o not in text for o in s.originals())
    vol = clean["/api/storage/volumes"]["records"][0]
    # stable: one original → one placeholder, inside paths and messages too
    assert (
        vol["name"] == "vol-1" and vol["svm"]["name"] == "svm-1" and vol["nas"]["path"] == "/vol-1"
    )
    sm = clean["/api/snapmirror/relationships"]["records"][0]
    assert sm["source"]["path"] == "svm-1:vol-1"
    assert sm["destination"]["path"].startswith(s.names["svm_dr"] + ":")
    lun = clean["/api/storage/luns"]["records"][0]
    assert lun["serial_number"] == "SERIAL-0001" and lun["location"]["volume"]["name"] == "vol-1"
    # free text is safe by default: only its length class is left
    ems = clean["/api/support/ems/events"]["records"][0]["log_message"]
    assert ems == "[text: 128+ chars]", ems
    assert clean["/api/cluster"]["contact"] == "[text: 1-31 chars]"
    assert clean["/api/cluster"]["location"] == "[text: 1-31 chars]"
    assert clean["/api/cluster"]["management_interfaces"][0]["ip"]["address"].startswith("192.0.2.")
    # what is not identifying stays as it is
    assert vol["state"] == "online" and vol["space"] == {"size": 1000, "used": 400}
    assert clean["/api/network/ethernet/ports"]["records"][0]["name"] == "e0a"
    assert clean["/api/support/ems/events"]["records"][0]["message"]["name"] == "wafl.vol.full"
    assert clean["/api/cluster"]["version"] == SAMPLE["/api/cluster"]["version"]
    assert (
        clean["/api/storage/volumes"]["records"][0]["uuid"]
        == "00000000-0000-4000-8000-000000000002"
    )
    # idempotent on its own output (the mock round trip relies on it)
    again, _ = cap.sanitize(clean)
    assert again == clean


def test_keep_free_text_opt_in_still_masks_names_hosts_and_addresses() -> None:
    clean, _ = cap.sanitize(SAMPLE, keep_text=True)
    ems = clean["/api/support/ems/events"]["records"][0]["log_message"]
    assert "vol-1@vserver:svm-1" in ems and "user@example.invalid" in ems and "2001:db8::" in ems
    # an FQDN inside a log message → a host placeholder
    assert "filesrv07.corp.acme-intra.example" not in ems and "(host-1.example.invalid)" in ems
    assert "10.20.30.41" not in ems and "acme" not in ems
    # a bare host name the capture knows nothing about stays in kept text: hence the opt-in only,
    # with a warning (the default above drops it)
    assert "FILESRV07" in ems
    assert "Building 7" in clean["/api/cluster"]["location"]
    doc = cap.document(
        SAMPLE, [], release="9.12.1", template={"id": "t"}, today="d", keep_text=True
    )
    assert doc["free_text"] == "kept" and "FREE TEXT KEPT" in doc["_comment"]
    assert cap.document(SAMPLE, [], release=None, template={}, today="d")["free_text"] == "redacted"


def test_fqdn_and_host_keys_anywhere() -> None:
    eps = {
        "/api/name-services/dns": {
            "records": [
                {"uuid": "11111111-0000-4000-8000-000000000009", "domains": ["corp.acme.example"],
                 "servers": ["10.1.1.1", "ns1.acme.example"]},
            ]
        },
        "/api/cluster": {"name": "cl1x", "uuid": "22222222-0000-4000-8000-00000000000a",
                         "ntp_server": "time.acme.example", "path": "/mnt/acme.example.net/x"},
    }  # fmt: skip
    clean, _ = cap.sanitize(eps)
    text = json.dumps(clean)
    assert "acme" not in text and "10.1.1.1" not in text
    rec = clean["/api/name-services/dns"]["records"][0]
    assert rec["domains"] == ["host-1.example.invalid"]
    assert rec["servers"][0].startswith("192.0.2.") and rec["servers"][1].endswith(
        ".example.invalid"
    )
    assert clean["/api/cluster"]["path"].startswith("/mnt/host-")


def test_refusal_rules() -> None:
    snap = {"template": {"id": "netapp_ontap", "requires": {"feature": "infra_storage"}}}
    snap["queries"] = [{"id": "about", "kind": "rest_get"}]
    assert cap.refusal(snap, {"infra_storage": False}) == "the feature infra_storage is turned off"
    assert cap.refusal(snap, {"infra_storage": True}) is None
    snap2 = {"template": {"id": "x", "requires": {"feature": "infra_storage"}}}
    snap2["queries"] = [{"id": "q", "variants": [{"kind": "http_get"}]}]
    assert "no rest_get query" in str(cap.refusal(snap2, {"infra_storage": True}))
    assert "declares no feature" in str(cap.refusal({"template": {"id": "y"}}, {}))


def test_cli_registers_infra_capture(capsys: pytest.CaptureFixture[str]) -> None:
    from netmon import cli

    with pytest.raises(SystemExit) as e:
        cli.main(["infra-capture", "--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "--binding" in out and "--out" in out


# ------------------------------------------------------------------ against the mock
NODE = ["name", "uuid"]
QUERIES: list[tuple[str, str, list[str], bool, dict[str, Any]]] = [
    ("about", "/api/cluster", ["name", "uuid", "version.full"], False, {}),
    (
        "nodes",
        "/api/cluster/nodes",
        [*NODE, "state", "serial_number", "ha.partners.name"],
        True,
        {},
    ),
    (
        "takeover_check",
        "/api/cluster/nodes",
        [*NODE, "ha.takeover_check.takeover_possible"],
        True,
        {},
    ),
    (
        "volumes",
        "/api/storage/volumes",
        [*NODE, "svm.name", "state", "space.size", "space.used"],
        True,
        {},
    ),
    ("luns", "/api/storage/luns", [*NODE, "svm.name", "serial_number", "status.mapped"], True, {}),
    ("lifs", "/api/network/ip/interfaces", [*NODE, "svm.name", "state", "ip.address"], True, {}),
    (
        "snapmirror",
        "/api/snapmirror/relationships",
        ["uuid", "source.path", "destination.path", "lag_time"],
        True,
        {"list_destinations_only": True},
    ),
    (
        "ems",
        "/api/support/ems/events",
        ["index", "time", "node.name", "message.severity", "log_message"],
        True,
        {"message.severity": ["emergency", "alert", "error"]},
    ),
]


def _resolved() -> list[Any]:
    from netmon.infra.collector.interface import ResolvedQuery

    out = []
    for qid, path, select, paged, query in QUERIES:
        fields: dict[str, Any] = {
            "path": path,
            "select": select,
            "rows": "/records" if paged else None,
            "extract": [{"field": "name", "json_pointer": "/name"}],
            "login": "basic",
            "query": query,
        }
        if paged:
            fields["paging"] = {
                "style": "next_link",
                "link": "/_links/next/href",
                "page_size_param": "max_records",
            }
            fields["server_timeout_param"] = "return_timeout"
        out.append(
            ResolvedQuery(binding_id=1, query_id=qid, kind="rest_get", fields=fields, timeout_s=30)
        )
    return out


async def _capture(m: OntapMock) -> dict[str, Any]:
    from netmon.infra import kinds
    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.interface import CredentialHandle, DeviceRef, ExecCtx

    if kinds.get("rest_get") is None:
        pytest.skip("kind rest_get (S2-01) is not in this build")
    secret = {"auth": "basic", "username": m.username(), "password": m.password, "port": m.port,
              "verify_tls": True, "ca_pem": m.ca_pem}  # fmt: skip

    async def open_credential(_: Any) -> dict[str, Any]:
        return secret

    runner = cap.recording_runner(pv.Runner)(
        DeviceRef(id=1, name="qa-cluster", host=m.host, infra_kind="service"),
        ExecCtx(),
        credentials={"storage_api": CredentialHandle("storage_api", "node:1")},
        open_credential=open_credential,
    )
    results = await cap.run_queries(_resolved(), runner)
    assert [r["status"] for r in results] == ["ok"] * len(QUERIES), results
    endpoints = cap.endpoints_of(runner.recorder.pages)
    tpl = {"id": "netapp_ontap", "version": 1}
    return cap.document(endpoints, results, release=m.release, template=tpl, today="2026-12-03")


def _originals() -> list[str]:
    """Identifying values of the fixtures the capture read (names, UUIDs, addresses, serials)."""
    out = [
        "qa-cluster-01",
        "svm1",
        "svm_dr",
        "vol_svm1_001",
        "svm2_data1",
        "QA0000000001",
        "QAlun0000001",
    ]
    out += ["198.51.100.11", "203.0.113.31", _fixture("cluster.json")["uuid"]]
    out += [v["uuid"] for v in _fixture("storage_volumes.json")["records"][:5]]
    return out


async def test_capture_of_the_mock_is_sanitised_and_round_trips(
    ontap_mock_factory: Callable[..., OntapMock], tmp_path: Path
) -> None:
    m1 = ontap_mock_factory()
    doc = await _capture(m1)
    text = json.dumps(doc)
    for o in _originals():
        assert o not in text, o
    assert m1.password not in text and m1.username() not in text
    assert (
        f"{m1.host}:{m1.port}" not in text
        and "Authorization" not in text
        and "max_records" not in text
    )
    assert doc["_comment"].startswith(
        "NetworkMonitor infra-capture of a netapp_ontap binding, release 9.12.1"
    )
    assert doc["format"] == cap.FORMAT and doc["captured_at"] == "2026-12-03"
    eps = doc["endpoints"]
    # unchanged except the placeholders: counts and the non-identifying values
    fx = _fixture("storage_volumes.json")["records"]
    vols = eps["/api/storage/volumes"]["records"]
    assert len(vols) == len(fx) == 40
    assert sorted((v["state"], v["space"]["size"], v["space"]["used"]) for v in vols) == sorted(
        (v["state"], v["space"]["size"], v["space"]["used"]) for v in fx
    )
    # the two node queries are merged into one record per node
    nodes = eps["/api/cluster/nodes"]["records"]
    assert len(nodes) == 2 and all(
        "takeover_check" in n["ha"] and "serial_number" in n for n in nodes
    )
    assert {n["serial_number"] for n in nodes} == {"SERIAL-0001", "SERIAL-0002"}
    assert len(eps["/api/support/ems/events"]["records"]) == 9

    # served by the mock, captured again: the same file
    f = tmp_path / "capture.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    m2 = ontap_mock_factory(capture=f)
    doc2 = await _capture(m2)
    assert doc2["endpoints"] == doc["endpoints"]
    assert doc2["queries"] == doc["queries"]


# ------------------------------------------------------------------ the database path
@requires_db
async def test_capture_binding_refuses_unknown_binding(rt: Any) -> None:
    with pytest.raises(cap.CaptureError, match="binding 987654 not found"):
        await cap.capture_binding(rt.sessionmaker, 987654)
