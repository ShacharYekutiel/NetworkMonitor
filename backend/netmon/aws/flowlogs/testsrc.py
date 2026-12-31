"""[1.10.0] part 2: the source Test (architecture § 15.2.12) on top of `aws.testconn.run_chain`.

Steps: `config` → `credentials` / `identity` / `hop` / `hop_identity` (the chain) →
`describe_flow_logs` (optional: a failure is a warning) → `list` (S3) or `filter` (CWL) →
`read` → `parse`. Stops at the first failing required step. Makes no write and never touches the
register or cursors. Hints carry exact values (bucket, prefix, ARNs, region), never a secret."""

from __future__ import annotations

import contextlib
import time
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

from netmon.aws import connections as conns
from netmon.aws import testconn as awstest
from netmon.aws import transport as tp
from netmon.aws.errors import AssistantError, network_hints
from netmon.aws.flowlogs import fields as flf
from netmon.aws.flowlogs import layout as lay
from netmon.aws.flowlogs import rawstore
from netmon.aws.flowlogs import sources as srcs
from netmon.aws.flowlogs.client import AwsCaller
from netmon.aws.flowlogs.ec2api import Ec2Api, level_of
from netmon.aws.flowlogs.logsapi import LogsApi
from netmon.aws.flowlogs.parse import NODATA, PARSE_ERRORS, SKIPDATA, Parser, parse_header
from netmon.aws.flowlogs.s3api import S3Api
from netmon.aws.sts import role_arn_of_session
from netmon.cloud import texts
from netmon.services.serialize import iso


def _cached(provider: object) -> object:
    """A provider with `get()` (the caching wrapper) over the Test's fixed credentials."""
    from netmon.aws.credentials import CachingProvider

    return CachingProvider(provider)  # type: ignore[arg-type]


READ_RANGE = 1024 * 1024 - 1
SAMPLE_LINES = 5000

HINTS: dict[str, str] = {
    "describe_flow_logs_optional": (
        "Optional: without ec2:DescribeFlowLogs the format comes from the file header / your "
        "field list and the VPC from the records."
    ),
    "s3_list_permission": (
        "Allow s3:ListBucket on arn:aws:s3:::{bucket} with the condition s3:prefix = {prefix} "
        "for {role_arn}."
    ),
    "s3_bucket_policy": (
        "The bucket is in another account ({bucket_owner}): its bucket policy must allow "
        "s3:ListBucket and s3:GetObject for {role_arn}."
    ),
    "s3_expected_owner": (
        "The bucket {bucket} is not owned by {bucket_owner}: check the bucket owner account id."
    ),
    "s3_bucket_region": "The bucket {bucket} is in {bucket_region}, not {region}.",
    "s3_bucket_name": "The bucket {bucket} does not exist: check its name.",
    "s3_no_objects": (
        "Nothing under {prefix}: the prefix must be the part before AWSLogs/, and delivery "
        "starts minutes after the flow log is created."
    ),
    "s3_prefix_has_awslogs": "Remove AWSLogs/ from the prefix {prefix}.",
    "s3_get_permission": "Allow s3:GetObject on arn:aws:s3:::{bucket}/{prefix} for {role_arn}.",
    "s3_kms_decrypt": (
        "The objects use SSE-KMS: allow kms:Decrypt on the bucket key for {role_arn}, and the "
        "key policy must allow that role."
    ),
    "s3_not_gzip": "The object {key} is not a gzip text flow-log file.",
    "logs_permission": "Allow logs:FilterLogEvents on {log_group_arn} for {role_arn}.",
    "logs_group_name": (
        "The log group {log_group} was not found in {region} (account {account}): check the "
        "name, the region and the account."
    ),
    "logs_cross_account": (
        "A log group of another account is read through a role in that account (access "
        "assume_role)."
    ),
    "logs_empty_window": (
        "No events in the last hour in {log_group}: is the flow log active, is the stream "
        "prefix right?"
    ),
    "format_mismatch": "The file header differs from the flow log's format; the header is used.",
    "format_unusable": "The format lacks required fields: {missing}.",
    "format_fields": (
        "The events have {got} fields but the field list has {want}: enter the flow log's format."
    ),
    "format_vpc_id": (
        "The records carry no vpc-id and no flow log is on a VPC: records of subnet / ENI flow "
        'logs go to "VPC unknown" unless the inventory knows the ENI. Add vpc-id subnet-id to '
        "the custom format."
    ),
    "parquet_unsupported": "Parquet flow-log files are not supported; use the text format.",
    "clock_skew": (
        "The server clock differs from AWS time by {skew_s} s; reading CloudWatch Logs needs "
        "less than {limit_s} s (cwl_safety_s / 2). Synchronise the clock (NTP)."
    ),
    "data_old": "The newest record ({newest}) is older than the lookback ({lookback_h} h).",
}


