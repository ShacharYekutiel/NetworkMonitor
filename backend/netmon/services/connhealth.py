"""[idea-S4] Connection health: one read of every connection NetworkMonitor keeps to the outside
(no toggle of its own: on while any infra area or `cloud_inventory` is ON).

Read only, from what is already stored: nothing is tested or asked of a monitored system here.
- AWS connections (`cloud_connections`): the last Test, the Roles Anywhere certificate's expiry.
- AWS inventory accounts (`cloud_accounts`, while `cloud_inventory` is ON): the last refresh and its
  error code, the last Test.
- Infrastructure collection (`infra_collection_state`, while an infra area is ON): per device and
  source (vSphere, NetApp, WinRM, SQL, LDAP, PowerShell, HTTP ...) the state, last success, last
  attempt, the error the collector recorded, authentication failures, the back-off, and the
  credential (profile name, or "manual").
- Paused credentials (`infra_credential_backoff`): a credential paused everywhere after failed
  sign-ins, until when.
- [1.11 stage G] SNMP (`snmp`): per device with an SNMP sensor, from the stored status of its
  SNMP sensors (the `snmp_system` sensor decides when the device has one: a down interface is
  not a failed connection), the last check, the stored message of a failing sensor, and the
  SNMP credential in effect (profile name, device, group or the built-in default; never a
  value).
- [1.11 stage G] SSH (`ssh`, while `config_backup` is ON): per device with a config backup
  status, the last result and its error code, the last success, consecutive failures and the
  SSH credential in effect.

Every row has one `health`: ok | failing | paused | disabled | unknown (never tested / run).
No secret is read: AWS keeps codes only; a certificate's dates come from the stored certificate.
A password's expiry is not known to NetworkMonitor (`password_expires_at` is always null: the
field is there for the sources that will report it).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from netmon.services.serialize import iso

HEALTHS = ("ok", "failing", "paused", "disabled", "unknown")
INFRA_HEALTH = {
    "ok": "ok",
    "failed": "failing",
    "backoff": "paused",
    "disabled": "disabled",
    "blocked": "disabled",
}


def _days_left(not_after: str | None, now: datetime) -> float | None:
    if not not_after:
        return None
    try:
        end = datetime.fromisoformat(not_after.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round((end - now).total_seconds() / 86400.0, 1)


async def _cloud_connections(rt: Any, session: Any, now: datetime) -> list[dict[str, Any]]:
    from netmon.aws import certs
    from netmon.aws import connections as conns
    from netmon.services import settings as settings_svc

    # [1.10.0] the setting, read for this answer (the warning of cert_status_view follows the
    # process's configured value of the same setting)
    exp_days = certs.bounded_days(await settings_svc.get(session, certs.EXPIRING_KEY))
    out = []
    for row in await conns.list_rows(session):
        last = row.get("last_test") or None
        cert = None
        if row.get("auth_mode") == "roles_anywhere":
            info, warns = rt.assistant.cert_status_view(conns.view(row))
            if info is not None:
                days = _days_left(info.get("not_after"), now)
                cert = {
                    "subject": info.get("subject"),
                    "not_after": info.get("not_after"),
                    "days_left": days,
                    "expiring": "cert_expiring" in warns or (days is not None and days < exp_days),
                }
        health = "unknown" if not last else ("ok" if last.get("ok") else "failing")
        if cert is not None and cert["days_left"] is not None and cert["days_left"] <= 0:
            health = "failing"
        out.append(
            {
                "id": row["id"],
                "name": row["name"],
                "auth_mode": row["auth_mode"],
                "region": row["region"],
                "health": health,
                "last_test": (
                    {
                        "ok": bool(last.get("ok")),
                        "at": last.get("at"),
                        "error_code": last.get("error_code"),
                    }
                    if last
                    else None
                ),  # fmt: skip
                "certificate": cert,
                "password_expires_at": None,
            }
        )
    return out


async def _cloud_accounts(session: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT id, account_id, name, enabled, status, last_test FROM cloud_accounts "
                "ORDER BY lower(name), id"
            )
        )
    ).all()
    out = []
    for r in rows:
        status = r.status or {}
        last = r.last_test or None
        if not r.enabled:
            health = "disabled"
        elif status.get("error"):
            health = "failing"
        elif status.get("last_refresh"):
            health = "ok"
        else:
            health = "unknown"
        out.append(
            {
                "id": r.id,
                "account_id": r.account_id,
                "name": r.name,
                "health": health,
                "last_refresh": status.get("last_refresh"),
                "error_code": status.get("error"),
                "last_test": ({"ok": bool(last.get("ok")), "at": last.get("at")} if last else None),
            }
        )
    return out


async def _infra(session: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT s.device_id, d.name AS device_name, d.host, s.source, s.state, "
                "s.last_success_at, s.last_attempt_at, s.error_step, s.error_class, s.error, "
                "s.auth_failures, s.backoff_until, s.credential_ref, p.name AS profile_name, "
                "p.kind AS profile_kind FROM infra_collection_state s "
                "JOIN devices d ON d.id = s.device_id "
                "LEFT JOIN connection_profiles p ON s.credential_ref LIKE 'profile:%' "
                "AND p.id = CASE WHEN s.credential_ref ~ '^profile:[0-9]{1,9}$' "
                "THEN CAST(substr(s.credential_ref, 9) AS integer) END "
                "ORDER BY s.source, lower(d.name), d.id"
            )
        )
    ).all()
    out = []
    for r in rows:
        ref = r.credential_ref or ""
        credential = (
            {"kind": "profile", "name": r.profile_name}
            if ref.startswith("profile:") and r.profile_name
            else {"kind": "manual", "name": None}
            # [1.11 stage E] a Linux link signs in with the [3] SSH credential of the device / group
            if ref.startswith(("node:", "sshdev:", "sshgrp:"))
            else None
        )
        out.append(
            {
                "device_id": r.device_id,
                "device_name": r.device_name,
                "host": r.host,
                "source": r.source,
                "health": INFRA_HEALTH.get(r.state, "unknown"),
                "state": r.state,
                "last_success_at": iso(r.last_success_at),
                "last_attempt_at": iso(r.last_attempt_at),
                "error_step": r.error_step,
                "error_class": r.error_class,
                "error": r.error,
                "auth_failures": int(r.auth_failures or 0),
                "backoff_until": iso(r.backoff_until),
                "credential": credential,
                "password_expires_at": None,
            }
        )
    return out


async def _paused(session: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT b.credential_ref, b.paused_until, b.failed_targets, b.since, "
                "p.name AS profile_name, p.kind AS profile_kind FROM infra_credential_backoff b "
                "LEFT JOIN connection_profiles p ON b.credential_ref LIKE 'profile:%' "
                "AND p.id = CASE WHEN b.credential_ref ~ '^profile:[0-9]{1,9}$' "
                "THEN CAST(substr(b.credential_ref, 9) AS integer) END "
                "WHERE b.paused_until > now() ORDER BY b.paused_until DESC"
            )
        )
    ).all()
    return [
        {
            "credential": (
                {"kind": "profile", "name": r.profile_name, "profile_kind": r.profile_kind}
                if r.profile_name
                else {"kind": "manual", "name": None, "profile_kind": None}
            ),
            "paused_until": iso(r.paused_until),
            "since": iso(r.since),
            "failed_targets": int(r.failed_targets),
        }
        for r in rows
    ]


# ---------------------------------------------------------------- [1.11 stage G] SNMP / SSH
SNMP_TYPES = (
    "snmp_system", "snmp_cpu", "snmp_memory", "snmp_interface", "snmp_custom", "snmp_disk",
    "snmp_walk_count",
)  # fmt: skip
MESSAGE_MAX = 300
# a sensor's stored status -> the connection's health (unreachable: the parent is down, so the
# connection itself was not tried)
SNMP_HEALTH = {
    "up": "ok",
    "warning": "ok",
    "down": "failing",
    "paused": "disabled",
    "unknown": "unknown",
    "unreachable": "unknown",
}
SSH_HEALTH = {"ok": "ok", "unchanged": "ok", "failed": "failing", "cancelled": "unknown"}


def _credential(origin: dict[str, Any] | None) -> dict[str, Any] | None:
    """The credential in effect, by name only: `{kind: profile | device | group | default |
    none, name, group_name}` (api.md `CredentialOrigin`, never a value)."""
    if not origin:
        return None
    if origin.get("mode") == "profile":
        kind = "profile"
    elif origin.get("source") == "self":
        kind = "device"
    elif origin.get("source") == "group":
        kind = "group"
    else:
        kind = str(origin.get("source") or "none")  # default (SNMP) / none (SSH)
    return {
        "kind": kind,
        "name": origin.get("profile_name"),
        "group_name": origin.get("group_name"),
    }


def snmp_health(sensors: list[dict[str, Any]], device_enabled: bool) -> str:
    """Pure: the health of a device's SNMP connection from its SNMP sensors' stored rows."""
    if not device_enabled:
        return "disabled"
    live = [s for s in sensors if s["enabled"] and s["status"] != "paused"]
    if not live:
        return "disabled"
    system = [s for s in live if s["type"] == "snmp_system"]
    if system:
        return SNMP_HEALTH.get(system[0]["status"], "unknown")
    healths = {SNMP_HEALTH.get(s["status"], "unknown") for s in live}
    if "ok" in healths:
        return "ok"
    if "failing" in healths:
        return "failing"
    return "unknown"


async def _snmp(session: Any, inv: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT s.device_id, s.type, s.enabled, s.status, s.status_message, "
                "s.last_check_at, s.last_status_change_at FROM sensors s "
                "WHERE s.type = ANY(:types) ORDER BY s.device_id, s.id"
            ),
            {"types": list(SNMP_TYPES)},
        )
    ).all()
    by_dev: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_dev.setdefault(r.device_id, []).append(dict(r._mapping))
    out = []
    for did, sensors in by_dev.items():
        d = inv.devices.get(did)
        if d is None:
            continue
        health = snmp_health(sensors, bool(d["enabled"]))
        checked = [s["last_check_at"] for s in sensors if s["last_check_at"] is not None]
        ok_at = [
            s["last_status_change_at"]
            for s in sensors
            if s["status"] in ("up", "warning") and s["last_status_change_at"] is not None
        ]
        err = None
        if health == "failing":
            down = [s for s in sensors if s["status"] == "down" and s["enabled"]]
            down.sort(key=lambda s: s["type"] != "snmp_system")
            err = (down[0]["status_message"] or None) if down else None
        out.append(
            {
                "device_id": did,
                "device_name": d["name"],
                "host": d["host"],
                "health": health,
                "sensors": len(sensors),
                "last_check_at": iso(max(checked)) if checked else None,
                "up_since": iso(min(ok_at)) if ok_at and health == "ok" else None,
                "error": err[:MESSAGE_MAX] if err else None,
                "credential": _credential(inv.origin("snmp", device_id=did)),
            }
        )
    out.sort(key=lambda r: (str(r["device_name"]).lower(), r["device_id"]))
    return out


async def _ssh(session: Any, inv: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT b.device_id, d.config_backup, b.last_attempt_at, b.last_result, "
                "b.last_error, b.last_message, b.last_success_at, b.consecutive_failures "
                "FROM config_backup_status b JOIN devices d ON d.id = b.device_id "
                "ORDER BY b.device_id"
            )
        )
    ).all()
    out = []
    for r in rows:
        d = inv.devices.get(r.device_id)
        if d is None:
            continue
        if not d["enabled"] or r.config_backup == "off":
            health = "disabled"
        elif r.last_result is None:
            health = "unknown"
        else:
            health = SSH_HEALTH.get(r.last_result, "unknown")
        msg = r.last_message if health == "failing" else None
        out.append(
            {
                "device_id": r.device_id,
                "device_name": d["name"],
                "host": d["host"],
                "health": health,
                "last_attempt_at": iso(r.last_attempt_at),
                "last_result": r.last_result,
                "error_code": r.last_error if health == "failing" else None,
                "error": msg[:MESSAGE_MAX] if msg else None,
                "last_success_at": iso(r.last_success_at),
                "consecutive_failures": int(r.consecutive_failures or 0),
                "credential": _credential(inv.origin("ssh", device_id=r.device_id)),
            }
        )
    out.sort(key=lambda r: (str(r["device_name"]).lower(), r["device_id"]))
    return out


async def overview(rt: Any, session: Any) -> dict[str, Any]:
    from netmon.infra.bindings.service import infra_used

    now = datetime.now(UTC)
    out: dict[str, Any] = {"generated_at": iso(now)}
    out["cloud_connections"] = await _cloud_connections(rt, session, now)
    if rt.features.enabled("cloud_inventory"):
        out["cloud_accounts"] = await _cloud_accounts(session)
    if await infra_used(rt, session):  # [1.11 stage D]
        out["infra"] = await _infra(session)
        out["paused_credentials"] = await _paused(session)
    # [1.11 stage G] SNMP and SSH (stored data only; nothing is sent to a device)
    from netmon.services.status import load_inventory

    inv = await load_inventory(session)
    out["snmp"] = await _snmp(session, inv)
    if rt.features.enabled("config_backup"):
        out["ssh"] = await _ssh(session, inv)
    summary = dict.fromkeys(HEALTHS, 0)
    for part in ("cloud_connections", "cloud_accounts", "infra", "snmp", "ssh"):
        for row in out.get(part, []):
            summary[row["health"]] += 1
    out["summary"] = summary
    return out
