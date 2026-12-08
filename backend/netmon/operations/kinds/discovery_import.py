"""[ops] `discovery.import` (architecture § 18.6): the discovery import as an operation, with
no item ceiling and no overall time budget (each device keeps APPLY_BUDGET_S), CONCURRENCY 8,
each item in its own transactions (devices created stay created). The checks are the
endpoint's (`api.discovery.import_checks`), answered before the operation exists; one
`discovery.import` audit row at the end, as the endpoint writes."""

from __future__ import annotations

from typing import Any

from pydantic import Field
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.discovery.serialize import ip_text
from netmon.operations.kinds.existing import params_loc, result, target
from netmon.operations.registry import Plan, StartContext
from netmon.schemas import ImportRequest


class DiscoveryImportIn(ImportRequest):
    scan_id: int = Field(ge=1)


class DiscoveryImportHandler:
    model = DiscoveryImportIn
    slot = None

    async def precheck(self, ctx: StartContext, data: DiscoveryImportIn) -> Plan:
        from netmon.api.discovery import import_checks

        try:
            scan, group_id = await import_checks(ctx.session, data.scan_id, data)
        except ApiError as exc:
            raise params_loc(exc) from None
        group_name = (
            await ctx.session.execute(
                text("SELECT name FROM groups WHERE id = :g"), {"g": group_id}
            )
        ).scalar_one_or_none()
        ids = [i.result_id for i in data.items]
        hosts = {
            int(r.id): ip_text(r.ip)
            for r in (
                await ctx.session.execute(
                    text(
                        "SELECT id, ip FROM discovery_results WHERE scan_id = :s AND id = ANY(:ids)"
                    ),
                    {"s": scan.id, "ids": ids},
                )
            ).all()
        }
        lang = getattr(ctx.user, "language", None) or "en"
        return Plan(
            params={"scan_id": scan.id, "group_name": group_name, "items": len(ids)},
            target=target("discovery_scan", scan.id, scan.profile_name),
            total=len(ids),
            result=result("group", group_id),
            extra={"scan": scan, "group_id": group_id, "lang": lang, "hosts": hosts, "data": data},
        )

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        from netmon.api.discovery import audit_import
        from netmon.discovery.importer import import_results

        x = plan.extra
        data: DiscoveryImportIn = x["data"]
        items = [i.model_dump() for i in data.items]
        handle.progress(0, counters={"created": 0, "failed": 0, "not_started": 0})
        res = await import_results(
            ctx.rt,
            x["scan"],
            x["group_id"],
            items,
            x["lang"],
            audit_ctx=ctx.audit,
            op=handle,
            unbounded=True,
            names=x["hosts"],
        )
        await audit_import(ctx.rt, ctx.audit, int(x["scan"].id), x["group_id"], res)
        # [infra-S7] NL-V 5, as for the synchronous import: created devices whose vhost checks
        # will not send a credential (a notice, never a failure)
        from netmon.infra.bindings import vhost_guard
        from netmon.operations.warnings import from_move_warnings

        created_ids = [
            int(c["device_id"])
            for c in res.get("created", [])
            if isinstance(c, dict) and c.get("device_id") is not None
        ]
        if created_ids:
            async with ctx.rt.sessionmaker() as session:
                found = await vhost_guard.vhost_move_warnings(session, device_ids=created_ids)
            handle.warn(from_move_warnings(found))
        created = len(res["created"])
        failed = len(res["errors"])
        counters = {
            "created": created,
            "failed": failed,
            "not_started": len(items) - created - failed,
        }
        if handle.cancel_requested and counters["not_started"]:
            await handle.finish("cancelled", counters=counters)
        elif failed == 0:
            await handle.finish("succeeded", counters=counters)
        else:
            await handle.finish("partial" if created else "failed", counters=counters)


HANDLER = DiscoveryImportHandler()
