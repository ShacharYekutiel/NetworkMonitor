"""[1.10.0] part 2: VPC Flow Logs configuration (api.md § "[1.10.0] Phase 4, part 2", sources,
Test, Discover, policies). Admin, session only (API tokens are barred; `/api/aws/flowlogs/*` in
1.10, `/api/cloud/traffic/*` since 1.11); feature
`cloud_traffic` (409 `feature_disabled` while OFF). The ExternalId never reaches the audit log
(`access.external_id_set` only); no AWS error message is returned."""

from __future__ import annotations

import contextlib
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, SessionUser
from netmon.api.errors import ApiError
from netmon.aws import connections as conns
from netmon.aws import policies as awspol
from netmon.aws.errors import AssistantError
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.aws.flowlogs import testsrc
from netmon.schemas.aws import AwsAccessIn
from netmon.services import audit
from netmon.services.features import feature_disabled
from netmon.services.serialize import iso, now_utc
from netmon.services.testids import FLOWLOG_TTL

router = APIRouter(dependencies=[Depends(feature_disabled("cloud_traffic"))])


def _cached(provider: object) -> object:
    """A provider with `get()` (the caching wrapper) over the Test's fixed credentials."""
    from netmon.aws.credentials import CachingProvider

    return CachingProvider(provider)  # type: ignore[arg-type]


KIND = "aws_flowlog_source"


