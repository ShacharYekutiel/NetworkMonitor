"""[infra-S2] S2-04 ONTAP privilege reader, call plan and the `storage_api` connection test
(architecture § IT.7.6, api.md § [infra-S2] Endpoints). Pure tables, then the mock profiles
(`ro`, `custom_ro`, `admin`, `custom_rw`, `svm_ro`, `no_role_read`) across the releases, then the
connection test's steps and reasons. Nothing is stored; only GETs are sent (the mock's log)."""

# ruff: noqa: E501  (the tables read best one case per line)
from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.kinds.rest_get import RestSession
from netmon.infra.rest import conntest
from netmon.infra.rest import ontap_privileges as op
from tests.conftest_ontap import OntapMock

CL = {"name": "c1", "uuid": "cl-uuid"}


def _acc(
    role: str | None = None,
    apps: dict[str, str | None] | None = None,
    scope: str = "cluster",
    owner: str = "cl-uuid",
) -> dict[str, Any]:
    a: dict[str, Any] = {
        "name": "mon",
        "owner": {"name": "c1" if scope == "cluster" else "svm1", "uuid": owner},
        "scope": scope,
    }
    if role:
        a["role"] = {"name": role}
    a["applications"] = [
        {"application": k, **({"role": {"name": v}} if v else {})}
        for k, v in (apps or {"http": None, "ontapi": None}).items()
    ]
    return a


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize("role", ["readonly", "vsadmin-readonly", "none"])
def test_read_set_is_read_only(role: str) -> None:
    rep = op.report(_acc(role), {}, CL)
    assert rep["state"] == "read_only" and rep["excess"] == [] and rep["digest"] is None
    assert rep["method"] == "ontap_role"
    assert rep["notes"] == (["broad_read"] if role == "readonly" else [])


@pytest.mark.parametrize("role", ["admin", "backup", "vsadmin", "vsadmin-volume", "autosupport"])
def test_other_predefined_roles_are_one_excess_entry(role: str) -> None:
    rep = op.report(_acc(role), {}, CL)
    assert rep["state"] == "excess"
    assert rep["excess"] == [
        {"privilege": f"role {role} (predefined)", "entities": ["http", "ontapi"], "more": 0}
    ]
    assert len(rep["digest"]) == 64


def test_custom_roles() -> None:
    privs = [
        {"path": "/api", "access": "readonly"},
        {"path": "/api/security", "access": "none"},
        {"path": "/api/storage/volumes", "access": "read_create_modify"},
        {"path": "volume snapshot", "access": "all", "query": "-vserver svm1"},
    ]
    rep = op.report(_acc("qa_custom"), {"qa_custom": privs}, CL)
    assert rep["state"] == "excess" and rep["notes"] == []
    assert [e["privilege"] for e in rep["excess"]] == [
        "role qa_custom: /api/storage/volumes read_create_modify",
        "role qa_custom: volume snapshot all (query -vserver svm1)",
    ]
    ro = op.report(_acc("qa_custom"), {"qa_custom": privs[:2]}, CL)
    assert ro["state"] == "read_only"
    # a custom role that could not be read → unknown (warning only)
    unk = op.report(_acc("qa_custom"), {"qa_custom": None}, CL)
    assert unk["state"] == "unknown" and unk["method"] == "none"


def test_both_role_shapes_and_the_digest() -> None:
    top = op.report(_acc("admin"), {}, CL)
    per_app = op.report(_acc(None, {"http": "admin", "ontapi": "admin"}), {}, CL)
    assert top["excess"] == per_app["excess"] and top["digest"] == per_app["digest"]
    mixed = op.report(_acc(None, {"http": "readonly", "ontapi": "admin"}), {}, CL)
    assert mixed["excess"] == [
        {"privilege": "role admin (predefined)", "entities": ["ontapi"], "more": 0}
    ]
    assert mixed["notes"] == ["broad_read"]
    # the digest is the sorted entries: stable under reordering
    a = op.report(_acc(None, {"http": "admin", "ontapi": "backup"}), {}, CL)
    b = op.report(_acc(None, {"ontapi": "backup", "http": "admin"}), {}, CL)
    assert (
        a["digest"]
        == b["digest"]
        == op.digest(["role backup (predefined)", "role admin (predefined)"])
    )
    assert op.report(_acc(None, {"http": None}), {}, CL)["state"] == "unknown"  # no role at all


