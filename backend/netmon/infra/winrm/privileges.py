"""[infra-S3] S3-04 the WinRM privilege check (architecture § IT.8.6; S1 decision 4 applied to
Windows). Collector code: no database. `check(session) -> report` is the reader B2's session hook
calls (`infra/privileges/check.winrm_checker`); the connection test and the bind preview call it
too. Read-only calls only:

1. **Effective write access**: `StdRegProv.CheckAccess` (it only *answers* whether the caller
   holds an access right; the catalog's read-only method) for `KEY_SET_VALUE |
   KEY_CREATE_SUB_KEY` on `HKLM\\SYSTEM\\CurrentControlSet\\Services` and
   `HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run` → excess `registry write: <key>`.
2. **Direct membership** of the privileged local groups, found by well-known SID (`Win32_Group
   WHERE LocalAccount = TRUE AND SID = …`), then `Win32_GroupUser WHERE GroupComponent = <the
   group>` compared with the account → excess `member of <group>`. A member of Administrators
   whose CheckAccess says "no write" gets the note `uac_filtered` (a local administrator's remote
   token is UAC-filtered; the membership still counts).
3. Both unreadable (`0x80041003` / access denied) → `unknown`, method `none`; else method
   `check_access`.

Report: `{state, method, excess: [{privilege, entities: [], more: 0}], digest, notes,
checked_at, detail?, about?: {caption, version, product_type}, account?: {kind: domain | local |
service}}` — digest = SHA-256 of the sorted entries, newline-joined (the S1 / S2 rule)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from netmon.infra.privileges.entries import EntryTexts
from netmon.infra.winrm import catalog, cluster_access, wql, wsman

METHOD = "check_access"
KEY_SET_VALUE = 0x0002
KEY_CREATE_SUB_KEY = 0x0004
WRITE = KEY_SET_VALUE | KEY_CREATE_SUB_KEY
KEYS = (
    r"SYSTEM\CurrentControlSet\Services",
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run",
)
# well-known SIDs of the privileged local groups (names differ by language: found by SID)
GROUPS: dict[str, str] = {
    "S-1-5-32-544": "Administrators",
    "S-1-5-32-548": "Account Operators",
    "S-1-5-32-549": "Server Operators",
    "S-1-5-32-550": "Print Operators",
    "S-1-5-32-551": "Backup Operators",
    "S-1-5-32-578": "Hyper-V Administrators",
}
ADMINISTRATORS = "S-1-5-32-544"
# every excess entry this check writes, en / he (the group name and the key are data)
ENTRIES = EntryTexts(
    {
        "registry_write": {
            "en": "registry write: HKLM\\{key}",
            "he": "הרשאת כתיבה ברישום: HKLM\\{key}",
        },
        "member_of": {"en": "member of {group}", "he": "חבר בקבוצה {group}"},
        "cluster_full_access": cluster_access.EXCESS_L10N,
    }
)
# every note this check writes (texts: the UI's `infra.s2.priv.note.<note>`)
NOTES = (
    "uac_filtered",
    cluster_access.NOTE_UNKNOWN,
    cluster_access.NOTE_VIA_GROUP,
    "services_denied",
    "services_start_mode_unknown",
)
# owner (Server 2025): a non-admin account may not list the services over a network sign-in (the
# Service Control Manager's default descriptor; read-access guide § 3.1). Said up front by the
# connection test, the bind preview and every check — a warning note, never blocking, no digest.
NOTE_SERVICES_DENIED = "services_denied"
# services listed without a start mode: one note entry per service, `services_start_mode_unknown:
# <name>` (at most NOTE_NAMES_MAX), a warning — the "automatic services stopped" sensor cannot judge
# them (guide § 3.1, individual services)
NOTE_START_MODE = "services_start_mode_unknown"
NOTE_NAMES_MAX = 100
WMI_ACCESS_DENIED = 0x80041003
_PART = re.compile(r'Domain="((?:[^"\\]|\\.)*)",Name="((?:[^"\\]|\\.)*)"')


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def digest(entries: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()


def account_of(secret: Mapping[str, Any]) -> tuple[str | None, str, str]:
    """(domain or None, user name, kind) of the credential's account. `DOMAIN\\user` → that
    domain; `user@REALM` (and every Kerberos account) → a domain account; a bare name over
    Basic / NTLM / certificate → a local account; `service_identity` → the service's own."""
    auth = str(secret.get("auth") or "kerberos")
    if auth == "service_identity":
        return None, "", "service"
    user = str(secret.get("username") or "").strip()
    if "\\" in user:
        dom, name = user.split("\\", 1)
        return dom, name, "local" if dom in ("", ".") else "domain"
    if "@" in user:
        return None, user.split("@", 1)[0], "domain"
    return None, user, "domain" if auth == "kerberos" else "local"


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def members(rows: Iterable[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """(domain, name) of each `PartComponent` of `Win32_GroupUser` rows."""
    out = []
    for r in rows:
        m = _PART.search(str(r.get("PartComponent") or ""))
        if m:
            out.append((_unescape(m.group(1)), _unescape(m.group(2))))
    return out


def is_account(member: tuple[str, str], domain: str | None, name: str, computer: str) -> bool:
    """Whether a group member is the credential's account (names case-insensitive; the domain
    compared only when the credential names one — `.` = this computer)."""
    mdom, mname = member
    if not name or mname.lower() != name.lower():
        return False
    if domain is None:
        return True
    want = computer if domain == "." else domain
    return mdom.lower() == want.lower()


def group_path(computer: str, domain: str, name: str) -> str:
    """A local group's object path as `Win32_GroupUser.GroupComponent` holds it."""

    def q(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    return f'\\\\{computer}\\root\\cimv2:Win32_Group.Domain="{q(domain)}",Name="{q(name)}"'


def report(
    write: Mapping[str, bool] | None,
    memberships: list[str] | None,
    *,
    about: Mapping[str, Any] | None = None,
    account_kind: str | None = None,
    detail: str | None = None,
    cluster: tuple[list[str], list[str]] | None = None,
    services_denied: bool = False,
    no_start_mode: list[str] | None = None,
) -> dict[str, Any]:
    """The report from what was read: `write` key → granted (None: CheckAccess unreadable);
    `memberships`: the privileged groups the account is a direct member of (None: unreadable).
    [infra-S4] `cluster`: (excess entries, notes) of the cluster access check (IT.9.5), merged
    into the node's report. Pure."""
    rep: dict[str, Any]
    c_excess, c_notes = cluster or ([], [])
    if write is None and memberships is None and not c_excess:
        rep = {"state": "unknown", "method": "none", "excess": [], "digest": None,
               "checked_at": _now(), "notes": [],
               "detail": detail or "the account's rights could not be read"}  # fmt: skip
    else:
        entries = [ENTRIES.make("registry_write", key=k) for k, ok in (write or {}).items() if ok]
        entries += [ENTRIES.make("member_of", group=g) for g in memberships or []]
        entries += c_excess
        notes = []
        if (
            write is not None
            and not any(write.values())
            and GROUPS[ADMINISTRATORS] in (memberships or [])
        ):
            notes.append("uac_filtered")
        excess = [{"privilege": e, "entities": [], "more": 0} for e in sorted(entries)]
        rep = {
            "state": "excess" if excess else "read_only",
            "method": METHOD,
            "excess": excess,
            "digest": digest(entries) if excess else None,
            "checked_at": _now(),
            "notes": notes,
        }
        if detail:
            rep["detail"] = detail
    rep["notes"] = sorted(
        {
            *rep["notes"],
            *c_notes,
            *([NOTE_SERVICES_DENIED] if services_denied else []),
            *(f"{NOTE_START_MODE}: {n}" for n in no_start_mode or []),
        }
    )
    if about is not None:
        rep["about"] = dict(about)
    if account_kind is not None:
        rep["account"] = {"kind": account_kind}
    return rep


def _denied(exc: wsman.WsmanError) -> bool:
    return exc.wmi_code == WMI_ACCESS_DENIED or exc.status in ("denied", "auth_failed")


async def _write_access(client: Any, limits: wsman.Limits) -> dict[str, bool] | None:
    out: dict[str, bool] = {}
    for key in KEYS:
        try:
            ans = await client.invoke(
                "root/default",
                "StdRegProv",
                "CheckAccess",
                {"hDefKey": catalog.HKLM, "sSubKeyName": key, "uRequired": WRITE},
                limits,
            )
        except wsman.WsmanError as exc:
            if _denied(exc):
                return None
            raise
        granted = str(ans.get("bGranted") or "").lower() == "true"
        # ReturnValue 0 = answered; a missing key (2) or a refusal (5) grants nothing
        out[key] = granted and str(ans.get("ReturnValue") or "0") == "0"
    return out


async def services_listable(client: Any, limits: wsman.Limits) -> tuple[bool, list[str]] | None:
    """(may the account list the services, the services listed without a start mode) — one
    enumerate of `Win32_Service` `Name, StartMode`, the approved class the `service_state` kind
    reads, cut at the query row limit. A refusal (WMI / WS-Man access denied) → (False, []): the
    Service Control Manager does not let the account enumerate (read-access guide § 3.1). A
    service whose configuration the account may not query (`SERVICE_QUERY_CONFIG`, default
    descriptors of third-party services) is expected to come back without `StartMode`; such
    names are returned (architect review; not verified on a lab server). None: another failure
    (said nowhere here: the query itself reports it)."""
    try:
        rows, _ = await client.enumerate(
            "root/cimv2", wql.select("Win32_Service", ["Name", "StartMode"]), limits
        )
    except wsman.WsmanError as exc:
        return (False, []) if _denied(exc) or exc.status == "denied" else None
    blank = sorted(
        str(r.get("Name")) for r in rows if r.get("Name") and not str(r.get("StartMode") or "")
    )
    return True, blank[:NOTE_NAMES_MAX]


async def _memberships(
    client: Any, limits: wsman.Limits, domain: str | None, name: str
) -> tuple[list[str] | None, str | None]:
    """(privileged groups the account is a direct member of, the computer name)."""
    sids = list(GROUPS)
    try:
        groups, _ = await client.enumerate(
            "root/cimv2",
            wql.select(
                "Win32_Group",
                ["Domain", "Name", "SID"],
                [
                    {"property": "LocalAccount", "op": "eq", "value": True},
                    {"property": "SID", "op": "in", "value": sids},
                ],
            ),
            limits,
        )
    except wsman.WsmanError as exc:
        if _denied(exc):
            return None, None
        raise
    found: list[str] = []
    computer = ""
    for g in sorted(
        groups, key=lambda r: sids.index(str(r.get("SID"))) if r.get("SID") in sids else 99
    ):
        sid, gdom, gname = (
            str(g.get("SID") or ""),
            str(g.get("Domain") or ""),
            str(g.get("Name") or ""),
        )
        if sid not in GROUPS or not gdom or not gname:
            continue
        computer = computer or gdom
        try:
            rows, _ = await client.enumerate(
                "root/cimv2",
                wql.select(
                    "Win32_GroupUser",
                    ["GroupComponent", "PartComponent"],
                    [
                        {
                            "property": "GroupComponent",
                            "op": "eq",
                            "value": group_path(gdom, gdom, gname),
                        }
                    ],
                ),
                limits,
            )
        except wsman.WsmanError as exc:
            if _denied(exc):
                return None, computer or None
            raise
        if any(is_account(m, domain, name, gdom) for m in members(rows)):
            found.append(GROUPS[sid])
    return found, computer or None


async def _about(client: Any, limits: wsman.Limits) -> dict[str, Any] | None:
    try:
        rows, _ = await client.enumerate(
            "root/cimv2",
            wql.select("Win32_OperatingSystem", ["Caption", "Version", "ProductType"]),
            limits,
        )
    except wsman.WsmanError:
        return None
    if not rows:
        return None
    r = rows[0]
    pt = r.get("ProductType")
    return {"caption": r.get("Caption"), "version": r.get("Version"),
            "product_type": int(pt) if str(pt or "").isdigit() else None}  # fmt: skip


async def check(session: Any, timeout: float = 30.0) -> dict[str, Any]:
    """The report of the session's account (see the module docstring). Uses the client the
    session was opened with (under the installation's protections); never builds another."""
    client = getattr(session, "client", None)
    if client is None:
        return report(None, None, detail="the WinRM session is not open")
    secret = getattr(session, "account_secret", None)
    domain, name, kind = account_of(secret() if callable(secret) else {})
    limits = wsman.Limits(timeout_s=timeout)
    about = await _about(client, limits)
    write = await _write_access(client, limits)
    if kind == "service":
        groups: list[str] | None = None  # the service identity: CheckAccess alone decides
    else:
        groups, _computer = await _memberships(client, limits, domain, name)
    detail = None
    if write is None and groups is not None:
        detail = "CheckAccess could not be read; group membership only"
    elif groups is None and write is not None and kind != "service":
        detail = "the local groups could not be read; CheckAccess only"
    # [infra-S4] S4-02 on a cluster node: the cluster's security descriptor (IT.9.5). Not when
    # nothing of the node could be read (no WMI access at all: the state is unknown anyway, and
    # whether the server is a cluster node cannot be told)
    cluster = None
    services = None
    if write is not None or groups is not None:
        cluster = await cluster_access.check(client, limits, domain, name)
        services = await services_listable(client, limits)
    return report(
        write,
        groups,
        about=about,
        account_kind=kind,
        detail=detail,
        cluster=cluster,
        services_denied=services is not None and not services[0],
        no_start_mode=services[1] if services is not None else None,
    )
