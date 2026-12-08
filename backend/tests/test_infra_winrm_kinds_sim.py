"""[infra-S3] S3-03 / S3-05 the WinRM kinds against the WS-Man simulator (tests/sim/winrm, S3-Q0),
over the product's session (Basic over HTTPS):

- an invalid query (unknown property) → status `error` with the nested WMI code 0x80041017 (not
  the outer WS-Man 0x80338000); an unknown class → `not_present`; WMI ACL refused → `denied`;
- `service_state` on 2012 R2 (no DelayedAutoStart) → retried without it, the result saying so;
- `event_log` cursor: from a cursor, only the newer records; a cleared log → read again with
  the note;
- the composite `registry.pending_reboot` per version (2016 none, 2019 component servicing,
  2022 file renames, 2025 Windows Update);
- `process` never asks for CommandLine / ExecutablePath (simulator log)."""

# ruff: noqa: E501
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest

from netmon.infra import kinds
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.winrm import session, wql, wsman


async def _session(sim: Any, profile: str = "nonadmin") -> session.WinrmSession:
    s = session.WinrmSession()
    secret = {"auth": "basic", "username": sim.username(profile), "password": sim.password,
              "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, "srv", sim.host), secret)
    return s


async def _run(s: Any, kind: str, fields: dict[str, Any], cursor: Any = None) -> Any:
    vf = kinds.validate_query_fields(kind, fields, "q")
    q = ResolvedQuery(1, "q", kind, vf.fields, timeout_s=20, cursor=cursor)
    return await kinds.get(kind).execute(s, q, ExecCtx())  # type: ignore[union-attr]


async def test_faults_from_the_simulator(winrm_sim: Any) -> None:
    s = await _session(winrm_sim)
    try:
        client = await s.ensure(ExecCtx())
        with pytest.raises(wsman.WsmanError) as e:
            await client.enumerate(
                "root/cimv2",
                wql.select("Win32_Service", ["Name", "NoSuchProperty"]),
                wsman.Limits(timeout_s=20),
            )
        assert e.value.wmi_code == 0x80041017 and e.value.status == "error"
        res = await _run(s, "wmi_class", {"class": "Win32_NoSuchClass", "properties": ["Name"]})
        assert res.status == "not_present"
    finally:
        await s.close()
    s = await _session(winrm_sim, "no_wmi_acl")
    try:
        res = await _run(s, "wmi_method_read", {"ref": "registry.pending_reboot"})
        assert res.status == "denied"
    finally:
        await s.close()


async def test_service_state_on_2012r2(winrm_sim_factory: Any) -> None:
    sim = winrm_sim_factory(version="2012r2")
    s = await _session(sim)
    try:
        res = await _run(s, "service_state", {})
        assert res.status == "ok" and res.message == "not on this version: DelayedAutoStart"
        assert res.rows and "DelayedAutoStart" not in res.rows[0]
    finally:
        await s.close()


async def test_event_log_cursor_and_cleared_log(winrm_sim: Any) -> None:
    s = await _session(winrm_sim)
    try:
        first = await _run(
            s,
            "event_log",
            {"log": "System", "types": ["error", "warning", "information"]},
            {"log": "System", "record": 0},
        )
        assert first.status == "ok" and first.cursor is not None
        start = first.cursor["record"]
        added = winrm_sim.eventlog_add("System", {"type": 1, "code": 7031, "source": "Service Control Manager", "message": "stopped"},
                                       {"type": 2, "code": 1014, "source": "DNS Client Events", "message": "timeout"})  # fmt: skip
        nxt = await _run(s, "event_log", {"log": "System"}, first.cursor)
        assert [r["record"] for r in nxt.rows] == sorted(
            (a["RecordNumber"] for a in added), reverse=True
        )
        assert nxt.cursor == {"log": "System", "record": start + 2}
        assert {r["type"] for r in nxt.rows} == {"error", "warning"} and all(
            r["time"] for r in nxt.rows
        )
        same = await _run(s, "event_log", {"log": "System"}, nxt.cursor)
        assert same.rows == [] and same.cursor == nxt.cursor and same.message is None
        winrm_sim.eventlog_clear("System")
        cleared = await _run(s, "event_log", {"log": "System"}, nxt.cursor)
        assert cleared.status == "ok"
        assert (
            cleared.message
            == "the System log was cleared or wrapped since the last collection; read again from the look-back"
        )
    finally:
        await s.close()


@pytest.mark.parametrize(
    ("version", "want"),
    [
        (
            "2016",
            {
                "component_servicing": 0,
                "windows_update": 0,
                "file_rename_operations": 0,
                "pending": 0,
            },
        ),
        (
            "2019",
            {
                "component_servicing": 1,
                "windows_update": 0,
                "file_rename_operations": 0,
                "pending": 1,
            },
        ),
        (
            "2022",
            {
                "component_servicing": 0,
                "windows_update": 0,
                "file_rename_operations": 1,
                "pending": 1,
            },
        ),
        (
            "2025",
            {
                "component_servicing": 0,
                "windows_update": 1,
                "file_rename_operations": 0,
                "pending": 1,
            },
        ),
    ],
)
async def test_pending_reboot_per_version(
    winrm_sim_factory: Any, version: str, want: dict[str, int]
) -> None:
    sim = winrm_sim_factory(version=version)
    s = await _session(sim)
    try:
        res = await _run(s, "wmi_method_read", {"ref": "registry.pending_reboot"})
        assert res.status == "ok" and res.rows == [want]
    finally:
        await s.close()
    assert {e.get("wmi_method") for e in sim.log() if e.get("op") == "invoke"} == {
        "EnumKey",
        "GetMultiStringValue",
    }


async def test_process_never_asks_for_command_lines(winrm_sim: Any) -> None:
    winrm_sim.clear_log()
    s = await _session(winrm_sim)
    try:
        res = await _run(s, "process", {})
        assert res.status == "ok" and res.rows
        assert all("CommandLine" not in r and "ExecutablePath" not in r for r in res.rows)
    finally:
        await s.close()
    wqls = [e.get("wql") or "" for e in winrm_sim.log() if e.get("op") == "enumerate"]
    assert wqls and not any("CommandLine" in w or "ExecutablePath" in w for w in wqls)
