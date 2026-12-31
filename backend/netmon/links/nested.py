"""[1.11 H7] Child links of nested device templates (docs/design-1.11.md §1.6; data-model.md
§ [1.11 H7] Nested templates).

A device template that `include:`s others is linked as one link per template of its include
tree: the parent's own link, and for every included template a **child link** (`parent_link_id`
= the link of the template that includes it). Each link holds the sensors of its own template's
items exactly as a link of a single template does, so apply, keep-in-sync, the row follow and
the threshold refresh work per template, unchanged.

- `link_tree`: create the links of a tree (an apply). A template already linked to the device
  keeps its link: a link of its own stays one (it is not taken over by the parent), a child link
  stays under its parent.
- `reconcile`: after the parent's template changed (an apply, a keep-in-sync of the parent): a
  child link whose template the tree no longer includes is **paused and kept** (its sensors are
  paused, "No longer included by its parent template", never deleted: gone = paused + kept); one
  included again is resumed (only the sensors this pause paused). A template the tree newly
  includes is linked by the next apply of the parent, never by a sync (nothing starts silently).
- `descendants`: the child links under a link (an unlink of the parent removes them too).

Nothing here reads a monitored system."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text

from netmon.links.guard import ALL_SCHEMAS
from netmon.templates import includes

# the sensor state flag of a sensor paused because its template is no longer included
FLAG = "template_include_removed"
MESSAGE = "No longer included by its parent template: paused"
BACK = "Included by its parent template again: resumed"
STATE_PAUSED = "paused"


async def _links(session: Any, device_id: int) -> list[Any]:
    from netmon.models.infra import TemplateBinding

    rows = await session.execute(
        select(TemplateBinding)
        .where(TemplateBinding.device_id == device_id, TemplateBinding.schema == 1)
        .order_by(TemplateBinding.id)
        .execution_options(**ALL_SCHEMAS, populate_existing=True)
    )
    return list(rows.scalars().all())


async def descendants(session: Any, link_id: int) -> list[Any]:
    """Every link under `link_id` (children, their children, ...), parents before children."""
    from netmon.models.infra import TemplateBinding

    out: list[Any] = []
    frontier = [link_id]
    seen = {link_id}
    while frontier:
        rows = (
            (
                await session.execute(
                    select(TemplateBinding)
                    .where(TemplateBinding.parent_link_id.in_(frontier))
                    .order_by(TemplateBinding.id)
                    .execution_options(**ALL_SCHEMAS)
                )
            )
            .scalars()
            .all()
        )
        frontier = []
        for r in rows:
            if r.id in seen:
                continue
            seen.add(r.id)
            out.append(r)
            frontier.append(int(r.id))
    return out


async def link_tree(
    session: Any, device_id: int, template: dict[str, Any], by_id: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """template id -> {link_id, parent_template_id, linked} for the root and every template of its
    tree (`linked`: `root`, `child` = a child link under its parent's link, `own` = the template
    already had a link of its own on the device (or one under another parent), kept as it is,
    `none` = no link possible: its id is a service binding on the device)."""
    from netmon.links.schema1 import ensure_link

    out: dict[str, dict[str, Any]] = {}
    root_id = await ensure_link(session, device_id, template)
    out[str(template["id"])] = {"link_id": root_id, "parent_template_id": None,
                                "linked": "root" if root_id is not None else "none"}  # fmt: skip
    for n in includes.tree(template, by_id):
        parent = out.get(n.parent_id) or {}
        plink = parent.get("link_id") if parent.get("linked") in ("root", "child") else None
        lid = await ensure_link(session, device_id, by_id[n.template_id], plink)
        kind = "none"
        if lid is not None:
            got = (
                await session.execute(
                    text("SELECT parent_link_id FROM template_bindings WHERE id = :l"), {"l": lid}
                )
            ).scalar()
            kind = "child" if plink is not None and got == plink else "own"
        out[n.template_id] = {"link_id": lid, "parent_template_id": n.parent_id, "linked": kind}
    return out


def _expected(template: dict[str, Any], by_id: dict[str, Any]) -> set[tuple[str, str]]:
    """(template, the template that includes it) of every child of the tree now."""
    return {(n.template_id, n.parent_id) for n in includes.tree(template, by_id)}


async def reconcile(
    session: Any,
    rt: Any,
    device_id: int,
    template: dict[str, Any],
    *,
    write: bool = True,
) -> dict[str, Any]:
    """The child links of the device's link of `template` that its include tree no longer holds:
    paused and kept (`removed`); those it holds again: resumed (`back`); templates it includes
    with no link on the device yet (`new`, linked by the next apply). `write=False` (a preview)
    changes nothing. In the caller's transaction; the caller writes the event (`event_text`)."""
    from netmon.models import Device, Sensor
    from netmon.templates import registry

    by_id = registry.current().by_id
    links = await _links(session, device_id)
    root = next(
        (b for b in links if b.template_id == template["id"] and b.parent_link_id is None), None
    )
    out: dict[str, Any] = {"removed": [], "back": [], "new": [], "moved": []}
    if root is None:
        return out
    expected = _expected(template, by_id)
    by_link = {int(b.id): b for b in links}
    tree_links = await descendants(session, int(root.id))
    linked = {b.template_id for b in links}
    out["new"] = sorted({c for c, _p in expected if c not in linked})
    device = await session.get(Device, device_id)
    now = datetime.now(UTC).isoformat()
    included: dict[int, bool] = {int(root.id): True}
    for b in tree_links:  # parents before children
        parent = by_link.get(int(b.parent_link_id or 0))
        ok = (
            parent is not None
            and included.get(int(parent.id), False)
            and (b.template_id, parent.template_id) in expected
        )
        if not ok:
            # another linked template of the device includes it too: it moves under that one's
            # link (it stays included, nothing is paused)
            other = _other_parent(b, root, links, by_id)
            if other is not None:
                out["moved"].append({"link_id": int(b.id), "template_id": b.template_id,
                                     "parent_link_id": int(other.id)})  # fmt: skip
                if write:
                    b.parent_link_id = int(other.id)
                ok = True
        included[int(b.id)] = ok
        sensors = list(
            (
                await session.execute(
                    select(Sensor).where(Sensor.link_id == b.id).order_by(Sensor.id)
                )
            ).scalars()
        )
        if not ok and b.state != STATE_PAUSED:
            ids = [int(s.id) for s in sensors if s.enabled]
            out["removed"].append({"link_id": int(b.id), "template_id": b.template_id,
                                   "sensors": ids})  # fmt: skip
            if write:
                b.state = STATE_PAUSED
                for s in sensors:
                    if not s.enabled:
                        continue
                    s.enabled = False
                    s.status = "paused"
                    s.status_message = MESSAGE
                    s.state = {**(s.state or {}), FLAG: now}
        elif ok and b.state == STATE_PAUSED:
            ids = [int(s.id) for s in sensors if (s.state or {}).get(FLAG)]
            out["back"].append({"link_id": int(b.id), "template_id": b.template_id,
                                "sensors": ids})  # fmt: skip
            if write:
                b.state = "active"
                for s in sensors:
                    if not (s.state or {}).get(FLAG):
                        continue
                    st = dict(s.state or {})
                    st.pop(FLAG, None)
                    s.state = st
                    s.enabled = True
                    s.status = "unknown" if device is not None and device.enabled else "paused"
                    s.status_message = BACK
    if write and (out["removed"] or out["back"]):
        await session.flush()
    return out


