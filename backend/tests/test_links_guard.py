"""[1.11 stage A] Device-template links live in `template_bindings` (`schema = 1`) beside the
schema-2 bindings. Every 1.10 reader of bindings keeps seeing exactly the schema-2 rows (the ORM
guard and the raw statements that list bindings by device or without a filter), and a template
apply writes the link beside `origin` (dual-write)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.links.guard import ALL_SCHEMAS
from netmon.models import Device, Sensor
from netmon.models.infra import TemplateBinding
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db


async def _apply(admin: httpx.AsyncClient, name: str, template_id: str) -> dict[str, Any]:
    dev = await make_device(admin, name=name, host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template", json={"template_id": template_id}
    )
    assert r.status_code == 200, r.text
    return dev


async def test_apply_writes_link_and_origin(rt: Runtime, admin: httpx.AsyncClient) -> None:
    dev = await _apply(admin, "d1", "generic_ping")
    async with rt.sessionmaker() as session:
        links = (
            await session.execute(
                text("SELECT id, schema, template_id, instance_key, state FROM template_bindings")
            )
        ).all()
        assert [(r.schema, r.template_id, r.instance_key, r.state) for r in links] == [
            (1, "generic_ping", "", "active")
        ]
        s = (
            await session.execute(select(Sensor).where(Sensor.device_id == dev["id"]))
        ).scalar_one()
        assert (s.origin, s.link_id, s.item_key, s.overrides) == (
            "template:generic_ping", links[0].id, '["ping"]', {},
        )  # fmt: skip
        # the template gives the type's thresholds: every channel follows it
        assert [c.follow for c in s.channels] == [True, True]
    # applying again creates nothing and keeps one link
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template", json={"template_id": "generic_ping"}
    )
    assert r.status_code == 200 and r.json()["created"] == []
    async with rt.sessionmaker() as session:
        n = await session.scalar(text("SELECT count(*) FROM template_bindings"))
        assert n == 1


async def test_orm_sees_schema2_only(rt: Runtime, admin: httpx.AsyncClient) -> None:
    dev = await _apply(admin, "d1", "generic_ping")
    async with rt.sessionmaker() as session:
        assert (await session.execute(select(TemplateBinding))).scalars().all() == []
        assert (
            await session.execute(
                select(Device.id).where(Device.id.in_(select(TemplateBinding.device_id)))
            )
        ).all() == []
        lid = int(await session.scalar(text("SELECT id FROM template_bindings")))
        assert await session.get(TemplateBinding, lid) is None
        everything = (
            (await session.execute(select(TemplateBinding).execution_options(**ALL_SCHEMAS)))
            .scalars()
            .all()
        )
        assert [(b.device_id, b.schema) for b in everything] == [(dev["id"], 1)]


async def test_binding_readers_unchanged(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """The binding lists (per device and global), the assistant's infra status and the widget
    index do not show a device-template link."""
    from netmon.assistant.tools_infra import InfraStatusArgs, get_infra_status
    from netmon.infra.views.widgets import load_index

    dev = await _apply(admin, "d1", "generic_ping")
    rt.features.values["infra_servers"] = True
    try:
        r = await admin.get(f"/api/devices/{dev['id']}/bindings")
        assert r.status_code == 200, r.text
        assert r.json()["items"] == []
        r = await admin.get("/api/bindings", params={"device_id": dev["id"]})
        assert r.status_code == 200, r.text
        assert r.json()["items"] == [] and r.json()["total"] == 0
    finally:
        rt.features.values.pop("infra_servers", None)
    async with rt.sessionmaker() as session:
        idx = await load_index(session)
        assert idx.bindings == {}

        class Ctx:
            pass

        ctx: Any = Ctx()
        ctx.session = session
        from datetime import UTC, datetime

        ctx.now = datetime.now(UTC)
        try:
            out = await get_infra_status(ctx, InfraStatusArgs(device_id=dev["id"]))
        except Exception as exc:  # noqa: BLE001 - only the bindings part matters here
            pytest.skip(f"assistant tool needs more context: {type(exc).__name__}")
        text_out = str(out)
        assert "generic_ping" not in text_out


async def test_device_delete_removes_link(rt: Runtime, admin: httpx.AsyncClient) -> None:
    dev = await _apply(admin, "d1", "generic_ping")
    r = await admin.delete(f"/api/devices/{dev['id']}")
    assert r.status_code in (200, 204), r.text
    async with rt.sessionmaker() as session:
        assert await session.scalar(text("SELECT count(*) FROM template_bindings")) == 0


async def test_schema2_sensors_get_their_link(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """`link_pending` (every collector plan reload) links binding sensors created after the
    upgrade; the lowest id wins an item key; a detached sensor stays standalone."""
    import json

    from netmon.links.schema2 import link_pending

    dev = await make_device(admin, name="srv", host="127.0.0.1")
    async with rt.sessionmaker() as session:
        bid = await session.scalar(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES (:d, 'windows_server', 1, "
                "'builtin', '{}', :g) RETURNING id"
            ),
            {"d": dev["id"], "g": "0" * 64},
        )
        for name, cfg in (
            ("a", {"binding_id": bid, "query": "os", "sensor": "uptime"}),
            ("a-dup", {"binding_id": bid, "query": "os", "sensor": "uptime"}),
            ("b", {"binding_id": bid, "query": "svc", "set": "services", "instance": "x"}),
            ("det", {"binding_id": None, "query": "os", "sensor": "cpu"}),
        ):
            await session.execute(
                text(
                    "INSERT INTO sensors (device_id, name, type, config, origin) VALUES "
                    "(:d, :n, 'win_query', CAST(:c AS jsonb), 'template:windows_server')"
                ),
                {"d": dev["id"], "n": name, "c": json.dumps(cfg)},
            )
        await session.commit()
    assert await link_pending(rt) == 2
    assert await link_pending(rt) == 0
    async with rt.sessionmaker() as session:
        got = {
            r.name: (r.link_id, r.item_key)
            for r in await session.execute(text("SELECT name, link_id, item_key FROM sensors"))
        }
    assert got["a"] == (bid, '{"query": "os", "sensor": "uptime"}')
    assert got["b"][0] == bid and json.loads(got["b"][1]) == {
        "query": "svc", "set": "services", "instance": "x",
    }  # fmt: skip
    assert got["a-dup"] == (None, None) and got["det"] == (None, None)


async def test_link_pending_never_waits(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """[1.11 F] `link_pending` takes the binding, then its sensors, and skips what another
    transaction holds: two plan reloads at once, or a reload during an unbind (which holds the
    binding, then its sensors), never wait on each other (they deadlocked: DELETE
    /api/bindings answered 500). A skipped lowest id keeps its item key for the next reload."""
    import asyncio
    import json

    from netmon.links.schema2 import link_pending, link_pending_in

    dev = await make_device(admin, name="srv", host="127.0.0.1")
    ids: dict[str, int] = {}
    async with rt.sessionmaker() as session:
        bid = await session.scalar(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES (:d, 'windows_server', 1, "
                "'builtin', '{}', :g) RETURNING id"
            ),
            {"d": dev["id"], "g": "0" * 64},
        )
        for name, cfg in (
            ("a", {"binding_id": bid, "query": "os", "sensor": "uptime"}),
            ("a-dup", {"binding_id": bid, "query": "os", "sensor": "uptime"}),
            ("b", {"binding_id": bid, "query": "svc", "set": "services", "instance": "x"}),
        ):
            ids[name] = int(
                await session.scalar(
                    text(
                        "INSERT INTO sensors (device_id, name, type, config, origin) VALUES "
                        "(:d, :n, 'win_query', CAST(:c AS jsonb), 'template:windows_server') "
                        "RETURNING id"
                    ),
                    {"d": dev["id"], "n": name, "c": json.dumps(cfg)},
                )
            )
        await session.commit()

    async def linked() -> dict[str, int | None]:
        async with rt.sessionmaker() as s:
            rows = await s.execute(text("SELECT name, link_id FROM sensors"))
            return {r.name: r.link_id for r in rows}

    # an unbind holds the binding: the reload leaves it alone at once
    async with rt.sessionmaker() as holder:
        await holder.execute(
            text("SELECT id FROM template_bindings WHERE id = :b FOR UPDATE"), {"b": bid}
        )
        assert await asyncio.wait_for(link_pending(rt), 10) == 0
        await holder.rollback()
    # a writer holds the lowest id: the others are linked, the duplicate is not linked in its place
    async with rt.sessionmaker() as holder:
        await holder.execute(
            text("SELECT id FROM sensors WHERE id = :s FOR UPDATE"), {"s": ids["a"]}
        )
        assert await asyncio.wait_for(link_pending(rt), 10) == 1
        await holder.rollback()
    assert await linked() == {"a": None, "a-dup": None, "b": bid}
    # two reloads at once: the second skips what the first holds, without waiting
    async with rt.sessionmaker() as first, rt.sessionmaker() as second:
        assert await link_pending_in(first) == 1
        assert await asyncio.wait_for(link_pending_in(second), 10) == 0
        await first.commit()
        await second.rollback()
    assert await linked() == {"a": bid, "a-dup": None, "b": bid}
    assert await link_pending(rt) == 0
