"""[infra-S3] QA2 S3-02 defect: `WinrmSession.open` built its client under the default protections,
so `infra_ntlm_allowed` ON / `infra_winrm_https_only` OFF never took effect for the collector or
the bind preview (both open before the first query). Now:

- the session pool and the preview hand the installation's settings (`ExecCtx`) to the session
  before `open` (`apply_ctx`), and the API preview's ExecCtx carries the WinRM fields;
- settings at their defaults (or nothing given) → the default-deny still applies (HTTPS only, no
  NTLM), with the IT.8.7 step / class;
- a setting changed while a session is open: `ensure(ctx)` rebuilds; a stricter one that refuses
  the credential closes the session and raises a `WsmanError` keeping the step / reason."""

# ruff: noqa: E501  (one case per line)
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.winrm import session, wql, wsman

DEV = DeviceRef(1, "srv", "127.0.0.1")
ALLOW = ExecCtx(winrm_https_only=False, winrm_ntlm_allowed=True)


def _ntlm(sim: Any, transport: str = "https") -> dict[str, Any]:
    s: dict[str, Any] = {"auth": "ntlm", "username": sim.username(), "password": sim.password}
    if transport == "http":
        return {**s, "transport": "http", "port": urlsplit(sim.http_url).port}
    return {**s, "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}


async def _version(s: session.WinrmSession, ctx: ExecCtx) -> str:
    c = await s.ensure(ctx)
    rows, _ = await c.enumerate(
        "root/cimv2", wql.select("Win32_OperatingSystem", ["Version"]), wsman.Limits(timeout_s=20)
    )
    return str(rows[0]["Version"])


@pytest.mark.parametrize(
    ("secret_of", "ctx", "step", "cls", "text"),
    [
        (lambda sim: _ntlm(sim), None, "auth", "protocol", "NTLM is turned off (setting infra_ntlm_allowed)"),
        (lambda sim: _ntlm(sim), ExecCtx(), "auth", "protocol", "NTLM is turned off (setting infra_ntlm_allowed)"),
        (lambda sim: _ntlm(sim, "http"), ExecCtx(winrm_ntlm_allowed=True), "connect", "protocol",
         "WinRM over HTTP is turned off (setting infra_encrypted_transport_only)"),
    ],
    ids=["nothing-given", "defaults", "http-at-default"],
)  # fmt: skip
async def test_default_deny_applies_at_the_defaults(
    winrm_sim: Any, secret_of: Any, ctx: ExecCtx | None, step: str, cls: str, text: str
) -> None:
    assert (ExecCtx().winrm_https_only, ExecCtx().winrm_ntlm_allowed) == (True, False)
    winrm_sim.clear_log()
    s = session.WinrmSession()
    if ctx is not None:
        s.apply_ctx(ctx)
    with pytest.raises(CollectFailure) as e:
        await s.open(DEV, secret_of(winrm_sim))
    assert (e.value.step, e.value.error_class, str(e.value)) == (step, cls, text)
    assert winrm_sim.log() == []  # nothing was sent


async def test_the_installations_settings_reach_open(winrm_sim: Any) -> None:
    for transport in ("https", "http"):
        s = session.WinrmSession()
        s.apply_ctx(ALLOW)
        await s.open(DEV, _ntlm(winrm_sim, transport))
        try:
            assert s.mechanism == "ntlm"
            assert (await _version(s, ALLOW)).startswith("10.0.")
        finally:
            await s.close()


async def test_a_stricter_setting_closes_the_open_session(winrm_sim: Any) -> None:
    s = session.WinrmSession()
    s.apply_ctx(ALLOW)
    await s.open(DEV, _ntlm(winrm_sim, "http"))
    try:
        assert (await _version(s, ALLOW)).startswith("10.0.")
        # NTLM turned off while the session is open
        with pytest.raises(wsman.WsmanError) as e:
            await s.ensure(ExecCtx(winrm_https_only=False))
        assert (e.value.status, e.value.step, e.value.reason) == ("error", "auth", "protocol")
        assert "infra_ntlm_allowed" in e.value.message
        assert s.client is None and s.http is None  # closed: nothing built under the old rules
        # HTTPS only turned on: refused at connect
        with pytest.raises(wsman.WsmanError) as e:
            await s.ensure(ExecCtx(winrm_ntlm_allowed=True))
        assert (e.value.step, e.value.reason) == ("connect", "protocol")
        # allowed again: rebuilt
        assert (await _version(s, ALLOW)).startswith("10.0.")
    finally:
        await s.close()


class _Rec:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.calls.append(("ctx", ctx.winrm_ntlm_allowed))

    async def open(self, device: DeviceRef, secret: Any) -> None:
        self.calls.append(("open", device.id))


async def test_pool_and_preview_apply_the_ctx_before_open() -> None:
    from types import SimpleNamespace

    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.sessions import SessionPool

    rec = _Rec()
    spec = SimpleNamespace(session_factory=lambda: rec)
    pool = SessionPool()
    slot = pool.slot(1, "winrm")
    job = SimpleNamespace(device=DEV, credential=None)
    assert await pool._take(slot, job, spec, None, ALLOW) is rec  # noqa: SLF001
    assert rec.calls == [("ctx", True), ("open", 1)]
    rec2 = _Rec()
    runner = pv.Runner(DEV, ALLOW, credentials={}, open_credential=None, blocked={})
    assert await runner._session("winrm", SimpleNamespace(session_factory=lambda: rec2)) is rec2  # noqa: SLF001
    assert rec2.calls == [("ctx", True), ("open", 1)]
