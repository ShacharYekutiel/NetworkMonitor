"""[infra-S2] S2-02 `rest_get` paging and cursor against the ONTAP REST mock (architecture § IT.7.2):
next-link paging (5 000 volumes at page size 1 000 → 5 requests, rows complete), the next-link
checks (another host / path / scheme → error and nothing sent there; a repeated link → paging
loop), the row cap (`truncated`), an oversized page, the empty-last-page rule, the redirect and
401 faults, the server-side timeout and page-size parameters, and the EMS "since" cursor (first
from the look-back, then from the stored value; only newer events)."""

# ruff: noqa: E501  (field tables read best one entry per line)
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import rest_get
from netmon.infra.rest import paging
from tests.conftest_ontap import OntapMock

VOLUMES: dict[str, Any] = {
    "path": "/api/storage/volumes",
    "select": ["name", "space.size", "space.used"],
    "rows": "/records",
    "extract": [
        {"field": "uuid", "json_pointer": "/uuid"},
        {"field": "name", "json_pointer": "/name"},
        {"field": "used_pct", "json_pointer": "/space/used", "convert": {"pct_of": {"whole": "/space/size"}}},
    ],
    "paging": {"style": "next_link", "link": "/_links/next/href", "page_size_param": "max_records"},
    "server_timeout_param": "return_timeout",
    "login": "basic",
}  # fmt: skip
EMS: dict[str, Any] = {
    "path": "/api/support/ems/events",
    "select": ["time", "message.name", "message.severity", "log_message", "node.name"],
    "rows": "/records",
    "extract": [
        {"field": "index", "json_pointer": "/index"},
        {"field": "time", "json_pointer": "/time"},
        {"field": "name", "json_pointer": "/message/name"},
        {"field": "severity", "json_pointer": "/message/severity"},
    ],
    "paging": {"style": "next_link", "link": "/_links/next/href", "page_size_param": "max_records"},
    "cursor": {"param": "time", "field": "time", "op": ">", "format": "iso8601"},
    "login": "basic",
}  # fmt: skip


def _q(fields: dict[str, Any], cursor: dict[str, Any] | None = None) -> ResolvedQuery:
    f = rest_get.validate_fields(fields, "q").fields
    return ResolvedQuery(1, "q", "rest_get", f, timeout_s=30, cursor=cursor)


async def _run(
    mock: OntapMock, fields: dict[str, Any], ctx: ExecCtx | None = None, **kw: Any
) -> Any:
    s = rest_get.RestSession()
    await s.open(
        DeviceRef(1, "c", mock.host, "service"),
        {
            "username": mock.username("ro"),
            "password": mock.password,
            "port": mock.port,
            "ca_pem": mock.ca_pem,
        },
    )
    try:
        return await rest_get.execute(s, _q(fields, **kw), ctx or ExecCtx())
    finally:
        await s.close()  # fmt: skip


def _paths(mock: OntapMock) -> list[str]:
    return [e["path"] for e in mock.log()]


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize(
    "link",
    [
        "https://other-host.test/api/storage/volumes?start.uuid=x",
        "//other-host.test/api/storage/volumes",
        "/api/storage/luns?start.uuid=x",
        "/api/storage/volumes/../luns",
        "javascript:alert(1)",
        "/api/storage/volumes?x=" + "a" * 2100,
        "",
        None,
        5,
    ],
)
def test_next_link_refused(link: Any) -> None:
    with pytest.raises(ValueError, match=paging.LEAVES):
        paging.check_next(link, "/api/storage/volumes")


