"""[infra-F0] Deny-lists (data-model § [infra-F0] Safety classes, kind registry and deny-lists).

Code constants, applied to every template file (the loader asks through the kind registry) and
again at run time to the returned rows (`filter_row`). Comparisons are case-insensitive. Pure
module (no imports from the database layer or the runtime)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

# ------------------------------------------------------------------ WMI / CIM properties
WMI_DENIED_PROPERTIES = ("commandline",)
WMI_DENIED_SUBSTRINGS = ("password", "secret", "key")
WMI_ALLOWED_PROPERTIES = ("keylength", "keyboardtype", "keyname")
WMI_CUT_PROPERTIES = ("executablepath",)  # readable, but its arguments part is cut

# ------------------------------------------------------------------ LDAP attributes
LDAP_DENIED_ATTRIBUTES = (
    "unicodePwd",
    "userPassword",
    "supplementalCredentials",
    "ms-Mcs-AdmPwd",
    "msLAPS-Password",
    "msLAPS-EncryptedPassword",
    "msLAPS-EncryptedDSRMPassword",
    "ms-FVE-RecoveryPassword",
    "msDS-ManagedPassword",
    "msPKIAccountCredentials",
    "msPKIDPAPIMasterKeys",
    "msPKIRoamingTimeStamp",
)
_LDAP_DENIED = frozenset(a.casefold() for a in LDAP_DENIED_ATTRIBUTES)

# ------------------------------------------------------------------ HTTP request headers
HTTP_ALLOWED_HEADERS = ("Accept", "Accept-Language", "User-Agent", "X-Requested-With")
_HTTP_ALLOWED = frozenset(h.casefold() for h in HTTP_ALLOWED_HEADERS)
HTTP_CREDENTIAL_HEADERS = ("Authorization", "Cookie", "Proxy-Authorization")
HTTP_CREDENTIAL_SUFFIXES = ("-key", "-token")

# families a kind declares in its registry entry (`deny_checks`)
WMI = "wmi_properties"
LDAP = "ldap_attributes"
HTTP_HEADERS = "http_headers"
SQL = "sql_statement"
FAMILIES = (WMI, LDAP, HTTP_HEADERS, SQL)


def wmi_property_denied(name: str) -> bool:
    n = name.casefold()
    if n in WMI_ALLOWED_PROPERTIES:
        return False
    return n in WMI_DENIED_PROPERTIES or any(s in n for s in WMI_DENIED_SUBSTRINGS)


def ldap_attribute_denied(name: str) -> bool:
    # an LDAP attribute description may carry options (`unicodePwd;binary`): the type decides
    return name.split(";", 1)[0].casefold() in _LDAP_DENIED


def http_header_is_credential(name: str) -> bool:
    n = name.casefold()
    return n in {h.casefold() for h in HTTP_CREDENTIAL_HEADERS} or n.endswith(
        HTTP_CREDENTIAL_SUFFIXES
    )


def http_header_denied(name: str) -> bool:
    """Only the allow-listed request headers may be written in a template; credentials come from
    the connection profile."""
    return http_header_is_credential(name) or name.casefold() not in _HTTP_ALLOWED


def wmi_message(name: str) -> str:
    return f"property {name} is on the deny-list"


def ldap_message(name: str) -> str:
    return f"attribute {name} is on the deny-list"


def http_header_message(name: str) -> str:
    return f"header {name} is not allowed (credentials come from the profile)"


_EXE = re.compile(r"^(.*?\.(?:exe|com|bat|cmd))(?=\s|$)", re.IGNORECASE)


def cut_arguments(path: str) -> str:
    """`"C:\\Program Files\\x\\y.exe" -k secret` → `C:\\Program Files\\x\\y.exe`."""
    p = path.strip()
    if p.startswith('"'):
        end = p.find('"', 1)
        return p[1:end] if end > 0 else p[1:]
    m = _EXE.match(p)
    if m:
        return m.group(1)
    return p.split(" -", 1)[0].split(" /", 1)[0]


def filter_row(row: Mapping[str, Any], families: Iterable[str]) -> dict[str, Any]:
    """Run-time defence in depth: drop deny-listed cells of a returned row (by its field name,
    which for WMI / LDAP kinds is the property / attribute name) and cut the arguments of
    `ExecutablePath`."""
    fams = set(families)
    out: dict[str, Any] = {}
    for k, v in row.items():
        if WMI in fams:
            if wmi_property_denied(k):
                continue
            if k.casefold() in WMI_CUT_PROPERTIES and isinstance(v, str):
                v = cut_arguments(v)
        if LDAP in fams and ldap_attribute_denied(k):
            continue
        out[k] = v
    return out
