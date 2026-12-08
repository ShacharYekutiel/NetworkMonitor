"""[infra-F0] Product-version detection and variant selection (data-model § Version detection
and variant selection; product rule (b): every vendor-supported version, never failing whole).

Pure functions:
- `parse_detected(raw, parse)` — the probe field's text → (comparable 4-tuple | None, the version
  text stored in `detected_version`); `dotted` (1-4 numeric components, leading digits of a
  component kept: "16.0.4135.4 RTM" → 16.0.4135.4), `semver` (core `X.Y.Z` of
  `X.Y.Z-pre+build`), `{"regex": …}` (RE2, its one group, then read as dotted);
- `version_status(meta, version)` — supported / best_effort / newer / unknown;
- `choose_variants(queries, version, facts, status)` — `variant_choice` (`{query id: index |
  None}` for the queries with variants).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from netmon.templates import schema2
from netmon.util.saferegex import compile_safe

Version = tuple[int, ...]
_LEADING = re.compile(r"^\s*v?(\d{1,9}(?:\.\d{1,9}){0,3})")
_SEMVER = re.compile(
    r"^\s*v?(\d{1,9})\.(\d{1,9})\.(\d{1,9})(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\s*$"
)
MAX_TEXT = 64  # template_bindings.detected_version varchar(64)
# [infra-S1] S1 decision 6 / 7: the phases that count as vendor support (one constant, in the
# loader) and the derived end of support of a range
COUNTED_PHASES = schema2.COUNTED_PHASES
support_ends = schema2.support_ends
SUPPORT_PASS_AT = time(0, 5)  # the daily support pass, in the installation's time zone


def parse_detected(raw: Any, parse: Any) -> tuple[Version | None, str | None]:
    if raw is None or isinstance(raw, bool):
        return None, None
    text = str(raw).strip()
    if not text:
        return None, None
    if isinstance(parse, Mapping) and "regex" in parse:
        rx = compile_safe(str(parse["regex"]), ignorecase=False, max_input=max(len(text), 1))
        m = rx.search(text) if rx is not None else None
        if m is None:
            return None, text[:MAX_TEXT]
        text = (m.group(1) if rx.groups else m.group(0)) or ""
        parse = "dotted"
    if parse == "semver":
        m = _SEMVER.match(text)
        if m is None:
            return None, text[:MAX_TEXT]
        core = ".".join(m.groups())
        return schema2.parse_version(core), text[:MAX_TEXT]
    m = _LEADING.match(text)
    if m is None:
        return None, text[:MAX_TEXT]
    return schema2.parse_version(m.group(1)), text[:MAX_TEXT]


def _lower_bound(terms: list[tuple[str, Version]]) -> Version | None:
    lows = [v for op, v in terms if op in (">=", ">", "==")]
    return max(lows) if lows else None


def _upper_bound(terms: list[tuple[str, Version]]) -> Version | None:
    highs = [v for op, v in terms if op in ("<=", "<", "==")]
    return min(highs) if highs else None


_UNSET: Any = object()  # [infra-S3] a caller that passes no facts: platform rules not applied


def _platform_ok(entry: Mapping[str, Any], facts: Any) -> bool:
    """[infra-S3] A phases item with `platform` matches only a binding whose detected platform
    fact is listed (Windows: ProductType; Server 2025 and Windows 11 24H2 share build 26100).
    `facts` not passed (`_UNSET`): not applied (callers that predate S3)."""
    allowed = entry.get("platform")
    if not allowed or facts is _UNSET:
        return True
    have = (facts or {}).get("platform") if isinstance(facts, Mapping) or facts is None else None
    return have is not None and str(have) in {str(a) for a in allowed}


def version_status(
    meta: Mapping[str, Any],
    version: Version | None,
    today: date | None = None,
    phases: list[Mapping[str, Any]] | None = None,
    facts: Any = _UNSET,
) -> str:
    """`supported` within a `supported_versions` range; `best_effort` below every range (or
    below `best_effort_below`); `newer` above every range; `unknown` without a detected
    version. Readings (contract silent): a version in a gap between two ranges is
    `best_effort`; a template that detects a version but lists no `supported_versions` is
    `unknown` (it claims no support either way)."""
    if version is None:
        return "unknown"
    ph = phases_of(meta) if phases is None else phases
    excluded = {  # [infra-S3] ranges whose platform list does not hold the binding's platform
        str(e.get("range")) for e in ph if not _platform_ok(e, facts)
    }
    ranges = []
    usable = []
    for r in meta.get("supported_versions") or []:
        try:
            t = schema2.parse_range(r)
        except ValueError:
            continue
        ranges.append(t)
        if str(r) not in excluded:
            usable.append(t)
    if any(schema2.range_matches(t, version) for t in usable):
        # [infra-S1] S1 decision 6: a range whose counted support has ended is best effort
        # (by date alone; `today` None = the F0 rule); no counted phase = never "open"
        if today is not None:
            entry = _phase_entry(ph, version, facts)
            if entry is not None and _ended(entry["phases"], today):
                return "best_effort"
        return "supported"
    below = schema2.parse_version(meta.get("best_effort_below"))
    if below is not None and version < below:
        return "best_effort"
    if not ranges:
        return "unknown"
    highs = [_upper_bound(t) for t in ranges]
    if all(h is not None and version >= h for h in highs):
        return "newer"
    return "best_effort"


# ------------------------------------------------------------------ [infra-S1] support phases
def phases_of(snapshot_or_meta: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The normalised `support_phases` of a binding snapshot (inside `source_template`) or of a
    template / its meta; `[]` without."""
    src = snapshot_or_meta.get("source_template")
    if isinstance(src, Mapping) and src.get("support_phases"):
        return list(src["support_phases"])
    meta = snapshot_or_meta.get("template")
    if isinstance(meta, Mapping) and meta.get("support_phases"):
        return list(meta["support_phases"])
    return list(snapshot_or_meta.get("support_phases") or [])