def test_account_scope_and_plan() -> None:
    assert op.report(_acc("readonly"), {}, CL)["account"] == {"scope": "cluster", "svm": None}
    svm = op.report(_acc("vsadmin-readonly", scope="svm", owner="svm-uuid"), {}, CL)
    assert svm["account"] == {"scope": "svm", "svm": "svm1"} and svm["cluster"] == CL
    acc = _acc(None, {"http": "my role", "ontapi": "readonly"})
    plan = op.plan("mon", acc)
    assert plan == [
        "/api/cluster?fields=name,uuid,version",
        "/api/security/accounts?name=mon&fields=owner%2Crole%2Capplications%2Clocked%2Cscope",
        "/api/security/roles/cl-uuid/my%20role?fields=privileges",
    ]


@pytest.mark.parametrize(
    ("status", "body", "step", "reason"),
    [
        (
            200,
            {"name": "c1", "uuid": "u", "version": {"full": "NetApp Release 9.12.1: Wed"}},
            None,
            None,
        ),
        (404, None, "about", "rest_unavailable"),
        (200, None, "about", "rest_unavailable"),  # not JSON
        (200, {"name": "x"}, "about", "not_ontap"),
        (401, None, "auth", "auth_failed"),
        (403, None, "auth", "denied"),
        (500, None, "about", None),
    ],
)
def test_classify(status: int, body: Any, step: str | None, reason: str | None) -> None:
    out = conntest.classify(status, body)
    assert (out.step, out.reason) == (step, reason)
    if reason is None and step is None:
        assert out.about == {
            "product": "ONTAP",
            "version": "9.12.1",
            "cluster_name": "c1",
            "cluster_uuid": "u",
        }
    assert (texts.storage_reason(reason) is None) == (reason is None)


def test_classify_exceptions_and_texts() -> None:
    assert conntest.classify(None, exc=httpx.ReadTimeout("x")).reason == "timeout"
    assert (
        conntest.classify(None, exc=httpx.ConnectError("certificate verify failed")).reason == "tls"
    )
    assert conntest.classify(None, exc=httpx.ConnectError("refused")).reason == "unreachable"
    assert set(texts.STORAGE_REASONS) == {
        "rest_unavailable",
        "not_ontap",
        "auth_failed",
        "denied",
        "tls",
        "unreachable",
        "timeout",
    }
    for t in texts.STORAGE_REASONS.values():
        assert t["en"] and t["he"]
    assert texts.storage_reason("rest_unavailable")["en"].startswith(
        "ONTAP REST is available from ONTAP 9.6"
    )


# ------------------------------------------------------------------ the mock profiles
async def _check(mock: OntapMock, profile: str) -> dict[str, Any]:
    s = RestSession()
    await s.open(
        DeviceRef(1, "c", mock.host, "service"),
        {
            "username": mock.username(profile),
            "password": mock.password,
            "port": mock.port,
            "ca_pem": mock.ca_pem,
        },
    )
    try:
        return await op.check(s)
    finally:
        await s.close()


@pytest.mark.parametrize("release", ["9.8", "9.12.1", "9.19.1"])
async def test_profiles_against_the_mock(ontap_mock_factory: Any, release: str) -> None:
    mock = ontap_mock_factory(release=release)
    mock.clear_log()
    ro = await _check(mock, "ro")
    assert ro["state"] == "read_only" and ro["notes"] == ["broad_read"]
    assert ro["account"] == {"scope": "cluster", "svm": None}
    assert ro["cluster"]["name"] == "qa-cluster-01"
    assert (await _check(mock, "custom_ro"))["state"] == "read_only"
    adm = await _check(mock, "admin")
    assert adm["state"] == "excess" and adm["excess"][0]["privilege"] == "role admin (predefined)"
    rw = await _check(mock, "custom_rw")
    assert rw["state"] == "excess"
    assert [e["privilege"] for e in rw["excess"]] == [
        "role qa_volumes_rw: /api/storage/volumes read_create_modify (query -vserver svm1)"
    ]
    svm = await _check(mock, "svm_ro")
    assert svm["state"] == "read_only" and svm["account"] == {"scope": "svm", "svm": "svm1"}
    unk = await _check(mock, "no_role_read")
    assert unk["state"] == "unknown" and unk["method"] == "none"
    log = mock.log()
    assert {e["method"] for e in log} == {"GET"}  # only GETs; nothing stored


async def test_check_wrong_password_is_an_auth_failure(ontap_mock: OntapMock) -> None:
    s = RestSession()
    await s.open(
        DeviceRef(1, "c", ontap_mock.host, "service"),
        {
            "username": "qa-ro",
            "password": "wrong-pw-xx",
            "port": ontap_mock.port,
            "ca_pem": ontap_mock.ca_pem,
        },
    )
    with pytest.raises(CollectFailure) as e:
        await op.check(s)
    await s.close()
    assert e.value.error_class == "auth_failed" and s.auth_failed


