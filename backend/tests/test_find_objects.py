"""[idea-S2] One Find for the whole system: `GET /api/search/objects`. Every infra area and
`cloud_inventory` OFF -> 409 (the Find page as before); each part only under its own feature;
an IP is matched exactly (devices, VM guest addresses, ESXi management address, the AWS IP index
through the flow views' own lookup), a name as a substring; the limit is bounded by a setting."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db
URL = "/api/search/objects"
T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
A = "111122223333"


async def _vsphere(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, int]:
    d = await make_device(admin, name="vc01", host="vc01.example.test")
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        for ref, type_, name, attrs, deleted in (
            (
                "vm-1",
                "vm",
                "web-1",
                {"ip": "10.0.1.10", "ips": ["10.0.1.10", "fe80::1"], "power": "poweredOn"},
                None,
            ),  # fmt: skip
            ("vm-2", "vm", "sql01", {"ip": "10.0.2.20", "ips": ["10.0.2.20", "10.0.9.9"]}, None),
            ("vm-3", "vm", "web-old", {"ip": "10.0.1.11"}, T0),  # removed: never found
            ("host-1", "host", "esx01", {"mgmt_ip": "10.0.0.5"}, None),
            ("ds-1", "datastore", "web-ds", {}, None),  # not a searched type
        ):
            await s.execute(
                text(
                    "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, "
                    "attributes, first_seen, last_seen, deleted_at) VALUES (:b, :d, :t, :r, :n, "
                    "CAST(:a AS jsonb), :fs, :fs, :del)"
                ),
                {
                    "b": b,
                    "d": d["id"],
                    "t": type_,
                    "r": ref,
                    "n": name,
                    "a": json.dumps(attrs),
                    "fs": T0,
                    "del": deleted,
                },  # fmt: skip
            )
        await s.commit()
    return {"device": d["id"]}


async def _aws(rt: Runtime) -> None:
    async with rt.sessionmaker() as s:
        for t in (
            "cloud_addresses",
            "cloud_resources",
            "cloud_accounts",
        ):  # not in the TRUNCATE list
            await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608
        await s.execute(
            text(
                "INSERT INTO cloud_accounts (account_id, name, regions) VALUES (:a, 'Prod', "
                "'{eu-west-1}')"
            ),  # fmt: skip
            {"a": A},
        )
        for t, rid, parent, name, data in (
            ("vpc", "vpc-1", None, "prod", {}),
            ("instance", "i-1", "subnet-1", "web-1", {}),
            ("eni", "eni-web", "subnet-1", None,
             {"instance_id": "i-1", "owner_kind": "ec2_instance", "owner_id": "i-1",
              "private_ips": [{"ip": "10.0.1.10", "primary": True}]}),
        ):  # fmt: skip
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "parent_id, "
                    "network, name, data) VALUES (:a, 'eu-west-1', :t, :r, :p, 'vpc-1', :n, "
                    "CAST(:d AS jsonb))"
                ),
                {"a": A, "t": t, "r": rid, "p": parent, "n": name, "d": json.dumps(data)},
            )
        await s.execute(
            text(
                "INSERT INTO cloud_addresses (ip, interface_id, origin, account_id, location, "
                "network, subnet, kind) VALUES ('10.0.1.10', 'eni-web', 'inventory', :a, "
                "'eu-west-1', 'vpc-1', 'subnet-1', 'private')"
            ),
            {"a": A},
        )
        await s.commit()


def _features(rt: Runtime, **on: bool) -> None:
    for k in ("infra_virtualization", "infra_servers", "cloud_inventory"):
        rt.features.values.pop(k, None)
    for k, v in on.items():
        rt.features.values[k] = v


async def test_off_is_409_and_nothing_read(rt: Runtime, viewer: httpx.AsyncClient) -> None:
    """No infrastructure in use and `cloud_inventory` OFF ([1.11 stage D]: no area toggle):
    `409` naming `cloud_inventory`; the Find page searches MAC / IP as before."""
    _features(rt)
    r = await viewer.get(URL, params={"q": "web"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    feats = {d["feature"] for d in r.json()["error"]["details"]}
    assert feats == {"cloud_inventory"}


async def test_ip_finds_every_kind(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    await _vsphere(rt, admin)
    await _aws(rt)
    dev = await make_device(admin, name="web-1-mgmt", host="10.0.1.10")
    try:
        _features(rt, infra_virtualization=True, cloud_inventory=True)
        r = await viewer.get(URL, params={"q": " 10.0.1.10 "})
        assert r.status_code == 200, r.text
        got = r.json()
        assert got["query"] == {"q": "10.0.1.10", "ip": "10.0.1.10"}
        p = got["parts"]
        assert [d["id"] for d in p["devices"]["items"]] == [dev["id"]]
        assert [(o["type"], o["name"], o["ip"]) for o in p["vsphere"]["items"]] == [
            ("vm", "web-1", "10.0.1.10")
        ]
        assert p["vsphere"]["items"][0]["power_state"] == "poweredOn"
        cloud = p["cloud"]["items"]
        assert len(cloud) == 1 and cloud[0]["owner_id"] == "i-1" and cloud[0]["name"] == "web-1"
        assert cloud[0]["vpc_id"] == "vpc-1" and cloud[0]["subnet_id"] == "subnet-1"
        # a secondary guest address and an ESXi management address
        r = await viewer.get(URL, params={"q": "10.0.9.9"})
        assert [o["name"] for o in r.json()["parts"]["vsphere"]["items"]] == ["sql01"]
        r = await viewer.get(URL, params={"q": "10.0.0.5"})
        items = r.json()["parts"]["vsphere"]["items"]
        assert [(o["type"], o["ip"]) for o in items] == [("host", "10.0.0.5")]
        # a removed VM is never found
        r = await viewer.get(URL, params={"q": "10.0.1.11"})
        assert r.json()["parts"]["vsphere"]["items"] == []
    finally:
        _features(rt)


async def test_name_and_each_part_under_its_feature(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.infra.bindings import service as svc

    await _vsphere(rt, admin)
    await _aws(rt)
    try:
        _features(rt, cloud_inventory=True)  # [1.11 stage D] the vsphere part is always there
        r = await viewer.get(URL, params={"q": "WEB"})
        assert r.status_code == 200, r.text
        p = r.json()["parts"]
        assert [o["name"] for o in p["vsphere"]["items"]] == ["web-1"]
        assert [(c["type"], c["name"]) for c in p["cloud"]["items"]] == [("instance", "web-1")]
        _features(rt)  # AWS OFF, infrastructure in use: no cloud part
        monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
        p = (await viewer.get(URL, params={"q": "web"})).json()["parts"]
        assert "cloud" not in p
        # VMs and hosts only (the datastore "web-ds" is not searched), removed ones never
        assert [o["name"] for o in p["vsphere"]["items"]] == ["web-1"]
        # a LIKE wildcard is a literal character
        p = (await viewer.get(URL, params={"q": "w%b"})).json()["parts"]
        assert p["vsphere"]["items"] == [] and p["devices"]["items"] == []
    finally:
        _features(rt)


async def test_windows_server_mark(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await make_device(admin, name="srv-win01", host="srv-win01.example.test")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("INSERT INTO infra_winrm_hosts (device_id, os_caption) VALUES (:d, :c)"),
            {"d": d["id"], "c": "Microsoft Windows Server 2022 Standard"},
        )
        await s.commit()
    try:
        # [1.11 stage D] no infra_servers toggle: the mark is always read
        _features(rt, cloud_inventory=True)
        items = (await viewer.get(URL, params={"q": "win01"})).json()["parts"]["devices"]["items"]
        assert items[0]["windows_server"] is True and "2022" in items[0]["os"]
    finally:
        _features(rt)


async def test_limits(rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    for i in range(3):
        await make_device(admin, name=f"edge-{i}", host=f"edge-{i}.example.test")
    try:
        _features(rt, cloud_inventory=True)
        part = (await viewer.get(URL, params={"q": "edge", "limit": 2})).json()["parts"]["devices"]
        assert len(part["items"]) == 2 and part["truncated"] is True
        part = (await viewer.get(URL, params={"q": "edge", "limit": 3})).json()["parts"]["devices"]
        assert len(part["items"]) == 3 and part["truncated"] is False
        assert (await viewer.get(URL, params={"q": "e"})).status_code == 422  # too short
        r = await viewer.get(URL, params={"q": "edge", "limit": 1_000_000_000})
        assert r.status_code == 422 and "infra_view_max_rows" in r.text  # the setting bounds it
    finally:
        _features(rt)


async def test_viewer_token_and_anonymous(rt: Runtime, client: httpx.AsyncClient) -> None:
    _features(rt, cloud_inventory=True)
    try:
        assert (await client.get(URL, params={"q": "web"})).status_code in (401, 403)
    finally:
        _features(rt)
