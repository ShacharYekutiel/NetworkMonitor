"""[1.11 stage B] One device-kind field (owner decision H8, `netmon.links.kind`): the mapping
table from the two 1.10 fields, the dual-write of a manual kind, "manual wins" over discovery,
the 1.10 writers keeping the kind in step, and the kind API (auth, no secrets)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.links import kind as k
from tests.conftest import make_device, requires_db


def ident(cls: str | None, vendor: str | None = None, **kw: Any) -> dict[str, Any]:
    return {
        "device_class": cls,
        "vendor": vendor,
        "model": None,
        "confidence": "high",
        "classified_by": "snmp",
        "suggested_template": "generic_ping",
        "snmp_ok": True,
        "sys_object_id": None,
        "sys_descr": None,
        "open_ports": [],
        "fingerprint": None,
        "identified_at": "2026-12-26T10:00:00Z",
        **kw,
    }


# (infra_kind, identity class, vendor, detected class) -> (kind, ambiguous)
MAPPING = [
    # no infra_kind: the discovered class (a firewall vendor's router: firewall)
    (None, None, None, None, "unknown", False),
    (None, "router", "cisco", None, "router", False),
    (None, "router", "fortinet", None, "firewall", False),
    (None, "router", "paloalto", None, "firewall", False),
    (None, "router", "checkpoint", None, "firewall", False),
    (None, "router", "pfsense", None, "firewall", False),
    (None, "router", "opnsense", None, "firewall", False),
    (None, "switch", "fortinet", None, "switch", False),
    (None, "switch", None, None, "switch", False),
    (None, "access_point", None, None, "access_point", False),
    (None, "printer", None, None, "printer", False),
    (None, "nas", None, None, "nas", False),
    (None, "server", None, None, "server", False),
    (None, "workstation", None, None, "workstation", False),
    (None, "unknown", None, None, "unknown", False),
    (None, "toaster", None, None, "unknown", False),
    # never identified: the port inventory's detected class
    (None, None, None, "switch", "switch", False),
    # infra_kind with an agreeing (or unknown) class wins
    ("server", None, None, None, "server", False),
    ("server", "server", None, None, "server", False),
    ("server", "unknown", None, None, "server", False),
    ("hypervisor", "server", None, None, "hypervisor", False),
    ("vm", "server", None, None, "vm", False),
    ("vm", "workstation", None, None, "vm", False),
    ("storage", "nas", None, None, "storage", False),
    ("storage", "server", None, None, "storage", False),
    ("bmc", None, None, None, "bmc", False),
    ("bmc", "unknown", None, None, "bmc", False),
    ("service", None, None, None, "service", False),
    # a class that contradicts infra_kind: ambiguous -> unknown
    ("server", "switch", None, None, "unknown", True),
    ("server", "printer", None, None, "unknown", True),
    ("hypervisor", "router", None, None, "unknown", True),
    ("vm", "router", "fortinet", None, "unknown", True),
    ("storage", "switch", None, None, "unknown", True),
    ("bmc", "server", None, None, "unknown", True),
    ("service", "server", None, None, "unknown", True),
    ("server", None, None, "switch", "unknown", True),
    ("bogus", None, None, None, "unknown", True),
]


@pytest.mark.parametrize(("infra", "cls", "vendor", "detected", "want", "amb"), MAPPING)
def test_mapping_table(
    infra: str | None, cls: str | None, vendor: str | None, detected: str | None, want: str,
    amb: bool,
) -> None:  # fmt: skip
    identity = ident(cls, vendor) if cls is not None else None
    assert k.derive(infra, identity, detected) == (want, amb)


def test_dual_write_table_and_round_trip() -> None:
    """Every kind writes an infra_kind / class pair 1.10 accepts; every kind but `firewall`
    comes back from its own pair (a firewall reads as a router there)."""
    from netmon.schemas import InfraKind
    from netmon.schemas.ports import DeviceClass

    infra_ok = set(InfraKind.__args__)  # type: ignore[attr-defined]
    class_ok = set(DeviceClass.__args__)  # type: ignore[attr-defined]
    assert set(k.LEGACY) == set(k.KINDS)
    assert len(k.KINDS) == 14
    for kind in k.KINDS:
        infra, cls = k.legacy_of(kind)
        assert infra is None or infra in infra_ok, kind
        assert cls in class_ok, kind
        back = k.derive(infra, ident(cls))[0]
        assert back == ("router" if kind == "firewall" else kind), kind


def test_frozen_copy_in_migration_equals_live() -> None:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config
    from tests.conftest import revision_of

    rev, _ = revision_of("DEVICE-KIND")
    mod = ScriptDirectory.from_config(_alembic_config()).get_revision(rev).module
    assert tuple(mod.KINDS) == k.KINDS
    assert mod.FIREWALL_VENDORS == k.FIREWALL_VENDORS
    assert mod.COMPATIBLE == k.COMPATIBLE
    assert {x: mod.LEGACY_CLASS[x] for x in k.KINDS} == {x: k.legacy_of(x)[1] for x in k.KINDS}
    for infra, cls, vendor, detected, *_ in MAPPING:
        identity = ident(cls, vendor) if cls is not None else None
        assert mod.derive(infra, identity, detected) == k.derive(infra, identity, detected)


# ------------------------------------------------------------------ API and the 1.10 writers
async def _kind(c: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await c.get(f"/api/devices/{device_id}/kind")
    assert r.status_code == 200, r.text
    return r.json()


async def _identify(
    c: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, device_id: int, got: dict[str, Any]
) -> dict[str, Any]:
    """The 1.10 re-identify (POST …/identify) with the probe replaced (no network)."""
    import netmon.discovery.identify as identify_mod

    async def fake(rt: Any, host: str, creds: Any) -> dict[str, Any]:
        return dict(got)

    monkeypatch.setattr(identify_mod, "identify_device", fake)
    r = await c.post(f"/api/devices/{device_id}/identify")
    assert r.status_code == 200, r.text
    return (await c.get(f"/api/devices/{device_id}")).json()


@requires_db
async def test_discovery_fills_the_kind(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = await make_device(admin, name="fw1")
    assert (await _kind(admin, d["id"]))["kind"] == "unknown"
    assert "kind" not in d and "kind_source" not in d  # the Device object is unchanged
    dev = await _identify(admin, monkeypatch, d["id"], ident("router", "fortinet"))
    assert dev["identity"]["device_class"] == "router"  # 1.10 identity as discovery found it
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"], got["detected"]) == ("firewall", "discovery", "firewall")
    await _identify(admin, monkeypatch, d["id"], ident("switch"))
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"]) == ("switch", "discovery")
    assert got["kinds"] == list(k.KINDS)


@requires_db
async def test_manual_wins_and_dual_writes(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    d = await make_device(admin, name="h1")
    await _identify(admin, monkeypatch, d["id"], ident("switch"))
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "hypervisor"})
    assert r.status_code == 200, r.text
    assert (r.json()["kind"], r.json()["source"]) == ("hypervisor", "manual")
    dev = (await admin.get(f"/api/devices/{d['id']}")).json()
    assert dev["infra_kind"] == "hypervisor"  # dual-write: both old fields
    assert dev["identity"]["device_class"] == "server"
    # a re-identify keeps the manual kind (and its class in the identity)
    dev = await _identify(admin, monkeypatch, d["id"], ident("router", "cisco"))
    assert dev["identity"]["device_class"] == "server" and dev["infra_kind"] == "hypervisor"
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"], got["detected"]) == ("hypervisor", "manual", "router")
    # a network kind clears infra_kind; firewall writes router into the identity
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "firewall"})
    dev = (await admin.get(f"/api/devices/{d['id']}")).json()
    assert "infra_kind" not in dev and dev["identity"]["device_class"] == "router"
    # back to discovery: derived from the fields as they are now
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": None})
    assert (r.json()["kind"], r.json()["source"]) == ("router", "discovery")
    audit = (await admin.get("/api/audit", params={"action": "device.update"})).json()["items"]
    assert any("kind" in (a.get("changes") or {}) for a in audit), audit
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "toaster"})
    assert r.status_code == 422
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "vm", "x": 1})
    assert r.status_code == 422


@requires_db
async def test_110_infra_kind_writes_keep_the_kind_in_step(admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="srv", infra_kind="server")
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"]) == ("server", "infra")
    r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": "vm"})
    assert r.status_code == 200, r.text
    assert (await _kind(admin, d["id"]))["kind"] == "vm"
    r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": None})
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"]) == ("unknown", "discovery")
    # a manual kind followed by a 1.10 infra_kind write: the latest choice wins
    await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "nas"})
    await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": "storage"})
    got = await _kind(admin, d["id"])
    assert (got["kind"], got["source"]) == ("storage", "infra")
    # a PATCH of another field changes nothing
    await admin.patch(f"/api/devices/{d['id']}", json={"description": "x"})
    assert (await _kind(admin, d["id"]))["kind"] == "storage"


@requires_db
async def test_kind_auth_and_no_secrets(
    app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await make_device(
        admin,
        name="snmp1",
        snmp_credentials={"version": "v2c", "community": "very-secret-community"},
    )
    r = await viewer.get(f"/api/devices/{d['id']}/kind")
    assert r.status_code == 200, r.text
    assert "very-secret-community" not in r.text
    r = await viewer.put(f"/api/devices/{d['id']}/kind", json={"kind": "switch"})
    assert r.status_code == 403
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anon:
        assert (await anon.get(f"/api/devices/{d['id']}/kind")).status_code == 401
        r = await anon.put(f"/api/devices/{d['id']}/kind", json={"kind": "switch"})
        assert r.status_code == 401
    r = await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "switch"})
    assert r.status_code == 200 and "very-secret-community" not in r.text
    assert (await admin.get("/api/devices/999999/kind")).status_code == 404
