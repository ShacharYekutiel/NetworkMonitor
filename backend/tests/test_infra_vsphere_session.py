"""[infra-S1] S1-02: `VsphereSession` against vcsim (architecture § IT.6.3) — egress-checked
connect, `NameBoundContext`, verify / CA / pin checked by our own TLS wrapper before the first
SOAP request, login / re-login / logout, the resizable thread pool and the session lock.
The vcsim-marked tests skip with a reason when the simulator binary is missing."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from netmon.infra import credentials as cr
from netmon.infra import kinds
from netmon.infra.collector.interface import (
    CollectFailure,
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.vsphere import client, session, tls
from netmon.util import egress

WRONG_PIN = "0" * 64


def _secret(vc: Any, **kw: Any) -> dict[str, Any]:
    s = {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
        "pinned_sha256": None,
    }
    s.update(kw)
    return s


def _device(vc: Any, host: str | None = None) -> DeviceRef:
    return DeviceRef(1, "vc", host or vc.host)


async def _open(vc: Any, **kw: Any) -> session.VsphereSession:
    host = kw.pop("host", None)
    s = session.VsphereSession()
    await s.open(_device(vc, host), _secret(vc, **kw))
    return s


async def _failure(vc: Any, **kw: Any) -> CollectFailure:
    host = kw.pop("host", None)
    s = session.VsphereSession()
    with pytest.raises(CollectFailure) as e:
        await s.open(_device(vc, host), _secret(vc, **kw))
    await s.close()
    return e.value


def _sessions(content: Any) -> int:
    return len(content.sessionManager.sessionList or [])


# ------------------------------------------------------------------ TLS: verify, CA, pin
@pytest.mark.vcsim
async def test_login_verify_with_test_ca_and_logout(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    checker = await _open(vc)
    assert checker.about is not None and checker.about["api_type"] == "VirtualCenter"
    assert set(checker.about) == {
        "version",
        "build",
        "api_type",
        "api_version",
        "product_line",
        "instance_uuid",
        "product",  # [S1-14] VspherePreview.about.product
    }
    assert checker.certificate_sha256 == vc.cert_sha256
    s = await _open(vc)
    assert await checker.call(_sessions) == 2
    await s.close()
    assert not s.is_open
    assert await checker.call(_sessions) == 1  # logout on close
    await checker.close()


@pytest.mark.vcsim
async def test_pin_without_verify_and_with_verify(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc, verify_tls=False, ca_pem=None, pinned_sha256=vc.cert_sha256)
    assert s.about is not None
    await s.close()
    s = await _open(vc, pinned_sha256=vc.cert_sha256.upper())  # both checks pass
    await s.close()


@pytest.mark.vcsim
async def test_wrong_pin_sends_nothing(vcsim_factory: Any) -> None:
    """A wrong pin: the socket is closed right after the handshake — the shim (which logs
    every request) saw none, and the error names the fingerprint mismatch."""
    vc = vcsim_factory(shim="passthrough")
    vc.shim_clear_calls()
    for kw in (
        {"verify_tls": False, "ca_pem": None, "pinned_sha256": WRONG_PIN},
        {"pinned_sha256": WRONG_PIN},  # verify ON: the chain passes, the pin still fails
    ):
        f = await _failure(vc, **kw)
        assert (f.step, f.error_class) == ("tls", "tls")
        assert str(f) == tls.PIN_MISMATCH
        assert "does not match the pinned certificate" in str(f)
    assert vc.shim_calls() == []
    # the right pin through the same shim: requests arrive
    s = await _open(vc, pinned_sha256=vc.cert_sha256)
    await s.close()
    assert vc.shim_calls()


@pytest.mark.vcsim
async def test_verify_without_the_ca_fails_tls(vcsim_factory: Any) -> None:
    vc = vcsim_factory(shim="passthrough")
    vc.shim_clear_calls()
    f = await _failure(vc, ca_pem=None)
    assert (f.step, f.error_class) == ("tls", "tls")
    assert "certificate verify failed" in str(f)
    assert vc.shim_calls() == []


@pytest.mark.vcsim
async def test_name_bound_connect_to_the_checked_address(
    vcsim_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device names `vcsim.netmon.test` (in the certificate, not in DNS): the socket goes
    to the address the egress guard checked, SNI and the hostname check use the name."""
    vc = vcsim_factory(shim="passthrough")
    resolved: list[str] = []

    async def fake_resolve(host: str, port: int) -> list[str]:
        resolved.append(host)
        return [vc.host] if host == vc.server_name else []

    monkeypatch.setattr(egress, "_resolve", fake_resolve)
    s = await _open(vc, host=vc.server_name)
    assert resolved == [vc.server_name] and s.address == vc.host
    await s.close()
    # IT.6.12-2 evidence: pyVmomi sends the connect address in the Host header
    hosts = {c.get("host") for c in vc.shim_calls()}
    assert hosts == {f"{vc.host}:{vc.port}"}
    # a name the certificate does not carry fails the hostname check
    monkeypatch.setattr(egress, "_resolve", lambda h, p: _const([vc.host]))
    f = await _failure(vc, host="other.netmon.test")
    assert f.error_class == "tls" and "certificate verify failed" in str(f)


