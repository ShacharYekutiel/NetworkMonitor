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