def _phase_entry(
    phases: list[Mapping[str, Any]], version: Version, facts: Any = _UNSET
) -> Mapping[str, Any] | None:
    for entry in phases:
        if not _platform_ok(entry, facts):
            continue
        try:
            if schema2.range_matches(schema2.parse_range(entry["range"]), version):
                return entry
        except (ValueError, KeyError, TypeError):
            continue
    return None


def _ended(phases: list[Mapping[str, Any]], today: date) -> bool:
    if not any(p["phase"] in COUNTED_PHASES for p in phases):
        return True  # only paid ESU / self-service: best effort, never "open" (lead ruling)
    end = support_ends(phases)
    return end is not None and end < today.isoformat()


def support(
    phases: list[Mapping[str, Any]],
    version: Version | None,
    today: date,
    notice_days: int,
    facts: Any = _UNSET,
) -> dict[str, Any] | None:
    """api.md `Binding.support`: the support facts of the detected version today; None without
    a version or without phases for its range."""
    if version is None:
        return None
    entry = _phase_entry(phases, version, facts)
    if entry is None:
        return None
    ps = list(entry["phases"])
    ended = _ended(ps, today)
    end = support_ends(ps) if any(p["phase"] in COUNTED_PHASES for p in ps) else None
    current = None
    if not ended:
        t = today.isoformat()
        current = next(
            (
                p
                for p in ps
                if p["phase"] in COUNTED_PHASES and (p["ends"] is None or p["ends"] >= t)
            ),
            None,
        )
    days_left = None
    if not ended and end is not None:
        days_left = (date.fromisoformat(end) - today).days
    return {
        "range": entry["range"],
        "phase": current["phase"] if current else None,
        "phase_ends": current["ends"] if current else None,
        "support_ends": end,
        "ended": ended,
        "days_left": days_left,
        "notice": days_left is not None and notice_days > 0 and days_left <= notice_days,
    }