def _other_parent(b: Any, root: Any, links: list[Any], by_id: dict[str, Any]) -> Any | None:
    """The active link of the device, outside `root`'s tree, whose template's include tree
    includes `b`'s template directly (None: none)."""
    by_template = {x.template_id: x for x in links}
    for r in links:
        if r.id == root.id or r.parent_link_id is not None:
            continue
        tpl = by_id.get(str(r.template_id))
        if tpl is None or not includes.includes(tpl):
            continue
        for c, p in _expected(tpl, by_id):
            if c != b.template_id:
                continue
            parent = by_template.get(p)
            if parent is not None and parent.id != b.id and parent.state != STATE_PAUSED:
                return parent
    return None


def changed_ids(result: dict[str, Any]) -> tuple[list[int], list[int]]:
    """(sensor ids paused, sensor ids resumed) of a `reconcile` result."""
    paused = [i for x in result.get("removed") or [] for i in x["sensors"]]
    back = [i for x in result.get("back") or [] for i in x["sensors"]]
    return paused, back


def event_text(template: dict[str, Any], device_name: str, result: dict[str, Any]) -> str | None:
    """The one `system` event of a reconcile that changed something (English, as every event)."""
    parts = []
    name = template.get("name")
    tname = name.get("en") if isinstance(name, dict) else str(name or template.get("id"))
    for x in result.get("removed") or []:
        parts.append(f"{x['template_id']} is no longer included: {len(x['sensors'])} sensors "
                     "paused and kept")  # fmt: skip
    for x in result.get("back") or []:
        parts.append(f"{x['template_id']} is included again: {len(x['sensors'])} sensors resumed")
    if not parts:
        return None
    return f"Template {tname} on {device_name}: {'; '.join(parts)}"[:4000]