def test_next_link_ok_and_cursor_helpers() -> None:
    ok = "/api/storage/volumes?fields=name&max_records=5&start.uuid=abc"
    assert paging.check_next(ok, "/api/storage/volumes") == ok
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    q = _q(EMS)
    assert (
        paging.cursor_start(q, ExecCtx(rest_cursor_lookback_s=900), now) == "2026-12-03T11:45:00Z"
    )
    q = _q(EMS, cursor={"value": "2026-12-01T10:00:00Z"})
    assert paging.cursor_start(q, ExecCtx(), now) == "2026-12-01T10:00:00Z"
    # ONTAP refuses fractional seconds (owner finding on 9.12.1P5): the look-back and a stored
    # value are both sent at seconds precision (a stored fraction is floored: nothing is skipped)
    frac_now = datetime(2026, 12, 7, 10, 28, 44, 405435, tzinfo=UTC)
    assert paging.cursor_start(_q(EMS), ExecCtx(rest_cursor_lookback_s=900), frac_now) == (
        "2026-12-07T10:13:44Z"
    )
    for stored, sent in (
        ("2026-12-07T10:13:44.405435Z", "2026-12-07T10:13:44Z"),
        ("2026-12-07T12:13:44.9+02:00", "2026-12-07T10:13:44Z"),
        ("2026-12-07T12:13:44+02:00", "2026-12-07T10:13:44Z"),
    ):
        assert paging.cursor_start(_q(EMS, cursor={"value": stored}), ExecCtx(), now) == sent
    assert paging.iso(frac_now) == "2026-12-07T10:28:44Z"
    q = _q(EMS, cursor={"value": "garbage"})  # a lost / unreadable cursor: the look-back
    assert paging.cursor_start(q, ExecCtx(rest_cursor_lookback_s=60), now) == "2026-12-03T11:59:00Z"
    rows = [{"time": "2026-12-01T10:00:00Z"}, {"time": "2026-12-02T09:00:00+00:00"}, {"time": None}]
    assert paging.next_cursor(rows, "time", "2026-11-30T00:00:00Z") == {
        "value": "2026-12-02T09:00:00+00:00"
    }
    assert paging.next_cursor([], "time", "2026-11-30T00:00:00Z") == {
        "value": "2026-11-30T00:00:00Z"
    }


# ------------------------------------------------------------------ against the mock
async def test_paging_small_cluster_params_and_conversion(ontap_mock: OntapMock) -> None:
    ontap_mock.clear_log()
    r = await _run(ontap_mock, VOLUMES, ExecCtx(rest_page_size=15, rest_server_timeout_s=7))
    assert r.status == "ok" and not r.truncated and len(r.rows) == 40, r
    assert len({x["uuid"] for x in r.rows}) == 40
    log = ontap_mock.log()
    assert len(log) == 3 and all(e["path"] == "/api/storage/volumes" for e in log)
    first = log[0]["query"]
    assert "max_records=15" in first and "return_timeout=7" in first and "fields=name" in first
    root = next(x for x in r.rows if x["name"] == "svm1_root")
    assert root["used_pct"] == pytest.approx(100 * 53687091 / 1073741824, rel=1e-4)


async def test_paging_5000_volumes_in_5_requests(ontap_mock_factory: Any) -> None:
    mock = ontap_mock_factory(scale=True)
    mock.clear_log()
    r = await _run(mock, VOLUMES, ExecCtx(rest_page_size=1000, response_max_bytes=16_000_000))
    assert r.status == "ok" and not r.truncated, r.message
    assert len(r.rows) == len({x["uuid"] for x in r.rows}) >= 5000
    assert len(mock.log()) == len(r.rows) // 1000 + (1 if len(r.rows) % 1000 else 0)
    # the row cap: pages stop at infra_query_max_rows → truncated
    mock.clear_log()
    r = await _run(
        mock,
        VOLUMES,
        ExecCtx(rest_page_size=1000, query_max_rows=1200, response_max_bytes=16_000_000),
    )
    assert r.status == "ok" and r.truncated and len(r.rows) == 1200
    assert len(mock.log()) == 2  # fmt: skip


@pytest.mark.parametrize("fault", ["foreign_next", "next_other_path"])
async def test_next_link_elsewhere_is_never_followed(ontap_mock: OntapMock, fault: str) -> None:
    ontap_mock.set_faults({"fault": fault, "path": "/api/storage/volumes"})
    ontap_mock.clear_log()
    r = await _run(ontap_mock, VOLUMES, ExecCtx(rest_page_size=15))
    assert (r.status, r.message) == ("error", paging.LEAVES)
    assert _paths(ontap_mock) == ["/api/storage/volumes"]  # nothing sent anywhere else


