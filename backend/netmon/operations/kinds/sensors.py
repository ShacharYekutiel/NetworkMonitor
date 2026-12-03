"""[ops] Sensor kinds of `POST /api/operations` (architecture § 18.6):

- `sensors.bulk_impact` / `bulk_severity` / `bulk_event_noise` / `bulk_delete`: the ids sorted
  ascending, batches of `operations_sensor_batch_size`; each batch is the synchronous
  endpoint's body over that batch (rows locked in id order, one audit row per changed sensor,
  commit), then that batch's after-commit work. Ids missing at their batch count as `gone` (not
  a failure); a batch that raises is rolled back and each of its ids is a failed item
  (`batch_failed`); cancel (or a server stop) is honoured between batches, the rest counted
  `not_started`. "Run again" re-applies the stored input (unchanged ones count `unchanged`,
  deleted ones `gone`).
- `sensors.create_many`: one transaction per item, exactly `POST /api/sensors`.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from netmon.api.errors import ApiError, validation_error
from netmon.operations.registry import Plan, StartContext
from netmon.operations.service import Handle, ResultRef, Target
from netmon.schemas import BulkDeleteIn, BulkImpactIn, BulkSeverityIn, SensorCreate
from netmon.schemas.noise import BulkEventNoiseIn, EventNoiseIn
from netmon.services import settings as settings_svc

log = logging.getLogger("netmon.operations")


async def _missing(session: Any, ids: list[int]) -> list[int]:
    found = {
        r[0]
        for r in await session.execute(
            text("SELECT id FROM sensors WHERE id = ANY(:ids)"), {"ids": ids}
        )
    }
    return [i for i in ids if i not in found]


async def _names(rt: Any, ids: list[int]) -> dict[int, str]:
    try:
        async with rt.sessionmaker() as s:
            return {
                r[0]: r[1]
                for r in await s.execute(
                    text("SELECT id, name FROM sensors WHERE id = ANY(:ids)"), {"ids": ids}
                )
            }
    except Exception:  # noqa: BLE001 - names are a nicety of the failure details
        return {}


class _Bulk:
    """The common batch loop; subclasses apply one batch and say what changed."""

    kind = ""
    model: type[BaseModel] = BulkImpactIn
    slot = None
    counter_changed = "updated"

    def public(self, data: Any, n: int) -> dict[str, Any]:
        return {"sensors": n}

    def check(self, data: Any) -> None:
        """Extra 4xx checks of the old endpoint (before any work)."""

    async def precheck(self, ctx: StartContext, data: Any) -> Plan:
        self.check(data)
        ids = sorted(set(data.sensor_ids))
        if ctx.rerun_of is None:  # "Run again": ids deleted since count as gone
            missing = await _missing(ctx.session, ids)
            if missing:
                raise validation_error(
                    ["body", "params", "sensor_ids"], f"unknown sensor ids: {missing[:20]}"
                )
        return Plan(
            params=self.public(data, len(ids)), total=len(ids), extra={"ids": ids, "data": data}
        )

    async def apply(self, rt: Any, session: Any, audit: Any, rows: list[Any], data: Any) -> Any:
        raise NotImplementedError

    def counted(self, result: Any, rows: list[Any]) -> dict[str, int]:
        changed = result[0]
        return {"updated": len(changed), "unchanged": len(rows) - len(changed)}

    async def after(self, rt: Any, audit: Any, result: Any, batch: list[int]) -> None:
        raise NotImplementedError

    async def finally_(self, rt: Any, any_changed: bool) -> None:
        """Once at the end (also after a cancel)."""

    async def run(self, ctx: StartContext, h: Handle, plan: Plan) -> None:
        from netmon.api.sensors import _locked_sensors

        rt = ctx.rt
        data = plan.extra["data"]
        ids: list[int] = plan.extra["ids"]
        async with rt.sessionmaker() as s:
            size = int(await settings_svc.get(s, "operations_sensor_batch_size"))
        size = max(1, size)
        any_changed = False
        try:
            for start in range(0, len(ids), size):
                if h.cancel_requested:
                    h.progress(inc={"not_started": len(ids) - start})
                    await h.finish("cancelled")
                    return
                batch = ids[start : start + size]
                try:
                    async with rt.sessionmaker() as session:
                        rows = list((await session.execute(_locked_sensors(batch))).scalars())
                        result = await self.apply(rt, session, ctx.audit, rows, data)
                        await session.commit()
                except Exception as exc:  # noqa: BLE001 - this batch rolled back, next one runs
                    log.warning(
                        "Operation %s: a batch of %d sensors failed (%s)",
                        h.id,
                        len(batch),
                        type(exc).__name__,
                    )
                    names = await _names(rt, batch)
                    for sid in batch:
                        h.fail_item(
                            name=names.get(sid, f"#{sid}"),
                            code="batch_failed",
                            message=type(exc).__name__,
                            item_type="sensor",
                            item_id=sid,
                        )
                    h.progress(add=len(batch))
                    continue
                inc = self.counted(result, rows)
                inc["gone"] = len(batch) - len(rows)
                any_changed = any_changed or bool(inc.get(self.counter_changed))
                h.progress(add=len(batch), inc=inc)
                try:
                    await self.after(rt, ctx.audit, result, batch)
                except Exception:  # noqa: BLE001 - committed; the follow-up work is logged
                    log.exception("Operation %s: after-commit work failed", h.id)
        finally:
            try:
                await self.finally_(rt, any_changed)
            except Exception:  # noqa: BLE001
                log.exception("Operation %s: final work failed", h.id)
        await h.finish(h.outcome())


class BulkImpact(_Bulk):
    kind = "sensors.bulk_impact"
    model = BulkImpactIn

    def public(self, data: Any, n: int) -> dict[str, Any]:
        return {"impact": data.impact, "sensors": n}

    async def apply(self, rt: Any, session: Any, audit: Any, rows: list[Any], data: Any) -> Any:
        from netmon.api.sensors import impact_rows

        return await impact_rows(session, audit, rows, data.impact)

    async def after(self, rt: Any, audit: Any, result: Any, batch: list[int]) -> None:
        from netmon.api.sensors import impact_after

        await impact_after(rt, audit, *result)


class BulkSeverity(_Bulk):
    kind = "sensors.bulk_severity"
    model = BulkSeverityIn

    def check(self, data: Any) -> None:
        from netmon.api.sensors import severity_keys

        if not severity_keys(data):
            raise validation_error(["body", "params"], "give severity_down and/or severity_warning")

    def public(self, data: Any, n: int) -> dict[str, Any]:
        from netmon.api.sensors import severity_keys

        return {**{k: getattr(data, k) for k in severity_keys(data)}, "sensors": n}

    async def apply(self, rt: Any, session: Any, audit: Any, rows: list[Any], data: Any) -> Any:
        from netmon.api.sensors import severity_keys, severity_rows

        values = {k: getattr(data, k) for k in severity_keys(data)}
        return await severity_rows(session, audit, rows, values)

    async def after(self, rt: Any, audit: Any, result: Any, batch: list[int]) -> None:
        from netmon.api.sensors import severity_after

        await severity_after(rt, audit, *result)


class BulkEventNoise(_Bulk):
    kind = "sensors.bulk_event_noise"
    model = BulkEventNoiseIn

    def public(self, data: Any, n: int) -> dict[str, Any]:
        return {**data.event_noise.changes(), "sensors": n}

    async def apply(self, rt: Any, session: Any, audit: Any, rows: list[Any], data: Any) -> Any:
        from netmon.api.sensors import noise_rows

        return await noise_rows(session, audit, rows, data.event_noise.changes())

    def counted(self, result: Any, rows: list[Any]) -> dict[str, int]:
        changed, _devices, skipped = result
        return {
            "updated": len(changed),
            "unchanged": len(rows) - len(changed) - skipped,
            "skipped_passive": skipped,
        }

    async def after(self, rt: Any, audit: Any, result: Any, batch: list[int]) -> None:
        from netmon.api.sensors import noise_after

        await noise_after(rt, result[1])

    async def finally_(self, rt: Any, any_changed: bool) -> None:
        if any_changed and rt.event_noise is not None:
            await rt.event_noise.release()


class BulkDelete(_Bulk):
    kind = "sensors.bulk_delete"
    model = BulkDeleteIn
    counter_changed = "deleted"

    async def apply(self, rt: Any, session: Any, audit: Any, rows: list[Any], data: Any) -> Any:
        from netmon.api.sensors import delete_rows

        devices = await delete_rows(session, audit, rows)
        return devices, [r.id for r in rows]

    def counted(self, result: Any, rows: list[Any]) -> dict[str, int]:
        return {"deleted": len(rows)}

    async def after(self, rt: Any, audit: Any, result: Any, batch: list[int]) -> None:
        from netmon.api.sensors import after_delete

        devices, deleted = result
        if deleted:
            await after_delete(rt, devices, deleted)


BULK_IMPACT = BulkImpact()
BULK_SEVERITY = BulkSeverity()
BULK_EVENT_NOISE = BulkEventNoise()
BULK_DELETE = BulkDelete()


# ---------------------------------------------------------------------------- create_many
class CreateItem(BaseModel):
    """`SensorCreate` without `device_id`; only the two types whose configs hold no secret."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=128)
    type: Literal["snmp_interface", "snmp_disk"]
    config: dict[str, Any] = Field(default_factory=dict)
    interval_s: int | None = Field(default=None, ge=10, le=86400)
    enabled: bool = True
    sort_order: int = 0
    channels: list[dict[str, Any]] | None = None
    impact: str | None = None  # checked by SensorCreate (precheck)
    severity_down: str | None = None
    severity_warning: str | None = None
    event_noise: EventNoiseIn | None = None


class CreateManyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int
    items: list[CreateItem] = Field(min_length=1)


class CreateMany:
    kind = "sensors.create_many"
    model = CreateManyIn
    slot = None

    @staticmethod
    def body(data: CreateManyIn, item: CreateItem) -> SensorCreate:
        return SensorCreate(device_id=data.device_id, **item.model_dump(exclude_unset=True))

    async def precheck(self, ctx: StartContext, data: CreateManyIn) -> Plan:
        from pydantic import ValidationError

        from netmon.models import Device
        from netmon.poller.sensor_types import validate_channel_overrides, validate_config

        device = await ctx.session.get(Device, data.device_id)
        if device is None:
            raise validation_error(["body", "params", "device_id"], "device does not exist")
        for i, item in enumerate(data.items):
            loc: list[str | int] = ["body", "params", "items", i]
            try:
                self.body(data, item)  # the endpoint's model (impact / severity values)
            except ValidationError as exc:
                e = exc.errors()[0]
                raise validation_error([*loc, *e.get("loc", ())], str(e.get("msg"))) from None
            try:
                cfg = validate_config(item.type, item.config)
                validate_channel_overrides(item.type, item.channels)
            except ApiError as exc:
                raise ApiError(
                    exc.status,
                    exc.code,
                    exc.message,
                    [{**d, "loc": [*loc, *d.get("loc", [])[1:]]} for d in exc.details or []]
                    or [{"loc": [*loc, "config"], "msg": exc.message}],
                ) from None
            del cfg
        types = sorted({i.type for i in data.items})
        return Plan(
            params={"type": types[0] if len(types) == 1 else "mixed", "sensors": len(data.items)},
            target=Target("device", device.id, device.name),
            total=len(data.items),
            result=ResultRef("device", device.id, "sensors"),
            extra={"data": data},
        )

    async def run(self, ctx: StartContext, h: Handle, plan: Plan) -> None:
        from netmon.api.sensors import create_one
        from netmon.poller.sensor_types import default_sensor_name

        rt = ctx.rt
        data: CreateManyIn = plan.extra["data"]
        n = len(data.items)
        for i, item in enumerate(data.items):
            if h.cancel_requested:
                h.progress(inc={"not_started": n - i})
                await h.finish("cancelled")
                return
            name = (item.name or "").strip()
            if not name:
                try:
                    name = default_sensor_name(item.type, item.config)
                except Exception:  # noqa: BLE001
                    name = item.type
            try:
                async with rt.sessionmaker() as session:
                    await create_one(rt, session, ctx.audit, self.body(data, item))
            except ApiError as exc:
                h.fail_item(name=name, code=exc.code, message=exc.message, item_type="sensor")
                h.progress(add=1, inc={"failed": 1})
                continue
            except Exception as exc:  # noqa: BLE001 - one item; the next one runs
                log.warning("Operation %s: creating a sensor failed (%s)", h.id, type(exc).__name__)
                h.fail_item(
                    name=name, code="internal", message=type(exc).__name__, item_type="sensor"
                )
                h.progress(add=1, inc={"failed": 1})
                continue
            h.progress(add=1, inc={"created": 1})
        await h.finish(h.outcome())


CREATE_MANY = CreateMany()
