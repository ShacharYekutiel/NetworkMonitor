"""[infra-S5] NL-1 the stored-secret gate of the `db` credential (architecture § IT.10.4;
S5-07 gate wiring): a saved credential's password goes only to a device whose *effective* `db`
credential it is, and only with every value that decides where or how it travels unchanged.
A typed host, another device, or a changed port / instance / Browser use / auth / account /
encryption / TLS trust → `422 secret_required` and **no connection made** (the test runner —
the one place a connection could start — is a spy whose call log stays empty). Node credential
inherit / manual / profile resolution as F0. S5-04 adds the real connection test behind the
same gate (and the stub-log assertions of its own)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.api import conn_profiles as api_cp
from tests.conftest import default_group_id, make_device, requires_db

PW = "db-gate-pw-for-tests-only"  # test credential, never a real one
PW2 = "db-gate-typed-pw-for-tests-only"
USER = "netmon_reader"
PIN = "cd" * 32


@pytest.fixture
async def infra(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, list[dict[str, Any]]]]:
    """The admin client with `infra_applications` ON and the spy runner: every call that would
    open a connection is recorded (the plaintext form it would use) instead."""
    calls: list[dict[str, Any]] = []

    async def spy(
        rt_: Any, session: Any, ctx: Any, kind: str, stored: Any, pid: Any, *a: Any, **k: Any
    ) -> dict[str, Any]:
        assert kind == "db" and pid is None  # always the gated plaintext form
        calls.append(dict(stored))
        return {"ok": True, "kind": "db"}

    monkeypatch.setattr(api_cp, "_run_test", spy)
    rt.features.values["infra_applications"] = True
    try:
        yield admin, calls
    finally:
        rt.features.values.pop("infra_applications", None)


async def _profile(c: httpx.AsyncClient, **creds: Any) -> int:
    body = {"username": USER, "password": PW, "port": 1500, **creds}
    r = await c.post(
        "/api/connection-profiles", json={"kind": "db", "name": "P", "credentials": body}
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _refused(r: httpx.Response) -> None:
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "secret_required", err
    assert err["details"][0]["loc"] == ["body", "credentials", "password"]
    assert PW not in r.text


@requires_db
async def test_saved_profile_targets(infra: tuple[httpx.AsyncClient, list[Any]]) -> None:
    c, calls = infra
    pid = await _profile(c)
    d1 = await make_device(c, name="sql1", host="192.0.2.10")
    d2 = await make_device(c, name="sql2", host="192.0.2.11")
    r = await c.put(f"/api/devices/{d1['id']}/node-credentials/db", json={"profile_id": pid})
    assert r.status_code == 200, r.text
    url = f"/api/connection-profiles/{pid}/test"
    # the device that uses it: the stored password, the stored values
    r = await c.post(url, json={"device_id": d1["id"]})
    assert r.status_code == 200, r.text
    assert len(calls) == 1 and calls[0]["password"] == PW and calls[0]["port"] == 1500
    calls.clear()
    # a typed host (even the device's own address) or another device: no stored secret
    for body in ({"host": "192.0.2.10"}, {"host": "sql.example.test"}, {"device_id": d2["id"]}):
        _refused(await c.post(url, json=body))
    # the device that uses it, but a value that changes how the secret travels
    changes: list[dict[str, Any]] = [
        {"port": 1501},
        {"instance": "SQL2"},
        {"credentials": {"port": 1433}},
        {"credentials": {"instance": "SQL2"}},
        {"credentials": {"use_browser": True}},
        {"credentials": {"auth": "kerberos"}},
        {"credentials": {"username": "sa"}},
        {"credentials": {"verify_tls": False, "pinned_sha256": PIN}},
        {"credentials": {"pinned_sha256": PIN}},
        {"credentials": {"realm": "CORP.EXAMPLE"}},
        {"credentials": {"spn_host": "sql1.corp.example"}},
    ]
    for extra in changes:
        _refused(await c.post(url, json={"device_id": d1["id"], **extra}))
    assert calls == []  # no connection was attempted
    # the same values re-sent are no change
    r = await c.post(url, json={"device_id": d1["id"], "port": 1500,
                                "credentials": {"username": USER}})  # fmt: skip
    assert r.status_code == 200 and calls[-1]["password"] == PW
    # the password typed again: any target and any value, with the typed password only
    calls.clear()
    for body in ({"host": "192.0.2.99", "port": 1501}, {"device_id": d2["id"]},
                 {"device_id": d1["id"], "instance": "SQL2"}):  # fmt: skip
        r = await c.post(url, json={**body, "credentials": {"password": PW2}})
        assert r.status_code == 200, (body, r.text)
    assert [x["password"] for x in calls] == [PW2] * 3
    assert calls[0]["port"] == 1501 and calls[2]["instance"] == "SQL2"
    # encryption strict is refused by name before anything else
    r = await c.post(url, json={"device_id": d1["id"],
                                "credentials": {"password": PW2, "encrypt": "strict"}})  # fmt: skip
    assert r.status_code == 422 and r.json()["error"]["code"] == "strict_not_supported"


@requires_db
async def test_unsaved_form_device_and_host(infra: tuple[httpx.AsyncClient, list[Any]]) -> None:
    c, calls = infra
    gid = await default_group_id(c)
    d1 = await make_device(c, name="sql1", host="192.0.2.10")
    d_none = await make_device(c, name="sql-none", host="192.0.2.12")
    url = "/api/connection-profiles/test"
    # no credential anywhere: no_credentials
    r = await c.post(url, json={"kind": "db", "device_id": d_none["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_credentials", r.text
    # a manual credential on the group: every device inherits it (F0 resolution)
    r = await c.put(
        f"/api/groups/{gid}/node-credentials/db",
        json={"credentials": {"username": USER, "password": PW, "instance": "SQL1"}},
    )
    assert r.status_code == 200, r.text
    r = await c.post(url, json={"kind": "db", "device_id": d1["id"]})
    assert r.status_code == 200, r.text
    assert calls[-1]["password"] == PW and calls[-1]["instance"] == "SQL1"
    calls.clear()
    for extra in ({"port": 1433}, {"instance": "OTHER"},
                  {"credentials": {"encrypt": "mandatory", "verify_tls": False,
                                   "pinned_sha256": PIN}},
                  {"credentials": {"use_browser": True}}):  # fmt: skip
        _refused(await c.post(url, json={"kind": "db", "device_id": d1["id"], **extra}))
    # a typed host never gets the stored secret: the password must be in the form
    r = await c.post(
        url, json={"kind": "db", "host": "192.0.2.10", "credentials": {"username": USER}}
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body",
        "credentials",
        "password",
    ]
    r = await c.post(url, json={"kind": "db", "host": "192.0.2.10"})
    assert r.status_code == 422
    assert calls == []
    r = await c.post(
        url,
        json={"kind": "db", "host": "192.0.2.10", "port": 1444,
              "credentials": {"username": USER, "password": PW2}},
    )  # fmt: skip
    assert r.status_code == 200 and calls[-1]["password"] == PW2 and calls[-1]["port"] == 1444
    # a profile on the device wins over the group's manual data (F0 resolution)
    pid = await _profile(c, port=1600)
    r = await c.put(f"/api/devices/{d1['id']}/node-credentials/db", json={"profile_id": pid})
    assert r.status_code == 200, r.text
    r = await c.post(url, json={"kind": "db", "device_id": d1["id"]})
    assert r.status_code == 200 and calls[-1]["port"] == 1600 and calls[-1]["instance"] is None
    # manual data on the device itself wins over everything above it
    r = await c.put(
        f"/api/devices/{d1['id']}/node-credentials/db",
        json={"credentials": {"username": "dev_reader", "password": PW2, "port": 1700}},
    )
    assert r.status_code == 200, r.text
    r = await c.post(url, json={"kind": "db", "device_id": d1["id"]})
    assert r.status_code == 200
    assert (calls[-1]["username"], calls[-1]["port"]) == ("dev_reader", 1700)


@requires_db
async def test_gate_runs_before_the_runner(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the spy: until S5-04's test exists the runner answers `not_implemented`; the gate
    still answers first (`secret_required`), so the order is fixed for S5-04's branch."""
    rt.features.values["infra_applications"] = True
    try:
        d = await make_device(admin, name="sql9", host="192.0.2.19")
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/db",
            json={"credentials": {"username": USER, "password": PW}},
        )
        assert r.status_code == 200, r.text
        r = await admin.post(
            "/api/connection-profiles/test", json={"kind": "db", "device_id": d["id"], "port": 9}
        )
        _refused(r)
        # `instance` is a db-only field of the test body
        r = await admin.post(
            "/api/connection-profiles/test",
            json={"kind": "http_api", "host": "192.0.2.10", "instance": "X", "credentials": {}},
        )
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
            "body",
            "instance",
        ], r.text
    finally:
        rt.features.values.pop("infra_applications", None)
