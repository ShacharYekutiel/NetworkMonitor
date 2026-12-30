"""[2b-2] Switch ports view: ports snapshot, port detail, manual refresh, MAC / IP search.

GETs read the last snapshot only (no SNMP)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found
from netmon.models import Device, Sensor
from netmon.operations.kinds import existing as ops_hooks
from netmon.ports import mark_sensor, read, renumber
from netmon.ports.eligibility import load_flags
from netmon.ports.importance import device_importance
from netmon.ports.scheduler import RefreshRunningError
from netmon.ports.search import search_mac
from netmon.schemas.ports import (
    ConnectedKindIn,
    DevicePorts,
    MacSearchResult,
    Port,
    PortDetail,
    PortImportanceIn,
    PortImportanceOut,
    PortSensorEffect,
    PortsRefreshResponse,
)
from netmon.services import audit
from netmon.services import settings as settings_svc
from netmon.services.sensors import lock_device_roots
from netmon.services.serialize import iso, sensor_out
from netmon.services.status import load_inventory
from netmon.util.disposition import attachment

router = APIRouter()

KINDS = ("physical", "lag", "vlan", "mgmt", "other")


def _running(rt: RT, device_id: int) -> bool:
    return rt.ports is not None and rt.ports.running(device_id)


async def _port_rows(
    rt: RT, session: DB, device_id: int, kind: list[str] | None = None
) -> tuple[read.Context, list[dict], list[dict]]:
    """(context, switch_ports rows, Port dicts with their private keys) of one device."""
    inv = await load_inventory(session)
    ctx = await read.load_context(session, inv, [device_id])
    rows = [
        dict(r)
        for r in (
            await session.execute(
                text("SELECT * FROM switch_ports WHERE device_id = :d ORDER BY if_index"),
                {"d": device_id},
            )
        ).mappings()
    ]
    lag = read.lag_ctx(rows) if rt.features.enabled("lag") else None  # [2b-3]
    if kind:
        rows = [r for r in rows if r["kind"] in kind]
    # MAC details (ARP / DNS / OUI) only for ports that can show them: a port above the
    # uplink threshold is an uplink and lists its count only
    wanted = {r["if_index"] for r in rows if r["mac_count"] <= ctx.threshold}
    if lag is not None:  # members show their LAG's MACs too
        for r in rows:
            lag_if = lag.lag_of.get(r["if_index"])
            if lag_if is not None and lag.rows[lag_if]["mac_count"] <= ctx.threshold:
                wanted.add(lag_if)
    macs = await read.present_macs(session, device_id, ctx.reverse_dns, if_indexes=sorted(wanted))
    if lag is not None:
        lag.macs = macs
    sensors = await read.interface_sensors(session, device_id)
    imp = await device_importance(session, device_id, ctx=ctx)  # [1.3]
    ports = [
        read.port_out(
            device_id,
            r,
            ctx,
            macs.get(r["if_index"], []),
            sensors.get(r["if_index"]),
            lag,
            imp.counted(r["if_index"]) if imp else None,
            imp.overrides.get(r["if_index"]) if imp else None,
        )
        for r in rows
    ]
    return ctx, rows, ports


@router.get("/api/devices/{device_id}/ports", response_model=DevicePorts)
async def device_ports(
    device_id: int,
    _: Viewer,
    rt: RT,
    session: DB,
    kind: list[str] | None = Query(default=None),
) -> dict:
    if await session.get(Device, device_id) is None:
        raise not_found("Device")
    bad = [k for k in kind or [] if k not in KINDS]
    if bad:
        raise ApiError(
            422,
            "validation_error",
            "Invalid kind",
            [{"loc": ["query", "kind"], "msg": f"must be one of {list(KINDS)}"}],
        )
    # The run state and the status row are read BEFORE the ports and MACs. Each statement
    # sees the latest commit (READ COMMITTED) and a run writes ports, MACs and its status in
    # one transaction, then clears `running` only after it returned: read in this order,
    # the status is never newer than the ports in the same response. Read the other way
    # round, a run that committed between the two reads produced "not running, last_run_at
    # = the new run" next to the previous run's MACs, and a client that waits for a newer
    # last_run_at (an API client polling after POST .../ports/refresh, the E2E suite) took
    # that stale snapshot as the new run's result.
    running = _running(rt, device_id)
    status_row = (
        await session.execute(
            text("SELECT * FROM port_inventory_status WHERE device_id = :d"), {"d": device_id}
        )
    ).first()
    ctx, rows, ports = await _port_rows(rt, session, device_id, kind)
    flags = ctx.flags[device_id]
    interval = int(await settings_svc.get(session, "port_inventory_min"))
    ports = [read.strip_private(p) for p in ports]
    arp_sources = sum(1 for f in ctx.flags.values() if f.arp)
    return {
        "device_id": device_id,
        "ports_effective": flags.ports,
        "arp_effective": flags.arp,
        "port_inventory": flags.port_inventory,
        "arp_collect": flags.arp_collect,
        "effective_class": flags.effective_class,
        "status": read.status_out(
            status_row,
            flags,
            running,
            rt.clock.now(),
            interval,
            arp_sources,
            lag_on=rt.features.enabled("lag"),
        ),
        "settings": {"interval_min": interval, "uplink_mac_threshold": ctx.threshold},
        "health": await read.device_health(session, device_id),
        "ports": ports,
        # [1.11] settings kept for ports absent now (netmon.ports.renumber.remembered)
        "remembered": [
            {**x, "last_seen": iso(x["last_seen"])}
            for x in await renumber.remembered(session, device_id)
        ],
    }


CSV_HEADER = [
    "port",
    "alias",
    "status",
    "vlan",
    "mode",
    "mac",
    "ip",
    "hostname",
    "vendor",
    "neighbor",
]


@router.get("/api/devices/{device_id}/ports.csv")
async def device_ports_csv(device_id: int, _: Viewer, rt: RT, session: DB) -> Response:
    """[1.3] One row per port x connected MAC (a port without MACs, or an uplink: one row
    without MAC). UTF-8 with BOM (Excel, Hebrew), spreadsheet-formula guard."""
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    lines = await ports_csv_lines(rt, session, device_id)
    return Response(
        "".join(lines),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": attachment(ports_csv_name(d.name))},
    )


def ports_csv_name(device_name: str) -> str:
    """[ops] The download name (direct and `export.ports_csv`)."""
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in device_name)[:64] or "device"
    return f"ports-{safe}.csv"


async def ports_csv_lines(rt: Any, session: Any, device_id: int) -> list[str]:
    """[ops] The CSV lines, BOM + header first (direct and `export.ports_csv`)."""
    from netmon.services.audit import BOM, csv_line

    _, _, ports = await _port_rows(rt, session, device_id)
    lines = [BOM + csv_line(CSV_HEADER)]
    for p in ports:
        neighbor = p["neighbor_name"] or ""
        if neighbor and p["neighbor_mgmt_address"]:
            neighbor = f"{neighbor} ({p['neighbor_mgmt_address']})"
        base = [p["name"], p["alias"], p["state"]]
        macs = p["macs"] or [None]
        for m in macs:
            vlan = m["vlan"] if m is not None and m["vlan"] is not None else p["pvid"]
            lines.append(
                csv_line(
                    [
                        *base,
                        vlan,
                        p["mode"],
                        m["mac"] if m else None,
                        m["ip"] if m else None,
                        m["hostname"] if m else None,
                        m["vendor"] if m else None,
                        neighbor,
                    ]
                )
            )
    return lines


@router.get("/api/devices/{device_id}/ports/{if_index}", response_model=PortDetail)
async def port_detail(
    device_id: int,
    if_index: int,
    user: Viewer,
    rt: RT,
    session: DB,
    include_uplink_macs: bool = False,
) -> dict:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    row = (
        (
            await session.execute(
                text("SELECT * FROM switch_ports WHERE device_id = :d AND if_index = :i"),
                {"d": device_id, "i": if_index},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("Port")
    inv = await load_inventory(session)
    ctx = await read.load_context(session, inv, [device_id])
    lag = None
    if rt.features.enabled("lag"):  # [2b-3]
        rows = [
            dict(r)
            for r in (
                await session.execute(
                    text("SELECT * FROM switch_ports WHERE device_id = :d"), {"d": device_id}
                )
            ).mappings()
        ]
        lag = read.lag_ctx(rows)
        lag_if = lag.lag_of.get(if_index)
        if lag_if is not None:
            lag.macs = await read.present_macs(session, device_id, ctx.reverse_dns, lag_if)
    macs = await read.present_macs(session, device_id, ctx.reverse_dns, if_index)
    sensors = await read.interface_sensors(session, device_id)
    sensor = sensors.get(if_index)
    imp = await device_importance(session, device_id, ctx=ctx)  # [1.3]
    port = read.port_out(
        device_id,
        dict(row),
        ctx,
        macs.get(if_index, []),
        sensor,
        lag,
        imp.counted(if_index) if imp else None,
        imp.overrides.get(if_index) if imp else None,
    )
    hidden = port["is_uplink"] and not include_uplink_macs
    if port["is_uplink"] and include_uplink_macs:
        port["macs"] = [read._public_mac(m) for m in port["_macs_all"][: read.UPLINK_MAC_CAP]]
    full = None
    if sensor is not None:
        s = await session.get(Sensor, sensor[0])
        if s is not None:
            full = sensor_out(
                s,
                d.name,
                d.group_id,
                device_enabled=bool(d.enabled),  # [1.10.0] ש7
                reveal_secrets=user.role == "admin",
                in_maintenance=bool(rt.maintenance and rt.maintenance.in_maintenance(d.id)),
            )
    return {
        **read.strip_private(port),
        "neighbors": port["_neighbors"],
        "macs_hidden": hidden,
        "sensor": full,
    }


@router.post(
    "/api/devices/{device_id}/ports/refresh", status_code=202, response_model=PortsRefreshResponse
)
async def refresh_ports(device_id: int, user: Admin, rt: RT, session: DB) -> dict:
    out, _op = await start_ports_refresh(rt, session, user, device_id)
    return out


async def start_ports_refresh(
    rt: Any, session: Any, user: Any, device_id: int, *, strict: bool = False
) -> tuple[dict, Any]:
    """[ops] The manual port inventory refresh (route and "Run again")."""
    device = await session.get(Device, device_id)
    if device is None:
        raise not_found("Device")
    device_name = device.name
    if _running(rt, device_id):
        raise ApiError(
            409,
            "ports_refresh_running",
            "A port inventory run for this device is in progress",
            [{"device_id": device_id}],
        )
    flags = (await load_flags(session, device_id))[device_id]
    await session.close()
    if flags.needs_detection(rt.clock.now()):
        from netmon.ports.runner import detect_class

        await detect_class(rt, device_id)  # SNMP on a POST only (10 s budget)
        async with rt.sessionmaker() as s2:
            flags = (await load_flags(s2, device_id))[device_id]
    if not (flags.ports or flags.arp):
        raise ApiError(
            409,
            "ports_disabled",
            "Port inventory and ARP collection are not enabled for this device",
            [
                {
                    "port_inventory": flags.port_inventory,
                    "arp_collect": flags.arp_collect,
                    "effective_class": flags.effective_class,
                }
            ],
        )
    op = await ops_hooks.start_op(
        rt,
        user_id=user.id,
        kind="ports.refresh",
        target=ops_hooks.target("device", device_id, device_name),
        result=ops_hooks.result("device", device_id, "ports"),
        input={"device_id": device_id},
        strict=strict,
    )
    try:
        rt.ports.refresh(device_id, op=op)
    except RefreshRunningError:
        await ops_hooks.discard(op)
        raise ApiError(
            409,
            "ports_refresh_running",
            "A port inventory run for this device is in progress",
            [{"device_id": device_id}],
        ) from None
    except BaseException:
        await ops_hooks.discard(op)
        raise
    return {"device_id": device_id, "queued": True, "operation_id": ops_hooks.op_id(op)}, op


@router.put("/api/devices/{device_id}/ports/{if_index}/connected-kind", response_model=Port)
async def put_connected_kind(
    device_id: int,
    if_index: int,
    body: ConnectedKindIn,
    user: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
) -> dict:
    """[premium] The user's choice of what is connected to a port (`kind: null` clears it and
    the derived kind applies again). Stored in `port_kind_overrides`; never sent to the
    device. Returns the port as `GET /api/devices/{id}/ports` lists it."""
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    port = (
        await session.execute(
            text(
                "SELECT name, collected_at FROM switch_ports WHERE device_id = :d AND if_index = :i"
            ),
            {"d": device_id, "i": if_index},
        )
    ).first()
    if port is None:
        raise not_found("Port")
    old = (
        await session.execute(
            text("SELECT kind FROM port_kind_overrides WHERE device_id = :d AND if_index = :i"),
            {"d": device_id, "i": if_index},
        )
    ).scalar()
    if body.kind is None:
        await session.execute(
            text("DELETE FROM port_kind_overrides WHERE device_id = :d AND if_index = :i"),
            {"d": device_id, "i": if_index},
        )
    else:
        await session.execute(
            text(
                "INSERT INTO port_kind_overrides (device_id, if_index, kind, updated_at, "
                "updated_by, if_name, if_last_seen) VALUES (:d, :i, :k, now(), :u, :n, NULL) "
                "ON CONFLICT (device_id, if_index) DO UPDATE SET kind = EXCLUDED.kind, "
                "updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by, "
                "if_name = EXCLUDED.if_name, if_last_seen = NULL"
            ),
            # [1.11] the port's name: the choice follows the port when it is back after an
            # inventory run without it (netmon.ports.renumber)
            {
                "d": device_id,
                "i": if_index,
                "k": body.kind,
                "u": user.id,
                "n": (port.name or None),
            },  # fmt: skip
        )
    if old != body.kind:
        await audit.record(
            session,
            ctx,
            "switch_port.update",
            audit.entity("switch_port", if_index, f"{d.name} {port.name}", device_id=device_id),
            {"connected_kind": [old, body.kind]},
        )
    await session.commit()
    _, _, ports = await _port_rows(rt, session, device_id)
    out = next((p for p in ports if p["if_index"] == if_index), None)
    if out is None:  # [1.9] committed, then the device was deleted before this read
        raise not_found("Port")
    if old != body.kind:  # open ports views / port modals refetch
        rt.hub.broadcast(
            "ports.updated",
            {
                "device_id": device_id,
                "ok": True,
                "collected_at": out["collected_at"],
                "arp_source": False,
            },
        )
    return read.strip_private(out)


@router.get("/api/search/mac", response_model=MacSearchResult)
async def mac_search(
    _: Viewer,
    rt: RT,
    session: DB,
    q: str | None = Query(default=None, max_length=64),
    ip: str | None = Query(default=None, max_length=64),
) -> dict:
    return await search_mac(session, q, ip, lag_on=rt.features.enabled("lag"))


async def _importance_target(
    session: DB, device_id: int, if_index: int
) -> tuple[Device, Any, bool | None]:
    """(device, switch_ports row, current override) or 404."""
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    port = (
        await session.execute(
            text(
                "SELECT if_index, name, descr FROM switch_ports "
                "WHERE device_id = :d AND if_index = :i"
            ),
            {"d": device_id, "i": if_index},
        )
    ).first()
    if port is None:
        raise not_found("Port")
    old = (
        await session.execute(
            text(
                "SELECT important FROM port_importance_overrides "
                "WHERE device_id = :d AND if_index = :i"
            ),
            {"d": device_id, "i": if_index},
        )
    ).scalar()
    return d, port, old


@router.post(
    "/api/devices/{device_id}/ports/{if_index}/importance/preview",
    response_model=PortSensorEffect,
)
async def preview_port_importance(
    device_id: int, if_index: int, body: PortImportanceIn, _: Admin, session: DB
) -> dict:
    """[1.8.1] What `PUT …/importance` with this body would do to the port's interface sensor
    (`dry_run: true`, nothing written): the confirmation dialog is built from it."""
    _, port, old = await _importance_target(session, device_id, if_index)
    eff = await mark_sensor.plan(session, device_id, port, old, body.important, dry_run=True)
    return eff.out()


@router.put(
    "/api/devices/{device_id}/ports/{if_index}/importance", response_model=PortImportanceOut
)
async def put_port_importance(
    device_id: int,
    if_index: int,
    body: PortImportanceIn,
    user: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
) -> dict:
    """[if-noise] The user's explicit importance of a port: `true` always important, `false`
    never important (also not for link-down / flapping alerts), `null` back to the criteria
    (settings `important_port_criteria`). Stored in `port_importance_overrides`; never sent to
    the device. Returns the port as `GET /api/devices/{id}/ports` lists it.
    [1.8.1] With `important_port_auto_sensor` ON the port's interface sensor follows the mark
    (netmon.ports.mark_sensor); `sensor_effect` says what happened."""
    from netmon.templates.apply import device_lock

    async with device_lock(device_id):  # no duplicate with a concurrent apply / mark
        d, port, old = await _importance_target(session, device_id, if_index)
        eff = await mark_sensor.plan(session, device_id, port, old, body.important, dry_run=False)
        # [1.9] root first for the whole write (services.sensors.lock_device_roots): group,
        # device FOR KEY SHARE (with the groups / devices that depend on the sensors to delete:
        # their ON DELETE SET NULL) before the override row (a child of the device) and the
        # port's sensors (FOR UPDATE / DELETE in mark_sensor.apply). Without it the unmark held
        # the override row, then the sensor, while DELETE devices / groups cascades sensors ->
        # override rows: a deadlock (tests/test_next_port_unmark_lock_order.py). The reads
        # above take no lock (the per-device lock serializes the marks).
        await lock_device_roots(session, [device_id], dependents_of=eff.delete_ids())
        if body.important is None:
            await session.execute(
                text(
                    "DELETE FROM port_importance_overrides WHERE device_id = :d AND if_index = :i"
                ),
                {"d": device_id, "i": if_index},
            )
        else:
            await session.execute(
                text(
                    "INSERT INTO port_importance_overrides (device_id, if_index, important, "
                    "updated_at, updated_by, if_name, if_last_seen) VALUES (:d, :i, :v, now(), "
                    ":u, :n, NULL) ON CONFLICT (device_id, if_index) DO UPDATE SET "
                    "important = EXCLUDED.important, updated_at = EXCLUDED.updated_at, "
                    "updated_by = EXCLUDED.updated_by, if_name = EXCLUDED.if_name, "
                    "if_last_seen = NULL"
                ),
                {
                    "d": device_id,
                    "i": if_index,
                    "v": body.important,
                    "u": user.id,
                    "n": (port.name or None),
                },  # fmt: skip [1.11] as the connected kind
            )
        after = await mark_sensor.apply(session, ctx, d, eff)
        if old != body.important:
            changes: dict[str, Any] = {"importance_override": [old, body.important]}
            if eff.sensor_created is not None:
                changes["sensor_created"] = [None, eff.sensor_created["sensor_id"]]
            if eff.sensor_deleted:
                changes["sensors_deleted"] = [[x["sensor_id"] for x in eff.sensor_deleted], None]
            await audit.record(
                session,
                ctx,
                "switch_port.update",
                audit.entity("switch_port", if_index, f"{d.name} {port.name}", device_id=device_id),
                changes,
            )
        await session.commit()
    await after(rt)
    ingest = getattr(rt, "ingest", None)
    if ingest is not None:
        ingest.ports.pop(device_id, None)  # the cached link-down port set
    _, _, ports = await _port_rows(rt, session, device_id)
    out = next((p for p in ports if p["if_index"] == if_index), None)
    if out is None:  # [1.9] committed, then the device was deleted before this read
        raise not_found("Port")
    changed = eff.sensor_created or eff.impact_raised or eff.sensor_deleted
    if old != body.important or changed:
        rt.hub.broadcast(
            "ports.updated",
            {
                "device_id": device_id,
                "ok": True,
                "collected_at": out["collected_at"],
                "arp_source": False,
            },
        )
    return {**read.strip_private(out), "sensor_effect": eff.out()}
