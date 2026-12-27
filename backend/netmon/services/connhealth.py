"""[idea-S4] Connection health: one read of every connection NetworkMonitor keeps to the outside
(no toggle of its own: on while any infra area or `aws_inventory` is ON).

Read only, from what is already stored: nothing is tested or asked of a monitored system here.
- AWS connections (`aws_connections`): the last Test, the Roles Anywhere certificate's expiry.
- AWS inventory accounts (`aws_accounts`, while `aws_inventory` is ON): the last refresh and its
  error code, the last Test.
- Infrastructure collection (`infra_collection_state`, while an infra area is ON): per device and
  source (vSphere, NetApp, WinRM, SQL, LDAP, PowerShell, HTTP ...) the state, last success, last
  attempt, the error the collector recorded, authentication failures, the back-off, and the
  credential (profile name, or "manual").
- Paused credentials (`infra_credential_backoff`): a credential paused everywhere after failed
  sign-ins, until when.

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


async def _aws_connections(rt: Any, session: Any, now: datetime) -> list[dict[str, Any]]:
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


async def _aws_accounts(session: Any) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT id, account_id, name, enabled, status, last_test FROM aws_accounts "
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
            if ref.startswith("node:")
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


async def overview(rt: Any, session: Any) -> dict[str, Any]:
    from netmon.infra.bindings.service import infra_used

    now = datetime.now(UTC)
    out: dict[str, Any] = {"generated_at": iso(now)}
    out["aws_connections"] = await _aws_connections(rt, session, now)
    if rt.features.enabled("aws_inventory"):
        out["aws_accounts"] = await _aws_accounts(session)
    if await infra_used(rt, session):  # [1.11 stage D]
        out["infra"] = await _infra(session)
        out["paused_credentials"] = await _paused(session)
    summary = dict.fromkeys(HEALTHS, 0)
    for part in ("aws_connections", "aws_accounts", "infra"):
        for row in out.get(part, []):
            summary[row["health"]] += 1
    out["summary"] = summary
    return out
