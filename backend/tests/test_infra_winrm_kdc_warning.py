"""[infra-S3] api.md (b7346f3): winrm credential responses (profile and node credential, GET and
PUT) always carry `warnings`; `kdc_required_with_sso` when the credential uses Kerberos, names no
KDC and SSO Kerberos's krb5.conf is in force (DNS KDC lookup off for the process). The save
still succeeds."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon import kerberos_conf as kc
from netmon.infra import credentials as cr
from tests.conftest import make_device, requires_db

PW = "winrm-kdc-test-only"


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    kc.reset()
    yield
    kc.reset()


def test_predicate() -> None:
    cases = [
        ({"auth": "kerberos", "kdc": []}, True),
        ({"kdc": None}, True),  # kerberos is the default auth
        ({"auth": "kerberos", "kdc": ["  "]}, True),
        ({"auth": "kerberos", "kdc": ["dc1.corp.example"]}, False),
        ({"auth": "ntlm"}, False),
        ({"auth": "basic"}, False),
        ({"auth": "certificate"}, False),
        ({"auth": "service_identity"}, False),
    ]
    for plain, _want in cases:  # SSO not in force: never
        assert kc.kdc_required_with_sso(plain) is False
        assert cr.winrm_warnings(plain) == []
    kc._state.sso_realms = ["EXAMPLE.NET"]  # noqa: SLF001 - as write_sso sets it
    for plain, want in cases:
        assert kc.kdc_required_with_sso(plain) is want, plain
        assert cr.winrm_warnings(plain) == (["kdc_required_with_sso"] if want else [])
    kc.clear_sso()
    assert cr.winrm_warnings({"auth": "kerberos"}) == []


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_profile_and_node_responses(
    rt: Any, servers: httpx.AsyncClient, tmp_path: Path
) -> None:
    admin = servers
    creds = {"username": "svc@CORP.EXAMPLE", "password": PW}
    # SSO not in force: always present, empty
    r = await admin.post(
        "/api/connection-profiles", json={"kind": "winrm", "name": "k0", "credentials": creds}
    )
    assert r.status_code == 201, r.text
    assert r.json()["credentials"]["warnings"] == []
    kc.write_sso(tmp_path / "run", ["EXAMPLE.NET"])  # SSO's acceptor started
    r = await admin.post(
        "/api/connection-profiles", json={"kind": "winrm", "name": "k1", "credentials": creds}
    )
    assert r.status_code == 201, r.text  # the save still succeeds
    pid = r.json()["id"]
    assert r.json()["credentials"]["warnings"] == ["kdc_required_with_sso"]
    got = (await admin.get(f"/api/connection-profiles/{pid}")).json()
    assert got["credentials"]["warnings"] == ["kdc_required_with_sso"]
    r = await admin.patch(
        f"/api/connection-profiles/{pid}", json={"credentials": {"kdc": ["dc1.corp.example"]}}
    )
    assert r.status_code == 200 and r.json()["credentials"]["warnings"] == []
    # node credential: PUT and GET
    d = await make_device(admin, name="srv-kdc", host="192.0.2.20")
    url = f"/api/devices/{d['id']}/node-credentials"
    r = await admin.put(f"{url}/winrm", json={"credentials": creds})
    assert r.status_code == 200, r.text
    assert r.json()["credentials"]["warnings"] == ["kdc_required_with_sso"]
    item = next(i for i in (await admin.get(url)).json()["items"] if i["kind"] == "winrm")
    assert item["credentials"]["warnings"] == ["kdc_required_with_sso"]
    # NTLM is refused at save while infra_ntlm_allowed is OFF (422 ntlm_disabled): allow it here
    r = await admin.put(f"{url}/winrm", json={"credentials": {"auth": "ntlm"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "ntlm_disabled", r.text
    await admin.put("/api/settings", json={"infra_ntlm_allowed": True})
    try:
        r = await admin.put(f"{url}/winrm", json={"credentials": {"auth": "ntlm"}})
        assert r.status_code == 200 and r.json()["credentials"]["warnings"] == []
    finally:
        await admin.put("/api/settings", json={"infra_ntlm_allowed": False})
    # other kinds carry no `warnings`
    r = await admin.post(
        "/api/connection-profiles",
        json={"kind": "http_api", "name": "h", "credentials": {"auth": "none"}},
    )
    assert r.status_code == 201 and "warnings" not in r.json()["credentials"]
