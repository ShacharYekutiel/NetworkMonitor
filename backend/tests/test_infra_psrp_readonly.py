"""[infra-S6] S6-07 the PSRP client is read-only by construction (architecture § IT.11.6; NL-3,
NL-4; network-lead conditions (a) and the psrpcore source-review findings 1-6).

The server side is psrpcore's own `ServerRunspacePool` in-process (`FakeShell`): it logs every
pipeline it receives (command text, `is_script`, parameters) — the QA PSRP stub (S6-Q5) runs the
same assertions over WS-Man."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from netmon.infra.psrp import catalog, client, clixml

psrpcore = pytest.importorskip("psrpcore")

from tests.fakes_psrp import FakeShell  # noqa: E402 - after the importorskip

PKG = Path(__file__).resolve().parents[1] / "netmon" / "infra" / "psrp"
NAME_MARKER = "EXMARK01"
DB_MARKER = "DBMARK 01"


SERVERS = [
    {"Name": NAME_MARKER, "Fqdn": "exmark01.example.test", "Site": "Default",
     "AdminDisplayVersion": "Version 15.2 (Build 2562.17)", "PrivateKey": "never-kept"}
]  # fmt: skip


async def _open(shell: FakeShell) -> client.Runspace:
    rs = client.Runspace(shell, account="svc-excmd@example.test")
    await rs.open()
    return rs


# ------------------------------------------------------------------ runs
async def test_only_allow_listed_commands_arrive() -> None:
    shell = FakeShell({"Get-ExchangeServer": SERVERS,
                       "Get-MailboxDatabaseCopyStatus": [{"Name": f"{DB_MARKER}\\{NAME_MARKER}",
                                                          "Status": "Healthy",
                                                          "CopyQueueLength": 3}]})  # fmt: skip
    rs = await _open(shell)
    try:
        a = await rs.run(catalog.build("exchange.servers"), max_objects=10, max_chars=1024)
        b = await rs.run(catalog.build("exchange.copy_status", {"Server": NAME_MARKER}),
                         max_objects=10, max_chars=1024)  # fmt: skip
        c = await rs.run(catalog.build("exchange.dag_status"), max_objects=10, max_chars=1024)
    finally:
        await rs.close()
    assert shell.pipelines == [
        [("Get-ExchangeServer", False, [])],
        [("Get-MailboxDatabaseCopyStatus", False, [("Server", NAME_MARKER)])],
        [("Get-DatabaseAvailabilityGroup", False, [("Status", True)])],
    ]
    for cmds in shell.pipelines:  # one Command object, never a script, allow-listed only
        assert len(cmds) == 1 and cmds[0][1] is False and cmds[0][0] in catalog.ALLOWED_CMDLETS
    assert a.rows == [{"Name": NAME_MARKER, "Fqdn": "exmark01.example.test",
                       "AdminDisplayVersion": "Version 15.2 (Build 2562.17)", "Edition": None,
                       "ServerRole": None, "Site": "Default"}]  # fmt: skip
    assert "PrivateKey" not in a.rows[0]  # reduced to the allow-listed properties
    assert b.rows[0]["Status"] == "Healthy" and b.rows[0]["CopyQueueLength"] == 3
    assert c.rows == [] and c.state == "Completed"
    assert rs.runs == ["exchange.servers (0 parameters)", "exchange.copy_status (1 parameter)",
                       "exchange.dag_status (1 parameter)"]  # fmt: skip
    assert shell.ops[0] == "create" and shell.ops[-1] == "delete"  # the session always closed
    # finding 3: no application arguments reach $PSSenderInfo
    assert not shell.app_args


async def test_max_objects_truncates() -> None:
    shell = FakeShell({"Get-Queue": [{"Identity": f"q{i}", "MessageCount": i} for i in range(5)]})
    rs = await _open(shell)
    try:
        r = await rs.run(catalog.build("exchange.queues", {"Server": "EX01"}), max_objects=2,
                         max_chars=1024)  # fmt: skip
    finally:
        await rs.close()
    assert r.truncated and [x["Identity"] for x in r.rows] == ["q0", "q1"]


async def test_missing_cmdlet_is_reported() -> None:
    shell = FakeShell(missing=("Get-Queue",))
    rs = await _open(shell)
    try:
        r = await rs.run(catalog.build("exchange.queues", {"Server": "EX01"}), max_objects=2,
                         max_chars=1024)  # fmt: skip
    finally:
        await rs.close()
    assert r.missing and r.errors
    assert "'Get-Queue'" not in r.errors[0]  # quoted literals cut (NL-3)


async def test_send_time_check_refuses_and_sends_nothing() -> None:
    shell = FakeShell()
    rs = await _open(shell)
    before = list(shell.ops)
    try:
        for spec in (
            catalog.CommandSpec("exchange.servers", "Set-ExchangeServer", ()),
            catalog.CommandSpec("exchange.queues", "Get-Queue", (("Server", "EX01; Stop"),)),
            catalog.CommandSpec("x", "Invoke-Expression", (("Command", "Get-Date"),)),
        ):
            with pytest.raises(catalog.CatalogError):
                await rs.run(spec, max_objects=1, max_chars=10)
    finally:
        await rs.close()
    assert shell.ops == [*before, "delete"] and shell.pipelines == []


def test_assert_pipeline_refuses_script_and_extra_commands() -> None:
    pool = client.make_pool()
    spec = catalog.build("exchange.servers")
    ps = psrpcore.ClientPowerShell(pool)
    ps.add_command(psrpcore.Command("Get-ExchangeServer", is_script=True))
    with pytest.raises(catalog.CatalogError):
        client.assert_pipeline(ps, spec)
    ps = psrpcore.ClientPowerShell(pool)
    ps.add_command(psrpcore.Command("Get-ExchangeServer"))
    ps.add_command(psrpcore.Command("Get-ExchangeServer"))
    with pytest.raises(catalog.CatalogError):
        client.assert_pipeline(ps, spec)
    ps = psrpcore.ClientPowerShell(pool)
    cmd = psrpcore.Command("Get-ExchangeServer")
    cmd.parameters.append(("Identity", "EX01"))
    ps.add_command(cmd)
    with pytest.raises(catalog.CatalogError):
        client.assert_pipeline(ps, spec)
    ok = client.build_pipeline(pool, spec)
    client.assert_pipeline(ok, spec)


async def test_public_key_request_refused_no_key(caplog: pytest.LogCaptureFixture) -> None:
    """Finding 4: a server PublicKeyRequest is refused with a logged reason; no key exists."""
    shell = FakeShell(request_key=True)
    rs = client.Runspace(shell)
    with pytest.raises(client.PsrpError) as e:
        await rs.open()
    await rs.close()
    assert e.value.reason == "runspace_refused"
    assert rs.pool._exchange_key is None  # noqa: SLF001 - psrpcore's own field
    assert "session key" in caplog.text
    assert shell.ops[-1] == "delete"


# ------------------------------------------------------------------ finding 1: logging (NL-3)
async def test_debug_root_logs_nothing_of_the_exchange(caplog: pytest.LogCaptureFixture) -> None:
    """Root at DEBUG: psrpcore must not log decoded PSRP XML (cmdlet names, parameters,
    returned server / database names)."""
    shell = FakeShell({"Get-ExchangeServer": SERVERS})  # the test's own server side
    root = logging.getLogger()
    old = root.level
    caplog.set_level(logging.DEBUG)
    # someone lowers psrpcore's level: the pin holds it again before every pass
    logging.getLogger("psrpcore._base").setLevel(logging.DEBUG)
    try:
        rs = await _open(shell)
        try:
            await rs.run(catalog.build("exchange.copy_status", {"Server": NAME_MARKER}),
                         max_objects=10, max_chars=1024)  # fmt: skip
            await rs.run(catalog.build("exchange.servers"), max_objects=10, max_chars=1024)
        finally:
            await rs.close()
    finally:
        root.setLevel(old)
    text = caplog.text + " ".join(r.getMessage() for r in caplog.records)
    for marker in (NAME_MARKER, "Get-MailboxDatabaseCopyStatus", "Get-ExchangeServer", "<Obj",
                   "exmark01.example.test"):  # fmt: skip
        assert marker not in text, marker
    assert not [r for r in caplog.records if r.name.startswith("psrpcore") and r.levelno < 30]
    assert logging.getLogger("psrpcore").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("psrpcore._base").getEffectiveLevel() >= logging.WARNING


# ------------------------------------------------------------------ static scans (NL-4)
_FORBIDDEN = re.compile(
    r"add_script|AddScript|is_script\s*=\s*True|Invoke-Expression|ScriptBlock|"
    r"InformationRecord\.create|ClixmlOutput|PSSecureString|SecureString\(|DPAPI|"
    r"application_arguments\s*=\s*(?!None)|exchange_key\(\)\s*$"
)


def test_static_no_script_text_in_the_psrp_package() -> None:
    files = sorted(PKG.glob("*.py"))
    assert files
    for f in files:
        for n, line in enumerate(f.read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            # docstrings name the forbidden calls; the scan is about code
            if code.strip().startswith(("-", "`", '"""')) or re.match(r"\s*\d+\. ", code):
                continue
            if "never" in code.lower() and "(" not in code.split("never", 1)[0]:
                continue
            assert not _FORBIDDEN.search(code), f"{f.name}:{n}: {line.strip()}"


def test_only_client_and_clixml_import_psrpcore() -> None:
    infra = PKG.parent
    users = {
        str(p.relative_to(infra))
        for p in infra.rglob("*.py")
        if re.search(r"^\s*(from|import) psrpcore", p.read_text(), re.M)
    }
    assert users <= {"psrp/client.py", "psrp/clixml.py"}, users


def test_clixml_values() -> None:
    import datetime as dt

    assert clixml.value("1.5 GB (1,610,612,736 bytes)") == 1_610_612_736
    assert clixml.value(dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)) == "2026-01-02T03:04:05Z"
    assert clixml.value(["a", 1]) == '["a", 1]'
    assert clixml.value(b"\x01") is None
    with pytest.raises(clixml.ClixmlRefused):
        clixml.scan(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>')
