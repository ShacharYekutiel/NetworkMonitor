"""[ש6 flows] The assistant's read-only tools over the flow search (netmon.assistant
.tools_flowsearch): `flow_search`, `flow_requests_replies`, `flow_filter_check`.

- gates: offered only while the assistant and a scope are ON (`cloud_traffic`; `flows` +
  `flows_device_search_enabled`), the rr tool the AWS scope only; with the features OFF the offered
  tools are exactly the earlier ones; the device switch is read again at call time;
- the cloud 3343 walkthrough through the rr tool (the fixtures of test_flowlogs_rr): "received 900,
  answered 560 (62%)" (the text names the ANSWERED packets, the numerator of the percentage),
  the NODATA / SKIPDATA minutes as missing windows, SYN without SYN-ACK; both servers of a
  3343 <-> 3343 heartbeat in the log: the tool's numbers are the page's;
- the search in both scopes (records / conversations / summaries basis), the row cap, the guard
  (statement timeout, no free slot), the filter check (error position, ambiguous names with their
  candidates), on-prem rr said plainly;
- no bucket, prefix, log group, ARN, key or connection field in any output; untrusted names."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.assistant import flowlimits, tools, tools_flowsearch
from netmon.assistant.tools import iso
from netmon.aws.flowlogs import rr, search
from netmon.aws.flowlogs import settings as fls
from netmon.runtime import Runtime
from netmon.services import settings as settings_svc
from tests.conftest import requires_db
from tests.flowlogs_helpers import AKID, BUCKET, FL, LOG_GROUP, SECRET, execute, feats, poll
from tests.test_3b_tools import ALL_ON, call
from tests.test_flowlogs_rr import INST, _caught_up, _iso, _rr, _scenario, _source, put_both_sides

MINE = {"flow_search", "flow_requests_replies", "flow_filter_check"}
DEV = "flows_device_search_enabled"
# never in an answer: the source's storage location, its connection, keys, ARNs (values) ...
FORBIDDEN = (BUCKET, "central/", LOG_GROUP, FL, AKID, SECRET, "arn:aws", "s3://")
# ... and no field of that kind (keys)
FORBIDDEN_KEYS = ("bucket", "bucket_owner", "prefix", "log_group", "connection_id", "connection",
                  "access", "access_key_id", "secret_access_key", "role_arn", "external_id",
                  "destination", "layout", "flow_log_ids")  # fmt: skip


def _keys(v: Any) -> set[str]:
    if isinstance(v, dict):
        return set(v) | {k for x in v.values() for k in _keys(x)}
    if isinstance(v, list):
        return {k for x in v for k in _keys(x)}
    return set()


def g(device: bool = False, **features: bool) -> tools.GateInfo:
    return tools.GateInfo(
        features=features,
        assistant={"send_config_excerpts": True},
        settings={"config_backup_mask_secrets": True, DEV: device},
        purpose="ask",
    )


CLOUD = {**ALL_ON, "cloud_traffic": True}


def _offered(gi: tools.GateInfo) -> set[str]:
    return {t.name for t in tools.available(gi)} & MINE


def _clean(res: tools.ToolRun) -> None:
    blob = json.dumps(res.envelope, ensure_ascii=False)
    for word in FORBIDDEN:
        assert word not in blob, (word, blob[:800])
    assert not _keys(res.envelope) & set(FORBIDDEN_KEYS), _keys(res.envelope)


# ================================================================ gates (pure)
def test_gates_and_the_unchanged_tool_list() -> None:
    assert _offered(g(**ALL_ON)) == set()  # flows ON, the device search OFF, no AWS flow logs
    assert _offered(g(**CLOUD)) == MINE
    assert _offered(g(device=True, **ALL_ON)) == {"flow_search", "flow_filter_check"}
    assert _offered(g(device=True, **{**CLOUD, "assistant": False})) == set()
    assert _offered(g(device=True, **{**ALL_ON, "flows": False})) == set()  # the setting alone
    reasons = {s["name"]: s["reason"] for s in tools.status(g(**ALL_ON))}
    assert reasons["flow_search"] == f"setting_off:{DEV}"
    assert reasons["flow_requests_replies"] == "feature_off:cloud_traffic"
    reasons = {s["name"]: s["reason"] for s in tools.status(g(**{**ALL_ON, "flows": False}))}
    assert reasons["flow_filter_check"] == "feature_off:cloud_traffic"
    # with the features OFF the offered tools (and their order) are exactly the earlier ones
    for feats_ in ({}, ALL_ON, {**ALL_ON, "cloud_inventory": True}):
        offered = [t.name for t in tools.available(g(**feats_))]
        assert not set(offered) & MINE
        assert offered == [n for n in tools.ORDER if n in offered]
    # appended at the end of the allow-list: the earlier tools keep their order
    assert list(tools.ORDER[-3:]) == ["flow_search", "flow_requests_replies", "flow_filter_check"]
    for name in MINE:
        t = tools.REGISTRY[name]
        assert {"name", "label", "detail"} <= set(t.untrusted)
        blob = json.dumps(t.schema())
        assert t.schema()["additionalProperties"] is False and "$ref" not in blob
    # [1.10.0] the row cap is the setting assistant_flow_rows_max (default flow_top's 25); the
    # argument's own bound is the setting's code maximum (a larger limit is cut at the call)
    assert flowlimits.DEFAULTS["assistant_flow_rows_max"] == 25
    tools_flowsearch.FlowSearchArgs.model_validate({"scope": "cloud", "limit": 26})
    with pytest.raises(ValueError):
        tools_flowsearch.FlowSearchArgs.model_validate({"scope": "cloud", "limit": 1001})


def _scopes(gi: tools.GateInfo) -> dict[str, list[str]]:
    return {
        t.name: t.spec(gi)["toolSpec"]["inputSchema"]["json"]["properties"]["scope"]["enum"]
        for t in tools.available(gi)
        if t.name in MINE
    }


def test_only_the_scopes_that_are_on_are_offered() -> None:
    """[1.10.0 real-AWS fix] With the on-prem search OFF the model was offered `scope = device`
    and its step failed with feature_disabled; now a scope that is OFF is not offered."""
    assert _scopes(g(**CLOUD)) == {n: ["cloud"] for n in MINE}
    assert _scopes(g(device=True, **ALL_ON)) == {
        "flow_search": ["device"],
        "flow_filter_check": ["device"],
    }
    both = g(device=True, **CLOUD)
    assert _scopes(both) == {n: ["cloud", "device"] for n in MINE}
    for name in MINE:  # both ON: the schema as before (byte for byte)
        t = tools.REGISTRY[name]
        assert t.spec(both)["toolSpec"]["inputSchema"]["json"] == t.schema()
    # every other tool's schema is unchanged by the gate
    for t in tools.available(both):
        if t.name not in MINE and not t.feature_args:
            assert t.schema(both) == t.schema()


def test_pointer() -> None:
    want = "port = 3343 AND\n" + " " * 15 + "^"
    assert tools_flowsearch._pointer("port = 3343 AND", 15, 15) == want
    assert tools_flowsearch._pointer("prt = 1", 0, 3) == "prt = 1\n^^^"


@requires_db
async def test_search_tools_say_how_far_back_the_records_go(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """[1.10.0 real-AWS fix] A range that starts before the record retention (or before the
    first stored records): the answer carries a note telling the model to say how far back the
    records go; a range inside them carries none."""
    t0 = put_both_sides(rt, fl_env["mock"])
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    now = rt.clock.now()
    until = now.isoformat()
    async with rt.sessionmaker() as session:
        ret = fls.num(await fls.load(session), "cloud_traffic_raw_retention_hours")
    wide = (now - timedelta(hours=ret + 2)).isoformat()
    s_args = {"scope": "cloud", "filter": "port = 3343", "view": "talkers", "since": wide,
              "until": until}  # fmt: skip
    res = await call(rt, "flow_search", s_args, g=g(**CLOUD))
    assert res.ok, res.envelope
    cov = res.envelope["data"]["coverage"]
    assert cov["clipped"] is True and cov["retention_h"] == ret
    note = res.envelope["note"]
    assert f"reach back only to {cov['records_since']}" in note and f"{ret} h" in note
    assert "Say in the answer how far back the records go." in note
    rr_args = {"filter": "port = 3343", "since": wide, "until": until}
    res = await call(rt, "flow_requests_replies", rr_args, g=g(**CLOUD))
    assert res.ok, res.envelope
    assert res.envelope["data"]["coverage"]["clipped"] is True
    assert "how far back the records go" in res.envelope["note"]
    # a range inside the stored records: no such note
    inside = {**s_args, "since": t0.isoformat(), "until": (t0 + timedelta(minutes=5)).isoformat()}
    await execute(  # the source stored its first records before t0
        rt,
        "UPDATE cloud_traffic_sources SET stats = jsonb_set(stats, '{raw,first_stored_at}', "
        "CAST(:t AS jsonb)) WHERE id = :i",
        t=json.dumps(_iso(t0 - timedelta(hours=1))),
        i=sid,
    )
    res = await call(rt, "flow_search", inside, g=g(**CLOUD))
    assert res.envelope["data"]["coverage"]["clipped"] is False
    assert res.envelope["note"] is None
    # a range before the first stored records: "may be missing"
    early = {**inside, "since": (t0 - timedelta(hours=2)).isoformat()}
    res = await call(rt, "flow_search", early, g=g(**CLOUD))
    assert "earlier traffic may be missing" in res.envelope["note"]
    # [1.10 NET-250] the note names the start of the earliest STORED record, not when the
    # first batch was stored (owner's AWS retest: "from 01:27" while the records start 01:07)
    await execute(  # a new source: its first batch stored 20 minutes after its first record
        rt,
        "UPDATE cloud_traffic_sources SET stats = jsonb_set(stats, '{raw,first_stored_at}', "
        "CAST(:t AS jsonb)) WHERE id = :i",
        t=json.dumps(_iso(t0 + timedelta(minutes=20))),
        i=sid,
    )
    async with rt.sessionmaker() as session:
        first = (
            await session.execute(text("SELECT min(start_ts) FROM cloud_traffic_records"))
        ).scalar_one()
    assert first == t0
    res = await call(rt, "flow_search", early, g=g(**CLOUD))
    assert res.ok, res.envelope
    src = res.envelope["data"]["sources"][0]["records_from"]
    assert src == _iso(t0 + timedelta(minutes=20))  # the API's own field is unchanged
    note = res.envelope["note"]
    assert f"stored only since {iso(t0)};" in note, note
    assert src not in note
    rr_early = {"filter": "port = 3343", "since": early["since"], "until": early["until"]}
    res = await call(rt, "flow_requests_replies", rr_early, g=g(**CLOUD))
    assert f"stored only since {iso(t0)};" in res.envelope["note"]
    # a range that starts at the first record: covered, no note (records_from is later)
    res = await call(rt, "flow_search", inside, g=g(**CLOUD))
    assert res.envelope["note"] is None
    # the description tells the model to say it
    desc = tools.REGISTRY["flow_search"].description
    assert "say in the answer how far back the records go" in desc
    assert "how far back" in tools.REGISTRY["flow_requests_replies"].description


# ================================================================ cloud: the 3343 walkthrough
@requires_db
async def test_rr_tool_both_sides_logged_equals_the_page(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """[1.10.0 real-AWS fix] Both cluster servers in the log, 3343 <-> 3343: the tool's numbers
    are the page's, each packet counted once, the text names the answered packets."""
    t0 = put_both_sides(rt, fl_env["mock"], a_to_b=20, b_to_a=40)
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    until = t0 + timedelta(minutes=5)
    args = {"filter": "port = 3343", "since": t0.isoformat(), "until": until.isoformat()}
    res = await call(rt, "flow_requests_replies", args, g=g(**CLOUD))
    assert res.ok, res.envelope
    d = res.envelope["data"]
    page = (await _rr(admin, "port = 3343", t0, until)).json()
    req = sum(p["req_packets"] for p in page["points"])
    rep = sum(p["rep_packets"] for p in page["points"])
    ans = sum(p["answered_packets"] for p in page["points"])
    assert d["totals"] == {"received": req, "replied": rep, "answered": ans, "pct": 50}
    assert (req, rep, ans) == (200, 100, 100)
    (red,) = d["red_windows"]
    (span,) = page["spans"]
    assert (red["received"], red["replied"], red["answered"], red["pct"]) == (
        span["req_packets"], span["rep_packets"], span["answered_packets"], span["pct"],
    )  # fmt: skip
    assert red["text_en"] == "received 200, answered 100 (50%)"
    assert red["text_he"] == "התקבלו 200, נענו 100 (50%)"