async def after_commit(rt: Any, device_id: int, result: dict[str, Any]) -> None:
    """The scheduler and the device's config after a reconcile that changed something."""
    paused, back = changed_ids(result)
    if not paused and not back:
        return
    if getattr(rt, "scheduler", None):
        for i in paused:
            rt.scheduler.remove(i)
        for i in back:
            await rt.scheduler.upsert(i)
    rt.config_changed("device", device_id, "updated")


async def reconcile_now(
    rt: Any, device_id: int, template: dict[str, Any], audit_ctx: Any = None
) -> dict[str, Any]:
    """`reconcile` in its own transaction, with its one event and audit row."""
    from netmon.models import Device
    from netmon.services import audit
    from netmon.services import events as events_svc

    evs = []
    async with rt.sessionmaker() as session:
        result = await reconcile(session, rt, device_id, template)
        if result["removed"] or result["back"]:
            device = await session.get(Device, device_id)
            dname = device.name if device is not None else str(device_id)
            msg = event_text(template, dname, result)
            if msg:
                evs.append(
                    await events_svc.add_event(
                        session, "system", msg, device_id=device_id, device_name=dname,
                        group_id=device.group_id if device is not None else None,
                    )
                )  # fmt: skip
            ctx = audit_ctx if audit_ctx is not None else audit.AuditCtx.system(rt)
            paused, back = changed_ids(result)
            await audit.record(
                session,
                ctx,
                "template_link.include_changed",
                audit.entity("device", device_id, dname, device_id=device_id),
                {
                    "template_id": [None, template["id"]],
                    "no_longer_included": [None, [x["template_id"] for x in result["removed"]]],
                    "included_again": [None, [x["template_id"] for x in result["back"]]],
                    "paused": [None, paused],
                    "resumed": [None, back],
                },
            )
        await session.commit()
    if evs:
        events_svc.published(rt, evs)
    await after_commit(rt, device_id, result)
    return result


async def paused_child(session: Any, device_id: int, template_id: str) -> bool:
    """The device's link of the template is a child link paused because its parent no longer
    includes it (its keep-in-sync does nothing until it is included again)."""
    row = (
        await session.execute(
            text(
                "SELECT state, parent_link_id FROM template_bindings WHERE device_id = :d "
                "AND template_id = :t AND instance_key = '' AND schema = 1"
            ),
            {"d": device_id, "t": template_id},
        )
    ).first()
    return row is not None and row.parent_link_id is not None and row.state == STATE_PAUSED
