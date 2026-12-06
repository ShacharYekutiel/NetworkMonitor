"""Harness orchestration: start NetworkMonitor in this process on a loopback port, build the
synthetic installation through the public API, drive the clients, sample, report.

The clients (WebSocket sockets, dashboard and tree callers) run in the same process as the
server, so the process CPU figure includes them (they only count frames, never decode them);
the report says so."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import platform
import secrets
import shutil
import socket
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from netmon.infra.harness import probes
from netmon.infra.harness import report as rep
from netmon.infra.harness.profiles import (
    ROWS_PER_DEVICE_S,
    RUNS_PER_DEVICE_S,
    Profile,
    template_yaml,
)

log = logging.getLogger("netmon.infra.harness")

TEMPLATES = ("harness_avail", "harness_capacity")
DASHBOARD_WIDGETS = 20
FILTERED_SENSORS = 20
CLIENT_PERIOD_S = 10.0  # the dashboard / tree clients call every 10 s


class HarnessError(RuntimeError):
    pass


@dataclass
class Options:
    database_url: str
    profile: Profile
    out_dir: Path
    latency_ms: int = 50
    fail_rate: float = 0.0
    churn: float = 0.0
    sample_s: float = 10.0
    setup_concurrency: int = 8
    plain: bool = False  # plain-PostgreSQL mode (NETMON_DISABLE_TIMESCALE=1)
    notes: list[str] = field(default_factory=list)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain_url(url: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgres+asyncpg://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


async def refuse_used_database(url: str) -> None:
    """The harness writes thousands of devices: only into a database without users."""
    import asyncpg

    conn = await asyncpg.connect(_plain_url(url))
    try:
        exists = await conn.fetchval("SELECT to_regclass('public.users') IS NOT NULL")
        if exists and await conn.fetchval("SELECT count(*) FROM users"):
            raise HarnessError(
                "this database already has users: the harness only runs against a throw-away "
                "database (create an empty one for it)"
            )
    finally:
        await conn.close()


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def device_host(i: int) -> str:
    """Addresses in 198.18.0.0/15 (RFC 2544 benchmarking range): never a real target; the
    synthetic kind makes no network call."""
    return f"198.{18 + ((i >> 16) & 1)}.{(i >> 8) & 255}.{i & 255}"


class _DropCounter(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if "Dropping slow WebSocket client" in record.getMessage():
            self.count += 1


class WsClient:
    """Counts frames (never decodes them); `filtered` sockets subscribe to 20 sensors. A socket
    the server drops (slow client) reconnects after 1 s, as the SPA does; reconnects are
    counted."""

    def __init__(self, url: str, cookie: str, origin: str, sensor_ids: list[int] | None) -> None:
        self.url, self.cookie, self.origin, self.sensor_ids = url, cookie, origin, sensor_ids
        self.frames = 0
        self.reconnects = 0
        self.connected = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        from websockets.asyncio.client import connect

        first = True
        while True:
            if not first:
                self.reconnects += 1
                await asyncio.sleep(1.0)
            first = False
            try:
                async with connect(
                    self.url,
                    additional_headers={"Cookie": self.cookie},
                    origin=self.origin,  # type: ignore[arg-type]
                    max_size=None,
                ) as ws:
                    self.connected = True
                    if self.sensor_ids is not None:
                        ids = ",".join(str(i) for i in self.sensor_ids)
                        topics = ["filtered", f"sensors:{ids}"]
                        await ws.send(json.dumps({"type": "subscribe", "topics": topics}))
                    async for _msg in ws:
                        self.frames += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect
                log.info("WebSocket client closed: %s", type(exc).__name__)
            self.connected = False

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


async def _gather_limited(n: int, coros: list[Any]) -> list[Any]:
    sem = asyncio.Semaphore(max(1, n))

    async def one(c: Any) -> Any:
        async with sem:
            return await c

    return await asyncio.gather(*(one(c) for c in coros))


async def _check(r: Any, what: str) -> Any:
    if r.status_code >= 300:
        raise HarnessError(f"{what}: HTTP {r.status_code} {r.text[:300]}")
    return r.json() if r.content else None


async def build_installation(client: Any, opts: Options) -> dict[str, Any]:
    p = opts.profile
    root = (await _check(await client.get("/api/groups", params={"parent_id": "root"}), "groups"))[
        "items"
    ][0]["id"]

    async def device(i: int) -> int:
        body = {"group_id": root, "name": f"harness-{i:05d}", "host": device_host(i)}
        d = await _check(await client.post("/api/devices", json=body), "create device")
        for t in TEMPLATES:
            await _check(
                await client.post(f"/api/devices/{d['id']}/bindings", json={"template_id": t}),
                f"bind {t}",
            )
        return int(d["id"])

    t0 = time.monotonic()
    ids = await _gather_limited(opts.setup_concurrency, [device(i) for i in range(p.devices)])
    if p.ping_sensors:
        body = {"group_id": root, "name": "harness-ping", "host": "127.0.0.1"}
        d = await _check(await client.post("/api/devices", json=body), "create ping device")
        await _gather_limited(
            opts.setup_concurrency,
            [
                client.post(
                    "/api/sensors",
                    json={
                        "device_id": d["id"],
                        "type": "ping",
                        "name": f"Ping {i}",
                        "config": {},
                        "interval_s": 60,
                    },
                )
                for i in range(p.ping_sensors)
            ],
        )
    return {"devices": len(ids), "setup_s": round(time.monotonic() - t0, 1)}


async def _binding_sensor_ids(rt: Any, n: int) -> tuple[list[int], int, int]:
    from sqlalchemy import text

    async with rt.sessionmaker() as session:
        total = int((await session.execute(text("SELECT count(*) FROM sensors"))).scalar_one())
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM sensors WHERE config ? 'binding_id' "
                    "AND config ? 'sensor' ORDER BY id"
                )
            )
        ).all()
    ids = [int(r[0]) for r in rows]
    return ids[:n], total, len(ids)


async def run(opts: Options) -> dict[str, Any]:
    import httpx
    import uvicorn

    from netmon import __version__
    from netmon.app import create_app
    from netmon.config import load_settings

    os.environ["NETMON_LOAD_HARNESS"] = "1"
    await refuse_used_database(opts.database_url)
    p = opts.profile
    data_dir = Path(tempfile.mkdtemp(prefix="netmon-harness-"))
    (data_dir / "templates").mkdir()
    for name, content in template_yaml(opts.latency_ms, opts.fail_rate, opts.churn).items():
        (data_dir / "templates" / name).write_text(content, encoding="utf-8")
    port = _free_port()
    overrides = {
        "DATABASE_URL": opts.database_url,
        "NETMON_DATA_DIR": str(data_dir),
        "NETMON_FRONTEND_DIST": str(data_dir / "no-dist"),
        "NETMON_HOST": "127.0.0.1",
        "NETMON_PORT": str(port),
        "NETMON_TRAP_PORT": "0",
        "NETMON_SYSLOG_PORT": "0",
        "NETMON_SYSLOG_TCP_PORT": "0",
        "NETMON_NETFLOW_PORT": "0",
        "NETMON_IPFIX_PORT": "0",
        "NETMON_SFLOW_PORT": "0",
        "NETMON_LOG_LEVEL": "warning",
    }
    if opts.plain:
        overrides["NETMON_DISABLE_TIMESCALE"] = "1"
    settings = load_settings(**overrides)
    settings.data_dir = data_dir
    app = create_app(settings)
    rt = app.state.rt
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    drops = _DropCounter()
    logging.getLogger("netmon.realtime").addHandler(drops)
    server_task = asyncio.create_task(server.serve())
    started = time.time()
    ws_clients: list[WsClient] = []
    bg: list[asyncio.Task[Any]] = []
    probe = probes.LoopProbe()
    try:
        for _ in range(600):
            if server.started or server_task.done():
                break
            await asyncio.sleep(0.1)
        if not server.started:
            raise HarnessError("the server did not start (see the log above)")
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base, timeout=120) as client:
            password = secrets.token_urlsafe(18)  # never written anywhere
            await _check(
                await client.post(
                    "/api/setup",
                    json={"username": "harness", "password": password, "language": "en"},
                ),
                "setup",
            )
            await _check(
                await client.put(
                    "/api/settings",
                    json={
                        "feature_infra_applications_enabled": True,
                        "feature_dashboards_enabled": True,
                    },
                ),
                "enable features",
            )
            from netmon.templates import registry

            missing = [t for t in TEMPLATES if t not in registry.current().service_by_id]
            if missing:
                errs = [e for e in registry.current().errors if "harness" in json.dumps(e)]
                raise HarnessError(f"harness templates not loaded: {missing} {errs}")
            setup = await build_installation(client, opts)
            dash_ids, sensors_total, binding_sensors = await _binding_sensor_ids(
                rt, max(DASHBOARD_WIDGETS, FILTERED_SENSORS)
            )
            widgets = [
                {
                    "id": f"w{i}",
                    "type": "value",
                    "x": (i % 4) * 3,
                    "y": (i // 4) * 2,
                    "w": 3,
                    "h": 2,
                    "bind": {"sensor": {"sensor_id": sid}},
                    "options": {},
                }
                for i, sid in enumerate(dash_ids[:DASHBOARD_WIDGETS])
            ]
            dash = await _check(
                await client.post(
                    "/api/dashboards",
                    json={"name": "Harness", "definition": {"schema": 1, "widgets": widgets}},
                ),
                "create dashboard",
            )
            settings_now = await _check(await client.get("/api/settings"), "settings")
            health = await _check(await client.get("/api/health/details"), "health")
            cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
            ws_url = f"ws://127.0.0.1:{port}/ws"
            for i in range(p.sockets):
                ids = dash_ids[:FILTERED_SENSORS] if i % 2 == 0 else None
                c = WsClient(ws_url, cookie, base, ids)
                c.start()
                ws_clients.append(c)
            probe.start()
            dash_lat: list[float] = []
            tree_lat: list[float] = []
            recording = [False]

            async def periodic(call: Any, sink: list[float]) -> None:
                while True:
                    t = time.perf_counter()
                    try:
                        r = await call()
                        ok = r.status_code < 300
                    except Exception:  # noqa: BLE001
                        ok = False
                    if recording[0] and ok:
                        sink.append((time.perf_counter() - t) * 1000.0)
                    await asyncio.sleep(CLIENT_PERIOD_S)

            bg.append(
                asyncio.create_task(
                    periodic(
                        lambda: client.post(f"/api/dashboards/{dash['id']}/data", json={}),
                        dash_lat,
                    )
                )
            )
            bg.append(asyncio.create_task(periodic(lambda: client.get("/api/tree"), tree_lat)))

            # ---------------- warm-up
            log.warning("harness: %s set up; warm-up %d s", setup, p.warmup_s)
            await asyncio.sleep(p.warmup_s)

            # ---------------- measured period
            import asyncpg

            pg = await asyncpg.connect(_plain_url(opts.database_url))
            try:
                pg0 = await probes.pg_stats(pg)
                coll = rt.infra_collector
                st = coll.writer.stats
                base_rows, base_fail = st.rows_written, st.write_failures
                base_waits = st.producer_waits
                st.depth_max = coll.writer.depth
                st.batch_latency_ms.clear()
                mon = rt.infra_load
                mon._collector_rows(time.time())  # noqa: SLF001 - count rows written so far
                runs0, rows0 = mon.runs_total, mon.rows_total
                frames0 = [c.frames for c in ws_clients]
                reconnects0 = sum(c.reconnects for c in ws_clients)
                drops0 = drops.count
                probe.reset()
                cpu = probes.CpuMeter(probes.proc_cpu_s)
                pgcpu_acc = probes.PostgresCpu()
                pgcpu = probes.CpuMeter(pgcpu_acc.read)
                rss = probes.RssPeak()
                recording[0] = True
                t_meas = time.monotonic()
                samples: list[dict[str, Any]] = []
                states: list[dict[str, Any]] = []
                last_state = None
                while time.monotonic() - t_meas < p.measure_s:
                    await asyncio.sleep(min(opts.sample_s, p.measure_s))
                    load = await _check(await client.get("/api/infra/load"), "infra load")
                    rss.sample()
                    pgcpu_acc.sample()
                    load["at_s"] = round(time.monotonic() - t_meas, 1)
                    samples.append(load)
                    if load["state"] != last_state:
                        if last_state is not None or load["state"] != "ok":
                            states.append({"at_s": load["at_s"], "state": load["state"]})
                        last_state = load["state"]
                recording[0] = False
                measured = time.monotonic() - t_meas
                mon._collector_rows(time.time())  # noqa: SLF001
                runs1, rows1 = mon.runs_total, mon.rows_total
                pg1 = await probes.pg_stats(pg)
                postgres = await pg.fetchval("SELECT current_setting('server_version')")
            finally:
                await pg.close()
            cpu_pct, pg_cpu_pct = cpu.read(), pgcpu.read()
            frames = [c.frames - f0 for c, f0 in zip(ws_clients, frames0, strict=True)]
            filt = [f for i, f in enumerate(frames) if i % 2 == 0]
            unfilt = [f for i, f in enumerate(frames) if i % 2 == 1]
            lat = sorted(st.batch_latency_ms)
            res: dict[str, Any] = {
                "sensors_total": sensors_total,
                "binding_sensors": binding_sensors,
                "runs_due_per_s": round(p.devices * RUNS_PER_DEVICE_S + p.ping_sensors / 60.0, 2),
                "runs_per_s": round((runs1 - runs0) / max(1.0, measured), 2),
                "lag_s": {
                    "p50_max": _max([s["lag_p50_s"] for s in samples]),
                    "p95_max": _max([s["lag_p95_s"] for s in samples]),
                    "max": _max([s["lag_max_s"] for s in samples]),
                    "p95_final": samples[-1]["lag_p95_s"] if samples else None,
                },
                "rows_due_per_s": round(
                    p.devices * ROWS_PER_DEVICE_S + p.ping_sensors * 2 / 60.0, 2
                ),
                "rows_per_s": round((rows1 - rows0) / max(1.0, measured), 2),
                "measurement_rows": st.rows_written - base_rows,
                "write_batch_latency_ms_p95": (
                    round(probes.pct(lat, 0.95) or 0.0, 1) if lat else None
                ),
                "result_queue_depth_max": st.depth_max,
                "write_failures": st.write_failures - base_fail,
                "producer_waits": st.producer_waits - base_waits,
                "db": {
                    "size_growth_mb_per_h": round(
                        (pg1["size"] - pg0["size"]) / 2**20 * 3600 / max(1.0, measured), 1
                    ),
                    "wal_kb_per_s": (
                        round((pg1["wal"] - pg0["wal"]) / 1024 / max(1.0, measured), 1)
                        if pg0["wal"] is not None and pg1["wal"] is not None
                        else None
                    ),
                    "cpu_pct": pg_cpu_pct,
                },
                "process": {
                    "cpu_pct": cpu_pct,
                    "rss_mb_max": round(rss.max / 2**20, 1) if rss.max else None,
                    "loop_lag_ms_p95": probes.summary(probe.samples)["p95"],
                    "loop_lag_ms_max": probes.summary(probe.samples)["max"],
                },
                "websocket": {
                    "filtered_sockets": len(filt),
                    "unfiltered_sockets": len(unfilt),
                    "filtered_frames_per_s": _rate(filt, measured),
                    "unfiltered_frames_per_s": _rate(unfilt, measured),
                    "reconnects": sum(c.reconnects for c in ws_clients) - reconnects0,
                    "connected_at_end": sum(1 for c in ws_clients if c.connected),
                    "drops": drops.count - drops0,
                },
                "api": {
                    "dashboard_data_ms": probes.summary(dash_lat),
                    "tree_ms": probes.summary(tree_lat),
                },
                "degradation": {
                    "states": states,
                    "time_to_degraded_s": next(
                        (s["at_s"] for s in states if s["state"] != "ok"), None
                    ),
                    "stretched_sensors_max": _max([s["stretched_sensors"] for s in samples]),
                    "load_state_final": samples[-1]["state"] if samples else None,
                    "recovery_s": None,
                },
                "setup": setup,
                "samples": samples,
            }
    finally:
        for c in ws_clients:
            await c.stop()
        for t in bg:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await probe.stop()
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server_task, 60)
        logging.getLogger("netmon.realtime").removeHandler(drops)
        shutil.rmtree(data_dir, ignore_errors=True)
    s = {
        "infra_lag_warning_s": settings_now.get("infra_lag_warning_s"),
        "infra_lag_critical_s": settings_now.get("infra_lag_critical_s"),
        "dashboards_data_budget_ms": settings_now.get("dashboards_data_budget_ms"),
    }
    notes = [
        "clients (WebSocket sockets, dashboard and tree callers) run in the server process: its "
        "CPU figure includes them",
        "PostgreSQL CPU = all `postgres` processes on this host (other databases included), "
        "accumulated per process at every sample",
        "rows written include the collection-status sensors' rows (one per (device, source) "
        "job), which the 'due' figure does not count",
        "recovery time after the load drops is not measured by this version (no load-drop phase)",
        *opts.notes,
    ]
    report = {
        "schema": rep.SCHEMA,
        "tool": "netmon infra-harness",
        "version": __version__,
        "started_at": _iso(started),
        "finished_at": _iso(time.time()),
        "profile": {
            **{k: v for k, v in asdict(p).items()},
            "devices": p.devices,
            "latency_ms": opts.latency_ms,
            "fail_rate": opts.fail_rate,
            "churn": opts.churn,
        },
        "environment": {
            "db_mode": "timescaledb" if health.get("timescale") else "plain",
            "cpus": os.cpu_count(),
            "memory_bytes": _memory(),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "postgres": postgres,
        },
        "settings": s,
        "results": res,
        "verdict": rep.verdict(res, s, measured),
        "notes": notes,
    }
    rep.validate(report)
    return report


def _max(vals: list[Any]) -> Any:
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def _rate(frames: list[int], seconds: float) -> float | None:
    if not frames:
        return None
    return round(sum(frames) / len(frames) / max(1.0, seconds), 2)


def _memory() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, ValueError, OSError):
        return None