# Test warnings this module adds to the chain's (`TestResult.warnings`; each has an en / he text
# in the UI, `awsFlow.warning.<code>`)
WARNINGS = ("describe_denied", "describe_error", "format_mismatch", "format_vpc_id", "data_old")


class _Fmt(dict):  # type: ignore[type-arg]
    def __missing__(self, key: str) -> str:
        return "?"


def hint(code: str, **values: Any) -> dict[str, Any]:
    vals = {k: str(v) for k, v in values.items() if v not in (None, "")}
    text = HINTS[code].format_map(_Fmt(vals))
    used = {k: v for k, v in vals.items() if "{" + k + "}" in HINTS[code]}
    return {"code": code, "text": text, "values": used}


class Run:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.error: dict[str, Any] | None = None
        self.detected: dict[str, Any] = {}
        self.parsed = False  # [1.10.0 search] the parse step passed
        self.sample_lines = 0  # data lines of the sample (records, NODATA / SKIPDATA, errors)
        self.ipv6_share = 0.0

    def ok(
        self, name: str, hop: int | None, detail: str | dict[str, str], t0: float, **kw: Any
    ) -> dict[str, Any]:
        """[1.11 F] `detail` may be a `netmon.cloud.texts` DETAILS line (`{en, he}`): the step
        then carries `detail_l10n` (its `detail` stays the English)."""
        if isinstance(detail, dict):
            st = awstest.step(name, hop, True, detail["en"], t0, None, kw.get("hints"), l10n=detail)
        else:
            st = awstest.step(name, hop, True, detail, t0, None, kw.get("hints"))
        self.steps.append(st)
        return st

    def fail(
        self,
        name: str,
        hop: int | None,
        code: str,
        detail: str,
        t0: float,
        hints: list[dict[str, Any]] | None = None,
    ) -> None:
        self.steps.append(awstest.step(name, hop, False, detail, t0, code, hints))
        self.error = {"code": code, "message": detail}


def _failed(op: str, err: AssistantError, refused: str) -> str:
    """The detail of a failed AWS call: a transport failure (`aws_network`) keeps its cause (TLS
    not trusted, proxy refused, DNS, timeout — host names only, never a URL or a secret); an AWS
    answer reads "<op> was refused"."""
    if err.code == "aws_network":
        return f"{op}: {err.message}"
    return refused


def _net_hints(err: AssistantError, service: str, region: str) -> list[dict[str, Any]]:
    """The connection Test's network hints (`errors.network_hints`) for a flow-log service."""
    return network_hints(err, {"service": service, "region": region})


def _hop(access: dict[str, Any]) -> int:
    return 1 if access.get("mode") != "direct" else 0