class SourceIn(BaseModel):
    """`FlowLogSourceIn` (every field optional; `fields` also as one format string)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=128)
    enabled: bool | None = None
    destination: Literal["s3", "cwl"] | None = None
    connection_id: int | None = None
    access: AwsAccessIn | None = None
    region: str | None = Field(default=None, max_length=32)
    bucket: str | None = Field(default=None, max_length=63)
    bucket_owner: str | None = Field(default=None, max_length=12)
    prefix: str | None = Field(default=None, max_length=512)
    layout: Literal["auto", "plain", "hive"] | None = None
    hourly: bool | None = None
    log_accounts: list[str] | None = Field(default=None, max_length=srcs.MAX_ACCOUNTS)
    log_regions: list[str] | None = Field(default=None, max_length=srcs.MAX_REGIONS)
    flow_log_ids: list[str] | None = Field(default=None, max_length=srcs.MAX_FLOW_LOG_IDS)
    log_group: str | None = Field(default=None, max_length=600)
    stream_prefix: str | None = Field(default=None, max_length=512)
    fields: list[str] | str | None = None
    kms_key_arn: str | None = Field(default=None, max_length=2048)
    lookback_h: int | None = None
    max_records_per_poll: int | None = None
    cwl_overlap_s: int | None = None
    cwl_safety_s: int | None = None
    cwl_tail_s: int | None = None
    cwl_slice_s: int | None = None
    raw_store: bool | None = None  # [1.10.0 search] not part of source_hash: no Test needed
    test_id: str | None = Field(default=None, max_length=64)

    def changes(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in self.model_fields_set:
            if k == "test_id":
                continue
            v = getattr(self, k)
            if k == "access":
                v = v.model_dump() if v is not None else None
            if (
                k
                in (
                    "enabled",
                    "destination",
                    "layout",
                    "lookback_h",
                    "max_records_per_poll",
                    "cwl_overlap_s",
                    "cwl_safety_s",
                    "cwl_tail_s",
                    "cwl_slice_s",
                    "log_accounts",
                    "log_regions",
                    "flow_log_ids",
                    "raw_store",
                )
                and v is None
            ):
                continue  # null keeps the stored / default value
            out[k] = v
        return out


class TestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: int | None = None
    source: SourceIn | None = None


class DiscoverIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: int | None = None
    access: AwsAccessIn | None = None
    region: str = Field(max_length=32)
    destination: Literal["s3", "cwl"] | None = None


# ---------------------------------------------------------------- helpers
async def _cfg(session: Any) -> dict[str, Any]:
    return await fls.load(session)


async def _row_or_404(session: Any, sid: int, *, lock: bool = False) -> dict[str, Any]:
    row = await srcs.get_row(session, sid, lock=lock)
    if row is None:
        raise ApiError(404, "not_found", "Flow-log source not found")
    return row


async def _conn(session: Any, src: dict[str, Any]) -> dict[str, Any] | None:
    return await conns.resolve(session, src.get("connection_id"))


async def _raw_usage(rt: Any, session: Any) -> dict[int, dict[str, Any]]:
    """[1.10.0 search] `FlowLogRawUsage` of every source (its share of the measured size)."""
    from netmon.aws.flowlogs import rawstore

    cfg = await _cfg(session)
    rows = await srcs.list_rows(session)
    now = now_utc()
    table_bytes = rawstore.state_of(rt).usage.get("table_bytes")
    share = rawstore.approx_bytes(rows, table_bytes, cfg, now)
    return {
        int(r["id"]): rawstore.usage_out(r.get("stats"), cfg, now, approx_bytes=share[r["id"]])
        for r in rows
    }


async def _out(
    session: Any, row: dict[str, Any], rt: Any, usage: dict[int, Any] | None = None
) -> dict[str, Any]:
    usage = usage if usage is not None else await _raw_usage(rt, session)
    return srcs.out(row, await _conn(session, row), usage.get(int(row["id"])))


def _hash(rt: Any, src: dict[str, Any], conn_row: dict[str, Any] | None) -> str:
    if conn_row is None:
        return srcs.source_hash(src, None, "")
    v = conns.view(conn_row)
    return srcs.source_hash(src, conn_row.get("id"), conns.connection_hash(v, rt.secret_key))


async def _validate(rt: Any, session: Any, src: dict[str, Any]) -> dict[str, Any]:
    cfg = await _cfg(session)
    errs = srcs.errors(src, minute_retention_h=int(cfg.get("flow_minute_retention_hours", 48)))
    if (
        src.get("connection_id") is not None
        and await conns.get_row(session, int(src["connection_id"])) is None
    ):
        errs.append({"loc": ["body", "connection_id"], "msg": "connection not found"})
    if errs:
        raise ApiError(422, "validation_error", "Invalid flow-log source", errs)
    return cfg


def _access_audit(a: dict[str, Any]) -> dict[str, Any]:
    a = conns.normalize_access(a)
    return {
        "mode": a["mode"],
        "role_arn": a.get("role_arn"),
        "external_id_set": bool(a.get("external_id")),
    }


def _details(src: dict[str, Any]) -> dict[str, Any]:
    """Audit details of a source: never an ExternalId value."""
    return {
        "destination": [None, src.get("destination")],
        "region": [None, src.get("region")],
        "bucket": [None, src.get("bucket")],
        "prefix": [None, src.get("prefix")],
        "log_group": [None, src.get("log_group")],
        "connection_id": [None, src.get("connection_id")],
        "access": [None, _access_audit(src.get("access") or {})],
    }


def _entity(row: dict[str, Any]) -> Any:
    return audit.entity(KIND, row.get("id"), row.get("name"))


def _require_test(
    rt: Any, user: Any, test_id: str | None, h: str, sid: int | None, reason: str
) -> None:
    if not rt.aws.tests.valid(KIND, test_id, user.id, h):
        raise ApiError(
            422,
            "test_required",
            "Run a successful Test of these values first",
            [{"source_id": sid, "reason": reason}],
        )


async def _apply_test_memo(
    rt: Any, session: Any, user: Any, test_id: str | None, h: str, sid: int
) -> bool:
    """A source saved with the test_id of a passing Test of exactly these values gets that
    Test's (non-secret) `last_test` / `detected`."""
    if not rt.aws.tests.valid(KIND, test_id, user.id, h):
        return False
    memo = rt.aws.tests.memo(test_id)
    if not memo:
        return False
    await session.execute(
        text(
            "UPDATE cloud_traffic_sources SET last_test = CAST(:l AS jsonb), "
            "detected = CAST(:d AS jsonb) WHERE id = :id"
        ),
        {
            "l": json.dumps(memo["last_test"]),
            "d": json.dumps(memo["detected"], default=str),
            "id": sid,
        },
    )
    return True


def _svc(rt: Any) -> Any:
    return getattr(rt, "flowlogs", None)


# ---------------------------------------------------------------- CRUD
@router.get("/api/cloud/traffic/sources")
async def list_sources(_: Admin, __: SessionUser, rt: RT, session: DB) -> dict:
    usage = await _raw_usage(rt, session)
    return {"items": [await _out(session, r, rt, usage) for r in await srcs.list_rows(session)]}