# ------------------------------------------------------------------ the connection test
async def test_connection_test_steps(ontap_mock: OntapMock) -> None:
    sec = {
        "username": ontap_mock.username("ro"),
        "password": ontap_mock.password,
        "ca_pem": ontap_mock.ca_pem,
    }
    ok, body = await conntest.run(ontap_mock.host, sec, port=ontap_mock.port)
    assert ok, body
    assert [s["step"] for s in body["steps"]] == list(conntest.STEPS) and all(
        s["ok"] for s in body["steps"]
    )
    assert body["about"] == {
        "product": "ONTAP",
        "version": "9.12.1P12",
        "cluster_name": "qa-cluster-01",
        "cluster_uuid": body["about"]["cluster_uuid"],
    }
    assert body["account"] == {"scope": "cluster", "svm": None}
    assert body["privileges"]["state"] == "read_only" and body["privileges"]["blocking"] is False
    assert body["certificate_sha256"] == ontap_mock.cert_sha256
    # admin: ok (the connection works), the report says what would block
    ok, body = await conntest.run(
        ontap_mock.host, {**sec, "username": ontap_mock.username("admin")}, port=ontap_mock.port
    )
    assert ok and body["privileges"]["state"] == "excess" and body["privileges"]["blocking"] is True
    ok, body = await conntest.run(
        ontap_mock.host,
        {**sec, "username": ontap_mock.username("admin")},
        port=ontap_mock.port,
        protection_on=False,
    )
    assert body["privileges"]["blocking"] is False
    # a wrong password: auth / auth_failed, with the texts
    ok, body = await conntest.run(
        ontap_mock.host, {**sec, "password": "wrong-pw-xx"}, port=ontap_mock.port
    )
    assert not ok and (body["step"], body["reason"]) == ("auth", "auth_failed")
    assert body["message_l10n"] == texts.STORAGE_REASONS["auth_failed"]
    assert body["certificate_sha256"] == ontap_mock.cert_sha256
    assert [s["detail"] for s in body["steps"] if not s["ok"]][1:] == ["not run"] * 2


async def test_connection_test_tls_and_pin(ontap_mock: OntapMock) -> None:
    base = {"username": ontap_mock.username("ro"), "password": ontap_mock.password}
    ontap_mock.clear_log()
    ok, body = await conntest.run(ontap_mock.host, base, port=ontap_mock.port)  # no CA
    assert not ok and (body["step"], body["reason"]) == ("tls", "tls")
    assert body["certificate_sha256"] == ontap_mock.cert_sha256  # offered for a pin
    ok, body = await conntest.run(
        ontap_mock.host,
        {**base, "verify_tls": False, "pinned_sha256": "0" * 64},
        port=ontap_mock.port,
    )
    assert not ok and body["reason"] == "tls"
    assert ontap_mock.log() == []  # no request reached the array, no credential was sent
    ok, body = await conntest.run(
        ontap_mock.host,
        {**base, "verify_tls": False, "pinned_sha256": ontap_mock.cert_sha256},
        port=ontap_mock.port,
    )
    assert ok, body


async def test_connection_test_unreachable_and_no_rest() -> None:
    import socket

    with socket.socket() as sk:  # a closed local port
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    ok, body = await conntest.run("127.0.0.1", {"username": "u", "password": "p"}, port=port)
    assert not ok and (body["step"], body["reason"]) == ("connect", "unreachable")

    # a TLS server that is not ONTAP: /api/cluster answers 404 → rest_unavailable (below 9.6)
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]  # noqa: ASYNC240 - test setup
    sys.path.insert(0, str(root / "tests" / "sim" / "httpapp"))
    import tempfile

    from harness import start_appliance  # type: ignore[import-not-found]

    from tests.test_infra_rest_kind import _cert

    c, k, pem, _fp = _cert(Path(tempfile.mkdtemp()))  # noqa: ASYNC240 - test setup
    app = start_appliance(version="2.4.1", cert=str(c), key=str(k))
    try:
        ok, body = await conntest.run(
            "127.0.0.1", {"username": "u", "password": "p", "ca_pem": pem}, port=app.port
        )
    finally:
        app.stop()
    assert not ok and (body["step"], body["reason"]) == ("about", "rest_unavailable"), body
    assert body["message_l10n"]["he"].startswith("ממשק REST של ONTAP")