@requires_db
async def test_cloud_3343_through_the_rr_tool(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    exp = _scenario(rt, fl_env["mock"], "heartbeat_3343", minutes=90, red_at=20, nodata_at=[60],
                    skipdata_at=[61])  # fmt: skip
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    t0 = datetime.fromtimestamp(exp["t0"], UTC)
    until = rt.clock.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
    args = {"filter": f"port = 3343 AND instance = {INST}", "since": t0.isoformat(),
            "until": until.isoformat()}  # fmt: skip
    res = await call(rt, "flow_requests_replies", args, g=g(**CLOUD))
    assert res.ok, res.envelope
    d = res.envelope["data"]
    assert (d["bucket_s"], d["orientation"], d["orientation_source"]) == (60, "in", "filter_port")
    assert d["service"] == {"port": 3343, "protocol": 17} and d["filter"]["kind"] == "port"
    assert (d["threshold_pct"], d["min_requests"], d["unit"]) == (80, 10, "packets")
    (red,) = d["red_windows"]
    assert red == {
        "start": _iso(exp["red"]["start"]),
        "end": _iso(exp["red"]["end"]),
        "received": 900,
        "replied": 560,
        "answered": 560,
        "pct": 62,
        "text_en": "received 900, answered 560 (62%)",
        "text_he": "התקבלו 900, נענו 560 (62%)",
    }
    assert d["red_windows_total"] == 1 and res.rows == 1
    # NODATA / SKIPDATA: missing windows (never red, never zero traffic)
    assert d["missing_windows"] == [
        {"start": _iso(exp["nodata"][0]), "end": _iso(exp["nodata"][0] + 60), "kind": "nodata"},
        {"start": _iso(exp["skipdata"][0]), "end": _iso(exp["skipdata"][0] + 60),
         "kind": "skipdata"},
    ]  # fmt: skip
    assert d["buckets"]["missing"] == 2 and d["buckets"]["red"] == 15
    assert d["tcp_flags"] is False and d["syn"] is None and d["syn_unanswered_windows"] == []
    assert d["pending_from"] is not None
    assert d["totals"]["received"] >= 900 and d["totals"]["pct"] < 100
    assert [s["name"] for s in d["sources"]] == ["central-logs"]
    assert set(d["sources"][0]) == {"id", "name", "records_from"}
    assert "points" not in d  # a bounded summary, not the chart's buckets
    _clean(res)
    # the same answer as the page's endpoint
    page = (
        await admin.get(
            "/api/flows/cloud/rr",
            params={"filter": args["filter"], "since": args["since"], "until": args["until"]},
        )
    ).json()
    assert page["spans"][0]["pct"] == red["pct"]
    # forced orientation: the replies become the requests (sent / answered)
    res = await call(rt, "flow_requests_replies", {**args, "orientation": "out"}, g=g(**CLOUD))
    assert res.envelope["data"]["orientation"] == "out"
    # the window lists are capped (the counts stay complete)
    async with rt.sessionmaker() as session:
        await settings_svc.put(session, "assistant_flow_windows_max", 1)
        await session.commit()
    try:
        res = await call(rt, "flow_requests_replies", args, g=g(**CLOUD))
        d = res.envelope["data"]
        assert len(d["missing_windows"]) == 1 and d["missing_windows_total"] == 2
        assert res.truncated is True
    finally:
        async with rt.sessionmaker() as session:
            await settings_svc.put(session, "assistant_flow_windows_max", 25)
            await session.commit()
    # the search over the same records: a records-basis summary, bounded
    since2 = (until - timedelta(hours=2)).isoformat()
    s_args = {"scope": "cloud", "filter": "port = 3343", "view": "conversations",
              "since": since2, "until": until.isoformat()}  # fmt: skip
    res = await call(rt, "flow_search", s_args, g=g(**CLOUD))
    assert res.ok, res.envelope
    d = res.envelope["data"]
    assert d["basis"] == "records" and d["filter"]["requests_replies"] is True
    assert d["items"] and all(
        {i["src_port"], i["dst_port"]} == {3343} or 3343 in (i["src_port"], i["dst_port"])
        for i in d["items"]
    )
    assert d["total_bytes"] >= d["shown_bytes"] > 0
    assert set(d["coverage"]) == {"records_since", "clipped", "retention_h"}
    _clean(res)
    res = await call(rt, "flow_search", {**s_args, "view": "talkers", "limit": 1}, g=g(**CLOUD))
    assert res.ok and len(res.envelope["data"]["items"]) == 1
    _clean(res)
    # no filter: the summaries (inside the same guard)
    res = await call(rt, "flow_search", {**s_args, "filter": "", "view": "applications"},
                     g=g(**CLOUD))  # fmt: skip
    assert res.ok, res.envelope
    assert res.envelope["data"]["basis"] == "summaries"
    _clean(res)
    # the feature OFF: not offered, nothing runs
    off = g(**{**CLOUD, "cloud_traffic": False})
    res = await call(rt, "flow_requests_replies", args, g=off)
    assert res.error == "feature_disabled"


@requires_db
async def test_syn_without_syn_ack(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    exp = _scenario(rt, fl_env["mock"], "tcp_syn", minutes=20, unanswered_at=5, unanswered_n=3)
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    t0 = datetime.fromtimestamp(exp["t0"], UTC)
    args = {"filter": "port = 1433", "since": t0.isoformat(),
            "until": (t0 + timedelta(minutes=20)).isoformat()}  # fmt: skip
    res = await call(rt, "flow_requests_replies", args, g=g(**CLOUD))
    assert res.ok, res.envelope
    d = res.envelope["data"]
    un = exp["unanswered"]
    assert d["tcp_flags"] is True and d["syn"]["syn_unanswered"] == 3
    assert d["syn_unanswered_windows"] == [
        {"start": _iso(un["start"]), "end": _iso(un["start"] + 180), "syn": 3, "syn_ack": 0,
         "syn_unanswered": 3}
    ]  # fmt: skip
    _clean(res)


@requires_db
async def test_rr_errors_and_the_guard(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await _source(rt, admin)
    now = rt.clock.now()
    rng = {"since": (now - timedelta(hours=1)).isoformat(), "until": now.isoformat()}
    # not narrow: said plainly; on-prem: no rr
    res = await call(rt, "flow_requests_replies", {"filter": "protocol = udp", **rng},
                     g=g(**CLOUD))  # fmt: skip
    assert res.error == "invalid_arguments" and "one port" in res.envelope["detail"]
    res = await call(rt, "flow_requests_replies", {"filter": "port = 1", "scope": "device"},
                     g=g(device=True, **CLOUD))  # fmt: skip
    assert res.error == "invalid_arguments"
    assert "AWS VPC Flow Logs only" in res.envelope["detail"]
    res = await call(rt, "flow_requests_replies", {"filter": "prt = 3343", **rng}, g=g(**CLOUD))
    assert res.error == "invalid_arguments" and "[0, 3)" in res.envelope["detail"]
    old = (now - timedelta(days=40)).isoformat()
    res = await call(rt, "flow_requests_replies", {"filter": "port = 3343", "since": old},
                     g=g(**CLOUD))  # fmt: skip
    assert res.error == "range_too_large"
    # the guard's statement timeout (data, so the slow expression runs)
    _scenario(rt, fl_env["mock"], "heartbeat_3343", minutes=5, red_at=1, red_replies=[0])
    assert (await poll(rt, sid))["ok"]
    await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 100})
    monkeypatch.setattr(rr, "EPOCH", "(SELECT TIMESTAMPTZ '2000-01-01' FROM pg_sleep(0.5))")
    res = await call(rt, "flow_requests_replies", {"filter": "port = 3343", **rng}, g=g(**CLOUD))
    assert res.error == "timeout"
    assert res.envelope["detail"].startswith("search_timeout:")
    assert "cloud_traffic_search_timeout_ms" in res.envelope["detail"]


@requires_db
async def test_busy_and_readonly(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    await _source(rt, admin)
    await admin.put("/api/settings", json={"cloud_traffic_search_concurrency": 1,
                                           "cloud_traffic_search_timeout_ms": 200})  # fmt: skip
    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    held, done = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with search.guard(rt, cfg):
            held.set()
            await done.wait()

    task = asyncio.create_task(hold())
    await held.wait()
    try:
        for name, args in (
            ("flow_search", {"scope": "cloud", "filter": "port = 443"}),
            ("flow_search", {"scope": "cloud"}),  # the summaries: the same slots
            ("flow_requests_replies", {"filter": "port = 443"}),
        ):
            res = await call(rt, name, args, g=g(**CLOUD))
            assert res.error == "timeout", (name, res.envelope)
            assert res.envelope["detail"].startswith("search_busy:")
            assert "cloud_traffic_search_concurrency" in res.envelope["detail"]
    finally:
        done.set()
        await task
    res = await call(rt, "flow_search", {"scope": "cloud", "filter": "port = 443"}, g=g(**CLOUD))
    assert res.ok, res.envelope


# ================================================================ the filter check
@requires_db
async def test_filter_check_cloud(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    from tests.test_flowlogs_search import _inventory

    await feats(admin, cloud_traffic=True)
    res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "port = 3343 AND"},
                     g=g(**CLOUD))  # fmt: skip
    assert res.ok, res.envelope
    d = res.envelope["data"]
    assert d["valid"] is False
    (e,) = d["errors"]
    assert (e["code"], e["start"], e["end"]) == ("syntax", 15, 15)
    assert d["pointer"] == "port = 3343 AND\n" + " " * 15 + "^"
    res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "prt = 3343"},
                     g=g(**CLOUD))  # fmt: skip
    e = res.envelope["data"]["errors"][0]
    assert (e["code"], e["start"], e["end"], e["at"]) == ("unknown_field", 0, 3, "prt")
    assert e["suggestion"] == "port"
    # a valid one: basis, rr eligibility, normalized
    res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "PORT=3343"},
                     g=g(**CLOUD))  # fmt: skip
    d = res.envelope["data"]
    assert d["valid"] and d["normalized"] == "port = 3343" and d["basis"] == "records"
    assert d["requests_replies"]["eligible"] is True and d["requests_replies"]["port"] == 3343
    res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "action = reject"},
                     g=g(**CLOUD))  # fmt: skip
    d = res.envelope["data"]
    assert d["basis"] == "summaries" and d["coarse"] == {"action": "reject"}
    assert (
        d["requests_replies"]["eligible"] is False
        and "one port" in d["requests_replies"]["explain"]
    )
    # names from AWS Name tags: ambiguous with its candidates, marked untrusted
    rt.cloud_lookup = _inventory()
    try:
        res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "instance = dup"},
                         g=g(**CLOUD))  # fmt: skip
        e = res.envelope["data"]["errors"][0]
        assert e["code"] == "ambiguous_name" and (e["start"], e["end"]) == (11, 14)
        assert {c["id"] for c in e["candidates"]} == {"i-0123456789abcdef2", "i-0123456789abcdef3"}
        assert {c["name"] for c in e["candidates"]} == {"dup"}
        assert {"name", "detail"} <= set(res.envelope["untrusted_fields"])
        res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "instance = WEB-1"},
                         g=g(**CLOUD))  # fmt: skip
        d = res.envelope["data"]
        assert d["resolved"][0]["label"] == "web-1" and d["terms"][0]["labels"] == ["web-1"]
        assert "labels" in res.envelope["untrusted_fields"]
        _clean(res)
    finally:
        rt.cloud_lookup = None
    # a limit setting: too long
    await admin.put("/api/settings", json={"cloud_traffic_filter_max_chars": 100})
    res = await call(rt, "flow_filter_check", {"scope": "cloud", "filter": "port = 1 " * 20},
                     g=g(**CLOUD))  # fmt: skip
    e = res.envelope["data"]["errors"][0]
    assert (e["code"], e["setting"]) == ("too_long", "cloud_traffic_filter_max_chars")
    # the device scope while its switch is OFF: refused at call time
    res = await call(rt, "flow_filter_check", {"scope": "device", "filter": "port = 1"},
                     g=g(**CLOUD))  # fmt: skip
    assert res.error == "feature_disabled" and DEV in res.envelope["detail"]


