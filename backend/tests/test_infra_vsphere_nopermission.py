"""[infra-S1] Owner's test round (bef8545): an account vCenter authenticates but refuses to log
in because it has no permission on the root folder (an SSO user / group with no Permission, or
the role below the root): `sessionManager.Login` raises `vim.fault.NoPermission`. It was
reported as `connect` / `protocol` with pyVmomi's raw text ("vSphere test failed at connect:
vim.fault.NoPermission: …"), read as "unreachable". Now `auth` / `access_denied` (the existing
class: authenticated, not authorised; data-model § error_class) with a message that names the fix,
never counting for the authentication back-off (only `auth_failed` does)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure, CollectJob, DeviceRef, ExecCtx
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.vsphere import client, conntest, session

SECRET_PASSWORD = "s3cret-Pa55-for-noperm"  # noqa: S105 - a test value, never sent


def _no_permission() -> BaseException:
    pv = client.import_pyvmomi()
    return pv.vim.fault.NoPermission(msg="Permission to perform this operation was denied.")


def test_failure_of_no_permission_at_login() -> None:
    pytest.importorskip("pyVmomi")
    pv = client.import_pyvmomi()
    f = session._failure(_no_permission(), pv)  # noqa: SLF001
    assert (f.step, f.error_class) == ("auth", "access_denied")
    assert "no permission on the vCenter" in str(f) and "Read-only" in str(f)
    assert "Propagate to children" in str(f)
    # InvalidLogin stays what it was
    bad = session._failure(pv.vim.fault.InvalidLogin(), pv)  # noqa: SLF001
    assert (bad.step, bad.error_class) == ("auth", "auth_failed")


class _NoPermissionSession(session.VsphereSession):
    """connect and TLS succeed; Login raises vim.fault.NoPermission (the real `open`)."""

    async def open(self, device: DeviceRef, secret: Any) -> None:  # type: ignore[override]
        self.address, self.certificate_sha256 = "192.0.2.10", "ab" * 32
        try:
            raise _no_permission()
        except Exception as exc:  # noqa: BLE001 - as `open` classifies a login failure
            raise session._failure(exc, client.import_pyvmomi()) from None  # noqa: SLF001


async def test_conntest_stops_at_auth_with_the_fix() -> None:
    pytest.importorskip("pyVmomi")
    ok, body = await conntest.run(
        "vc.example.test",
        {"username": "netmon-ro", "password": SECRET_PASSWORD},
        session_factory=_NoPermissionSession,
    )
    assert not ok and body["step"] == "auth"
    assert [(s["step"], s["ok"]) for s in body["steps"]] == [
        ("connect", True),
        ("tls", True),
        ("auth", False),
        ("about", False),
        ("privileges", False),
    ]
    assert body["message"].startswith("vSphere test failed at auth: ")
    assert "no permission on the vCenter" in body["message"]
    assert body["message_l10n"] == texts.VSPHERE_NO_PERMISSION
    assert SECRET_PASSWORD not in repr(body)


async def test_open_login_no_permission_through_the_real_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`VsphereSession.open` itself: connect fine, Login refused with NoPermission."""
    pytest.importorskip("pyVmomi")
    from types import SimpleNamespace

    async def addresses(host: str, port: int, timeout: float = 0) -> list[str]:
        return ["192.0.2.10"]

    def login(_content: Any, user: str, password: str) -> None:
        raise _no_permission()

    si = SimpleNamespace(_stub=SimpleNamespace(pool=[], DropConnections=lambda: None))
    monkeypatch.setattr(session.egress, "checked_addresses", addresses)
    monkeypatch.setattr(client, "connect", lambda *a: (si, SimpleNamespace()))
    monkeypatch.setattr(client, "login", login)
    s = session.VsphereSession()
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "vc", "vc.example.test"), {"username": "u", "password": "p"})
    assert (e.value.step, e.value.error_class) == ("auth", "access_denied")
    assert not s.auth_failed and not s.is_open  # never counts for the back-off


async def test_job_failure_is_access_denied_without_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The collection job's result: `auth` / `access_denied`, `auth_failed` False (no back-off),
    the actionable text; its `error_l10n` and the device's status text say the same."""
    pytest.importorskip("pyVmomi")
    import dataclasses

    from netmon.infra import kinds
    from netmon.infra.collector.interface import CredentialHandle, ResolvedQuery

    pool = SessionPool()
    spec = kinds.REGISTRY["vsphere"]
    monkeypatch.setitem(
        kinds.REGISTRY, "vsphere", dataclasses.replace(spec, session_factory=_NoPermissionSession)
    )

    async def opener(handle: Any) -> dict[str, Any]:
        return {"username": "netmon-ro", "password": SECRET_PASSWORD}

    job = CollectJob(
        CollectJob.new_id(),
        "vsphere",
        DeviceRef(1, "vc", "vc.example.test", "service"),
        [1],
        [ResolvedQuery(1, "about", "vsphere", {})],
        CredentialHandle("vsphere", "device", 1),
        30,
    )
    res = await pool.run_job(job, ExecCtx(), opener)
    assert res.outcome == "failed" and res.error is not None
    assert (res.error.step, res.error.cls) == ("auth", "access_denied")
    assert not res.auth_failed
    assert "no permission on the vCenter" in res.error.message
    assert SECRET_PASSWORD not in repr(res)
    l10n = texts.collection_error(
        source="vsphere",
        state="failed",
        step="auth",
        cls="access_denied",
        error=res.error.message,
        pause_until=None,
        now=datetime.now(UTC),
    )
    assert l10n == texts.VSPHERE_NO_PERMISSION
    assert "Read-only" in l10n["en"] and "Read-only" in l10n["he"]
    # other sources keep the generic text
    assert (
        texts.collection_error(
            source="winrm",
            state="failed",
            step="auth",
            cls="access_denied",
            error="x",
            pause_until=None,
            now=datetime.now(UTC),
        )
        != texts.VSPHERE_NO_PERMISSION
    )