@router.post("/api/cloud/traffic/sources", status_code=201)
async def create_source(
    body: SourceIn, user: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit
) -> dict:
    fields = body.changes()
    missing = [
        {"loc": ["body", f], "msg": "required"}
        for f in ("name", "destination", "region")
        if not fields.get(f)
    ]
    if missing:
        raise ApiError(422, "validation_error", "Invalid flow-log source", missing)
    src = srcs.merged(None, fields)
    cfg = await _validate(rt, session, src)
    if await srcs.count(session) >= fls.num(cfg, "cloud_traffic_max_sources"):
        raise ApiError(
            409,
            "conflict",
            "Too many flow-log sources (cloud_traffic_max_sources)",
            [{"setting": "cloud_traffic_max_sources"}],
        )
    if await srcs.name_taken(session, src["name"]):
        raise ApiError(
            409, "conflict", "A flow-log source with this name exists", [{"field": "name"}]
        )
    conn_row = await _conn(session, src)
    h = _hash(rt, src, conn_row)
    needs = bool(src["enabled"]) and bool(cfg.get("cloud_traffic_require_test", True))
    if needs:
        _require_test(rt, user, body.test_id, h, None, "enable")
    sid = await srcs.insert(session, src)
    used = await _apply_test_memo(rt, session, user, body.test_id, h, sid)
    if src["enabled"]:
        await session.execute(
            text("UPDATE cloud_traffic_sources SET health = 'ok' WHERE id = :id"), {"id": sid}
        )
    row = await _row_or_404(session, sid)
    await audit.record(session, ctx, "aws_flowlog_source.create", _entity(row), _details(row))
    if row.get("raw_store"):  # [1.10.0 search]
        await audit.record(session, ctx, "aws_flowlog_source.raw_store_on", _entity(row))
    await session.commit()
    if (needs or used) and body.test_id:
        rt.aws.tests.consume(body.test_id)
    return await _out(session, row, rt)


@router.get("/api/cloud/traffic/sources/{sid}")
async def get_source(sid: int, _: Admin, __: SessionUser, rt: RT, session: DB) -> dict:
    return await _out(session, await _row_or_404(session, sid), rt)


@router.patch("/api/cloud/traffic/sources/{sid}")
async def patch_source(
    sid: int, body: SourceIn, user: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit
) -> dict:
    row = await _row_or_404(session, sid, lock=True)
    fields = body.changes()
    src = srcs.merged(row, fields)
    cfg = await _validate(rt, session, src)
    if src["name"] != row["name"] and await srcs.name_taken(session, src["name"], sid):
        raise ApiError(
            409, "conflict", "A flow-log source with this name exists", [{"field": "name"}]
        )
    before = srcs.merged(row, {})
    conn_new = await _conn(session, src)
    conn_old = await _conn(session, before)
    h_new = _hash(rt, src, conn_new)
    changed = _hash(rt, before, conn_old) != h_new
    needs = False
    if src["enabled"] and bool(cfg.get("cloud_traffic_require_test", True)):
        if not row["enabled"]:
            needs = True
            _require_test(rt, user, body.test_id, h_new, sid, "enable")
        elif changed:
            needs = True
            _require_test(rt, user, body.test_id, h_new, sid, "changed")
    await srcs.update(session, sid, src)
    used = await _apply_test_memo(rt, session, user, body.test_id, h_new, sid)
    reset_cwl = src["destination"] != before["destination"] or any(
        src.get(k) != before.get(k) for k in srcs.RESET_CWL
    )
    reset_s3 = src["destination"] != before["destination"] or any(
        src.get(k) != before.get(k) for k in srcs.RESET_S3
    )
    if reset_s3:
        await session.execute(
            text("DELETE FROM cloud_traffic_objects WHERE source_id = :id"), {"id": sid}
        )
    if reset_cwl:
        await session.execute(
            text("DELETE FROM cloud_traffic_tail WHERE source_id = :id"), {"id": sid}
        )
    if reset_s3 or reset_cwl:
        await session.execute(
            text("UPDATE cloud_traffic_sources SET cursor = '{}'::jsonb WHERE id = :id"),
            {"id": sid},
        )
    if src["enabled"] != row["enabled"]:
        await session.execute(
            text(
                "UPDATE cloud_traffic_sources SET health = :h, health_reasons = '{}' WHERE id = :id"
            ),
            {"h": "ok" if src["enabled"] else "disabled", "id": sid},
        )
    names = sorted(
        k
        for k in srcs.EDITABLE
        if k not in ("enabled", "raw_store") and src.get(k) != before.get(k)
    )
    after = await _row_or_404(session, sid)
    if names:
        ch: dict[str, Any] = {"fields": [None, names]}
        if "access" in names:
            ch["access"] = [_access_audit(before["access"]), _access_audit(src["access"])]
        await audit.record(session, ctx, "aws_flowlog_source.update", _entity(after), ch)
    if src["enabled"] != row["enabled"]:
        action = "aws_flowlog_source.enable" if src["enabled"] else "aws_flowlog_source.disable"
        await audit.record(session, ctx, action, _entity(after))
    if bool(src.get("raw_store")) != bool(before.get("raw_store")):  # [1.10.0 search]
        action = (
            "aws_flowlog_source.raw_store_on"
            if src.get("raw_store")
            else "aws_flowlog_source.raw_store_off"
        )
        await audit.record(session, ctx, action, _entity(after))
    await session.commit()
    if (needs or used) and body.test_id:
        rt.aws.tests.consume(body.test_id)
    svc = _svc(rt)
    access_moved = src.get("connection_id") != before.get("connection_id") or src.get(
        "access"
    ) != before.get("access")
    if svc is not None and (reset_s3 or reset_cwl or not src["enabled"] or access_moved):
        svc.forget(sid)
    return await _out(session, after, rt)