# ================================================================ the device scope
@requires_db
async def test_device_scope(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from tests.test_flows_search_device import _data

    d = await _data(rt, admin)
    on = g(device=True, **ALL_ON)
    rng = d["rng"]
    res = await call(rt, "flow_search", {"scope": "device", "filter": "port = 443",
                                         "view": "applications", **rng}, g=on)  # fmt: skip
    assert res.ok, res.envelope
    data = res.envelope["data"]
    assert data["basis"] == "conversations" and data["total_bytes"] == 900
    assert [(i["key"], i["bytes"]) for i in data["items"]] == [("tcp/443", 900)]
    assert data["coverage"]["unsearched_bytes"] == 0 and data["coverage"]["retention_h"] == 24
    assert "requests-vs-replies" in res.envelope["note"]
    res = await call(rt, "flow_search", {"scope": "device", "filter": "port = 443",
                                         "side": "src", **rng}, g=on)  # fmt: skip
    assert [(i["ip"], i["bytes"]) for i in res.envelope["data"]["items"]] == [
        ("10.0.0.1", 600),
        ("10.0.0.2", 300),
    ]
    # a coarse filter (one exporter by device name) and no filter: the summaries
    page = (
        await admin.get("/api/flows/top/talkers", params={"exporter_id": d["eid"], **rng})
    ).json()
    for flt in ("exporter = core", ""):
        res = await call(rt, "flow_search", {"scope": "device", "filter": flt, **rng}, g=on)
        assert res.ok, res.envelope
        assert res.envelope["data"]["basis"] == "summaries"
        assert res.envelope["data"]["total_bytes"] == page["total_bytes"]
    res = await call(rt, "flow_search", {"scope": "device", "filter": "action = reject", **rng},
                     g=on)  # fmt: skip
    assert res.error == "invalid_arguments" and "filter:" in res.envelope["detail"]
    res = await call(rt, "flow_search", {"scope": "device", "action": "reject"}, g=on)
    assert res.error == "invalid_arguments"
    # the check: an AWS field in the device scope, at its position; rr said plainly
    res = await call(rt, "flow_filter_check",
                     {"scope": "device", "filter": "port = 443 AND vpc = x"}, g=on)  # fmt: skip
    e = res.envelope["data"]["errors"][0]
    assert (e["start"], e["end"]) == (15, 18) and e["at"] == "vpc"
    both = {"scope": "device", "filter": "exporter = core AND port = 443"}
    res = await call(rt, "flow_filter_check", both, g=on)
    rrx = res.envelope["data"]["requests_replies"]
    assert rrx["eligible"] is False and "AWS VPC Flow Logs only" in rrx["explain"]
    assert res.envelope["data"]["resolved"][0]["label"] == "core"
    # the cloud scope while cloud_traffic is OFF: refused
    res = await call(rt, "flow_search", {"scope": "cloud"}, g=on)
    assert res.error == "feature_disabled"
    # the switch turned OFF after the question started: refused at call time
    r = await admin.put("/api/settings", json={DEV: False})
    assert r.status_code == 200
    res = await call(rt, "flow_search", {"scope": "device", "filter": "port = 443"}, g=on)
    assert res.error == "feature_disabled" and DEV in res.envelope["detail"]
    # gated off entirely without the setting
    res = await call(rt, "flow_search", {"scope": "device"}, g=g(**ALL_ON))
    assert res.error == "feature_disabled"


@requires_db
async def test_agent_gate_reads_the_device_switch(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.assistant import agent

    async with rt.sessionmaker() as s:
        st = await agent._settings(rt, s)  # noqa: SLF001
    assert agent.gate_info(rt, st, "ask").settings[DEV] is False
    r = await admin.put("/api/settings", json={DEV: True})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        st = await agent._settings(rt, s)  # noqa: SLF001
    assert agent.gate_info(rt, st, "ask").settings[DEV] is True


def test_labels_he_en() -> None:
    from netmon.assistant import tables

    assert tables.tool_label("flow_requests_replies", "he") == "בקשות מול תשובות"
    assert tables.tool_label("flow_search", "en") == "Flow search"
    assert tables.header_label("received", "he") == "בקשות (מנות)"
    assert tables.header_label("syn_unanswered", "en") == "SYN without SYN-ACK"


@requires_db
async def test_the_database_ends_the_query_before_the_tool_budget(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting (60 s) above the tool's budget (3 s): the guard's statement timeout is the
    time left minus the margin, so the database ends the statement (`search_timeout` naming the
    setting), the slot and the connection are released, and the page path is unchanged."""
    import time

    from sqlalchemy import text

    sid = await _source(rt, admin)
    _scenario(rt, fl_env["mock"], "heartbeat_3343", minutes=5, red_at=1, red_replies=[0])
    assert (await poll(rt, sid))["ok"]
    r = await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 60_000,
                                               "cloud_traffic_search_concurrency": 1})  # fmt: skip
    assert r.status_code == 200, r.text
    monkeypatch.setattr(rr, "EPOCH", "(SELECT TIMESTAMPTZ '2000-01-01' FROM pg_sleep(30))")
    args = {"filter": "port = 3343"}
    t0 = time.monotonic()
    res = await call(rt, "flow_requests_replies", args, g=g(**CLOUD), timeout_s=3.0)
    took = time.monotonic() - t0
    assert res.error == "timeout", res.envelope
    detail = res.envelope["detail"]
    assert detail.startswith("search_timeout:") and "cloud_traffic_search_timeout_ms" in detail
    assert took < 3.0  # the database answered first, not the tool's own timeout
    # the statement is gone from the server and the one slot is free again
    async with rt.sessionmaker() as s:
        running = (
            await s.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
                    "AND query LIKE '%pg_sleep(30)%' AND pid <> pg_backend_pid()"
                )
            )
        ).scalar()
    assert running == 0
    assert search.DEADLINE.get() is None  # reset after the call
    res = await call(rt, "flow_search", {"scope": "cloud", "filter": "port = 3343"},
                     g=g(**CLOUD), timeout_s=3.0)  # fmt: skip
    assert res.ok, res.envelope  # not search_busy
    # the page path: no deadline, the setting alone (60 s)
    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    async with search.guard(rt, cfg) as s:
        assert (await s.execute(text("SHOW statement_timeout"))).scalar() == "1min"
    # a tool's guard: the time left minus the margin
    search_deadline = search.DEADLINE.set(time.monotonic() + 2.0)
    try:
        async with search.guard(rt, cfg) as s:
            got = (await s.execute(text("SHOW statement_timeout"))).scalar()
    finally:
        search.DEADLINE.reset(search_deadline)
    assert got.endswith("ms") and 1000 < int(got[:-2]) <= 2000
