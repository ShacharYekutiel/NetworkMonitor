"""[infra-S3] The method catalog: the only WMI methods the WS-Man client may `Invoke`
(architecture § IT.8.2 / IT.8.4). Pure; collector code. Every entry is a read: registry
reads of `StdRegProv` and its `CheckAccess` (which asks whether the caller *could* write; it
changes nothing).

S3-01 holds the methods and their typed arguments (what the builder checks); S3-03 adds the
`wmi_method_read` refs with the allowed registry roots and value names."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

HKLM = 0x80000002  # hDefKey of HKEY_LOCAL_MACHINE


@dataclass(frozen=True)
class Method:
    namespace: str
    cls: str
    name: str
    args: tuple[tuple[str, type], ...]  # (argument name, int | str), in the request's order


_REG = ("root/default", "StdRegProv")
_KEY = (("hDefKey", int), ("sSubKeyName", str))
_VALUE = (*_KEY, ("sValueName", str))
METHODS: dict[tuple[str, str, str], Method] = {
    (m.namespace, m.cls, m.name): m
    for m in (
        Method(*_REG, "EnumKey", _KEY),
        Method(*_REG, "GetDWORDValue", _VALUE),
        Method(*_REG, "GetStringValue", _VALUE),
        Method(*_REG, "GetMultiStringValue", _VALUE),
        Method(*_REG, "CheckAccess", (*_KEY, ("uRequired", int))),
    )
}


class NotCatalogued(ValueError):
    """An Invoke of a method (or with arguments) the catalog does not hold."""


def method(namespace: str, cls: str, name: str, args: dict[str, Any]) -> Method:
    """The catalog entry, after checking the arguments: exactly the declared names, each of
    its declared type (`bool` is not an `int` here)."""
    m = METHODS.get((namespace, cls, name))
    if m is None:
        raise NotCatalogued(f"method {namespace}:{cls}.{name} is not in the read-only catalog")
    if set(args) != {a for a, _ in m.args}:
        raise NotCatalogued(f"{cls}.{name} takes exactly {', '.join(a for a, _ in m.args)}")
    for a, typ in m.args:
        v = args[a]
        if isinstance(v, bool) or not isinstance(v, typ):
            raise NotCatalogued(f"{cls}.{name}: {a} must be {typ.__name__}")
    return m


# ------------------------------------------------------------------ [S3-03] wmi_method_read refs
# A template names a ref and its `args.key` (one of the allowed keys, exactly) and, for a value
# read, `args.value` (one of the allowed value names). `registry.check_access` is code-only
# (the privilege check), never a template ref.
ALLOWED_KEYS = (
    r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing",
    r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update",
    r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager",
    r"HKLM\SOFTWARE\Microsoft\Updates",
)
ALLOWED_VALUES = ("PendingFileRenameOperations", "UpdateExeVolatile")


@dataclass(frozen=True)
class Ref:
    ref: str
    method: str
    takes_value: bool
    row_fields: tuple[str, ...]


REFS: dict[str, Ref] = {
    r.ref: r
    for r in (
        Ref("registry.enum_key", "EnumKey", False, ("name",)),
        Ref("registry.get_dword", "GetDWORDValue", True, ("present", "value")),
        Ref("registry.get_string", "GetStringValue", True, ("present", "value")),
        Ref("registry.get_multi_string", "GetMultiStringValue", True, ("present", "value")),
    )
}
# [S3-05] one composite read (data-model § [infra-S3] Sensor identity): the three pending-reboot
# signals in one row, so one sensor holds the badge and its reasons. No args: the keys are fixed.
PENDING_REBOOT = "registry.pending_reboot"
PENDING_REBOOT_FIELDS = (
    "component_servicing",
    "windows_update",
    "file_rename_operations",
    "pending",
)
PENDING_REBOOT_READS = (  # (row field, method, key, value name or None, sub key that signals it)
    ("component_servicing", "EnumKey", ALLOWED_KEYS[0], None, "RebootPending"),
    ("windows_update", "EnumKey", ALLOWED_KEYS[1], None, "RebootRequired"),
    (
        "file_rename_operations",
        "GetMultiStringValue",
        ALLOWED_KEYS[2],
        "PendingFileRenameOperations",
        None,
    ),
)
# [infra-S6] S6-04 the Exchange Server setup key (architecture § IT.11.8): four DWORD values in one
# row, plus `version` (`15.2.2562.17`, the version probe's field). The key is fixed and read only
# by this composite (it is not one of ALLOWED_KEYS, so no other ref can name it); the key or a
# value missing → the query is `not_present` (not an Exchange server).
EXCHANGE_SETUP = "registry.exchange_setup"
EXCHANGE_SETUP_KEY = r"HKLM\SOFTWARE\Microsoft\ExchangeServer\v15\Setup"
EXCHANGE_SETUP_VALUES = ("MsiProductMajor", "MsiProductMinor", "MsiBuildMajor", "MsiBuildMinor")
EXCHANGE_SETUP_FIELDS = (*EXCHANGE_SETUP_VALUES, "version")
# [infra-S7] S7-03 the SharePoint Server setup (architecture § IT.12.4; key and value names
# **unverified**, recollection — a stop step): one row. Exactly three values are read, each named
# here; the `dsn` value beside `ConfigDb\Id` (the configuration database's connection string,
# which may hold a SQL password) is never read: no ref can name another value under `Secure`.
# `…\16.0` missing → `not_present` (2013 is `15.0`); access denied on it → `denied`; denied on
# `Secure\ConfigDb` alone → the row with `farm_id: null`, `farm_id_note: unreadable`.
SHAREPOINT_SETUP = "registry.sharepoint_setup"
SHAREPOINT_KEY = r"HKLM\SOFTWARE\Microsoft\Shared Tools\Web Server Extensions\16.0"
SHAREPOINT_SETUP_READS = (  # (row field, key, value name)
    ("version", SHAREPOINT_KEY, "Version"),
    ("server_role", SHAREPOINT_KEY + r"\WSS", "ServerRole"),
    ("farm_id", SHAREPOINT_KEY + r"\Secure\ConfigDb", "Id"),
)
# `build_month`: [infra-S7] S7-04 the SE build's release month (`infra.sharepoint.builds`, data)
SHAREPOINT_SETUP_FIELDS = (
    "version", "server_role", "farm_id", "farm_id_note", "present", "build_month",
)  # fmt: skip
COMPOSITE_REFS = (PENDING_REBOOT, EXCHANGE_SETUP, SHAREPOINT_SETUP)
CODE_ONLY_REFS = ("registry.check_access",)
HIVES = {"HKLM": HKLM}


def split_key(key: str) -> tuple[int, str]:
    """`HKLM\\SOFTWARE\\…` → (hDefKey, sub key)."""
    hive, _, sub = key.partition("\\")
    return HIVES[hive], sub
