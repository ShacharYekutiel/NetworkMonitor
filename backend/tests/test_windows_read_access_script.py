"""[infra-S3] S3-AR: `deploy/windows-read-access/Test-NetmonReadAccess.ps1` must stay read-only.

A static check (no PowerShell needed): every `Verb-Noun` command in the script must be on a
read-only allow-list, the one WMI method it calls must be GetSecurityDescriptor, and no other
writing construct (external tools, WMI write methods, remote sessions, dynamic code) may appear.
A new command in the script fails this test until it is reviewed and added here on purpose."""

from __future__ import annotations

import re
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "deploy"
    / "windows-read-access"
    / "Test-NetmonReadAccess.ps1"
)

# every command the script may use: reads, local formatting, and loading a module into the session
ALLOWED = {
    "ForEach-Object",
    "Format-Table",
    "Get-ADGroupMember",
    "Get-CimInstance",
    "Get-ClusterAccess",
    "Get-Date",
    "Get-Item",
    "Get-LocalGroupMember",
    "Get-Module",
    "Get-NetFirewallAddressFilter",
    "Get-NetFirewallPortFilter",
    "Get-NetFirewallRule",
    "Get-Service",
    "Get-WSManInstance",
    "Import-Module",
    "Invoke-CimMethod",  # only GetSecurityDescriptor, checked below
    "Out-String",
    "Test-Path",
    "Where-Object",
    "Write-Output",
}
FORBIDDEN_VERBS = (
    "Add|Block|Clear|Connect|Copy|Disable|Disconnect|Dismount|Enable|Enter|Export|Grant|Install|"
    "Invoke-Command|Invoke-Expression|Invoke-RestMethod|Invoke-WebRequest|Mount|Move|New|Publish|"
    "Push|Register|Remove|Rename|Reset|Restart|Restore|Resume|Revoke|Set|Start|Stop|Suspend|"
    "Unblock|Uninstall|Unregister|Update|Write-EventLog"
)
OTHER_FORBIDDEN = [
    (
        r"\.(Put|Delete|Create|Change|SetSecurityDescriptor|SetSD|StartService|StopService)\s*\(",
        "WMI write method",
    ),
    (
        r"(^|[\s;|&(])(reg|sc|netsh|winrm|wmic|icacls|cacls|net|cmd|powershell|pwsh)(\.exe)?\s",
        "external tool",
    ),
    (r"-ComputerName\b|-CimSession\b|New-PSSession|Enter-PSSession", "remote target"),
    (r"\biex\b|\[scriptblock\]::Create|\[WMIClass\]|\[ADSI\]", "dynamic code or writable object"),
    (r"Set-ItemProperty|New-ItemProperty|Remove-ItemProperty|HKLM:|HKCU:", "registry write path"),
    (r">\s*\S|Out-File|Set-Content|Add-Content", "file write"),
]


def _code() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)  # block comments (the help text)
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())  # line comments


def test_script_exists_and_says_it_changes_nothing() -> None:
    head = SCRIPT.read_text(encoding="utf-8")[:2000]
    assert "THIS SCRIPT CHANGES NOTHING" in head


def test_only_allowed_commands() -> None:
    used = set(re.findall(r"\b([A-Z][a-z]+-[A-Z][A-Za-z]+)\b", _code()))
    assert used, "no command found: the parser is broken"
    assert used <= ALLOWED, f"commands not on the read-only allow-list: {sorted(used - ALLOWED)}"


def test_no_forbidden_verb() -> None:
    bad = re.findall(rf"\b(?:{FORBIDDEN_VERBS})-[A-Z][A-Za-z]+\b", _code())
    assert not bad, f"writing commands: {bad}"


def test_only_read_method_invoked() -> None:
    for line in _code().splitlines():
        if "Invoke-CimMethod" in line:
            assert "-MethodName GetSecurityDescriptor" in line, line.strip()


def test_no_other_writing_construct() -> None:
    code = _code()
    for pattern, what in OTHER_FORBIDDEN:
        m = re.search(pattern, code, flags=re.M)
        assert m is None, f"{what}: {m.group(0)!r}"