async def run_test(
    rt: Any, src: dict[str, Any], conn_row: dict[str, Any] | None, *, test_mode: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(result, view) — `result` is the api.md `FlowLogTestResult` without the test id."""
    run = Run()
    t0 = time.monotonic()
    cfg = rt.flowlogs.cfg if getattr(rt, "flowlogs", None) is not None else {}
    errs = srcs.errors(src, minute_retention_h=int(cfg.get("flow_minute_retention_hours", 48)))
    view = conns.view(conn_row) if conn_row is not None else None
    if errs:
        detail = "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in errs)
        run.fail("config", None, "validation_error", detail, t0)
        return _result(run, None, None), view or {}
    if view is None or not conns.configured(view):
        run.fail(
            "config",
            None,
            "aws_connection_unconfigured",
            "The AWS connection is missing or incomplete",
            t0,
        )
        return _result(run, None, None), view or {}
    access = conns.normalize_access(src.get("access"))
    run.ok(
        "config",
        None,
        texts.detail("fl_config", destination=src["destination"], region=src["region"]),
        t0,
    )
    chain = await awstest.run_chain(
        view, [access], secret_key=rt.secret_key, test_mode=test_mode, consumer="flowlog_test"
    )
    run.steps += [s for s in chain.steps if s["step"] != "config"]
    run.warnings += chain.warnings
    if not chain.ok:
        run.error = chain.error
        return _result(run, chain.identity, chain.hop_identity), view
    ident = chain.hop_identity or chain.identity or {}
    reader = role_arn_of_session(ident.get("arn")) or access.get("role_arn")
    hop = _hop(access)
    http = tp.make_client(view, operations=tp.FLOWLOG_OPERATIONS)
    from netmon.aws.flowlogs import settings as fls

    caller = AwsCaller(
        http,
        _cached(awstest.FixedProvider(chain.creds)),
        view,  # type: ignore[arg-type]
        max_page_bytes=fls.num(cfg, "cloud_traffic_max_page_mb") * 1024 * 1024,
        now=rt.clock.now,
    )
    ctx = {"role_arn": reader, "account": ident.get("account"), "region": src["region"]}
    try:
        await _describe(run, src, caller, view, hop)
        if src["destination"] == "s3":
            await _s3(rt, run, src, caller, view, hop, ctx)
        else:
            await _cwl(rt, run, src, caller, view, hop, ctx)
    finally:
        with contextlib.suppress(Exception):
            await http.aclose()
    return _result(run, chain.identity, chain.hop_identity), view


def _result(run: Run, identity: Any, hop_identity: Any) -> dict[str, Any]:
    det = {
        "newest_object_key_time": None,
        "newest_record_end": None,
        "sample": None,
        "estimate": None,  # [1.10.0 search] FlowLogVolumeEstimate once `parse` passed
        **run.detected,
    }
    return {
        "ok": run.error is None,
        "test_id": None,
        "expires_at": None,
        "steps": run.steps,
        "warnings": list(dict.fromkeys(run.warnings)),
        "error": run.error,
        "identity": identity,
        "hop_identity": hop_identity,
        "detected": det,
    }


async def _describe(
    run: Run, src: dict[str, Any], caller: AwsCaller, view: dict[str, Any], hop: int
) -> None:
    t0 = time.monotonic()
    api = Ec2Api(caller, region=src["region"], overrides=view.get("endpoint_overrides"))
    flt = (
        {"log-destination-type": "s3"}
        if src["destination"] == "s3"
        else {"log-group-name": srcs.log_group_parts(src["log_group"])[2]}
    )
    try:
        fl, _ = await api.describe(flt, max_pages=5)
    except AssistantError as err:
        if err.code == "aws_ec2_access_denied":
            run.detected["describe"] = "denied"
            run.warnings.append("describe_denied")
            run.ok(
                "describe_flow_logs",
                hop,
                texts.detail("fl_describe_refused"),
                t0,
                hints=[hint("describe_flow_logs_optional")],
            )
        else:
            run.detected["describe"] = "error"
            run.warnings.append("describe_error")
            run.ok(
                "describe_flow_logs",
                hop,
                texts.detail("fl_describe_failed", error=err.message or err.code),
                t0,
                hints=_net_hints(err, "ec2", src["region"]),
            )
        return
    if src["destination"] == "s3":
        fl = [f for f in fl if f.destination.startswith(f"arn:aws:s3:::{src['bucket']}")]
    run.detected["describe"] = "ok"
    run.detected["flow_logs"] = [
        {
            "id": f.flow_log_id,
            "resource_id": f.resource_id,
            "level": level_of(f.resource_id),
            "log_format": f.log_format,
            "destination": f.destination or f.log_group,
        }
        for f in fl[:100]
    ]
    formats = {f.log_format for f in fl if f.log_format}
    if src["destination"] == "cwl" and len(formats) == 1:
        run.detected["describe_fields"] = flf.parse_log_format(next(iter(formats)))
    run.ok("describe_flow_logs", hop, texts.detail("fl_describe", n=len(fl)), t0)


def _s3_hints(
    err: AssistantError, src: dict[str, Any], ctx: dict[str, Any], *, get: bool
) -> list[dict[str, Any]]:
    p = f"{src.get('prefix') or ''}AWSLogs/*"
    v = {
        "bucket": src["bucket"],
        "prefix": p,
        "role_arn": ctx.get("role_arn"),
        "bucket_owner": src.get("bucket_owner"),
        "region": src["region"],
    }
    if err.code == "aws_s3_access_denied":
        out = [hint("s3_get_permission" if get else "s3_list_permission", **v)]
        if ctx.get("account") and ctx["account"] != src.get("bucket_owner"):
            out.append(hint("s3_bucket_policy", **v))
        out.append(hint("s3_expected_owner", **v))
        return out
    if err.code == "aws_s3_owner_mismatch":
        return [hint("s3_expected_owner", **v)]
    if err.code == "aws_s3_wrong_region":
        region = (err.details[0] if err.details else {}).get("bucket_region")
        return [hint("s3_bucket_region", bucket_region=region, **v)]
    if err.code == "aws_s3_no_such_bucket":
        return [hint("s3_bucket_name", **v)]
    if err.code == "aws_kms_denied":
        return [hint("s3_kms_decrypt", **v)]
    if err.code == "aws_network":
        return _net_hints(err, "s3", src["region"])
    return []


async def _s3(
    rt: Any,
    run: Run,
    src: dict[str, Any],
    caller: AwsCaller,
    view: dict[str, Any],
    hop: int,
    ctx: dict[str, Any],
) -> None:
    now = rt.clock.now()
    t0 = time.monotonic()
    prefix = src.get("prefix") or ""
    api = S3Api(
        caller,
        bucket=src["bucket"],
        region=src["region"],
        owner=src["bucket_owner"],
        overrides=view.get("endpoint_overrides"),
    )
    base = prefix + lay.AWSLOGS
    try:
        page = await api.list_page(base, delimiter="/")
        layout, accounts = lay.accounts_from_prefixes(prefix, page.prefixes)
        if src["layout"] != "auto":
            layout = src["layout"]
        if src.get("log_accounts"):
            accounts = [a for a in src["log_accounts"]]
        if not layout or not accounts:
            run.fail(
                "list",
                hop,
                "flowlog_no_data",
                f"ListObjectsV2 {src['bucket']}/{base}: no flow-log accounts",
                t0,
                [hint("s3_no_objects", prefix=base)],
            )
            return
        hive = layout == "hive"
        pairs = []
        for a in accounts[:5]:
            acc_base = lay.account_prefix(prefix, a, hive)
            regs = src.get("log_regions") or lay.regions_from_prefixes(
                acc_base, (await api.list_page(acc_base, delimiter="/")).prefixes, hive
            )
            pairs += [(a, r) for r in regs]
        newest = None
        newest_page: tuple[str, list[Any]] = ("", [])
        hourly = src.get("hourly")
        for a, r in pairs[:5]:
            for t in reversed(lay.partition_times(now, int(src["lookback_h"]) + 24, False)):
                day = lay.partition_prefix(prefix, a, r, t, hive=hive, hourly=False)
                pg = await api.list_page(day)
                infos = [(o, lay.parse_key(o.key, prefix)) for o in pg.objects]
                infos = [(o, i) for o, i in infos if i is not None]
                if infos:
                    o, i = max(infos, key=lambda x: (x[1].key_time, x[0].key))
                    if newest is None or i.key_time > newest[1].key_time:
                        newest = (o, i)
                        newest_page = (day, [x[1] for x in infos])
                    hourly = i.hourly if hourly is None else hourly
                    break
    except AssistantError as err:
        run.fail(
            "list",
            hop,
            err.code,
            _failed(
                f"ListObjectsV2 {src['bucket']}/{base}",
                err,
                f"ListObjectsV2 {src['bucket']}/{base} was refused",
            ),
            t0,
            _s3_hints(err, src, ctx, get=False),
        )
        return
    run.detected.update(
        layout=layout, accounts=accounts, regions=sorted({r for _, r in pairs}), hourly=hourly
    )
    if newest is None:
        run.fail(
            "list",
            hop,
            "flowlog_no_data",
            f"no flow-log object under {base}",
            t0,
            [hint("s3_no_objects", prefix=base)],
        )
        return
    obj, info = newest
    run.detected["newest_object_key_time"] = iso(info.key_time)
    run.ok("list", hop, texts.detail("fl_list", layout=layout, n=len(accounts), newest=obj.key), t0)
    t0 = time.monotonic()
    if info.parquet:
        run.fail(
            "read",
            hop,
            "flowlog_format_unusable",
            f"{obj.key} is a Parquet file",
            t0,
            [hint("parquet_unsupported")],
        )
        return
    try:
        resp = await api.get_object(obj.key, range_end=READ_RANGE)
        try:
            raw = b""
            async for chunk in resp.aiter_raw():
                raw += chunk
                if len(raw) > READ_RANGE + 1:
                    break
        finally:
            await resp.aclose()
    except AssistantError as err:
        run.fail(
            "read",
            hop,
            err.code,
            _failed(f"GetObject {obj.key}", err, f"GetObject {obj.key} was refused"),
            t0,
            _s3_hints(err, src, ctx, get=True),
        )
        return
    try:
        text = zlib.decompressobj(47).decompress(raw, 64 * 1024 * 1024)
    except zlib.error:
        run.fail(
            "read",
            hop,
            "flowlog_format_unusable",
            f"{obj.key} is not gzip",
            t0,
            [hint("s3_not_gzip", key=obj.key)],
        )
        return
    run.ok("read", hop, texts.detail("fl_read_bytes", n=len(raw)), t0)
    lines = text.decode("utf-8", "replace").split("\n")
    if len(raw) > READ_RANGE:
        lines = lines[:-1]  # the last line may be cut by the range
    header = parse_header(lines[0]) if lines else []
    run.detected.update(fields=header, field_source="header")
    _parse_step(run, src, header, lines[1:], hop, now, "header", obj_flow_log=info.flow_log_id)
    if run.parsed:  # [1.10.0 search] the volume estimate from what was read
        part, page_infos = newest_page
        per_hour = sum(
            1
            for i in page_infos
            if info.key_time - timedelta(hours=1) < i.key_time <= info.key_time
        )
        per_object = rawstore.s3_records_per_object(
            run.sample_lines, int(obj.size), min(len(raw), int(obj.size))
        )
        run.detected["estimate"] = rawstore.estimate(
            records_per_day=per_object * max(1, per_hour) * 24,
            basis="s3_sample",
            fields=header,
            cfg=_cfg(rt),
            mode=getattr(rt, "flow_records_mode", None),
            partial=len(pairs) > 1,
            measured={
                "partition": part,
                "objects_per_hour": max(1, per_hour),
                "records_per_object": per_object,
            },
            ipv6_share=run.ipv6_share,
        )


async def _cwl(
    rt: Any,
    run: Run,
    src: dict[str, Any],
    caller: AwsCaller,
    view: dict[str, Any],
    hop: int,
    ctx: dict[str, Any],
) -> None:
    now = rt.clock.now()
    t0 = time.monotonic()
    g_region, g_acct, g_name = srcs.log_group_parts(src["log_group"])
    acct = g_acct or ctx.get("account")
    from netmon.aws.policies import log_group_arn

    v = {
        "log_group": src["log_group"],
        "region": src["region"],
        "account": acct,
        "role_arn": ctx.get("role_arn"),
        "log_group_arn": log_group_arn(src["region"], acct or "<account>", src["log_group"]),
    }
    api = LogsApi(
        caller,
        region=src["region"],
        log_group=src["log_group"],
        stream_prefix=src.get("stream_prefix"),
        overrides=view.get("endpoint_overrides"),
    )
    end = int(now.timestamp() * 1000)
    try:
        events, _ = await api.page(end - 3_600_000, end, limit=50)
    except AssistantError as err:
        hints = []
        if err.code == "aws_logs_access_denied":
            hints = [hint("logs_permission", **v)]
            if g_acct and ctx.get("account") and g_acct != ctx["account"]:
                hints.append(hint("logs_cross_account"))
        elif err.code == "aws_logs_not_found":
            hints = [hint("logs_group_name", **v)]
        elif err.code == "aws_network":
            hints = _net_hints(err, "logs", src["region"])
        detail = _failed(f"FilterLogEvents {g_name}", err, f"FilterLogEvents {g_name} was refused")
        run.fail("filter", hop, err.code, detail, t0, hints)
        return
    from netmon.aws.flowlogs.logsapi import skew_s

    skew = skew_s(rt.clock.now(), api.last_date)
    limit = int(src["cwl_safety_s"]) / 2
    if skew is not None and skew > limit:
        run.fail(
            "filter",
            hop,
            "aws_clock_skew",
            f"the server clock differs from AWS time by {round(skew)} s",
            t0,
            [hint("clock_skew", skew_s=round(skew), limit_s=limit)],
        )
        return
    if not events:
        run.fail(
            "filter",
            hop,
            "flowlog_no_data",
            f"no events in {g_name} in the last hour",
            t0,
            [hint("logs_empty_window", **v)],
        )
        return
    run.ok("filter", hop, texts.detail("fl_filter", n=len(events)), t0)
    run.ok("read", hop, texts.detail("fl_read_events", n=len(events)), time.monotonic())
    from netmon.aws.flowlogs.cwlreader import field_list

    fields, how = field_list(src, run.detected)
    run.detected.update(fields=fields, field_source=how)
    _parse_step(run, src, fields, [e.message for e in events], hop, now, how)
    if run.parsed:  # [1.10.0 search] one bounded FilterLogEvents window for the estimate
        run.detected["estimate"] = await _cwl_estimate(rt, api, now, fields, run.ipv6_share)


def _cfg(rt: Any) -> dict[str, Any]:
    return rt.flowlogs.cfg if getattr(rt, "flowlogs", None) is not None else {}


async def _cwl_estimate(
    rt: Any, api: LogsApi, now: datetime, fields: list[str], ipv6_share: float
) -> dict[str, Any] | None:
    """Events of `[now − 15 min, now − 10 min)` (delivery lag) × 288, paged up to
    `cloud_traffic_test_estimate_pages`; the cap reached → a lower bound ("at least")."""
    from netmon.aws.flowlogs import settings as fls

    cfg = _cfg(rt)
    end = int(now.timestamp() * 1000) - 600_000
    start = end - 300_000
    max_pages = fls.num(cfg, "cloud_traffic_test_estimate_pages")
    events = 0
    token = None
    pages = 0
    try:
        while True:
            evs, token = await api.page(start, end - 1, token)
            pages += 1
            events += sum(1 for e in evs if start <= e.timestamp < end)
            if not token or pages >= max_pages:
                break
    except AssistantError:
        return None
    return rawstore.estimate(
        records_per_day=events * 288,
        basis="cwl_window",
        fields=fields,
        cfg=cfg,
        mode=getattr(rt, "flow_records_mode", None),
        lower_bound=bool(token),
        measured={"window_s": 300, "events": events},
        ipv6_share=ipv6_share,
    )


def _parse_step(
    run: Run,
    src: dict[str, Any],
    fields: list[str],
    lines: list[str],
    hop: int,
    now: datetime,
    how: str,
    obj_flow_log: str | None = None,
) -> None:
    t0 = time.monotonic()
    missing = flf.required_missing(fields)
    if missing:
        run.fail(
            "parse",
            hop,
            "flowlog_format_unusable",
            "required fields are missing",
            t0,
            [hint("format_unusable", missing=", ".join(missing))],
        )
        return
    parser = Parser(fields)
    sample = {
        "lines": 0,
        "records": 0,
        "parse_errors": 0,
        "nodata": 0,
        "skipdata": 0,
        "accept": 0,
        "reject": 0,
        "enis": set(),
        "vpcs": set(),
        "subnets": set(),
    }
    newest = None
    counts: dict[int, int] = {}
    n6 = 0
    # every data line of the read counts for the volume estimate (the sample stops at 5000)
    run.sample_lines = sum(1 for ln in lines[SAMPLE_LINES:] if ln.strip())
    for ln in lines[:SAMPLE_LINES]:
        if not ln.strip():
            continue
        sample["lines"] += 1
        run.sample_lines += 1
        counts[len(ln.split())] = counts.get(len(ln.split()), 0) + 1
        r = parser.parse(ln)
        if r == PARSE_ERRORS:
            sample["parse_errors"] += 1
        elif r == NODATA:
            sample["nodata"] += 1
        elif r == SKIPDATA:
            sample["skipdata"] += 1
        elif not isinstance(r, str):
            sample["records"] += 1
            n6 += ":" in r.src
            sample["reject" if r.action == "reject" else "accept"] += 1
            for k, val in (("enis", r.eni), ("vpcs", r.vpc), ("subnets", r.subnet)):
                if val:
                    sample[k].add(val)
            newest = r.end if newest is None or r.end > newest else newest
    for k in ("enis", "vpcs", "subnets"):
        sample[k] = sorted(sample[k])[:50]
    run.ipv6_share = n6 / sample["records"] if sample["records"] else 0.0
    run.detected["sample"] = sample
    if newest is not None:
        run.detected["newest_record_end"] = iso(datetime.fromtimestamp(newest, UTC))
    hints: list[dict[str, Any]] = []
    if sample["lines"] and not sample["records"] and sample["parse_errors"]:
        got = max(counts, key=lambda k: counts[k]) if counts else 0
        run.fail(
            "parse",
            hop,
            "flowlog_format_unusable",
            "no line matches the field list",
            t0,
            [hint("format_fields", got=got, want=len(fields))],
        )
        return
    for f in run.detected.get("flow_logs") or []:
        if obj_flow_log and f.get("id") == obj_flow_log and f.get("log_format"):
            if flf.parse_log_format(f["log_format"]) != fields:
                hints.append(hint("format_mismatch"))
                run.warnings.append("format_mismatch")
    vpc_level = any(f.get("level") == "vpc" for f in run.detected.get("flow_logs") or [])
    if "vpc-id" not in fields and not vpc_level:
        hints.append(hint("format_vpc_id"))
        run.warnings.append("format_vpc_id")
    if newest is not None and now - datetime.fromtimestamp(newest, UTC) > timedelta(
        hours=int(src["lookback_h"])
    ):
        hints.append(
            hint(
                "data_old",
                newest=iso(datetime.fromtimestamp(newest, UTC)),
                lookback_h=src["lookback_h"],
            )
        )
        run.warnings.append("data_old")
    run.ok(
        "parse",
        hop,
        texts.detail("fl_parse", n=sample["records"], errors=sample["parse_errors"], how=how),
        t0,
        hints=hints,
    )
    run.parsed = True
