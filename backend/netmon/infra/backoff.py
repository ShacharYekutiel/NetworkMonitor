"""[infra-F0] F0-08 authentication back-off in the database (data-model § `infra_collection_state`
and `infra_credential_backoff`; the pure rules are `credentials.next_state` / `global_pause`).

- per (credential, device): `infra_collection_state.auth_failures` / `backoff_until`, state
  `backoff` while it runs;
- per credential, everywhere: an `infra_credential_backoff` row while it is paused (audit
  `infra_credential.pause`, actor system);
- cleared by an edit of the credential (`clear_credential`) or "retry now" (`clear_pair`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.infra import credentials as cr


@dataclass(frozen=True)
class Block:
    """Why a (device, source) is not collected now."""

    until: datetime
    everywhere: bool  # the credential's global pause (else the pair's own back-off)


async def settings(session: Any) -> cr.BackoffSettings:
    from netmon.services import settings as settings_svc

    keys = (
        "infra_auth_backoff_enabled",
        "infra_auth_backoff_failures",
        "infra_auth_backoff_initial_s",
        "infra_auth_backoff_max_s",
        "infra_auth_backoff_targets",
        "infra_auth_backoff_window_s",
    )
    return cr.BackoffSettings.from_values({k: await settings_svc.get(session, k) for k in keys})


async def blocked(
    session: Any, device_id: int, source: str, ref: str | None, now: datetime, enabled: bool
) -> Block | None:
    if not enabled:
        return None
    row = (
        await session.execute(
            text(
                "SELECT backoff_until, credential_ref FROM infra_collection_state "
                "WHERE device_id = :d AND source = :s"
            ),
            {"d": device_id, "s": source},
        )
    ).first()
    if (
        row is not None
        and row.backoff_until is not None
        and row.backoff_until > now
        and (ref is None or row.credential_ref == ref)
    ):
        return Block(row.backoff_until, False)
    if ref:
        p = (
            await session.execute(
                text("SELECT paused_until FROM infra_credential_backoff WHERE credential_ref = :r"),
                {"r": ref},
            )
        ).first()
        if p is not None and p.paused_until > now:
            return Block(p.paused_until, True)
    return None


async def global_pauses(session: Any, refs: set[str], now: datetime) -> dict[str, datetime]:
    """credential ref -> the end of its global pause, for the credentials paused now (read by
    the collection-state texts: a pair paused only through its credential has no
    `backoff_until` of its own)."""
    if not refs:
        return {}
    rows = await session.execute(
        text(
            "SELECT credential_ref, paused_until FROM infra_credential_backoff "
            "WHERE credential_ref = ANY(:r) AND paused_until > :n"
        ),
        {"r": sorted(refs), "n": now},
    )
    return {r.credential_ref: r.paused_until for r in rows}


async def after_result(
    session: Any,
    rt: Any,
    *,
    device_id: int,
    source: str,
    ref: str | None,
    outcome: str,
    error_class: str | None,
    attempted_auth_failure: bool,
    now: datetime,
    s: cr.BackoffSettings,
) -> datetime | None:
    """Apply the state machine to the (device, source) row the writer just upserted (its
    `auth_failures` already counts this result). Returns the pair's `backoff_until`."""
    row = (
        await session.execute(
            text(
                "SELECT auth_failures, backoff_until FROM infra_collection_state "
                "WHERE device_id = :d AND source = :s"
            ),
            {"d": device_id, "s": source},
        )
    ).first()
    if row is None:
        return None
    if not attempted_auth_failure:
        if outcome != "failed":  # a success clears the pair (the writer reset the counter)
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET backoff_until = NULL "
                    "WHERE device_id = :d AND source = :s AND backoff_until IS NOT NULL"
                ),
                {"d": device_id, "s": source},
            )
        return row.backoff_until if outcome == "failed" else None
    prev = cr.PairState(max(0, int(row.auth_failures) - 1), row.backoff_until)
    nxt = cr.next_state(prev, outcome, error_class, now, s)
    await session.execute(
        text(
            "UPDATE infra_collection_state SET backoff_until = :u, "
            "state = CASE WHEN CAST(:u AS timestamptz) IS NOT NULL THEN 'backoff' ELSE state END "
            "WHERE device_id = :d AND source = :s"
        ),
        {"u": nxt.backoff_until, "d": device_id, "s": source},
    )
    if ref and s.enabled:
        await _maybe_pause(session, rt, ref, now, s)
    return nxt.backoff_until


async def _maybe_pause(
    session: Any, rt: Any, ref: str, now: datetime, s: cr.BackoffSettings
) -> None:
    n = int(
        await session.scalar(
            text(
                "SELECT count(*) FROM infra_collection_state WHERE credential_ref = :r "
                "AND error_class = 'auth_failed' AND auth_failures > 0 AND last_attempt_at >= :w"
            ),
            {"r": ref, "w": now - timedelta(seconds=s.window_s)},
        )
        or 0
    )
    if not cr.global_pause(n, s):
        return
    existing = (
        await session.execute(
            text("SELECT paused_until FROM infra_credential_backoff WHERE credential_ref = :r"),
            {"r": ref},
        )
    ).first()
    if existing is not None and existing.paused_until > now:
        return
    until = now + timedelta(seconds=s.initial_s)
    await session.execute(
        text(
            "INSERT INTO infra_credential_backoff (credential_ref, paused_until, failed_targets, "
            "since) VALUES (:r, :u, :n, :t) ON CONFLICT (credential_ref) DO UPDATE SET "
            "paused_until = EXCLUDED.paused_until, failed_targets = EXCLUDED.failed_targets, "
            "since = EXCLUDED.since"
        ),
        {"r": ref, "u": until, "n": n, "t": now},
    )
    from netmon.services import audit

    name = (await cr.credential_names(session, {ref})).get(ref, ref)
    await audit.record(
        session,
        audit.AuditCtx.system(rt),
        "infra_credential.pause",
        audit.entity("credential", None, name),
        {"credential": [None, name], "failed_targets": [None, n], "paused_until": [None, until]},
    )


async def clear_credential(session: Any, ref: str) -> None:
    """A credential was edited: its global pause and every pair's back-off end."""
    await session.execute(
        text("DELETE FROM infra_credential_backoff WHERE credential_ref = :r"), {"r": ref}
    )
    await session.execute(
        text(
            "UPDATE infra_collection_state SET auth_failures = 0, backoff_until = NULL, "
            "state = CASE WHEN state = 'backoff' THEN 'failed' ELSE state END "
            "WHERE credential_ref = :r"
        ),
        {"r": ref},
    )


async def clear_pair(session: Any, device_id: int, source: str) -> str | None:
    """ "Retry now": the pair's back-off and its credential's global pause end. Returns the
    credential ref of the pair (None when it has no row)."""
    row = (
        await session.execute(
            text(
                "UPDATE infra_collection_state SET auth_failures = 0, backoff_until = NULL, "
                "state = CASE WHEN state = 'backoff' THEN 'failed' ELSE state END "
                "WHERE device_id = :d AND source = :s RETURNING credential_ref"
            ),
            {"d": device_id, "s": source},
        )
    ).first()
    ref = row.credential_ref if row is not None else None
    if ref:
        await session.execute(
            text("DELETE FROM infra_credential_backoff WHERE credential_ref = :r"), {"r": ref}
        )
    return ref
