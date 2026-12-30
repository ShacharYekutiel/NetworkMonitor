"""[idea-S4] Connection health (`GET /api/connection-health`; no toggle of its own: on while an
infra area or cloud_inventory is ON, 409 otherwise like the other gated routes): read only from what
is stored; one `health` per row; each part only while its own feature is ON; the credential named
by its profile (or "manual"); paused credentials; no secret."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db
URL = "/api/connection-health"
PW = "health-pw-for-tests-only"  # test credential, never a real one


@pytest.fixture
async def health(rt: Runtime) -> AsyncIterator[None]:
    rt.features.values["cloud_inventory"] = True  # one of the features that turn the page on
    try:
        yield
    finally:
        for f in ("infra_servers", "cloud_inventory"):
            rt.features.values.pop(f, None)


async def test_off_is_409(rt: Runtime, viewer: httpx.AsyncClient) -> None:
    for f in ("infra_servers", "cloud_inventory"):
        rt.features.values.pop(f, None)
    r = await viewer.get(URL)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    # the same answer as Find across the system (the other route on these features)
    other = await viewer.get("/api/search/objects", params={"q": "web"})
    assert r.json()["error"]["details"] == other.json()["error"]["details"]


async def test_anonymous(client: httpx.AsyncClient) -> None:
    assert (await client.get(URL)).status_code in (401, 403)


async def test_on_with_nothing(
    rt: Runtime, viewer: httpx.AsyncClient, health: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra.bindings import service as svc

    rt.features.values.pop("cloud_inventory", None)
    # infrastructure in use alone turns it on too ([1.11 stage D]: no area toggle)
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
    r = await viewer.get(URL)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["cloud_connections"] == [] and "cloud_accounts" not in got
    assert got["infra"] == [] and got["paused_credentials"] == []
    assert got["summary"] == {"ok": 0, "failing": 0, "paused": 0, "disabled": 0, "unknown": 0}


async def _seed(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, Any]:
    rt.features.values["infra_servers"] = True
    p = await admin.post(
        "/api/connection-profiles",
        json={"kind": "winrm", "name": "svc-win", "credentials": {"username": "u@corp.example",
                                                                   "password": PW}},
    )  # fmt: skip
    assert p.status_code == 201, p.text
    pid = p.json()["id"]
    d1 = await make_device(admin, name="srv1", host="srv1.example.test")
    d2 = await make_device(admin, name="srv2", host="srv2.example.test")
    d3 = await make_device(admin, name="vc01", host="vc01.example.test")
    async with rt.sessionmaker() as s:
        for t in ("cloud_addresses", "cloud_resources", "cloud_accounts"):
            await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608 - not in the TRUNCATE list
        await s.execute(text("DELETE FROM cloud_connections"))
        await s.execute(text("DELETE FROM infra_credential_backoff"))
        for dev, source, state, ref, err, fails in (
            (d1["id"], "winrm", "ok", f"profile:{pid}", None, 0),
            (d2["id"], "winrm", "failed", f"profile:{pid}", "Access is denied", 2),
            (d3["id"], "vsphere", "backoff", "node:77", "InvalidLogin", 5),
        ):
            await s.execute(
                text(
                    "INSERT INTO infra_collection_state (device_id, source, state, "
                    "last_success_at, last_attempt_at, error_class, error, auth_failures, "
                    "backoff_until, credential_ref) VALUES (:d, :s, :st, now(), now(), "
                    ":ec, :e, :f, CASE WHEN :st = 'backoff' THEN now() + interval '1 hour' END, "
                    ":r)"
                ),
                {
                    "d": dev,
                    "s": source,
                    "st": state,
                    "ec": "auth" if err else None,
                    "e": err,
                    "f": fails,
                    "r": ref,
                },  # fmt: skip
            )
        await s.execute(
            text(
                "INSERT INTO infra_credential_backoff (credential_ref, paused_until, "
                "failed_targets, since) VALUES (:r, now() + interval '1 hour', 3, now())"
            ),
            {"r": f"profile:{pid}"},
        )
        for acct, name, enabled, status in (
            ("111122223333", "Prod", True, {"last_refresh": "2026-12-10T10:00:00Z"}),
            ("444455556666", "Dev", True, {"error": "AccessDenied"}),
            ("777788889999", "Old", False, {}),
        ):
            await s.execute(
                text(
                    "INSERT INTO cloud_accounts (account_id, name, regions, enabled, status) "
                    "VALUES (:a, :n, '{eu-west-1}', :e, CAST(:s AS jsonb))"
                ),
                {"a": acct, "n": name, "e": enabled, "s": json.dumps(status)},
            )
        await s.execute(
            text(
                "INSERT INTO cloud_connections (name, auth_mode, region, aad_scope, last_test) "
                "VALUES ('main', 'access_key', 'eu-west-1', 'scope-test', CAST(:t AS jsonb))"
            ),
            {
                "t": json.dumps(
                    {
                        "ok": False,
                        "at": "2026-12-10T09:00:00Z",
                        "error_code": "ExpiredToken",
                        "by": "admin",
                    }
                )
            },  # fmt: skip
        )
        await s.commit()
    return {"profile": pid, "d1": d1["id"], "d2": d2["id"], "d3": d3["id"]}


async def test_every_part(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    health: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.infra.bindings import service as svc

    ids = await _seed(rt, admin)
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)  # [1.11 stage D] in use
    rt.features.values["cloud_inventory"] = True
    r = await viewer.get(URL)
    assert r.status_code == 200, r.text
    got = r.json()
    assert PW not in r.text
    conn = got["cloud_connections"]
    assert [(c["name"], c["health"]) for c in conn] == [("main", "failing")]
    assert conn[0]["last_test"] == {
        "ok": False,
        "at": "2026-12-10T09:00:00Z",
        "error_code": "ExpiredToken",
    }
    assert "by" not in json.dumps(conn[0]["last_test"])  # only what the page shows
    assert conn[0]["certificate"] is None and conn[0]["password_expires_at"] is None
    assert [(a["name"], a["health"]) for a in got["cloud_accounts"]] == [
        ("Dev", "failing"),
        ("Old", "disabled"),
        ("Prod", "ok"),
    ]
    assert got["cloud_accounts"][0]["error_code"] == "AccessDenied"
    infra = {(x["device_id"], x["source"]): x for x in got["infra"]}
    ok = infra[(ids["d1"], "winrm")]
    assert ok["health"] == "ok" and ok["credential"] == {"kind": "profile", "name": "svc-win"}
    bad = infra[(ids["d2"], "winrm")]
    assert bad["health"] == "failing" and bad["error"] == "Access is denied"
    assert bad["auth_failures"] == 2
    paused = infra[(ids["d3"], "vsphere")]
    assert paused["health"] == "paused" and paused["backoff_until"]
    assert paused["credential"] == {"kind": "manual", "name": None}
    assert got["paused_credentials"][0]["credential"]["name"] == "svc-win"
    assert got["paused_credentials"][0]["failed_targets"] == 3
    assert got["summary"] == {"ok": 2, "failing": 3, "paused": 1, "disabled": 1, "unknown": 0}


async def test_parts_follow_their_features(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, health: None
) -> None:
    await _seed(rt, admin)
    # [1.11 stage D] no infrastructure in use (no link, no detached sensor), cloud_inventory ON
    rt.features.values.pop("infra_servers", None)
    got = (await viewer.get(URL)).json()
    assert "infra" not in got and "paused_credentials" not in got
    assert len(got["cloud_connections"]) == 1 and len(got["cloud_accounts"]) == 3
    assert got["summary"]["failing"] == 2
