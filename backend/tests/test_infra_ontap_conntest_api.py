"""[infra-S2] S2-04 the `storage_api` connection test through the API (api.md § [infra-S2]
Endpoints, `POST /api/connection-profiles[/{id}]/test`), and the 1.8.1 stored-secret rule for
every node-table kind (`_check_node_secret_target`; lead ruling 2026-12-04).

- 200 body against the ONTAP mock (steps, about, account, PrivilegeReport with `notes`, the
  certificate fingerprint), GETs only, nothing stored, an audit row `connection_profile.test`.
- 502 `storage_api_error`: `details[0]` = `{step, steps, certificate_sha256, reason,
  message_l10n}`; neither `message` nor the log carries credential material (caplog).
- 1.8.1 rule, as `test_181_hardening.py`'s profile cases, for `storage_api` (ONTAP mock),
  `vsphere` (vcsim) and `http_api` (F0 appliance sim): a device whose effective credential is
  the profile → the test runs; a device that does not use it → `422 secret_required` and not a
  byte reaches the target; a typed address → 422, unless the secret is typed in the request."""

from __future__ import annotations

import json
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import http_test
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.conftest_ontap import OntapMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, start_appliance  # noqa: E402

WRONG = "Wr0ng-" + secrets.token_hex(6)  # a typed wrong password: must appear nowhere