@router.delete("/api/cloud/traffic/sources/{sid}", status_code=204)
async def delete_source(
    sid: int, _: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit
) -> Response:
    row = await _row_or_404(session, sid, lock=True)
    await session.execute(text("DELETE FROM cloud_traffic_sources WHERE id = :id"), {"id": sid})
    await audit.record(session, ctx, "aws_flowlog_source.delete", _entity(row), _details(row))
    await session.commit()
    svc = _svc(rt)
    if svc is not None:
        svc.forget(sid)
    return Response(status_code=204)


@router.post("/api/cloud/traffic/sources/{sid}/poll", status_code=202)
async def poll_now(sid: int, _: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit) -> dict:
    row = await _row_or_404(session, sid)
    svc = _svc(rt)
    out = (
        svc.poll_now(sid, bool(row["enabled"]))
        if svc is not None
        else {"queued": False, "reason": "disabled"}
    )
    await audit.record(
        session, ctx, "aws_flowlog_source.poll_now", _entity(row), {"queued": [None, out["queued"]]}
    )
    await session.commit()
    return out


# ---------------------------------------------------------------- test
async def test_source(
    body: TestIn, user: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit
) -> dict:
    if not rt.aws.tests.allow(user.id):
        raise ApiError(429, "rate_limited", "Too many tests; try again in a few minutes")
    row = await _row_or_404(session, body.source_id) if body.source_id is not None else None
    fields = body.source.changes() if body.source is not None else {}
    if row is None and body.source is None:
        raise ApiError(
            422,
            "validation_error",
            "source_id or source is required",
            [{"loc": ["body", "source"], "msg": "required"}],
        )
    src = srcs.merged(row, fields)
    src["id"] = row["id"] if row else 0
    src["name"] = src.get("name") or (row or {}).get("name") or "draft"
    src["last_test"] = (row or {}).get("last_test")
    conn_row = await _conn(session, src)
    if conn_row is None and src.get("connection_id") is None:
        pass  # the Test's config step reports aws_connection_unconfigured
    await session.close()
    result, _ = await testsrc.run_test(
        rt, src, conn_row, test_mode=bool(getattr(rt.settings, "netmon_test_mode", False))
    )
    failing = next((s for s in result["steps"] if not s["ok"]), None)
    ident = result.get("hop_identity") or result.get("identity") or {}
    det = {
        k: v
        for k, v in result["detected"].items()
        if k not in ("sample", "newest_object_key_time", "newest_record_end", "estimate")
    }
    det = {**((row or {}).get("detected") or {}), **det, "at": iso(now_utc())}
    last = {
        "ok": bool(result["ok"]),
        "at": iso(now_utc()),
        "by": user.username,
        "error_code": (result.get("error") or {}).get("code"),
        "account": ident.get("account"),
        "arn": ident.get("arn"),
    }
    if result["ok"]:
        # a Test of unsaved values: its (non-secret) last_test / detected are applied when the
        # values are saved with this test_id (create or edit)
        tid, exp = rt.aws.tests.issue(
            KIND,
            user.id,
            _hash(rt, src, conn_row),
            ttl=FLOWLOG_TTL,
            memo={"last_test": last, "detected": det},
        )
        result["test_id"], result["expires_at"] = tid, iso(exp)
    async with rt.sessionmaker() as s2:
        if row is not None:
            await s2.execute(
                text(
                    "UPDATE cloud_traffic_sources SET last_test = CAST(:l AS jsonb), "
                    "detected = CAST(:d AS jsonb) WHERE id = :id"
                ),
                {"l": json.dumps(last), "d": json.dumps(det, default=str), "id": row["id"]},
            )
        await audit.record(
            s2,
            ctx,
            "aws_flowlog_source.test",
            audit.entity(KIND, row["id"] if row else None, src["name"]),
            {
                "ok": [None, bool(result["ok"])],
                "failing_step": [None, failing["step"] if failing else None],
                "error_code": [None, (result.get("error") or {}).get("code")],
                "access": [None, _access_audit(src.get("access") or {})],
            },
        )
        await s2.commit()
    if result.get("error"):
        result["error"] = {
            "code": result["error"]["code"],
            "message": (failing or {}).get("detail") or result["error"]["code"],
        }
    return result


