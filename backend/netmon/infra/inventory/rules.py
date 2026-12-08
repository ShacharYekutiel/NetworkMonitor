"""[infra-S1] S1-13 promotion rules (owner decision D17; data-model § `infra_promotion_rules`).

- **Definition:** `match` = `{folder?: [path prefix ≤ 256] ≤ 20, tag?: [name ≤ 128] ≤ 20,
  name_regex?: RE2 ≤ 200, power?: [on | off | suspended]}` — AND of the given keys, OR within a
  list; at least one key. `definition_digest` = SHA-256 of the canonical JSON of `match`,
  `group_id`, `templates`, `add_ping`.
- **Preview before enable:** a rule is stored disabled; enabling, or changing the definition of
  an enabled rule, needs the digest of a preview of that definition (`409 preview_required`).
- **Evaluation** (`evaluate`, queued by the inventory writer for VMs that are new or whose
  folder / tags / name / power changed, and for all VMs when a rule is enabled): the first
  matching enabled rule (sort order, then id) promotes the VM; VM templates and removed objects
  never; up to `infra_vm_autopromote_cap` VM devices per vCenter (counting manual promotions),
  the rest `capped` in `last_result`, with **one** warning event per rule and run where the
  capped count grew. A VM that stops matching is never demoted.
- **Tags:** a rule with `tag` conditions matches nothing while the vCenter's VMs carry no
  `tags` attribute (the tagging service was not readable); its preview says so.
- **Group deleted:** the FK sets `group_id` NULL; such an enabled rule is disabled (event and
  audit `system`) at its next read or evaluation — see the S1-13 report.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from netmon.infra import event_texts
from netmon.util.saferegex import SafePatternError, check_safe, compile_safe

MATCH_KEYS = ("folder", "tag", "name_regex", "power")
POWER = ("on", "off", "suspended")
LIST_MAX = 20
SAMPLE_MAX = 20


class RuleError(ValueError):
    def __init__(self, loc: list[Any], msg: str) -> None:
        super().__init__(msg)
        self.loc = loc


# ------------------------------------------------------------------ pure
def check_match(match: Any) -> dict[str, Any]:
    if not isinstance(match, Mapping):
        raise RuleError(["match"], "must be an object")
    unknown = sorted(set(match) - set(MATCH_KEYS))
    if unknown:
        raise RuleError(["match", unknown[0]], f"unknown key: {unknown[0]}")
    out: dict[str, Any] = {}
    for key, maxlen in (("folder", 256), ("tag", 128)):
        if key in match and match[key] is not None:
            v = match[key]
            if (
                not isinstance(v, list)
                or len(v) > LIST_MAX
                or not all(isinstance(x, str) and 1 <= len(x) <= maxlen for x in v)
            ):
                raise RuleError(
                    ["match", key], f"must be a list of at most {LIST_MAX} texts ≤ {maxlen}"
                )
            if v:
                out[key] = list(v)
    if match.get("name_regex") not in (None, ""):
        rx = match["name_regex"]
        if not isinstance(rx, str):
            raise RuleError(["match", "name_regex"], "must be a text")
        try:
            check_safe(rx, max_len=200)
        except SafePatternError as exc:
            raise RuleError(["match", "name_regex"], f"invalid regex: {exc}") from None
        out["name_regex"] = rx
    if "power" in match and match["power"] is not None:
        v = match["power"]
        if not isinstance(v, list) or not all(x in POWER for x in v) or len(set(v)) != len(v):
            raise RuleError(["match", "power"], f"must be a list of {list(POWER)}")
        if v:
            out["power"] = list(v)
    if not out:
        raise RuleError(["match"], "a rule needs at least one condition")
    return out


def digest(
    match: Mapping[str, Any], group_id: int | None, templates: list[str], add_ping: bool
) -> str:
    body = {"match": match, "group_id": group_id, "templates": templates, "add_ping": add_ping}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def matches(match: Mapping[str, Any], name: str, attrs: Mapping[str, Any]) -> bool:
    if "folder" in match:
        path = str(attrs.get("folder_path") or "")
        if not any(path == f or path.startswith(f.rstrip("/") + "/") for f in match["folder"]):
            return False
    if "tag" in match:
        tags = attrs.get("tags")
        if not isinstance(tags, list) or not set(match["tag"]) & {str(t) for t in tags}:
            return False
    if "name_regex" in match:
        rx = compile_safe(match["name_regex"], ignorecase=True, max_input=len(name) + 1)
        if rx is None or rx.search(name) is None:
            return False
    if "power" in match and attrs.get("power") not in match["power"]:
        return False
    return True


def promotable(o: Any) -> bool:
    attrs = o.attributes or {}
    return o.type == "vm" and o.deleted_at is None and attrs.get("template") is not True


# ------------------------------------------------------------------ database
async def vms(session: Any, bid: int, ids: list[int] | None = None) -> list[Any]:
    sql = (
        "SELECT id, ref, name, type, attributes, device_id, deleted_at FROM infra_objects "
        "WHERE binding_id = :b AND type = 'vm' AND deleted_at IS NULL"
    )
    p: dict[str, Any] = {"b": bid}
    if ids is not None:
        sql += " AND id = ANY(:i)"
        p["i"] = list(ids)
    return list(await session.execute(text(sql + " ORDER BY lower(name), id"), p))


async def tags_available(session: Any, bid: int) -> bool:
    return bool(
        (
            await session.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM infra_objects WHERE binding_id = :b "
                    "AND type = 'vm' AND attributes ? 'tags')"
                ),
                {"b": bid},
            )
        ).scalar_one()
    )


async def enabled_rules(session: Any, bid: int) -> list[Any]:
    return list(
        await session.execute(
            text(
                "SELECT * FROM infra_promotion_rules WHERE binding_id = :b AND enabled "
                "AND group_id IS NOT NULL ORDER BY sort_order, id"
            ),
            {"b": bid},
        )
    )


async def preview(
    session: Any,
    bid: int,
    match: Mapping[str, Any],
    group_id: int | None,
    templates: list[str],
    add_ping: bool,
    *,
    sort_order: int = 0,
    rule_id: int | None = None,
) -> dict[str, Any]:
    """api.md `RulePreview` from the stored inventory (no remote call)."""
    from netmon.infra.inventory.promote import count_promoted
    from netmon.services import settings as settings_svc

    tags_ok = await tags_available(session, bid)
    cap = int(await settings_svc.get(session, "infra_vm_autopromote_cap"))
    promoted = await count_promoted(session, bid)
    earlier = [
        r
        for r in await enabled_rules(session, bid)
        if r.id != rule_id and (r.sort_order, r.id) < (sort_order, rule_id or 2**31)
    ]
    hit, already, claimed, sample = 0, 0, 0, []
    for o in await vms(session, bid):
        if not promotable(o):
            continue
        attrs = o.attributes or {}
        if "tag" in match and not tags_ok:
            continue
        if not matches(match, o.name, attrs):
            continue
        hit += 1
        if o.device_id is not None:
            already += 1
            continue
        if any(matches(r.match, o.name, attrs) for r in earlier):
            claimed += 1
            continue
        if len(sample) < SAMPLE_MAX:
            sample.append(
                {
                    "object_id": int(o.id),
                    "name": o.name,
                    "folder_path": attrs.get("folder_path"),
                    "power": attrs.get("power"),
                }
            )
    would = hit - already - claimed
    room = max(0, cap - promoted)
    return {
        "digest": digest(match, group_id, templates, add_ping),
        "matched": hit,
        "already_devices": already,
        "would_promote": min(would, room),
        "over_cap": max(0, would - room),
        "cap": cap,
        "claimed_by_earlier_rules": claimed,
        "tags_available": tags_ok,
        "sample": sample,
    }


async def disable_orphans(session: Any, rt: Any, bid: int) -> list[Any]:
    """Enabled rules whose group was deleted (FK set it NULL): disabled, event + audit system.
    Returns the events (caller commits and publishes)."""
    from netmon.services import audit
    from netmon.services import events as events_svc

    rows = list(
        await session.execute(
            text(
                "UPDATE infra_promotion_rules SET enabled = false, updated_at = now() "
                "WHERE binding_id = :b AND enabled AND group_id IS NULL RETURNING id, name"
            ),
            {"b": bid},
        )
    )
    evs = []
    if rows:
        vc = (
            await session.execute(
                text(
                    "SELECT d.id, d.name, d.group_id FROM template_bindings b "
                    "JOIN devices d ON d.id = b.device_id WHERE b.id = :b"
                ),
                {"b": bid},
            )
        ).one()
        for r in rows:
            await audit.record(
                session,
                audit.AuditCtx.system(rt),
                "infra_promotion_rule.disable",
                audit.entity("infra_promotion_rule", int(r.id), r.name),
                {"enabled": [True, False], "reason": [None, "group deleted"]},
            )
            evs.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    event_texts.render("infra_sync", "rule_disabled", rule=r.name, vc=vc.name)[
                        "en"
                    ],
                    device_id=vc.id,
                    device_name=vc.name,
                    group_id=vc.group_id,
                )
            )
    return evs


async def evaluate(rt: Any, bid: int, object_ids: list[int] | None = None) -> dict[int, dict]:
    """Run the enabled rules of a vCenter over `object_ids` (None: every VM). Returns rule id →
    its `last_result`."""
    from netmon.infra.inventory import promote as pm
    from netmon.services import events as events_svc
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as session:
        from netmon.infra.inventory import locks  # [infra-S1] QA D1 lock order (B1)

        if not await locks.share_binding(session, bid):
            return {}  # the vCenter was deleted meanwhile
        evs = await disable_orphans(session, rt, bid)
        await session.commit()
        events_svc.published(rt, evs)
        rules = await enabled_rules(session, bid)
        if not rules:
            return {}
        tags_ok = await tags_available(session, bid)
        cap = int(await settings_svc.get(session, "infra_vm_autopromote_cap"))
        promoted = await pm.count_promoted(session, bid)
        objs = await vms(session, bid, object_ids)
    picks: dict[int, list[int]] = {r.id: [] for r in rules}
    stats = {
        r.id: {"matched": 0, "promoted": 0, "already": 0, "capped": 0, "errors": []} for r in rules
    }
    for o in objs:
        if not promotable(o):
            continue
        attrs = o.attributes or {}
        for r in rules:
            if "tag" in r.match and not tags_ok:
                continue
            if matches(r.match, o.name, attrs):
                stats[r.id]["matched"] += 1
                if o.device_id is not None:
                    stats[r.id]["already"] += 1
                else:
                    picks[r.id].append(int(o.id))
                break  # the first matching rule wins
    room = max(0, cap - promoted)
    out: dict[int, dict] = {}
    for r in rules:
        ids = picks[r.id][:room]
        st = stats[r.id]
        st["capped"] = len(picks[r.id]) - len(ids)
        if ids:
            res = await pm.promote(
                rt,
                pm.Request(ids, int(r.group_id), list(r.templates or []), bool(r.add_ping)),
                rule_id=int(r.id),
            )
            st["promoted"] = len(res["created"])
            st["errors"] = [
                f"{c['name']}: {t['id']}: {t['message']}"
                for c in res["created"]
                for t in c["templates"]
                if not t["ok"]
            ][:10]
            room -= st["promoted"]
        out[r.id] = st
        await _record(rt, r, st, cap)
    return out


async def _record(rt: Any, r: Any, st: dict[str, Any], cap: int) -> None:
    from netmon.services import events as events_svc

    prev = int((r.last_result or {}).get("capped") or 0)
    evs = []
    async with rt.sessionmaker() as session:
        from netmon.infra.inventory import locks  # [infra-S1] QA D1 lock order (B1)

        if not await locks.share_binding(session, int(r.binding_id)):
            return  # the vCenter (and its rules) were deleted meanwhile
        await session.execute(
            text(
                "UPDATE infra_promotion_rules SET last_run_at = :t, "
                "last_result = CAST(:r AS jsonb) WHERE id = :i"
            ),
            {"t": datetime.now(UTC), "r": json.dumps(st), "i": r.id},
        )
        if st["capped"] > prev:  # one warning event per rule and run where the capped count grew
            vc = (
                await session.execute(
                    text(
                        "SELECT d.id, d.name, d.group_id FROM template_bindings b "
                        "JOIN devices d ON d.id = b.device_id WHERE b.id = :b"
                    ),
                    {"b": r.binding_id},
                )
            ).one()
            evs.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    event_texts.render(
                        "infra_sync",
                        "rule_capped",
                        rule=r.name,
                        vc=vc.name,
                        count=st["capped"],
                        cap=cap,
                        setting="infra_vm_autopromote_cap",
                    )["en"],  # fmt: skip
                    device_id=vc.id,
                    device_name=vc.name,
                    group_id=vc.group_id,
                )
            )
        if st["promoted"]:
            vc = (
                await session.execute(
                    text(
                        "SELECT d.id, d.name, d.group_id FROM template_bindings b "
                        "JOIN devices d ON d.id = b.device_id WHERE b.id = :b"
                    ),
                    {"b": r.binding_id},
                )
            ).one()
            evs.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    event_texts.render(
                        "infra_sync",
                        "rule_promoted_one" if st["promoted"] == 1 else "rule_promoted",
                        rule=r.name,
                        count=st["promoted"],
                        vc=vc.name,
                    )["en"],  # fmt: skip
                    device_id=vc.id,
                    device_name=vc.name,
                    group_id=vc.group_id,
                )
            )
        await session.commit()
    events_svc.published(rt, evs)


def rule_out(r: Any, group_name: str | None) -> dict[str, Any]:
    from netmon.services.serialize import iso

    return {
        "id": int(r.id),
        "binding_id": int(r.binding_id),
        "name": r.name,
        "enabled": bool(r.enabled),
        "match": dict(r.match or {}),
        "group_id": r.group_id,
        "group_name": group_name,
        "templates": list(r.templates or []),
        "add_ping": bool(r.add_ping),
        "sort_order": int(r.sort_order),
        "definition_digest": r.definition_digest,
        "previewed": r.previewed_digest is not None and r.previewed_digest == r.definition_digest,
        "last_run_at": iso(r.last_run_at),
        "last_result": r.last_result,
        "created_at": iso(r.created_at),
        "updated_at": iso(r.updated_at),
    }