def zone_of(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except (KeyError, ValueError, OSError):
        return ZoneInfo("UTC")


def today_in(tz: Any, now: datetime) -> date:
    """The current date in the installation's time zone (`timezone` setting)."""
    return now.astimezone(zone_of(tz)).date()


def next_support_pass(tz: Any, now: datetime) -> datetime:
    """The next 00:05 in the installation's time zone after `now` (aware)."""
    zi = zone_of(tz)
    local = now.astimezone(zi)
    at = datetime.combine(local.date(), SUPPORT_PASS_AT, tzinfo=zi)
    if at <= local:
        at = datetime.combine(local.date() + timedelta(days=1), SUPPORT_PASS_AT, tzinfo=zi)
    return at


@dataclass(frozen=True)
class SupportCtx:
    today: date
    notice_days: int


async def support_ctx(session: Any, now: datetime) -> SupportCtx:
    from netmon.services import settings as settings_svc

    tz = await settings_svc.get(session, "timezone")
    notice = await settings_svc.get(session, "infra_support_end_notice_days")
    return SupportCtx(today_in(tz, now), int(notice if notice is not None else 90))


def support_view(
    snapshot: Mapping[str, Any],
    detected_text: str | None,
    stored_status: str | None,
    ctx: SupportCtx,
    facts: Any = _UNSET,
) -> tuple[str | None, dict[str, Any] | None]:
    """(`version_status`, `support`) of a binding / preview computed at read time from the
    snapshot's phases, the detected version text and today (S1-17)."""
    meta = snapshot.get("template") or {}
    probe = meta.get("version_probe") or {}
    parsed = None
    if detected_text:
        # the stored text is what the probe extracted (a regex parse stored its group), so it
        # is read as dotted again, not with the regex ([infra-S2] S2-08: `NetApp Release …`)
        parse = probe.get("parse", "dotted")
        parsed, _ = parse_detected(detected_text, "semver" if parse == "semver" else "dotted")
    phases = phases_of(snapshot)
    if parsed is None:
        return stored_status, None
    status = version_status(meta, parsed, ctx.today, phases, facts)
    return status, support(phases, parsed, ctx.today, ctx.notice_days, facts)


def _facts_match(when: Mapping[str, Any], facts: Mapping[str, Any] | None) -> bool:
    for key in ("edition", "platform"):
        allowed = when.get(key)
        if not allowed:
            continue
        have = (facts or {}).get(key)
        if have is None or str(have).lower() not in {str(a).lower() for a in allowed}:
            return False
    return True


def choose_variant(
    variants: list[Mapping[str, Any]],
    version: Version | None,
    facts: Mapping[str, Any] | None,
    status: str,
) -> int | None:
    """The first variant whose `when` matches. Without a match: for a `newer` product the
    variant with the highest lower bound at or below the version ("the newest variant whose
    lower bound matches"); for an `unknown` version a variant without a version condition, else
    the one with the highest lower bound (the newest API generation is tried rather than
    nothing: never failing whole). Otherwise None ("not supported on <version>")."""
    parsed = []
    for i, v in enumerate(variants):
        when = v.get("when") or {}
        terms = schema2.parse_range(when["version"]) if when.get("version") else None
        parsed.append((i, when, terms))
    for i, when, terms in parsed:
        if not _facts_match(when, facts):
            continue
        if terms is None:
            return i
        if version is not None and schema2.range_matches(terms, version):
            return i
    if version is None:
        for i, when, terms in parsed:
            if terms is None and _facts_match(when, facts):
                return i
        candidates = [
            (_lower_bound(t) or (0,), -i, i) for i, w, t in parsed if t and _facts_match(w, facts)
        ]
        return max(candidates)[2] if candidates else None
    if status == "newer":
        candidates = []
        for i, when, terms in parsed:
            if not terms or not _facts_match(when, facts):
                continue
            low = _lower_bound(terms)
            if low is None or low <= version:
                candidates.append((low or (0,), -i, i))
        return max(candidates)[2] if candidates else None
    return None


def choose_variants(
    queries: list[Mapping[str, Any]],
    version: Version | None,
    facts: Mapping[str, Any] | None,
    status: str,
) -> dict[str, int | None]:
    return {
        q["id"]: choose_variant(q["variants"], version, facts, status)
        for q in queries
        if q.get("variants")
    }


def probe_variant(q: Mapping[str, Any]) -> int | None:
    """Which variant the version probe runs before the version is known: one without a version
    condition, else the newest (highest lower bound)."""
    if not q.get("variants"):
        return None
    return choose_variant(q["variants"], None, None, "unknown")


def facts_of(row: Mapping[str, Any] | None, probe: Mapping[str, Any]) -> dict[str, str] | None:
    if not row:
        return None
    out = {}
    for fact, key in (("edition", "edition_field"), ("platform", "platform_field")):
        field = probe.get(key)
        if field and row.get(field) is not None:
            out[fact] = str(row[field])[:128]
    return out or None