# ---------------------------------------------------------------- discover
@router.post("/api/cloud/traffic/discover")
async def discover(
    body: DiscoverIn, user: Admin, __: SessionUser, rt: RT, session: DB, ctx: Audit
) -> dict:
    from netmon.aws import testconn as awstest
    from netmon.aws import transport as tp
    from netmon.aws.endpoints import REGION_RE
    from netmon.aws.flowlogs.client import AwsCaller
    from netmon.aws.flowlogs.ec2api import Ec2Api, level_of

    if not rt.aws.tests.allow(user.id):
        raise ApiError(429, "rate_limited", "Too many tests; try again in a few minutes")
    if not REGION_RE.match(body.region):
        raise ApiError(
            422,
            "validation_error",
            "invalid AWS region",
            [{"loc": ["body", "region"], "msg": "invalid AWS region"}],
        )
    conn_row = await conns.resolve(session, body.connection_id)
    view = conns.view(conn_row) if conn_row is not None else None
    if view is None or not conns.configured(view):
        raise ApiError(
            409, "aws_connection_unconfigured", "The AWS connection is missing or incomplete"
        )
    access = conns.normalize_access(body.access.model_dump() if body.access else None)
    errs = conns.access_errors(access, view)
    if errs:
        raise ApiError(422, "validation_error", "Invalid access", errs)
    existing = await srcs.list_rows(session)
    cfg = await _cfg(session)
    await session.close()
    chain = await awstest.run_chain(
        view,
        [access],
        secret_key=rt.secret_key,
        test_mode=bool(getattr(rt.settings, "netmon_test_mode", False)),
        consumer="flowlog_test",
    )
    if not chain.ok:
        code = (chain.error or {}).get("code") or "aws_auth_failed"
        raise ApiError(
            502 if code != "validation_error" else 422,
            code,
            "The AWS credentials could not be obtained",
        )
    http = tp.make_client(view, operations=tp.FLOWLOG_OPERATIONS)
    error = None
    found: list[Any] = []
    truncated = False
    try:
        caller = AwsCaller(
            http,
            _cached(awstest.FixedProvider(chain.creds)),
            view,  # type: ignore[arg-type]
            max_page_bytes=fls.num(cfg, "cloud_traffic_max_page_mb") * 1024 * 1024,
            now=rt.clock.now,
        )
        api = Ec2Api(caller, region=body.region, overrides=view.get("endpoint_overrides"))
        flt = (
            {"log-destination-type": {"s3": "s3", "cwl": "cloud-watch-logs"}[body.destination]}
            if body.destination
            else {}
        )
        found, truncated = await api.describe(
            flt, max_pages=fls.num(cfg, "cloud_traffic_max_list_pages")
        )
    except AssistantError as err:
        if err.code in ("aws_auth_failed", "aws_token_expired", "aws_clock_skew", "aws_network"):
            raise ApiError(err.status, err.code, err.message) from None
        error = {"code": err.code, "message": err.message}
    finally:
        with contextlib.suppress(Exception):
            await http.aclose()
    items = [_discovered(f, body, existing, level_of) for f in found]
    async with rt.sessionmaker() as s2:
        await audit.record(
            s2,
            ctx,
            "aws_flowlog_source.discover",
            audit.entity(KIND, None, None),
            {
                "connection_id": [None, body.connection_id],
                "region": [None, body.region],
                "count": [None, len(items)],
            },
        )
        await s2.commit()
    return {"items": items, "truncated": truncated, "error": error}


