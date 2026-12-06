"""[4] Release 1.9.0 owner decision: when the endpoint overrides of an AWS connection change,
stored credentials must be entered again (`422 credentials_required_for_endpoint_change`).

Someone with edit rights but without the key must not be able to point an override at their
own host and receive requests signed with the stored credentials (or the session token). The
rule (`netmon.aws.connections.reentry_required`) applies to `PATCH`, to the Test of a saved
connection with draft overrides, and to the certificate copy. Pure unit tests first, then the
API against the Bedrock + Roles Anywhere + STS mock."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.aws import connections as conns
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.p4_aws import (
    AKID,
    SECRET,
    create,
    create_ak,
    create_ra,
    env_setup,
    overrides,
    pki_file,
    start_mock,
)

CODE = "credentials_required_for_endpoint_change"
SK = "0" * 64
EVIL = "http://127.0.0.1:9"
TOKEN = "FwoGZXIvYXdzEJr" + "A" * 40


# ---------------------------------------------------------------- pure rule
def _row(mode: str, ov: list[dict[str, str]], **settings: Any) -> dict[str, Any]:
    return {
        "id": 1,
        "name": "x",
        "auth_mode": mode,
        "region": "us-east-1",
        "endpoint_overrides": ov,
        "settings": {**conns.SETTINGS_DEFAULTS, **settings},
        "aad_scope": "aws.conn.test",
    }


OV = [{"service": "sts", "region": "us-east-1", "url": "https://vpce-1.sts.example.com"}]
OV2 = [*OV, {"service": "rolesanywhere", "region": "us-east-1", "url": "https://ra.example.com"}]
CHANGED = [{"service": "sts", "region": "us-east-1", "url": "https://attacker.example.net"}]
AK = {"secret_access_key_enc": "ct1", "session_token_enc": "ct2"}
RA = {"ra_key_enc": "ct3"}


def _need(before: dict, fields: dict) -> list[str]:
    after = conns.merge(before, fields, SK)
    return conns.reentry_required(before, after, fields)


def test_changed_overrides_added_changed_removed_and_normalised() -> None:
    assert conns.changed_overrides(OV, OV2) == [("rolesanywhere", "us-east-1")]
    assert conns.changed_overrides(OV, CHANGED) == [("sts", "us-east-1")]
    assert conns.changed_overrides(OV2, OV) == []  # removal only
    assert conns.changed_overrides(OV2, []) == []
    same = [{"service": "sts", "region": "us-east-1", "url": "HTTPS://VPCE-1.sts.example.com/"}]
    assert conns.changed_overrides(OV, same) == []
    other_region = [{"service": "sts", "region": "eu-west-1", "url": OV[0]["url"]}]
    assert conns.changed_overrides(OV, other_region) == [("sts", "eu-west-1")]


def test_access_key_add_or_change_needs_the_stored_secrets() -> None:
    before = _row("access_key", OV, **AK)
    assert _need(before, {"endpoint_overrides": OV2}) == ["secret_access_key", "session_token"]
    assert _need(before, {"endpoint_overrides": CHANGED}) == [
        "secret_access_key",
        "session_token",
    ]
    assert _need(before, {"endpoint_overrides": CHANGED, "secret_access_key": "s"}) == [
        "session_token"
    ]
    # entered again, or the token cleared ("" = nothing stored any more)
    assert (
        _need(
            before, {"endpoint_overrides": CHANGED, "secret_access_key": "s", "session_token": "t"}
        )
        == []
    )
    assert (
        _need(
            before, {"endpoint_overrides": CHANGED, "secret_access_key": "s", "session_token": ""}
        )
        == []
    )
    # a stored key without a token: only the secret
    assert _need(
        _row("access_key", OV, secret_access_key_enc="c"), {"endpoint_overrides": OV2}
    ) == ["secret_access_key"]


def test_removal_unchanged_and_other_fields_need_nothing() -> None:
    before = _row("access_key", OV2, **AK)
    assert _need(before, {"endpoint_overrides": OV}) == []
    assert _need(before, {"endpoint_overrides": []}) == []
    assert _need(before, {"endpoint_overrides": list(reversed(OV2))}) == []
    assert _need(before, {"name": "y", "region": "eu-west-1", "proxy_mode": "direct"}) == []
    assert _need(before, {}) == []


def test_modes_without_stored_material_are_unaffected() -> None:
    assert _need(_row("default_chain", OV), {"endpoint_overrides": CHANGED}) == []
    # leftover secrets of another mode are not used by default_chain
    assert _need(_row("default_chain", OV, **AK, **RA), {"endpoint_overrides": CHANGED}) == []
    assert _need(_row("access_key", []), {"endpoint_overrides": CHANGED}) == []
    assert _need(_row("roles_anywhere", []), {"endpoint_overrides": CHANGED}) == []


def test_roles_anywhere_key_and_pending_csr_key() -> None:
    assert _need(_row("roles_anywhere", OV, **RA), {"endpoint_overrides": OV2}) == ["certificate"]
    assert _need(
        _row("roles_anywhere", OV, ra_csr_key_enc="k"), {"endpoint_overrides": CHANGED}
    ) == ["csr"]
    assert _need(_row("roles_anywhere", OV2, **RA), {"endpoint_overrides": OV}) == []


def test_switching_the_mode_back_does_not_dodge_the_rule() -> None:
    # step 1: away from access_key with a new override (the secret is not used: allowed)
    before = _row("access_key", OV, **AK)
    step1 = {"auth_mode": "default_chain", "endpoint_overrides": CHANGED}
    assert _need(before, step1) == []
    # step 2: back to access_key with the stored secret and the attacker's override
    mid = conns.merge(before, step1, SK)
    assert _need(mid, {"auth_mode": "access_key"}) == ["secret_access_key", "session_token"]
    assert (
        _need(mid, {"auth_mode": "access_key", "secret_access_key": "s", "session_token": ""}) == []
    )
    # without any override the default AWS endpoints are used: nothing to re-enter
    assert _need(_row("default_chain", [], **AK), {"auth_mode": "access_key"}) == []
    # same for a leftover Roles Anywhere key
    assert _need(_row("access_key", OV, **RA), {"auth_mode": "roles_anywhere"}) == ["certificate"]


# ---------------------------------------------------------------- API
@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


@pytest.fixture
async def env(rt: Runtime, admin: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch):
    await env_setup(rt, mock, monkeypatch)
    yield admin
    rt.aws.tests.clear()


def _refused(r: httpx.Response, fields: list[str]) -> None:
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == CODE
    assert [d["loc"] for d in err["details"]] == [["body", f] for f in fields]
    for f in fields:
        assert f in err["message"]
    assert SECRET not in r.text and TOKEN not in r.text


def _changed(mock: Any) -> list[dict[str, str]]:
    return [
        {"service": "sts", "region": "us-east-1", "url": EVIL},
        {"service": "rolesanywhere", "region": "us-east-1", "url": mock.url},
    ]


def _added(mock: Any) -> list[dict[str, str]]:
    return [*overrides(mock), {"service": "sts", "region": "eu-west-1", "url": EVIL}]


@requires_db
async def test_patch_access_key_add_change_remove(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    k = await create_ak(c, mock)
    url = f"/api/aws/connections/{k['id']}"
    # added override / changed URL without the secret -> 422, nothing stored
    _refused(await c.patch(url, json={"endpoint_overrides": _added(mock)}), ["secret_access_key"])
    _refused(await c.patch(url, json={"endpoint_overrides": _changed(mock)}), ["secret_access_key"])
    assert (await c.get(url)).json()["endpoint_overrides"] == overrides(mock)
    # the same overrides (other order, trailing slash) and other fields: no re-entry
    same = [{**o, "url": o["url"] + "/"} for o in reversed(overrides(mock))]
    r = await c.patch(url, json={"endpoint_overrides": same, "name": "Keys 2"})
    assert r.status_code == 200, r.text
    # with the secret in the same request -> 200
    r = await c.patch(url, json={"endpoint_overrides": _added(mock), "secret_access_key": SECRET})
    assert r.status_code == 200, r.text
    assert r.json()["endpoint_overrides"] == _added(mock) and r.json()["secret_access_key_set"]
    # removing overrides only (back to the AWS endpoints) -> 200 without the secret
    r = await c.patch(url, json={"endpoint_overrides": overrides(mock)})
    assert r.status_code == 200, r.text
    r = await c.patch(url, json={"endpoint_overrides": []})
    assert r.status_code == 200 and r.json()["endpoint_overrides"] == []


@requires_db
async def test_patch_session_token_must_be_entered_or_cleared(
    env: httpx.AsyncClient, mock: Any
) -> None:
    c = env
    k = await create_ak(c, mock, "Temp", access_key_id="ASIA" + AKID[4:], session_token=TOKEN)
    url = f"/api/aws/connections/{k['id']}"
    ov = _changed(mock)
    _refused(
        await c.patch(url, json={"endpoint_overrides": ov}), ["secret_access_key", "session_token"]
    )
    _refused(
        await c.patch(url, json={"endpoint_overrides": ov, "secret_access_key": SECRET}),
        ["session_token"],
    )
    r = await c.patch(
        url, json={"endpoint_overrides": ov, "secret_access_key": SECRET, "session_token": TOKEN}
    )
    assert r.status_code == 200 and r.json()["session_token_set"] is True, r.text
    r = await c.patch(
        url,
        json={"endpoint_overrides": overrides(mock), "secret_access_key": SECRET,
              "session_token": ""},
    )  # fmt: skip
    assert r.status_code == 200 and r.json()["session_token_set"] is False, r.text


@requires_db
async def test_patch_default_chain_unaffected_and_mode_switch_back(
    env: httpx.AsyncClient, mock: Any
) -> None:
    c = env
    d = await create(c, {"name": "Chain", "auth_mode": "default_chain", "region": "us-east-1"})
    r = await c.patch(f"/api/aws/connections/{d['id']}", json={"endpoint_overrides": _added(mock)})
    assert r.status_code == 200, r.text
    # access key -> default chain with a new override (allowed) -> back to access key (refused)
    k = await create_ak(c, mock)
    url = f"/api/aws/connections/{k['id']}"
    r = await c.patch(
        url, json={"auth_mode": "default_chain", "endpoint_overrides": _changed(mock)}
    )
    assert r.status_code == 200, r.text
    _refused(await c.patch(url, json={"auth_mode": "access_key"}), ["secret_access_key"])
    r = await c.patch(url, json={"auth_mode": "access_key", "secret_access_key": SECRET})
    assert r.status_code == 200, r.text


@requires_db
async def test_patch_roles_anywhere_certificate_and_csr(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    a = await create_ra(c, mock)
    url = f"/api/aws/connections/{a['id']}"
    _refused(await c.patch(url, json={"endpoint_overrides": _changed(mock)}), ["certificate"])
    r = await c.patch(url, json={"endpoint_overrides": [overrides(mock)[1]]})  # removal only
    assert r.status_code == 200, r.text
    # the documented way: delete the certificate, save, upload again
    assert (await c.delete(f"{url}/cert")).status_code == 204
    r = await c.patch(url, json={"endpoint_overrides": _changed(mock)})
    assert r.status_code == 200, r.text
    r = await c.post(
        f"{url}/cert",
        files={
            "file": ("c.pem", pki_file(mock, "leaf-rsa.pem")),
            "key": ("c.key", pki_file(mock, "leaf-rsa.key")),
        },
    )
    assert r.status_code == 200, r.text
    # a pending CSR key counts as stored material too
    b = await create_ra(c, mock, "Pending", cert="")
    r = await c.post(
        f"/api/aws/connections/{b['id']}/cert/csr",
        json={"common_name": "netmonitor.example.net", "key_type": "ec"},
    )
    assert r.status_code == 200, r.text
    _refused(
        await c.patch(f"/api/aws/connections/{b['id']}", json={"endpoint_overrides": _added(mock)}),
        ["csr"],
    )


@requires_db
async def test_test_endpoint_with_draft_overrides(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    k = await create_ak(c, mock)
    draft = {
        "name": "Keys",
        "auth_mode": "access_key",
        "region": "us-east-1",
        "proxy_mode": "direct",
        "access_key_id": AKID,
    }
    mock.reset()
    for ov in (_added(mock), _changed(mock)):
        r = await c.post(
            "/api/aws/connections/test",
            json={"connection_id": k["id"], "connection": {**draft, "endpoint_overrides": ov}},
        )
        _refused(r, ["secret_access_key"])
    assert mock.requests() == []  # nothing was sent anywhere
    # with the secret in the draft: the Test runs (the dead STS URL fails at `identity`)
    r = await c.post(
        "/api/aws/connections/test",
        json={
            "connection_id": k["id"],
            "connection": {
                **draft,
                "endpoint_overrides": _changed(mock),
                "secret_access_key": SECRET,
            },
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["ok"] is True
    # the saved overrides, or fewer of them: stored secrets are used as before
    for ov in (overrides(mock), [overrides(mock)[1]]):
        r = await c.post(
            "/api/aws/connections/test",
            json={"connection_id": k["id"], "connection": {**draft, "endpoint_overrides": ov}},
        )
        assert r.status_code == 200, r.text
    r = await c.post("/api/aws/connections/test", json={"connection_id": k["id"]})
    assert r.status_code == 200 and r.json()["ok"], r.text
    # an unsaved form carries its own secret: unaffected
    r = await c.post(
        "/api/aws/connections/test",
        json={"connection": {**draft, "endpoint_overrides": _changed(mock),
                             "secret_access_key": SECRET}},
    )  # fmt: skip
    assert r.status_code == 200, r.text


@requires_db
async def test_certificate_copy_only_to_the_source_endpoints(
    env: httpx.AsyncClient, mock: Any
) -> None:
    c = env
    a = await create_ra(c, mock, "A")
    b = await create_ra(c, mock, "B", cert="", endpoint_overrides=_changed(mock))
    r = await c.post(
        f"/api/aws/connections/{b['id']}/cert/copy", json={"from_connection_id": a["id"]}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == CODE, r.text
    assert r.json()["error"]["details"][0]["loc"] == ["body", "certificate"]
    assert (await c.get(f"/api/aws/connections/{b['id']}")).json()["certificate"] is None
    # fewer overrides than the source (default AWS endpoints) is fine
    r = await c.patch(f"/api/aws/connections/{b['id']}", json={"endpoint_overrides": []})
    assert r.status_code == 200, r.text
    r = await c.post(
        f"/api/aws/connections/{b['id']}/cert/copy", json={"from_connection_id": a["id"]}
    )
    assert r.status_code == 200, r.text
