"""[infra-S6] The network lead's Kerberos short-name decision, backend half
(`netmon/infra/bindings/kerberos_hosts.py`): the bind's dry run and apply carry the warning code
`kerberos_short_hostname` in `warnings` when a Kerberos binding (WinRM / db / psrp with Kerberos)
targets a short host name (no dot, not an IP literal); never blocking."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.infra.bindings import kerberos_hosts as kh
from tests.conftest import make_device, requires_db

CODE = "kerberos_short_hostname"


@pytest.mark.parametrize(
    ("host", "short"),
    [
        ("exch01", True),
        ("EXCH01.", True),
        ("localhost", True),
        ("exch01.corp.example", False),
        ("192.0.2.5", False),
        ("::1", False),
        ("[fe80::1]", False),
        ("fe80::1", False),
        ("", False),
        (None, False),
    ],
)
def test_short_name(host: str | None, short: bool) -> None:
    assert kh.is_short_name(host) is short


def test_uses_kerberos() -> None:
    assert kh.uses_kerberos("winrm", {}) and kh.uses_kerberos("winrm", {"auth": "kerberos"})
    assert not kh.uses_kerberos("winrm", {"auth": "ntlm"})
    assert kh.uses_kerberos("db", {"auth": "kerberos"})
    assert not kh.uses_kerberos("db", {}) and not kh.uses_kerberos("db", {"auth": "sql"})
    assert kh.uses_kerberos("psrp", {})
    assert not kh.uses_kerberos("http", {"auth": "kerberos"})


@pytest.fixture
async def servers(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """`infra_servers` ON; the WinRM session and the privilege check stubbed (nothing is
    contacted: the warning comes from the stored credential and the device's host only)."""
    from netmon.infra import kinds
    from netmon.infra.privileges import check

    class Sess:
        async def open(self, ref: Any, secret: Any) -> None:
            pass

        async def close(self) -> None:
            pass

    async def checker(_s: Any) -> dict[str, Any]:
        return {"state": "exact", "method": "check_access", "excess": [], "digest": "a" * 64}

    real_get = kinds.get
    monkeypatch.setattr(
        kinds, "get",
        lambda k: dataclasses.replace(real_get(k), session_factory=Sess)
        if real_get(k) is not None and real_get(k).source == "winrm" else real_get(k),
    )  # fmt: skip
    monkeypatch.setattr(check, "winrm_checker", lambda: checker)
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _server(admin: httpx.AsyncClient, name: str, host: str, **cred: Any) -> int:
    d = await make_device(admin, name=name, host=host, infra_kind="server")
    body = {"auth": "kerberos", "username": "svc-read@CORP.EXAMPLE", "password": "pw-1234567890",
            "kdc": ["dc1.corp.example"], **cred}  # fmt: skip
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/winrm", json={"credentials": body}
    )
    assert r.status_code == 200, r.text
    return int(d["id"])


async def _preview(admin: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    body = {"template_id": "windows_server", "dry_run": True}
    r = await admin.post(f"/api/devices/{device_id}/bindings", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


@requires_db
async def test_short_host_warns_at_preview_and_apply(servers: httpx.AsyncClient) -> None:
    admin = servers
    short = await _server(admin, "exch01", "exch01")
    pv = await _preview(admin, short)
    assert pv["warnings"].count(CODE) == 1  # the code itself, beside the English lines
    # apply: the binding is created (never blocked), the 201 says it too
    r = await admin.post(f"/api/devices/{short}/bindings", json={"template_id": "windows_server"})
    assert r.status_code == 201, r.text
    assert r.json()["warnings"] == [CODE]
    # a params dry run of the existing binding says it as well
    bid = r.json()["id"]
    r = await admin.patch(f"/api/bindings/{bid}", json={"params": {}, "dry_run": True})
    assert r.status_code == 200, r.text
    assert CODE in r.json()["warnings"]


@requires_db
@pytest.mark.parametrize(
    ("host", "cred"),
    [
        ("exch02.corp.example", {}),  # an FQDN
        ("192.0.2.60", {"spn_host": "exch02.corp.example"}),  # an IP with its SPN host
        ("exch02", {"spn_host": "exch02.corp.example"}),  # the SPN host is what Kerberos uses
        ("exch02", {"auth": "basic", "kdc": None}),  # not Kerberos
    ],
)
async def test_no_warning(servers: httpx.AsyncClient, host: str, cred: dict[str, Any]) -> None:
    admin = servers
    dev = await _server(admin, "srv-ok", host, **cred)
    assert CODE not in (await _preview(admin, dev))["warnings"]
    r = await admin.post(f"/api/devices/{dev}/bindings", json={"template_id": "windows_server"})
    assert r.status_code == 201, r.text
    assert r.json()["warnings"] == []


@requires_db
async def test_short_spn_host_warns(servers: httpx.AsyncClient) -> None:
    dev = await _server(servers, "srv-spn", "srv3.corp.example", spn_host="srv3")
    assert CODE in (await _preview(servers, dev))["warnings"]


@requires_db
async def test_no_credential_no_warning(servers: httpx.AsyncClient) -> None:
    d = await make_device(servers, name="bare", host="bare", infra_kind="server")
    assert CODE not in (await _preview(servers, int(d["id"])))["warnings"]


async def test_db_and_psrp_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """`db` with Kerberos: the device's host (or `spn_host`); `psrp`: each member server's host
    (the cmdlets run there, not on the organisation device)."""
    from types import SimpleNamespace

    from netmon.infra import credentials as cr

    stored: dict[str, dict[str, Any] | None] = {}
    members: list[Any] = []

    async def resolve_device(_s: Any, _d: Any, kind: str) -> Any:
        h = SimpleNamespace(kind=kind) if stored.get(kind) is not None else None
        return SimpleNamespace(handle=h)

    async def open_plain(_s: Any, h: Any) -> Any:
        return stored[h.kind]

    async def psrp_members(_s: Any, _org: int) -> list[Any]:
        return list(members)

    monkeypatch.setattr(cr, "resolve_device", resolve_device)
    monkeypatch.setattr(cr, "open_handle_plain", open_plain)
    monkeypatch.setattr(cr, "psrp_members", psrp_members)

    def snap(source: str) -> dict[str, Any]:
        return {"queries": [{"id": "q", "source": source}]}

    dev = SimpleNamespace(id=7, host="sql01")
    stored["db"] = {"auth": "kerberos"}
    assert await kh.short_host_warnings(None, dev, snap("db")) == [CODE]
    stored["db"] = {"auth": "kerberos", "spn_host": "sql01.corp.example"}
    assert await kh.short_host_warnings(None, dev, snap("db")) == []
    stored["db"] = {"auth": "sql"}
    assert await kh.short_host_warnings(None, dev, snap("db")) == []

    org = SimpleNamespace(id=9, host="exchange-org")  # the org device's own host is not used
    stored["psrp"] = {"username": "svc@CORP.EXAMPLE"}
    assert await kh.short_host_warnings(None, org, snap("psrp")) == []  # no members yet
    members[:] = [SimpleNamespace(id=1, name="EX1", host="ex1.corp.example")]
    assert await kh.short_host_warnings(None, org, snap("psrp")) == []
    members.append(SimpleNamespace(id=2, name="EX2", host="ex2"))
    assert await kh.short_host_warnings(None, org, snap("psrp")) == [CODE]
    stored["psrp"] = None  # no psrp credential: nothing to say
    assert await kh.short_host_warnings(None, org, snap("psrp")) == []
