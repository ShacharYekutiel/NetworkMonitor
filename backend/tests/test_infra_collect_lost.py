"""[infra-S1] QA D2: a source that stops answering must never stay `ok`.

- vSphere session boundary: a transport error during a call (socket, TLS, HTTP framing — e.g.
  `BrokenPipeError` from the inventory poll after vcsim was killed) drops the session and
  becomes a `CollectFailure` with a safe text; a vSphere fault is not one.
- Session pool: a failure in a session's `prepare_job` fails the job with its error and the
  session is not reused (the next job reconnects).
- Runtime: any exception that escapes a collection is still recorded as a failed collection
  (`query` / `internal`), so no kind stays falsely `ok`.
- vcsim end to end: kill vcsim after a collection -> the next collection fails (`refused`),
  the collection-status sensor leaves `up`, the objects page is stale."""

from __future__ import annotations

import asyncio
import errno
import ssl
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import runtime as rmod
from netmon.infra.collector.interface import CollectFailure
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.kinds import synthetic
from netmon.infra.vsphere import client
from netmon.infra.vsphere import session as vs
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.test_infra_collector import _collect, coll, syn_templates  # noqa: F401

SECRET = "hunter2-token"


# ---------------------------------------------------------------- session boundary (pure)
def _open_session(monkeypatch: pytest.MonkeyPatch) -> vs.VsphereSession:
    s = vs.VsphereSession()
    s._content = object()  # noqa: SLF001 - an open session without a server
    monkeypatch.setattr(client, "set_timeout", lambda *_a: None)
    return s


@pytest.mark.parametrize(
    ("exc", "step", "cls", "text_has"),
    [
        (BrokenPipeError(errno.EPIPE, "Broken pipe"), "connect", "refused", "BrokenPipeError"),
        (ConnectionResetError(errno.ECONNRESET, "reset"), "connect", "refused", "reset"),
        (TimeoutError(), "query", "timeout", "did not answer"),
        (ssl.SSLEOFError(8, SECRET), "tls", "tls", "TLS error"),
    ],
)
async def test_transport_error_drops_the_session(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException, step: str, cls: str, text_has: str
) -> None:
    s = _open_session(monkeypatch)

    def boom(_content: Any) -> None:
        raise exc

    with pytest.raises(CollectFailure) as got:
        await s.call(boom)
    f = got.value
    assert (f.step, f.error_class) == (step, cls)
    assert text_has in str(f) and SECRET not in str(f)
    assert s.broken  # dropped: the pool does not reuse it, the next job reconnects


async def test_http_framing_error_is_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    s = _open_session(monkeypatch)

    def boom(_content: Any) -> None:
        raise http.client.RemoteDisconnected("Remote end closed connection")

    with pytest.raises(CollectFailure, match="connection to vCenter lost"):
        await s.call(boom)
    assert s.broken


async def test_vsphere_fault_keeps_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _open_session(monkeypatch)
    monkeypatch.setattr(client, "is_fault", lambda *_a: False)

    class InvalidProperty(Exception):
        pass

    def boom(_content: Any) -> None:
        raise InvalidProperty("x")

    with pytest.raises(InvalidProperty):
        await s.call(boom)
    assert not s.broken


async def test_prepare_job_raises_only_when_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.infra.collector.interface import ExecCtx

    s = _open_session(monkeypatch)

    async def lost(*_a: Any, **_k: Any) -> None:
        await s._drop()  # noqa: SLF001
        raise CollectFailure("connection to vCenter lost (BrokenPipeError)", cls="refused")

    monkeypatch.setattr(s, "refresh_inventory", lost)
    with pytest.raises(CollectFailure):
        await s.prepare_job([], ExecCtx())
    s2 = _open_session(monkeypatch)

    async def other(*_a: Any, **_k: Any) -> None:
        raise CollectFailure("inventory problem", step="query", cls="protocol")

    monkeypatch.setattr(s2, "refresh_inventory", other)
    await s2.prepare_job([], ExecCtx())  # kept: the queries report it


def test_internal_failure_result() -> None:
    r = rmod.internal_failure((7, "vsphere"), RuntimeError(SECRET))
    assert (r.outcome, r.device_id, r.source) == ("failed", 7, "vsphere")
    assert r.error is not None and (r.error.step, r.error.cls) == ("query", "internal")
    assert "RuntimeError" in r.error.message and SECRET not in r.error.message


# ---------------------------------------------------------------- with the database
async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        return [dict(r._mapping) for r in await s.execute(text(sql), p)]  # noqa: SLF001


