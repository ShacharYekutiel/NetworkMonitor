"""[ops] `template.apply` (architecture § 18.6): `templates.apply.apply_template` exactly as
`POST /api/devices/{id}/apply-template` (per-device lock, REFRESH_WAIT_S), as an operation.
The endpoint's checks (device, template, replaced sensor ids) are answered before the
operation exists; counters come from its result."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from netmon.api.errors import ApiError, not_found, validation_error
from netmon.models import Device
from netmon.operations.kinds.existing import params_loc, result, target
from netmon.operations.registry import Plan, StartContext
from netmon.schemas import ApplyTemplateRequest
from netmon.templates.builtin import get_template


class TemplateApplyIn(ApplyTemplateRequest):
    device_id: int = Field(ge=1)


def _name(template: dict[str, Any], lang: str) -> str | None:
    name = template.get("name")
    if isinstance(name, dict):
        return str(name.get(lang) or name.get("en") or template.get("id"))
    return str(name) if name else str(template.get("id"))


def counters_of(res: dict[str, Any]) -> dict[str, int]:
    skipped = list(res.get("skipped") or [])
    exists = sum(1 for s in skipped if s.get("reason") == "exists")

    def n(v: Any) -> int:
        return len(v) if isinstance(v, list | tuple | set) else int(v or 0)

    return {
        "created": n(res.get("created")),
        "exists": exists,
        "skipped": len(skipped) - exists,
        "removed": n(res.get("removed")) + n(res.get("replaced")),
        "kept_important": n(res.get("kept_important")),
    }


def _sensor(handle: Any, outcome: str, e: dict[str, Any], *, typed: bool) -> None:
    detail = {"type": e.get("type")} if typed else None
    if typed and e.get("template_id"):  # [1.11 H7] only a parent's apply tags its items
        detail = {**(detail or {}), "template_id": e["template_id"]}
    handle.add_result(
        outcome=outcome,
        name=str(e.get("name") or ""),
        item_type="sensor",
        item_id=e.get("sensor_id"),
        detail=detail,
    )


def add_results(handle: Any, res: dict[str, Any]) -> None:
    """[ops] api.md § Item results: one item per entry of the ApplyTemplateResult lists, in the
    order created, replaced, removed, kept_important, skipped (the old result is rebuilt from
    them)."""
    for e in res.get("created") or []:
        _sensor(handle, "created", e, typed=True)
    for e in res.get("replaced") or []:
        _sensor(handle, "replaced", e, typed=True)
    for e in res.get("removed") or []:
        _sensor(handle, "removed", e, typed=False)
    for e in res.get("kept_important") or []:
        _sensor(handle, "kept_important", e, typed=False)
    for e in res.get("skipped") or []:
        detail = {"type": e.get("type")}
        if e.get("template_id"):
            detail["template_id"] = e["template_id"]
        handle.add_result(
            outcome="skipped",
            name=str(e.get("name") or ""),
            item_type="sensor",
            code=e.get("reason"),
            message=e.get("message"),
            detail=detail,
        )
    for e in res.get("includes") or []:  # [1.11 H7] a parent's apply: its child links
        handle.add_result(
            outcome="included",
            name=str(e.get("template_id") or ""),
            item_type="template_link",
            item_id=e.get("link_id"),
            detail={k: e.get(k) for k in ("parent_template_id", "linked", "created")},
        )


class TemplateApplyHandler:
    model = TemplateApplyIn
    slot = None

    async def precheck(self, ctx: StartContext, data: TemplateApplyIn) -> Plan:
        from netmon.templates.apply import _validate_replace_ids

        device = await ctx.session.get(Device, data.device_id)
        if device is None:
            raise not_found("Device")
        template = get_template(data.template_id)
        if template is None:
            raise validation_error(["body", "params", "template_id"], "unknown template")
        if data.remove_sensor_ids:
            try:
                await _validate_replace_ids(
                    ctx.rt, device.id, template, list(data.remove_sensor_ids)
                )
            except ApiError as exc:
                raise params_loc(exc) from None
        lang = getattr(ctx.user, "language", None) or "en"
        ifaces = data.interfaces
        return Plan(
            params={
                "template_id": data.template_id,
                "template_name": _name(template, lang),
                "interfaces": len(ifaces) if isinstance(ifaces, list) else ifaces,
                "remove": len(data.remove_sensor_ids),
            },
            target=target("device", device.id, device.name),
            result=result("device", device.id, "sensors"),
            extra={"data": data, "template": template, "lang": lang},
        )

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        from netmon.templates.apply import apply_template
        from netmon.templates.selection import REFRESH_WAIT_S

        x = plan.extra
        data: TemplateApplyIn = x["data"]
        try:
            res = await apply_template(
                ctx.rt,
                data.device_id,
                x["template"],
                x["lang"],
                audit_ctx=ctx.audit,
                interfaces=data.interfaces,
                remove_unselected=data.remove_unselected_interfaces,
                refresh_s=REFRESH_WAIT_S,
                remove_sensor_ids=data.remove_sensor_ids,
            )
        except ApiError as exc:  # e.g. the device was deleted meanwhile
            await handle.finish(
                "failed",
                error_code="target_gone" if exc.status == 404 else "subsystem",
                error=exc.message,
            )
            return
        # skipped template sensors (probe failed, no rows, ...) are a normal outcome of an
        # apply, as in the endpoint's answer: counted, not failures
        counters = counters_of(res)
        add_results(handle, res)
        await handle.finish("succeeded", counters=counters)


HANDLER = TemplateApplyHandler()