async def _group(c: httpx.AsyncClient, name: str) -> int:
    r = await c.post("/api/groups", json={"name": name, "parent_id": await default_group_id(c)})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _profile(c: httpx.AsyncClient, kind: str, name: str, creds: dict[str, Any]) -> int:
    r = await c.post(
        "/api/connection-profiles", json={"kind": kind, "name": name, "credentials": creds}
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _assign(c: httpx.AsyncClient, kind: str, node: str, node_id: int, body: Any) -> None:
    r = await c.put(f"/api/{node}/{node_id}/node-credentials/{kind}", json=body)
    assert r.status_code == 200, r.text


async def _targets(
    c: httpx.AsyncClient, kind: str, pid: int, host: str, manual: dict[str, Any]
) -> dict[str, int]:
    """`direct`: the profile on the device; `inherits`: through its group; `own`: in that
    group, but its own manual data takes precedence; `none`: no credential of the kind."""
    g = await _group(c, f"g-{kind}")
    devs = {
        "direct": await make_device(c, name=f"{kind}-direct", host=host),
        "inherits": await make_device(c, name=f"{kind}-inherits", host=host, group_id=g),
        "own": await make_device(c, name=f"{kind}-own", host=host, group_id=g),
        "none": await make_device(c, name=f"{kind}-none", host=host),
    }
    await _assign(c, kind, "devices", devs["direct"]["id"], {"profile_id": pid})
    await _assign(c, kind, "groups", g, {"profile_id": pid})
    await _assign(c, kind, "devices", devs["own"]["id"], {"credentials": manual})
    return {k: int(d["id"]) for k, d in devs.items()}


def _secret_required(r: httpx.Response, fields: list[str], why: str) -> None:
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "secret_required"
    assert err["message"] == (
        f"Enter the secret again to test the profile against this target ({why})"
    )
    assert err["details"] == [
        {"loc": ["body", "credentials", f], "msg": "required for this target"} for f in fields
    ]


NOT_USED = "the device does not use this profile"
NOT_DEVICE = "the target is not a device that uses this profile"


# ------------------------------------------------------------------ storage_api (ONTAP mock)
@pytest.fixture
async def storage(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


def _ontap_creds(mock: OntapMock, profile: str = "ro") -> dict[str, Any]:
    return {
        "username": mock.username(profile),
        "password": mock.password,
        "port": mock.port,
        "verify_tls": True,
        "ca_pem": mock.ca_pem,
    }


def _clean(mock: OntapMock, *texts: str) -> None:
    for t in texts:
        assert mock.password not in t
        assert WRONG not in t
        assert "BEGIN CERTIFICATE" not in t


@requires_db
async def test_storage_test_200_502_and_audit(
    rt: Runtime,
    storage: httpx.AsyncClient,
    ontap_mock: OntapMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    mock = ontap_mock
    pid = await _profile(storage, "storage_api", "ONTAP ro", _ontap_creds(mock))
    devs = await _targets(storage, "storage_api", pid, mock.host, _ontap_creds(mock, "admin"))
    mock.clear_log()
    r = await storage.post(
        f"/api/connection-profiles/{pid}/test", json={"device_id": devs["direct"]}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["kind"] == "storage_api"
    assert (out["host"], out["port"]) == (mock.host, mock.port)
    assert [s["step"] for s in out["steps"]] == ["connect", "tls", "auth", "about", "privileges"]
    assert all(s["ok"] for s in out["steps"])
    assert out["about"]["product"] == "ONTAP" and out["about"]["version"].startswith("9.12.1")
    assert out["account"] == {"scope": "cluster", "svm": None}
    pr = out["privileges"]
    assert set(pr) == {
        "state", "method", "excess", "digest", "checked_at", "blocking", "message_l10n", "notes",
    }  # fmt: skip
    assert pr["state"] == "read_only" and pr["blocking"] is False
    assert pr["notes"] == ["broad_read"]
    assert out["certificate_sha256"] == mock.cert_sha256
    assert {e["method"] for e in mock.log()} == {"GET"}
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM infra_storage_sources"))).scalar() == 0
    # an excess account: reported, not stored
    pid_admin = await _profile(storage, "storage_api", "ONTAP admin", _ontap_creds(mock, "admin"))
    r = await storage.post(
        f"/api/connection-profiles/{pid_admin}/test",
        json={"host": mock.host, "credentials": {"password": mock.password}},
    )
    assert r.status_code == 200, r.text
    pr = r.json()["privileges"]
    assert pr["state"] == "excess" and pr["blocking"] is True and pr["digest"]
    # 502: a wrong typed password → the auth step, the shape of details[0]
    r = await storage.post(
        f"/api/connection-profiles/{pid}/test",
        json={"host": mock.host, "credentials": {"password": WRONG}},
    )
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert err["code"] == "storage_api_error"
    assert err["message"].startswith("Storage API test failed at auth")
    (d,) = err["details"]
    assert set(d) == {"step", "steps", "certificate_sha256", "reason", "message_l10n"}
    assert (d["step"], d["reason"]) == ("auth", "auth_failed")
    assert d["certificate_sha256"] == mock.cert_sha256
    assert set(d["message_l10n"]) == {"en", "he"}
    assert [s["step"] for s in d["steps"]] == ["connect", "tls", "auth", "about", "privileges"]
    # 502 at tls: the CA does not match; the fingerprint is still offered
    r = await storage.post(
        "/api/connection-profiles/test",
        json={
            "kind": "storage_api",
            "host": mock.host,
            "credentials": {**_ontap_creds(mock), "ca_pem": None},
        },
    )
    assert r.status_code == 502, r.text
    d = r.json()["error"]["details"][0]
    assert (d["step"], d["reason"]) == ("tls", "tls")
    assert d["certificate_sha256"] == mock.cert_sha256
    # port: valid for storage_api now
    r = await storage.post(
        f"/api/connection-profiles/{pid}/test",
        json={"device_id": devs["direct"], "port": mock.port},
    )
    assert r.status_code == 200, r.text
    # audit: one row per test, target and outcome, never a credential
    rows = (
        await storage.get(
            "/api/audit",
            params={"entity_type": "connection_profile", "action": "connection_profile.test"},
        )
    ).json()["items"]
    mine = [a for a in rows if a["entity_id"] == pid]
    assert len(mine) == 3, mine
    assert {json.dumps(a["changes"]["target"]) for a in mine} >= {
        json.dumps([None, f"device:{devs['direct']}"]),
        json.dumps([None, f"host:{mock.host}"]),
    }
    assert sorted(a["changes"]["ok"][1] for a in mine) == [False, True, True]
    _clean(mock, caplog.text, json.dumps(rows), err["message"])


@requires_db
async def test_storage_stored_secret_only_to_a_device_that_uses_the_profile(
    storage: httpx.AsyncClient, ontap_mock: OntapMock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mock = ontap_mock
    pid = await _profile(storage, "storage_api", "ONTAP gate", _ontap_creds(mock))
    devs = await _targets(storage, "storage_api", pid, mock.host, _ontap_creds(mock, "admin"))
    url = f"/api/connection-profiles/{pid}/test"
    # a device that uses the profile (directly, or inherited): the stored secret is used
    for k in ("direct", "inherits"):
        r = await storage.post(url, json={"device_id": devs[k]})
        assert r.status_code == 200, (k, r.text)
    # a device that does not use it: 422 and nothing reaches the cluster
    mock.clear_log()
    for k in ("own", "none"):
        r = await storage.post(url, json={"device_id": devs[k]})
        _secret_required(r, ["password"], NOT_USED)
    # a typed address: 422 (even the cluster's own address)
    r = await storage.post(url, json={"host": mock.host})
    _secret_required(r, ["password"], NOT_DEVICE)
    # other unsaved edits do not count as typing the secret
    r = await storage.post(url, json={"host": mock.host, "credentials": {"port": mock.port}})
    _secret_required(r, ["password"], NOT_DEVICE)
    assert mock.log() == []
    # the secret typed in the request: allowed against any target
    r = await storage.post(
        url, json={"host": mock.host, "credentials": {"password": mock.password}}
    )
    assert r.status_code == 200, r.text
    r = await storage.post(
        url, json={"device_id": devs["own"], "credentials": {"password": mock.password}}
    )
    assert r.status_code == 200, r.text
    # an unknown device: 404 before anything is sent
    r = await storage.post(url, json={"device_id": 999_999})
    assert r.status_code == 404, r.text
    _clean(mock, caplog.text)


# ------------------------------------------------------------------ vsphere (vcsim)
def _ca(vc: Any) -> str:
    return Path(vc.ca_file).read_text(encoding="ascii")


@requires_db
@pytest.mark.vcsim
async def test_vsphere_stored_secret_only_to_a_device_that_uses_the_profile(
    rt: Runtime, admin: httpx.AsyncClient, vcsim_factory: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    vc = vcsim_factory()
    creds = {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": _ca(vc),
    }
    rt.features.values["infra_virtualization"] = True
    try:
        pid = await _profile(admin, "vsphere", "VC", creds)
        devs = await _targets(admin, "vsphere", pid, vc.host, {**creds, "password": WRONG})
        url = f"/api/connection-profiles/{pid}/test"
        for k in ("direct", "inherits"):
            r = await admin.post(url, json={"device_id": devs[k]})
            assert r.status_code == 200, (k, r.text)
            assert r.json()["kind"] == "vsphere"
        for k in ("own", "none"):
            _secret_required(
                await admin.post(url, json={"device_id": devs[k]}), ["password"], NOT_USED
            )
        _secret_required(await admin.post(url, json={"host": vc.host}), ["password"], NOT_DEVICE)
        r = await admin.post(url, json={"host": vc.host, "credentials": {"password": vc.password}})
        assert r.status_code == 200, r.text
        assert vc.password not in caplog.text and WRONG not in caplog.text
    finally:
        rt.features.values.pop("infra_virtualization", None)


# ------------------------------------------------------------------ http_api (F0 appliance)
@pytest.fixture(scope="module")
def tls_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Appliance, str]]:
    from tests.test_infra_credentials import _cert

    c, k, _pem, fp = _cert(tmp_path_factory.mktemp("tls-gate"))
    app = start_appliance(version="2.4.1", cert=str(c), key=str(k))
    try:
        yield app, fp
    finally:
        app.stop()


@requires_db
async def test_http_api_stored_secret_only_to_a_device_that_uses_the_profile(
    rt: Runtime,
    admin: httpx.AsyncClient,
    tls_app: tuple[Appliance, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    app, fp = tls_app
    pw = "Pw-" + secrets.token_hex(8)
    token = "Tk-" + secrets.token_hex(8)
    app.reset()
    app.auth("basic", username="mon", password=pw)
    monkeypatch.setattr(http_test, "PORT", app.port)
    tls = {"verify_tls": False, "pinned_sha256": fp}
    basic = {"auth": "basic", "username": "mon", "password": pw, **tls}
    rt.features.values["infra_servers"] = True
    try:
        pid = await _profile(admin, "http_api", "API basic", basic)
        devs = await _targets(admin, "http_api", pid, "127.0.0.1", {**basic, "password": WRONG})
        url = f"/api/connection-profiles/{pid}/test"
        body = {"path": "/api/v2/health"}
        for k in ("direct", "inherits"):
            r = await admin.post(url, json={**body, "device_id": devs[k]})
            assert r.status_code == 200, (k, r.text)
        app.clear_log()
        for k in ("own", "none"):
            r = await admin.post(url, json={**body, "device_id": devs[k]})
            _secret_required(r, ["password"], NOT_USED)
        r = await admin.post(url, json={**body, "host": "127.0.0.1"})
        _secret_required(r, ["password"], NOT_DEVICE)
        assert app.log() == []
        r = await admin.post(
            url, json={**body, "host": "127.0.0.1", "credentials": {"password": pw}}
        )
        assert r.status_code == 200, r.text
        # a profile holding both secrets names both; "" (clearing) counts as entered
        both = await _profile(
            admin, "http_api", "API both", {**basic, "auth": "bearer", "token": token}
        )
        r = await admin.post(
            f"/api/connection-profiles/{both}/test", json={**body, "host": "127.0.0.1"}
        )
        _secret_required(r, ["password", "token"], NOT_DEVICE)
        r = await admin.post(
            f"/api/connection-profiles/{both}/test",
            json={**body, "host": "127.0.0.1", "credentials": {"token": token}},
        )
        _secret_required(r, ["password"], NOT_DEVICE)
        r = await admin.post(
            f"/api/connection-profiles/{both}/test",
            json={**body, "host": "127.0.0.1", "credentials": {"token": token, "password": ""}},
        )
        assert r.status_code != 422, r.text
        # a profile without a stored secret (auth none): nothing to protect, any target
        none = await _profile(admin, "http_api", "API none", {"auth": "none", **tls})
        r = await admin.post(
            f"/api/connection-profiles/{none}/test", json={**body, "host": "127.0.0.1"}
        )
        assert r.status_code != 422, r.text
        for t in (caplog.text,):
            assert pw not in t and token not in t and WRONG not in t
    finally:
        rt.features.values.pop("infra_servers", None)