async def _bind_syn(admin: httpx.AsyncClient, c: InfraCollector) -> dict[str, Any]:
    d = await make_device(admin, host="10.1.7.1")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_syn"})
    assert r.status_code == 201, r.text
    await c.idle()
    await c.reload()
    return d


async def _state(rt: Any, device_id: int, source: str) -> dict[str, Any]:
    rows = await _q(
        rt,
        "SELECT state, error_step, error_class, error FROM infra_collection_state "
        "WHERE device_id = :d AND source = :s",
        d=device_id,
        s=source,
    )
    return rows[0]


@requires_db
async def test_runtime_records_an_escaping_exception(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,  # noqa: F811
    coll: InfraCollector,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await _bind_syn(admin, coll)
    assert await _collect(coll, rt) == 1
    assert (await _state(rt, d["id"], "synthetic"))["state"] == "ok"

    async def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(coll, "_collect", broken)
    await _collect(coll, rt, advance=3600)
    st = await _state(rt, d["id"], "synthetic")
    assert (st["state"], st["error_step"], st["error_class"]) == ("failed", "query", "internal")
    assert SECRET not in (st["error"] or "")
    status = await _q(
        rt,
        "SELECT status FROM sensors WHERE device_id = :d AND name = 'Synthetic collection'",
        d=d["id"],
    )
    assert status[0]["status"] != "up"


@requires_db
async def test_pool_fails_the_job_when_prepare_fails(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,  # noqa: F811
    coll: InfraCollector,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await _bind_syn(admin, coll)
    calls = {"n": 0}

    async def lost(self: Any, queries: Any, ctx: Any) -> None:
        calls["n"] += 1
        raise CollectFailure("connection to vCenter lost (BrokenPipeError)", cls="refused")

    monkeypatch.setattr(synthetic.SyntheticSession, "prepare_job", lost, raising=False)
    await _collect(coll, rt)
    st = await _state(rt, d["id"], "synthetic")
    assert (st["state"], st["error_class"]) == ("failed", "refused")
    opened = coll.pool.opened(d["id"], "synthetic")

    async def odd(self: Any, queries: Any, ctx: Any) -> None:
        raise ValueError(SECRET)

    monkeypatch.setattr(synthetic.SyntheticSession, "prepare_job", odd, raising=False)
    await _collect(coll, rt, advance=3600)
    st = await _state(rt, d["id"], "synthetic")
    assert (st["state"], st["error_class"]) == ("failed", "internal")
    assert SECRET not in (st["error"] or "") and "ValueError" in (st["error"] or "")
    assert coll.pool.opened(d["id"], "synthetic") == opened + 1  # not reused: reconnected


# ---------------------------------------------------------------- vcsim, end to end
def _cred(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


@requires_db
@pytest.mark.vcsim
async def test_vcenter_stopped_goes_failed_and_stale(
    rt: Runtime, admin: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    vc = vcsim_factory(version="8.0.3")
    rt.features.values["infra_virtualization"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    old = rt.infra_collector
    rt.infra_collector = c

    async def run() -> None:
        await c.idle()
        now[0] += 4000
        await c.reload()
        await c.run_due()
        await c.writer.flush()
        await rt.drain()

    try:
        r = await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
        assert r.status_code == 200, r.text
        d = await make_device(admin, name="vc-lost", host="localhost", infra_kind="service")
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": _cred(vc)}
        )
        assert r.status_code == 200, r.text
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings",
            json={"template_id": "vmware_vcenter", "dry_run": False},
        )
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        await c.load_settings()
        c.writer.start()
        await run()
        assert (await _state(rt, d["id"], "vsphere"))["state"] == "ok"
        vc.stop()
        await asyncio.sleep(0.2)
        # the inventory update is due (the session's own monotonic clock: as after
        # `infra_vsphere_update_interval_s` of real time) -> the poll meets the dead socket
        for sess in c.pool.slot(d["id"], "vsphere").sessions:
            sess.last_update = None
        await run()
        st = await _state(rt, d["id"], "vsphere")
        assert st["state"] == "failed", st
        assert st["error_class"] in ("refused", "timeout", "tls"), st
        page = (await admin.get("/api/infra/objects", params={"binding_id": bid})).json()
        assert page["stale"] is True, page
        status = await _q(
            rt,
            "SELECT status FROM sensors WHERE device_id = :d "
            "AND config ->> 'query' = 'collector.status'",
            d=d["id"],
        )
        assert status and all(s["status"] != "up" for s in status), status
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_virtualization", None)
