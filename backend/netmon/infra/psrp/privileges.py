"""[infra-S6] S6-08 the cmdlet account's excess rights (architecture § IT.11.7; S1 decision 4).
Collector code: no database. `check(session) -> report` is the reader behind
`infra/privileges/check.psrp_checker`; the `psrp` connection test and the opt-in call it too.

In the opened RBAC session, **`Get-Command`** (sent only here, without parameters) lists the
commands the account can actually run. Exchange's RBAC session exposes only the role's cmdlets
plus its proxy commands (both **unverified**: the stop records them).

- **excess** = every returned name outside the 7 allow-listed cmdlets and the proxy set
  (`catalog.PROXY_COMMANDS`) — names only (NL-3);
- a missing allow-listed cmdlet is **not** excess: a note `missing: <cmdlet>` (the query using
  it is `denied` with the grant text);
- `Get-Command` unreadable (refused, absent, no rows) → `unknown` (method `none`): a warning,
  never a block.

Report: `{state: read_only | excess | unknown, method: exchange_rbac | none, excess:
[{privilege, entities: [], more: 0}], digest, notes, checked_at, detail?}`; digest = SHA-256 of
the sorted names, newline-joined (the S1 / S2 / S3 rule)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from netmon.infra.psrp import catalog
from netmon.infra.psrp.client import PsrpError

METHOD = "exchange_rbac"
APPROVED = frozenset(e.cmdlet for e in catalog.ENTRIES)
_FOLD_ALLOWED = {n.casefold() for n in (*APPROVED, *catalog.PROXY_COMMANDS)}


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def digest(names: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(names)).encode("utf-8")).hexdigest()


def unknown(detail: str) -> dict[str, Any]:
    return {
        "state": "unknown",
        "method": "none",
        "excess": [],
        "digest": None,
        "notes": [],
        "checked_at": _now(),
        "detail": detail,
    }


def classify(names: Iterable[str]) -> dict[str, Any]:
    """The report of a `Get-Command` name list."""
    seen = {str(n).strip() for n in names if str(n).strip()}
    excess = sorted(n for n in seen if n.casefold() not in _FOLD_ALLOWED)
    have = {n.casefold() for n in seen}
    notes = [f"missing: {c}" for c in sorted(APPROVED) if c.casefold() not in have]
    return {
        "state": "excess" if excess else "read_only",
        "method": METHOD,
        "excess": [{"privilege": n, "entities": [], "more": 0} for n in excess],
        "digest": digest(excess) if excess else None,
        "notes": notes,
        "checked_at": _now(),
    }


def step_detail(rep: dict[str, Any]) -> str:
    """The connection test's `commands` step text."""
    return {
        "read_only": "only the approved commands",
        "excess": "more than the approved commands",
    }.get(str(rep.get("state")), "commands could not be listed")


async def check(session: Any) -> dict[str, Any]:
    """Get-Command in the session's runspace (opened on the job's first answering member when
    none is open; left open for the job's queries, closed at once for a check-only job).
    Raises `PsrpError` when no member server can be reached (nothing is collected then)."""
    from netmon.infra.collector.interface import CollectFailure

    rs = session.runspace
    if rs is None:
        try:
            rs = await session.open_pass(list(session.servers))
        except PsrpError as exc:
            cls = "auth_failed" if exc.reason == "auth_failed" else exc.reason
            raise CollectFailure(exc.message, step=exc.step, cls=cls) from None
    try:
        r = await rs.run(
            catalog.get_command(),
            max_objects=10_000,
            max_chars=256,
        )
    except PsrpError as exc:
        await session.end_pass()
        return unknown(f"Get-Command failed ({exc.reason})")
    finally:
        if not session.job_queries:
            await session.end_pass()
    names = [row.get("Name") for row in r.rows if isinstance(row.get("Name"), str)]
    if r.missing or not names:
        return unknown("Get-Command could not be read in the cmdlet session")
    return classify(names)
