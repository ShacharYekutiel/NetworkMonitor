"""[ops] `alert_rule.existing_problems` (architecture § 18.6): the existing-problems action of
`POST /api/alert-rules/{id}/existing-problems` as an operation. The operation's `request_id` is
the action's `request_id` (its own idempotency table `alert_rule_existing_actions` stays). The
endpoint's 4xx checks are answered before the operation exists
(`services.existing_problems.check_action`); the action checks again under its locks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import ApiError
from netmon.operations.kinds.existing import result, target
from netmon.operations.registry import Plan, StartContext


class ExistingProblemsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: int = Field(ge=1)
    action: Literal["summary", "notify"]
    confirm_flood: bool = False
    expected_messages: int | None = Field(default=None, ge=0)


def counters_of(res: dict[str, Any]) -> dict[str, int]:
    summary = res.get("summary") or {}
    notify = res.get("notify") or {}
    chans = summary.get("channels") or []
    ok = sum(1 for c in chans if c.get("ok"))
    return {
        "messages_sent": ok,
        "messages_failed": len(chans) - ok,
        "notifications": int(notify.get("rows_created") or 0),
    }


class ExistingProblemsHandler:
    model = ExistingProblemsIn
    slot = None

    async def precheck(self, ctx: StartContext, data: ExistingProblemsIn) -> Plan:
        from netmon.services import existing_problems as ep

        rid = str(ctx.request_id or "").lower()
        spec = await ep.check_action(
            ctx.rt,
            ctx.session,
            data.rule_id,
            rid,
            data.action,
            confirm_flood=data.confirm_flood,
            expected_messages=data.expected_messages,
        )
        return Plan(
            params={"rule_name": spec.name, "action": data.action},
            target=target("alert_rule", spec.id, spec.name),
            result=result("alert_rule", spec.id),
            extra={"data": data, "request_id": rid},
        )

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        from netmon.services import existing_problems as ep

        data: ExistingProblemsIn = plan.extra["data"]
        rid = plan.extra["request_id"]
        actor = SimpleNamespace(id=ctx.user.id, username=ctx.user.username)
        try:
            if data.action == "summary":
                res = await ep.run_summary(ctx.rt, data.rule_id, rid, actor, ctx.audit)
            else:
                res = await ep.run_notify(
                    ctx.rt,
                    data.rule_id,
                    rid,
                    actor,
                    ctx.audit,
                    confirm_flood=data.confirm_flood,
                    expected_messages=data.expected_messages,
                )
        except ApiError as exc:  # changed since the checks (rule disabled / deleted, ...)
            await handle.finish(
                "failed",
                error_code="target_gone" if exc.status == 404 else "subsystem",
                error=exc.message,
            )
            return
        counters = counters_of(res)
        for c in (res.get("summary") or {}).get("channels") or []:
            if not c.get("ok"):
                handle.fail_item(
                    name=str(c.get("name") or c.get("channel_id")),
                    code="send_failed",
                    item_type="channel",
                    item_id=c.get("channel_id"),
                )
        if counters["messages_failed"] and counters["messages_sent"]:
            state = "partial"
        elif counters["messages_failed"]:
            state = "failed"
        else:
            state = "succeeded"
        await handle.finish(
            state,
            counters=counters,
            error="No message could be sent" if state == "failed" else None,
            error_code="subsystem" if state == "failed" else None,
        )


HANDLER = ExistingProblemsHandler()
