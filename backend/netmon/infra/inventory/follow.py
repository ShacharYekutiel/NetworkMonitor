"""[infra-S1] Host maintenance mode = maintenance window (data-model § Host maintenance mode,
design § 7.3; protection `infra_maintenance_follows_host`, ON by default).

While the feature and the setting are ON and a host **device** is in vSphere maintenance mode,
one maintenance window with `infra_follow = 'host'` is kept open for it (scope `device`, kind
`once`, `created_by` NULL); the tracker makes it cover the host and every device whose current
`runs_on` relation points at the host. The host object's `attributes.maintenance_window_id`
remembers the window for the maintenance period:

- entering maintenance → a window from the moment it entered, `ends_at = now + horizon`;
- still in maintenance → `ends_at` pushed to `now + horizon`, at most every horizon / 4 (so a
  silent vCenter lets the window end on its own);
- the window was deleted by a user → **not** re-opened until the host leaves maintenance (the
  remembered id points at no window); editing a follow window is refused by the API;
- leaving maintenance, the feature or the setting OFF → `ends_at = now` (the tracker writes the
  "ended" event), memory cleared.

The callers (the inventory writer's follow-window step, S1-08; `close_all` on a feature /
setting change) reload the tracker after a change (`rt.maintenance.reload()`)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

FOLLOW_HOST = "host"
NAME_MAX = 128
COMMENT = (
    "Opened by NetworkMonitor because vCenter reports the host in maintenance mode; closes when "
    "the host leaves it."
)
MEMORY_KEY = "maintenance_window_id"


def window_name(host_name: str) -> str:
    return f"Host maintenance mode: {host_name}"[:NAME_MAX]


@dataclass(frozen=True)
class HostFacts:
    """One host object as the writer sees it after an update batch."""

    object_id: int
    device_id: int | None  # the host device (no device: no window)
    name: str
    in_maintenance: bool
    entered_at: datetime | None  # when the host entered maintenance mode (else: now)
    remembered: int | None  # attributes.maintenance_window_id


async def _remember(session: Any, object_id: int, window_id: int | None) -> None:
    if window_id is None:
        await session.execute(
            text(
                "UPDATE infra_objects SET attributes = attributes - :k, updated_at = now() "
                "WHERE id = :o AND attributes ? :k"
            ),
            {"k": MEMORY_KEY, "o": object_id},
        )
    else:
        await session.execute(
            text(
                "UPDATE infra_objects SET attributes = attributes || CAST(:v AS jsonb), "
                "updated_at = now() WHERE id = :o"
            ),
            {"v": json.dumps({MEMORY_KEY: window_id}), "o": object_id},
        )


async def _end(session: Any, window_id: int, now: datetime) -> bool:
    """`ends_at = now` (never before `starts_at`: the `once` CHECK needs ends > starts)."""
    res = await session.execute(
        text(
            "UPDATE maintenance_windows SET ends_at = GREATEST(:now, starts_at + interval "
            "'1 second'), updated_at = now() WHERE id = :w AND infra_follow IS NOT NULL "
            "AND ends_at > :now"
        ),
        {"now": now, "w": window_id},
    )
    return bool(res.rowcount)


async def sync_host(
    session: Any, host: HostFacts, now: datetime, horizon_s: int, follow_on: bool
) -> bool:
    """Apply the rules to one host; `follow_on` = feature ON and setting ON. Returns True when a
    window was opened, extended or ended (the caller reloads the tracker after its commit)."""
    horizon = timedelta(seconds=horizon_s)
    window = None
    if host.remembered is not None:
        window = (
            await session.execute(
                text(
                    "SELECT id, ends_at FROM maintenance_windows "
                    "WHERE id = :w AND infra_follow IS NOT NULL"
                ),
                {"w": host.remembered},
            )
        ).first()
    if not (host.in_maintenance and follow_on and host.device_id is not None):
        changed = False
        if window is not None:
            changed = await _end(session, int(window.id), now)
        if host.remembered is not None and not host.in_maintenance:
            await _remember(session, host.object_id, None)  # the maintenance period is over
        return changed
    if host.remembered is not None and window is None:
        return False  # a user deleted it: not re-opened for this maintenance period
    if window is not None and window.ends_at > now:
        if window.ends_at - now <= horizon - horizon / 4:
            await session.execute(
                text(
                    "UPDATE maintenance_windows SET ends_at = :e, updated_at = now() WHERE id = :w"
                ),
                {"e": now + horizon, "w": int(window.id)},
            )
            return True
        return False
    # no window yet, or it ended on its own (vCenter was silent past the horizon): a new one
    starts = min(host.entered_at or now, now)
    wid = (
        await session.execute(
            text(
                "INSERT INTO maintenance_windows (name, enabled, scope, device_id, kind, "
                "starts_at, ends_at, comment, created_by, infra_follow) VALUES (:n, true, "
                "'device', :d, 'once', :s, :e, :c, NULL, 'host') RETURNING id"
            ),
            {
                "n": window_name(host.name),
                "d": host.device_id,
                "s": starts,
                "e": now + horizon,
                "c": COMMENT,
            },
        )
    ).scalar_one()
    await _remember(session, host.object_id, int(wid))
    return True


async def close_all(session: Any, now: datetime) -> list[int]:
    """The feature or `infra_maintenance_follows_host` went OFF: every open follow window ends
    now and its memory is cleared (switched ON again during the same period, a new window
    opens; a user's deletion stays remembered). Returns the ended window ids."""
    rows = await session.execute(
        text(
            "UPDATE maintenance_windows SET ends_at = GREATEST(:now, starts_at + interval "
            "'1 second'), updated_at = now() WHERE infra_follow IS NOT NULL AND ends_at > :now "
            "RETURNING id"
        ),
        {"now": now},
    )
    ended = [int(r.id) for r in rows]
    if ended:
        await session.execute(
            text(
                "UPDATE infra_objects SET attributes = attributes - :k, updated_at = now() "
                "WHERE type = 'host' AND jsonb_typeof(attributes->:k) = 'number' "
                "AND (attributes->>:k)::bigint = ANY(:ids)"
            ),
            {"k": MEMORY_KEY, "ids": ended},
        )
    return ended


async def after_settings_change(rt: Any, before: dict[str, Any], after: dict[str, Any]) -> None:
    """`PUT /api/settings` hook: the protection switched OFF → `close_all` ([1.11 stage D] the
    `infra_virtualization` toggle is removed)."""
    keys = ("infra_maintenance_follows_host",)
    turned_off = any(bool(before.get(k, False)) and not bool(after.get(k, False)) for k in keys)
    if not turned_off:
        return
    async with rt.sessionmaker() as session:
        ended = await close_all(session, rt.clock.now())
        await session.commit()
    if ended and getattr(rt, "maintenance", None) is not None:
        await rt.maintenance.reload()
