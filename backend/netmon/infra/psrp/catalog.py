"""[infra-S6] S6-07 **THE allow-list** of the PSRP collector (architecture § IT.11.6; NL-4).

Code, reviewed like code, never extended by a template. These eight commands are the complete
set the code can send: the seven `Get-*` cmdlets of the table below, plus `Get-Command` (only
for the excess check, IT.11.7; never referable from a template). Each is sent as **one
`Command` object** (a cmdlet name plus named parameters) — never script text.

- Parameters are typed: a member server name (`SERVER_RE`) or a database name (`DATABASE_RE`),
  values only from our own LDAP reads, or a switch the entry always sets (`-Status`).
- `build(ref, args)` is the only way a command spec is made; `check(spec)` runs again right
  before the pipeline is sent (send-time check; anything off the list → `CatalogError`, nothing
  sent).
- `properties`: what is kept from each output object (everything else dropped,
  `clixml.reduce`). Every property list is **unverified** per version.

Pure module."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

SERVER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
DATABASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
VALUE_RES = {"server": SERVER_RE, "database": DATABASE_RE}
GET_COMMAND = "Get-Command"
GET_COMMAND_PROPERTIES = ("Name", "CommandType")


class CatalogError(ValueError):
    """A command, parameter or value outside the allow-list (the message names the ref /
    parameter, never a value)."""


@dataclass(frozen=True)
class Entry:
    ref: str
    cmdlet: str
    params: Mapping[str, str] = field(default_factory=dict)  # name -> value type
    switches: tuple[str, ...] = ()  # always set
    required: tuple[str, ...] = ()
    exclusive: bool = False  # at most one of `params`
    member_param: str | None = None  # bound per member server by `for_each_member`
    properties: tuple[str, ...] = ()


ENTRIES: tuple[Entry, ...] = (
    Entry(
        "exchange.copy_status",
        "Get-MailboxDatabaseCopyStatus",
        params={"Server": "server", "Identity": "database"},
        exclusive=True,
        member_param="Server",
        properties=(
            "Name",
            "DatabaseName",
            "MailboxServer",
            "Status",
            "ContentIndexState",
            "CopyQueueLength",
            "ReplayQueueLength",
            "LastInspectedLogTime",
            "ActivationPreference",
            "ActiveDatabaseCopy",
        ),  # fmt: skip
    ),
    Entry(
        "exchange.database_status",
        "Get-MailboxDatabase",
        switches=("Status",),
        properties=(
            "Name",
            "Server",
            "MountedOnServer",
            "Mounted",
            "DatabaseSize",
            "AvailableNewMailboxSpace",
            "LastFullBackup",
            "LastIncrementalBackup",
            "MasterServerOrAvailabilityGroup",
            "ActivationPreference",
        ),  # fmt: skip
    ),
    Entry(
        "exchange.dag_status",
        "Get-DatabaseAvailabilityGroup",
        switches=("Status",),
        properties=(
            "Name",
            "Servers",
            "OperationalServers",
            "PrimaryActiveManager",
            "WitnessServer",
            "WitnessShareInUse",
        ),  # fmt: skip
    ),
    Entry(
        "exchange.servers",
        "Get-ExchangeServer",
        properties=("Name", "Fqdn", "AdminDisplayVersion", "Edition", "ServerRole", "Site"),
    ),
    Entry(
        "exchange.component_state",
        "Get-ServerComponentState",
        params={"Identity": "server"},
        required=("Identity",),
        member_param="Identity",
        properties=("Component", "State"),
    ),
    Entry(
        "exchange.queues",
        "Get-Queue",
        params={"Server": "server"},
        member_param="Server",
        # no LastError: it can carry addresses
        properties=("Identity", "DeliveryType", "Status", "MessageCount", "NextHopDomain"),
    ),
    Entry(
        "exchange.certificates",
        "Get-ExchangeCertificate",
        params={"Server": "server"},
        member_param="Server",
        # never PrivateKey, RawData or export data
        properties=(
            "Thumbprint",
            "Subject",
            "Issuer",
            "NotBefore",
            "NotAfter",
            "Services",
            "Status",
            "IsSelfSigned",
            "CertificateDomains",
        ),  # fmt: skip
    ),
)
CATALOG: dict[str, Entry] = {e.ref: e for e in ENTRIES}
REFS: tuple[str, ...] = tuple(CATALOG)
# every command the code can send (the excess check compares the session's list with this)
ALLOWED_CMDLETS: frozenset[str] = frozenset({*(e.cmdlet for e in ENTRIES), GET_COMMAND})
# [IT.11.7] the RBAC session's own proxy commands (exact set unverified; recorded at the stop)
PROXY_COMMANDS: frozenset[str] = frozenset(
    {
        "Get-Command",
        "Get-FormatData",
        "Get-Help",
        "Select-Object",
        "Measure-Object",
        "Out-Default",
        "Exit-PSSession",
    }  # fmt: skip
)


@dataclass(frozen=True)
class CommandSpec:
    """One command to send: the cmdlet and its named parameters (`(name, value)`; a switch has
    value True). `ref` names it in logs and audit (with the parameter count, never values)."""

    ref: str
    cmdlet: str
    parameters: tuple[tuple[str, Any], ...] = ()

    @property
    def parameter_count(self) -> int:
        return len(self.parameters)

    def label(self) -> str:
        """What a log / audit / event may say about this run (NL-3)."""
        n = self.parameter_count
        return f"{self.ref} ({n} parameter{'s' if n != 1 else ''})"


def value_ok(kind: str, value: Any) -> bool:
    rx = VALUE_RES.get(kind)
    return rx is not None and isinstance(value, str) and bool(rx.match(value))


def check_args(entry: Entry, args: Mapping[str, Any] | None) -> dict[str, str]:
    """Typed arguments of one entry (raises `CatalogError`)."""
    a = dict(args or {})
    for k in a:
        if k not in entry.params:
            raise CatalogError(f"{entry.ref} takes no parameter {k}")
    if entry.exclusive and len(a) > 1:
        raise CatalogError(f"{entry.ref} takes at most one of {', '.join(entry.params)}")
    for k in entry.required:
        if k not in a:
            raise CatalogError(f"{entry.ref} needs the parameter {k}")
    for k, v in a.items():
        if not value_ok(entry.params[k], v):
            raise CatalogError(f"{entry.ref}: parameter {k} is not a valid {entry.params[k]} name")
    return {k: str(v) for k, v in a.items()}


def build(ref: str, args: Mapping[str, Any] | None = None) -> CommandSpec:
    """The command of an allow-listed ref (raises `CatalogError`)."""
    entry = CATALOG.get(ref)
    if entry is None:
        raise CatalogError(f"{ref} is not an approved command")
    a = check_args(entry, args)
    params: list[tuple[str, Any]] = [(k, a[k]) for k in entry.params if k in a]
    params.extend((s, True) for s in entry.switches)
    return check(CommandSpec(ref, entry.cmdlet, tuple(params)))


def get_command() -> CommandSpec:
    """`Get-Command` without parameters: the excess check only (IT.11.7)."""
    return CommandSpec("excess_check", GET_COMMAND, ())


def check(spec: CommandSpec) -> CommandSpec:
    """The send-time check: the cmdlet, each parameter and each value exactly as the
    allow-list says. Raises `CatalogError` (nothing is sent)."""
    if spec.cmdlet == GET_COMMAND:
        if spec.ref != "excess_check" or spec.parameters:
            raise CatalogError("Get-Command is sent only by the excess check, without parameters")
        return spec
    entry = CATALOG.get(spec.ref)
    if entry is None or entry.cmdlet != spec.cmdlet:
        raise CatalogError(f"{spec.ref} is not an approved command")
    names = [n for n, _v in spec.parameters]
    if len(set(names)) != len(names):
        raise CatalogError(f"{spec.ref}: a parameter is repeated")
    args: dict[str, Any] = {}
    for name, value in spec.parameters:
        if name in entry.switches:
            if value is not True:
                raise CatalogError(f"{spec.ref}: {name} is a switch")
            continue
        args[name] = value
    if set(entry.switches) - set(names):
        raise CatalogError(f"{spec.ref}: the switches {', '.join(entry.switches)} are always set")
    check_args(entry, args)
    return spec


def properties(ref: str) -> tuple[str, ...]:
    if ref == "excess_check":
        return GET_COMMAND_PROPERTIES
    entry = CATALOG.get(ref)
    return entry.properties if entry is not None else ()
