"""[ops] `event_rules.enable_many` (architecture § 18.6): turn many event rules on or off, one
transaction per rule through exactly the `PATCH /api/event-rules/{id}` path (audit
`event_rule.update` per changed rule). A rule already in the wanted state is `unchanged`
(nothing written), a rule deleted meanwhile is `gone`. Not cancellable (seconds)."""

from __future__ import annotations

import logging

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from netmon.api.errors import ApiError, validation_error
from netmon.operations.registry import Plan, StartContext
from netmon.operations.service import Handle

log = logging.getLogger("netmon.operations")


class EnableManyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_ids: list[int] = Field(min_length=1)
    enabled: bool


class EnableMany:
    kind = "event_rules.enable_many"
    model = EnableManyIn
    slot = None

    async def precheck(self, ctx: StartContext, data: EnableManyIn) -> Plan:
        ids = sorted(set(data.rule_ids))
        found = {
            r[0]
            for r in await ctx.session.execute(
                text("SELECT id FROM event_rules WHERE id = ANY(:ids)"), {"ids": ids}
            )
        }
        missing = [i for i in ids if i not in found]
        if missing and ctx.rerun_of is None:
            raise validation_error(
                ["body", "params", "rule_ids"], f"unknown event rule ids: {missing[:20]}"
            )
        return Plan(
            params={"rules": len(ids), "enabled": data.enabled},
            total=len(ids),
            extra={"ids": ids, "enabled": data.enabled},
        )

    async def run(self, ctx: StartContext, h: Handle, plan: Plan) -> None:
        from netmon.api.ingest import update_rule

        rt = ctx.rt
        enabled: bool = plan.extra["enabled"]
        for rid in plan.extra["ids"]:
            name = f"#{rid}"
            try:
                async with rt.sessionmaker() as session:
                    row = (
                        await session.execute(
                            text("SELECT name, enabled FROM event_rules WHERE id = :i"), {"i": rid}
                        )
                    ).one_or_none()
                    if row is None:
                        h.progress(add=1, inc={"gone": 1})
                        continue
                    name = row.name
                    if row.enabled == enabled:
                        h.progress(add=1, inc={"unchanged": 1})
                        continue
                    await update_rule(rt, session, ctx.audit, rid, {"enabled": enabled})
            except ApiError as exc:
                if exc.status == 404:
                    h.progress(add=1, inc={"gone": 1})
                    continue
                h.fail_item(
                    name=name, code=exc.code, message=exc.message, item_type="rule", item_id=rid
                )
                h.progress(add=1)
                continue
            except Exception as exc:  # noqa: BLE001 - one rule; the next one runs
                log.warning(
                    "Operation %s: updating rule %s failed (%s)", h.id, rid, type(exc).__name__
                )
                h.fail_item(
                    name=name,
                    code="internal",
                    message=type(exc).__name__,
                    item_type="rule",
                    item_id=rid,
                )
                h.progress(add=1)
                continue
            h.progress(add=1, inc={"updated": 1})
        await h.finish(h.outcome())


ENABLE_MANY = EnableMany()