async def _const(v: Any) -> Any:
    return v


@pytest.mark.vcsim
async def test_egress_blocked_before_connect(
    vcsim_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    vc = vcsim_factory(shim="passthrough")
    vc.shim_clear_calls()
    egress.override_loopback(False)
    try:
        f = await _failure(vc)
    finally:
        egress.override_loopback(True)
    assert (f.step, f.error_class) == ("connect", "refused")
    assert "Blocked target" in str(f)
    assert vc.shim_calls() == []


# ------------------------------------------------------------------ login, re-login, back-off
@pytest.mark.vcsim
async def test_invalid_login_counts_for_backoff(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    f = await _failure(vc, password="not-the-password")
    assert (f.step, f.error_class, str(f)) == (
        "auth",
        "auth_failed",
        "vSphere authentication failed",
    )
    assert "not-the-password" not in str(f)
    pool = SessionPool()
    secret = _secret(vc, password="not-the-password")

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    job = CollectJob(
        job_id="j",
        source="vsphere",
        device=_device(vc),
        binding_ids=[1],
        queries=[ResolvedQuery(1, "about", "vsphere", {"mode": "about"})],
        credential=CredentialHandle("vsphere", "node:1"),
        deadline_s=60,
    )
    st = cr.PairState()
    now = cr_now()
    for _ in range(2):
        res = await pool.run_job(job, ExecCtx(), open_credential)
        assert res.outcome == "failed" and res.auth_failed is True
        assert res.error is not None and (res.error.step, res.error.cls) == ("auth", "auth_failed")
        st = cr.next_state(st, res.outcome, res.error.cls, now, cr.BackoffSettings())
    assert st.auth_failures == 2 and st.backoff_until is not None  # two failures → paused
    await pool.close()


def cr_now() -> Any:
    from datetime import UTC, datetime

    return datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.mark.vcsim
async def test_not_authenticated_relogs_in_once(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc)
    assert await s.call(lambda c: c.rootFolder.name) == "Datacenters"
    await s._run(client.logout, s.content)  # noqa: SLF001 - the server forgets the session
    assert await s.call(lambda c: c.rootFolder.name) == "Datacenters"
    assert s.relogins == 1
    # a re-login that is refused: auth_failed, no loop
    await s._run(client.logout, s.content)  # noqa: SLF001
    s._password = "changed-meanwhile"  # noqa: SLF001
    with pytest.raises(CollectFailure) as e:
        await s.call(lambda c: c.rootFolder.name)
    assert e.value.error_class == "auth_failed" and s.auth_failed and s.relogins == 2
    await s.close()


@pytest.mark.vcsim
async def test_job_about_through_the_registry(vcsim_factory: Any) -> None:
    vc = vcsim_factory(version="8.0.3")
    secret = _secret(vc)

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    pool = SessionPool()
    job = CollectJob(
        job_id="j",
        source="vsphere",
        device=_device(vc),
        binding_ids=[1],
        queries=[ResolvedQuery(1, "about", "vsphere", {"mode": "about"})],
        credential=CredentialHandle("vsphere", "node:1"),
        deadline_s=60,
    )
    res = await pool.run_job(job, ExecCtx(), open_credential)
    assert res.outcome == "ok", res
    row = res.results[0].rows[0]
    assert row["version"] == "8.0.3" and row["api_type"] == "VirtualCenter"
    assert pool.opened(1, "vsphere") == 1
    res = await pool.run_job(job, ExecCtx(), open_credential)  # the session is reused
    assert res.outcome == "ok" and pool.opened(1, "vsphere") == 1
    await pool.close()
    assert kinds.REGISTRY["vsphere"].session_factory().__class__ is session.VsphereSession


# ------------------------------------------------------------------ threads and the lock
async def test_thread_pool_resize_while_calls_run() -> None:
    pool = session.ThreadPool(2)
    loop = asyncio.get_running_loop()
    started = threading.Event()
    names: list[str] = []

    def slow() -> str:
        started.set()
        time.sleep(0.3)
        names.append(threading.current_thread().name)
        return "done"

    first = pool.executor()
    fut = loop.run_in_executor(first, slow)
    await asyncio.to_thread(started.wait, 5)
    assert pool.resize(4) is True and pool.workers == 4
    assert pool.resize(4) is False
    second = pool.executor()
    assert second is not first
    assert await fut == "done"  # the running call finished on the old pool
    assert await loop.run_in_executor(second, lambda: threading.current_thread().name)
    assert names[0].startswith(session.THREAD_PREFIX)
    with pytest.raises(RuntimeError):
        first.submit(lambda: None)  # the old pool takes nothing new
    pool.shutdown()


async def test_calls_of_one_session_never_overlap() -> None:
    """Even when a caller stops waiting (timeout), the next call of the same session waits
    for the thread of the previous one."""
    s = session.VsphereSession(session.ThreadPool(4))
    s._content = object()  # noqa: SLF001 - an open session without a server
    s._si = None  # noqa: SLF001
    active = [0]
    peak = [0]

    def work(_content: Any, d: float) -> float:
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(d)
        active[0] -= 1
        return d

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(s.call(work, 0.3), 0.05)
    results = await asyncio.gather(s.call(work, 0.05), s.call(work, 0.05))
    assert results == [0.05, 0.05] and peak[0] == 1
    s.threads.shutdown()


def test_failure_classes() -> None:
    import ssl

    assert session._failure(tls.PinMismatch("ab")).step == "tls"  # noqa: SLF001
    blocked = session._failure(egress.EgressBlocked("Blocked target: x"))  # noqa: SLF001
    assert (blocked.step, blocked.error_class) == ("connect", "refused")
    assert session._failure(TimeoutError()).error_class == "timeout"  # noqa: SLF001
    assert session._failure(ConnectionRefusedError()).error_class == "refused"  # noqa: SLF001
    v = ssl.SSLCertVerificationError("x")
    v.verify_message = "self-signed certificate"
    f = session._failure(v)  # noqa: SLF001
    assert (f.step, f.error_class) == ("tls", "tls") and "self-signed" in str(f)
    assert session._failure(ValueError("odd")).error_class == "protocol"  # noqa: SLF001


async def test_open_without_username_is_no_credentials() -> None:
    s = session.VsphereSession()
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "vc", "127.0.0.1"), {"password": "x"})
    assert (e.value.step, e.value.error_class) == ("auth", "no_credentials")


def test_name_bound_context_delegates() -> None:
    import ssl

    base = ssl.create_default_context()
    ctx = tls.NameBoundContext(base, " [vc.example.test.] ", "AB" * 32)
    assert ctx.server_name == "vc.example.test" and ctx.pinned_sha256 == "ab" * 32
    assert ctx.check_hostname is True and ctx.verify_mode == ssl.CERT_REQUIRED
    assert (
        tls.context_for({"verify_tls": False, "pinned_sha256": "c" * 64}, "h").check_hostname
        is False
    )


@pytest.mark.skipif(not __import__("os").environ.get("TEST_DATABASE_URL"), reason="no database")
async def test_thread_setting_resizes_the_pool(rt: Any, admin: Any) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    before = session.THREADS.workers
    c = InfraCollector(rt)
    try:
        r = await admin.put("/api/settings", json={"infra_collect_threads_vsphere": 5})
        assert r.status_code == 200, r.text
        await c._vsphere_threads()  # noqa: SLF001 - what load_settings / settings_changed run
        assert session.THREADS.workers == 5
    finally:
        session.THREADS.resize(before)
