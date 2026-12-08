"""[infra-S2] S2-07 the privilege rules of S1 decision 4, shared by every source table (pure; no
database). Moved here from S1's `inventory/sources.py` unchanged in behaviour (S1's privilege
tests run unmodified as the proof) and parameterised by `PrivilegeSource`.

- **Blocking**: `excess`, not accepted (the accepted digest is not the current one) and the
  protection ON. `unknown` never blocks (warning only).
- **Subset keeps the acceptance**: a new `excess` set that is a subset of the one accepted (the
  acceptance was in force) keeps it, with the new digest stored as accepted (audit `system`,
  reason `subset`); a different set blocks again until accepted again.
- **Warning marks** on the source's device (lead ruling 2026-12-03, visible whenever the
  account has excess rights, blocked or not): `excess_privileges_accepted` /
  `excess_privileges` / `privileges_unknown`; the protection switch never changes a mark."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

WARNING_ORDER = ("excess_privileges_accepted", "excess_privileges", "privileges_unknown")
STATES = ("not_checked", "read_only", "excess", "unknown")


@dataclass(frozen=True)
class PrivilegeSource:
    """One source table that holds a privilege state."""

    source: str  # collector source (`infra_collection_state.source`)
    table: str  # its source table (one row per binding)
    feature: str  # the feature gating it
    protection_key: str  # the protection setting (block excess privileges)
    interval_key: str  # the re-check interval setting
    audit_prefix: str  # audit actions `<prefix>.risk_accept` / `.risk_withdraw` / `.blocked`
    system_name: str  # in texts: "vCenter", "ONTAP"
    via: bool = False  # bindings collected through another one exist (`via_binding_id`)
    # [infra-S3] the row key: one row per binding (`binding_id`), or per device (`device_id`:
    # `infra_winrm_hosts`, one account and session per server whatever its bindings)
    key_column: str = "binding_id"
    # the collector kind whose session opens this source: a check-only job (no queries) of a
    # blocked source takes it (QA2 defect on S3-08: the registry drives it, never a tuple)
    session_kind: str = ""


VSPHERE = PrivilegeSource(
    source="vsphere",
    table="infra_vsphere_sources",
    feature="infra_virtualization",
    protection_key="infra_vsphere_block_excess_privileges",
    interval_key="infra_vsphere_privilege_check_interval_s",
    audit_prefix="infra_vsphere",
    system_name="vCenter",
    via=True,
    session_kind="vsphere",
)
STORAGE = PrivilegeSource(
    source="storage_api",
    table="infra_storage_sources",
    feature="infra_storage",
    protection_key="infra_storage_block_excess_privileges",
    interval_key="infra_storage_privilege_check_interval_s",
    audit_prefix="infra_storage",
    system_name="ONTAP",
    session_kind="rest_get",
)
WINRM = PrivilegeSource(  # [infra-S3] S3-08
    source="winrm",
    table="infra_winrm_hosts",
    feature="infra_servers",
    protection_key="infra_winrm_block_excess_privileges",
    interval_key="infra_winrm_privilege_check_interval_s",
    audit_prefix="infra_servers",
    system_name="Windows",
    key_column="device_id",
    session_kind="wmi_class",
)
SQL = PrivilegeSource(  # [infra-S5] S5-08 (one row per mssql_instance binding)
    source="db",
    table="infra_sql_sources",
    feature="infra_applications",
    protection_key="infra_sql_block_excess_privileges",
    interval_key="infra_sql_privilege_check_interval_s",
    audit_prefix="infra_sql",
    system_name="SQL Server",
    session_kind="sql_query",
)
EXCHANGE = PrivilegeSource(  # [infra-S6] S6-09 (one row per exchange_org binding; option B)
    source="psrp",
    table="infra_exchange_orgs",
    feature="infra_mgmt_cmdlets",
    protection_key="infra_mgmt_cmdlets_block_excess",
    interval_key="infra_exchange_privilege_check_interval_s",
    audit_prefix="infra_exchange",
    system_name="Exchange",
    session_kind="mgmt_cmdlet",
)
SOURCES: dict[str, PrivilegeSource] = {
    s.source: s for s in (VSPHERE, STORAGE, WINRM, SQL, EXCHANGE)
}


def excess_ids(rep: Mapping[str, Any] | None) -> list[str]:
    return sorted(str(e.get("privilege")) for e in (rep or {}).get("excess") or [])


def blocking(rep: Mapping[str, Any] | None, accepted: str | None, protection_on: bool) -> bool:
    if rep is None or rep.get("state") != "excess" or not protection_on:
        return False
    return not (accepted is not None and accepted == rep.get("digest"))


def warning_of(state: str | None, digest: str | None, accepted: str | None) -> str | None:
    if state == "unknown":
        return "privileges_unknown"
    if state != "excess":
        return None
    if digest is not None and accepted == digest:
        return "excess_privileges_accepted"
    return "excess_privileges"


def sort_warnings(marks: Iterable[str]) -> list[str]:
    found = set(marks)
    return [w for w in WARNING_ORDER if w in found]


@dataclass(frozen=True)
class Decision:
    """What storing a new report changes (`old`: the stored row, or None)."""

    accepted: str | None  # the accepted digest to store
    subset_kept: bool  # the acceptance survived as a subset (audit `system`, reason subset)
    before_block: bool
    after_block: bool
    old_mark: str | None
    new_mark: str | None
    old_ids: list[str]
    new_ids: list[str]


def decide(old: Any, rep: Mapping[str, Any], protection_on: bool) -> Decision:
    """`old` has `privilege_state`, `privileges_excess`, `privileges_digest`,
    `risk_accepted_digest` (a row, or None before the first report)."""
    new_ids = excess_ids(rep)
    digest = rep.get("digest")
    accepted = old.risk_accepted_digest if old is not None else None
    old_ids = sorted(str(e.get("privilege")) for e in (old.privileges_excess if old else []) or [])
    in_force = old is not None and accepted is not None and accepted == old.privileges_digest
    subset = (
        rep.get("state") == "excess"
        and in_force
        and digest != accepted
        and set(new_ids) <= set(old_ids)
    )
    if subset:
        accepted = digest
    before = old is not None and blocking(
        {
            "state": old.privilege_state,
            "digest": old.privileges_digest,
            "excess": old.privileges_excess or [],
        },
        old.risk_accepted_digest,
        protection_on,
    )
    return Decision(
        accepted=accepted,
        subset_kept=subset,
        before_block=before,
        after_block=blocking(rep, accepted, protection_on),
        old_mark=(
            warning_of(old.privilege_state, old.privileges_digest, old.risk_accepted_digest)
            if old is not None
            else None
        ),
        new_mark=warning_of(rep.get("state"), digest, accepted),
        old_ids=old_ids,
        new_ids=new_ids,
    )


def blocked_message(src: PrivilegeSource, rep: Mapping[str, Any]) -> str:
    """The collection-status text while blocked (S1's vSphere wording kept exactly)."""
    n = len(rep.get("excess") or [])
    if src.source == "vsphere":
        from netmon.infra.vsphere.privileges import blocked_message as vsphere_text

        return vsphere_text(rep)
    return (
        f"Collection blocked: the {src.system_name} account can change the system ({n} "
        f"right{'s' if n != 1 else ''} beyond read) — accept the risk or use a read-only account"
    )