def _discovered(f: Any, body: DiscoverIn, existing: list[dict[str, Any]], level_of: Any) -> dict:
    dest_type = {"s3": "s3", "cloud-watch-logs": "cwl", "kinesis-data-firehose": "firehose"}.get(
        f.destination_type, "cwl"
    )
    level = level_of(f.resource_id)
    reason = None
    if level in ("tgw", "tgw_attachment"):
        reason = "transit_gateway"
    elif dest_type == "firehose":
        reason = "firehose"
    elif (f.file_format or "").lower() == "parquet":
        reason = "parquet"
    bucket = prefix = None
    destination = f.log_group
    if dest_type == "s3":
        rest = f.destination.removeprefix("arn:aws:s3:::")
        bucket, _, prefix = rest.partition("/")
        prefix = prefix.split("AWSLogs/", 1)[0] if prefix else ""
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        destination = f"{bucket}/{prefix}"
    elif dest_type == "firehose":
        destination = f.destination
    src_id = None
    for r in existing:
        if dest_type == "s3" and r.get("bucket") == bucket and (r.get("prefix") or "") == prefix:
            src_id = r["id"]
        if (
            dest_type == "cwl"
            and r.get("log_group")
            and srcs.log_group_parts(r["log_group"])[2] == f.log_group
        ):
            src_id = r["id"]
    from netmon.aws.flowlogs import fields as flf

    fields = flf.parse_log_format(f.log_format) if f.log_format else []
    prefill = None
    if reason is None:
        prefill = {
            "name": f.flow_log_id,
            "destination": dest_type,
            "region": body.region,
            "connection_id": body.connection_id,
            "access": conns.normalize_access(body.access.model_dump() if body.access else None),
            "enabled": False,
        }
        if dest_type == "s3":
            prefill.update(
                bucket=bucket,
                prefix=prefix or "",
                flow_log_ids=[f.flow_log_id],
                layout="hive" if f.hive else ("plain" if f.hive is False else "auto"),
                hourly=f.hourly,
            )
        else:
            prefill.update(log_group=f.log_group, fields=fields or None)
    return {
        "flow_log_id": f.flow_log_id,
        "resource_id": f.resource_id,
        "level": level if level in ("vpc", "subnet", "eni", "tgw", "tgw_attachment") else "other",
        "destination_type": dest_type,
        "destination": destination,
        "log_format": f.log_format,
        "fields": fields,
        "max_aggregation_s": f.max_aggregation_s,
        "file_format": (f.file_format or "plain-text") if dest_type == "s3" else None,
        "hive": f.hive if dest_type == "s3" else None,
        "hourly": f.hourly if dest_type == "s3" else None,
        "status": f.status,
        "traffic_type": f.traffic_type,
        "supported": reason is None,
        "reason": reason,
        "source_id": src_id,
        "prefill": prefill,
    }


# ---------------------------------------------------------------- policies
async def policies(body: TestIn, _: Admin, __: SessionUser, rt: RT, session: DB) -> dict:
    row = await _row_or_404(session, body.source_id) if body.source_id is not None else None
    fields = body.source.changes() if body.source is not None else {}
    src = srcs.merged(row, fields)
    src["name"] = src.get("name") or "draft"
    errs = [
        e
        for e in srcs.errors(src, minute_retention_h=10_000)
        if e["loc"][-1]
        in (
            "destination",
            "bucket",
            "bucket_owner",
            "prefix",
            "log_group",
            "region",
            "kms_key_arn",
            "role_arn",
            "mode",
        )
    ]
    if errs:
        raise ApiError(422, "validation_error", "Invalid flow-log source", errs)
    conn_row = await _conn(session, src)
    view = conns.view(conn_row) if conn_row is not None else None
    last = (row or {}).get("last_test") or {}
    cert = conns.cert_values(view, rt.secret_key) if view is not None else {}
    return awspol.render_traffic_source(
        src, view, cert, reader_arn=last.get("arn"), reader_account=last.get("account")
    )