async def test_paging_loop(ontap_mock: OntapMock) -> None:
    ontap_mock.set_faults({"fault": "next_loop", "path": "/api/storage/volumes"})
    r = await _run(ontap_mock, VOLUMES, ExecCtx(rest_page_size=15))
    assert (r.status, r.message) == ("error", paging.LOOP)


async def test_empty_last_page_after_records_is_truncated(ontap_mock: OntapMock) -> None:
    ontap_mock.set_faults(
        {"fault": "empty_page", "path": "/api/storage/volumes", "after_records": 15}
    )
    r = await _run(ontap_mock, VOLUMES, ExecCtx(rest_page_size=15))
    assert r.status == "ok" and r.truncated and len(r.rows) == 15


async def test_oversized_redirect_and_401(ontap_mock: OntapMock) -> None:
    ontap_mock.set_faults({"fault": "oversized", "path": "/api/storage/volumes", "bytes": 300_000})
    r = await _run(ontap_mock, VOLUMES, ExecCtx(response_max_bytes=100_000))
    assert (r.status, r.message) == ("error", "response larger than 100000 bytes")
    ontap_mock.set_faults({"fault": "redirect", "path": "/api/storage/volumes"})
    ontap_mock.clear_log()
    r = await _run(ontap_mock, VOLUMES)
    assert (r.status, r.message) == ("error", "HTTP 302: redirect not followed")
    assert len(ontap_mock.log()) == 1
    ontap_mock.set_faults({"fault": "unauthorized", "path": "/api/storage/volumes"})
    r = await _run(ontap_mock, VOLUMES)
    assert r.status == "denied"
    ontap_mock.clear_faults()


async def test_ems_cursor_first_lookback_then_stored(ontap_mock: OntapMock) -> None:
    # first collection: no stored cursor → the look-back (a long one reads the fixture's events)
    ontap_mock.clear_log()
    r = await _run(ontap_mock, EMS, ExecCtx(rest_cursor_lookback_s=86_400 * 3650))
    assert r.status == "ok" and len(r.rows) == 12, r
    assert "time=%3E" in ontap_mock.log()[0]["query"] or "time=>" in ontap_mock.log()[0]["query"]
    cur = r.cursor
    assert cur == {"value": max((x["time"] for x in r.rows), key=lambda t: t)}
    # the next collection from the stored value: nothing new, the cursor stays
    r2 = await _run(ontap_mock, EMS, cursor=cur)
    assert r2.status == "ok" and r2.rows == [] and r2.cursor == cur
    # two new events: only they are read, the cursor moves to the newest
    # ONTAP event times have no fraction (the request filter must not have one either)
    t1 = (datetime.now(UTC) + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t2 = (datetime.now(UTC) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ontap_mock.add_ems({"severity": "error", "name": "qa.one", "time": t1},
                       {"severity": "alert", "name": "qa.two", "time": t2})  # fmt: skip
    r3 = await _run(ontap_mock, EMS, cursor=cur)
    assert [x["name"] for x in r3.rows] == ["qa.one", "qa.two"] and r3.cursor == {"value": t2}
    # the default look-back (15 min, from a now with microseconds) reads only recent events —
    # the strict mock answers 400 to a fractional second, as ONTAP 9.12.1P5 did
    ontap_mock.clear_log()
    r4 = await _run(ontap_mock, EMS)
    assert r4.status == "ok", r4
    assert {x["name"] for x in r4.rows} == {"qa.one", "qa.two"}
    sent = dict(parse_qsl(ontap_mock.log()[0]["query"]))["time"]
    assert re.fullmatch(r">\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", sent), sent
    # a stored cursor that carries a fraction (an older build stored the look-back) recovers
    r5 = await _run(ontap_mock, EMS, cursor={"value": "2026-01-01T00:00:00.123456Z"})
    assert r5.status == "ok", r5
