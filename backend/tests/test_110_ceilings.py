"""[1.10.0] The remaining numeric ceilings of the 1.10.0 code became settings (owner rule: no
hard-coded ceilings, every limit is a setting with a reason). For each key: the default is the
old constant, a value outside the range is refused (422), and a lowered value changes what the
code does; a cut list says so (a total / `truncated`), never silently."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from netmon.assistant import flowlimits
from netmon.aws import certs
from netmon.aws import transport as tp
from netmon.aws.flowlogs import exposure, search
from netmon.aws.flowlogs import settings as fls
from netmon.flows import search as dsearch
from netmon.poller import guard
from netmon.runtime import Runtime
from netmon.schemas import SettingsPut
from netmon.services import settings as settings_svc
from netmon.services import update_check as uc
from tests.conftest import requires_db
from tests.flowlogs_helpers import feats
from tests.test_3b_tools import ALL_ON, call
from tests.test_assistant_flow_tools import g

CLOUD = {**ALL_ON, "cloud_traffic": True}

# key -> (old constant = default, minimum, maximum)
OLD: dict[str, tuple[int, int, int]] = {
    "aws_cert_expiring_days": (30, 1, 365),
    "assistant_flow_rows_max": (25, 1, 1000),
    "assistant_flow_windows_max": (25, 1, 1000),
    "assistant_flow_filter_errors_max": (10, 1, 100),
    "assistant_flow_candidates_max": (10, 1, 100),
    "assistant_flow_resolved_items_max": (20, 1, 1000),
    "cloud_traffic_filter_errors_max": (20, 1, 1000),
    "cloud_traffic_filter_candidates_max": (10, 1, 1000),
    "cloud_traffic_lookup_max": (100, 1, 10_000),
    "poll_write_failure_event_every_s": (3600, 60, 86_400),
    "update_check_notes_max_chars": (4000, 500, 100_000),
    "update_check_timeout_s": (20, 5, 300),
    "update_check_connect_timeout_s": (10, 1, 120),
    "aws_http_connect_timeout_s": (10, 1, 120),
    "aws_http_timeout_s": (90, 5, 900),
    "aws_stream_first_event_timeout_s": (60, 5, 900),
    "aws_stream_idle_timeout_s": (30, 5, 900),
    "aws_metadata_timeout_s": (2, 1, 30),
}


def _reason(key: str) -> str:
    for reasons in (
        flowlimits.REASONS, certs.REASONS, tp.REASONS, uc.REASONS, guard.REASONS
    ):  # fmt: skip
        if key in reasons:
            return reasons[key]
    return fls.reason(key)


# ================================================================ defaults, ranges, reasons
def test_defaults_are_the_old_constants_with_ranges_and_reasons() -> None:
    defaults = settings_svc.defaults()
    for key, (old, lo, hi) in OLD.items():
        assert defaults[key] == old, key
        assert len(_reason(key)) > 30, key
        SettingsPut.model_validate({key: lo})
        SettingsPut.model_validate({key: hi})
        for bad in (lo - 1, hi + 1):
            with pytest.raises(ValueError):
                SettingsPut.model_validate({key: bad})
    # the module registries agree with the schema
    for key, (lo, hi) in {**flowlimits.LIMITS, **certs.LIMITS, **tp.LIMITS, **uc.LIMITS}.items():
        assert OLD[key][1:] == (lo, hi), key
    for key in ("cloud_traffic_filter_errors_max", "cloud_traffic_filter_candidates_max",
                "cloud_traffic_lookup_max"):  # fmt: skip
        assert fls.LIMITS[key][:3] == OLD[key], key
    assert guard.LIMITS["poll_write_failure_event_every_s"] == (60, 86_400)


@requires_db
async def test_put_outside_the_range_is_refused_and_inside_is_kept(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    s = (await admin.get("/api/settings")).json()
    assert {k: s[k] for k in OLD} == {k: v[0] for k, v in OLD.items()}
    for key, (_, lo, hi) in OLD.items():
        for bad in (lo - 1, hi + 1):
            r = await admin.put("/api/settings", json={key: bad})
            assert r.status_code == 422, (key, bad, r.text)
    new = {k: lo for k, (_, lo, _) in OLD.items()}
    r = await admin.put("/api/settings", json=new)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in OLD} == new


# ================================================================ certificate "expiring" days
def _cert(days_left: int) -> x509.Certificate:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "t")])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days_left, hours=1))
        .sign(key, hashes.SHA256())
    )


def test_cert_expiring_is_pure_with_the_days_passed_in() -> None:
    c = _cert(45)
    now = datetime.now(UTC)
    assert certs.expiring(c, now, 30) is False
    assert certs.expiring(c, now, 60) is True
    assert certs.bounded_days("x") == 30 and certs.bounded_days(0) == 30
    assert certs.bounded_days(366) == 30 and certs.bounded_days(60) == 60


@requires_db
async def test_cert_expiring_days_setting_applies_at_once(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    assert certs.expiring_days() == 30
    c = _cert(45)
    assert not certs.expiring(c, datetime.now(UTC), certs.expiring_days())
    r = await admin.put("/api/settings", json={"aws_cert_expiring_days": 60})
    assert r.status_code == 200, r.text
    assert certs.expiring_days() == 60  # no restart
    assert certs.expiring(c, datetime.now(UTC), certs.expiring_days())


# ================================================================ AWS / update-check timeouts
@requires_db
async def test_aws_timeouts_reach_the_built_clients(rt: Runtime, admin: httpx.AsyncClient) -> None:
    async with tp.make_client({"proxy_mode": "direct"}) as http:
        t = http.timeout
        assert (t.connect, t.read, t.write, t.pool) == (10.0, 90.0, 90.0, 90.0)
    async with tp.metadata_client() as http:
        assert http.timeout.connect == 2.0 and http.timeout.read == 2.0
    r = await admin.put(
        "/api/settings",
        json={
            "aws_http_connect_timeout_s": 3,
            "aws_http_timeout_s": 40,
            "aws_stream_first_event_timeout_s": 15,
            "aws_stream_idle_timeout_s": 7,
            "aws_metadata_timeout_s": 1,
        },
    )
    assert r.status_code == 200, r.text
    async with tp.make_client({"proxy_mode": "direct"}) as http:
        assert (http.timeout.connect, http.timeout.read) == (3.0, 40.0)
    async with tp.metadata_client() as http:
        assert http.timeout.connect == 1.0 and http.timeout.read == 1.0
    t = tp.timeouts()
    assert (t["aws_stream_first_event_timeout_s"], t["aws_stream_idle_timeout_s"]) == (15.0, 7.0)


def test_aws_timeouts_out_of_range_read_as_default() -> None:
    try:
        got = tp.configure({"aws_http_timeout_s": 4, "aws_metadata_timeout_s": "x"})
        assert got["aws_http_timeout_s"] == 90.0 and got["aws_metadata_timeout_s"] == 2.0
    finally:
        tp.reset()


@requires_db
async def test_update_check_limits_reach_the_client_and_the_notes(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    from tests.test_update_check import release

    client = uc.make_client()
    try:
        assert (client.timeout.connect, client.timeout.read) == (10.0, 20.0)
    finally:
        await client.aclose()
    doc = release("v9.0.0", body="x" * 600)
    assert uc.parse_release(doc)["notes_truncated"] is False
    r = await admin.put(
        "/api/settings",
        json={
            "update_check_notes_max_chars": 500,
            "update_check_timeout_s": 7,
            "update_check_connect_timeout_s": 2,
        },
    )
    assert r.status_code == 200, r.text
    client = uc.make_client()
    try:
        assert (client.timeout.connect, client.timeout.read) == (2.0, 7.0)
    finally:
        await client.aclose()
    got = uc.parse_release(doc)
    assert len(got["notes"]) == 500 and got["notes_truncated"] is True  # `cut` stays visible


# ================================================================ write-failure event interval
def test_write_failure_event_interval_is_the_setting() -> None:
    spawned: list[Any] = []

    class Rt:
        def spawn(self, coro: Any) -> None:
            spawned.append(coro)
            coro.close()

    guard.reset()
    try:
        t0 = datetime(2026, 12, 1, tzinfo=UTC)
        assert guard.note_give_up(Rt(), 7, "lock", t0) is True
        guard.write_ok(7)  # the episode ends; a new one starts 61 s later
        assert guard.note_give_up(Rt(), 7, "lock", t0 + timedelta(seconds=61)) is False  # 1 h
        guard.write_ok(7)
        guard.configure({"poll_write_failure_event_every_s": 60})
        assert guard.config().write_failure_event_every_s == 60
        assert guard.note_give_up(Rt(), 7, "lock", t0 + timedelta(seconds=122)) is True
        assert len(spawned) == 2
        assert (
            guard.configure({"poll_write_failure_event_every_s": 59}).write_failure_event_every_s
            == 3600
        )
    finally:
        guard.reset()


# ================================================================ audit filter stored whole
def test_export_audit_keeps_the_whole_filter() -> None:
    long = "port = 1 OR " * 150 + "port = 2"  # > 1000 characters
    now = datetime.now(UTC)
    a = search.export_audit(long, now, now, None, False, 1, "direct", False)
    assert a["filter"] == [None, long]
    b = dsearch.export_audit(long, now, now, None, 1, "direct", False)
    assert b["filter"] == [None, long]
    c = exposure.export_audit(long, now, now, "all", 1, "direct", False)
    assert c["filter"] == [None, long]


# ================================================================ the filter language (API)
@requires_db
async def test_filter_errors_max_cuts_and_says_so(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    bad = "port = x AND port = y AND port = z"
    r = await admin.get("/api/flows/search/filter", params={"source": "cloud", "filter": bad})
    assert r.status_code == 422
    err = r.json()["error"]
    assert len(err["details"]) == 3 and "details_total" not in err  # not cut: shape unchanged
    r = await admin.put("/api/settings", json={"cloud_traffic_filter_errors_max": 2})
    assert r.status_code == 200, r.text
    err = (
        await admin.get("/api/flows/search/filter", params={"source": "cloud", "filter": bad})
    ).json()["error"]
    assert len(err["details"]) == 2 and err["details_total"] == 3


@requires_db
async def test_filter_candidates_max_cuts_and_says_so(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    from tests.test_flowlogs_search import _inventory

    await feats(admin, cloud_traffic=True)
    rt.cloud_lookup = _inventory()
    try:
        q = {"filter": "instance = dup"}
        (e,) = (
            await admin.get("/api/flows/search/filter", params={**q, "source": "cloud"})
        ).json()["error"]["details"]
        assert len(e["candidates"]) == 2 and "candidates_total" not in e
        r = await admin.put("/api/settings", json={"cloud_traffic_filter_candidates_max": 1})
        assert r.status_code == 200, r.text
        (e,) = (
            await admin.get("/api/flows/search/filter", params={**q, "source": "cloud"})
        ).json()["error"]["details"]
        assert len(e["candidates"]) == 1 and e["candidates_total"] == 2
    finally:
        rt.cloud_lookup = None


@requires_db
async def test_suggest_limit_is_the_lookup_setting(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    r = await admin.get("/api/flows/search/suggest", params={"source": "cloud", "limit": 100})
    assert r.status_code == 200, r.text
    r = await admin.get("/api/flows/search/suggest", params={"source": "cloud", "limit": 101})
    assert r.status_code == 422 and "cloud_traffic_lookup_max" in r.text
    r = await admin.put("/api/settings", json={"cloud_traffic_lookup_max": 5})
    assert r.status_code == 200, r.text
    assert (
        await admin.get("/api/flows/search/suggest", params={"source": "cloud", "limit": 5})
    ).status_code == 200
    r = await admin.get("/api/flows/search/suggest", params={"source": "cloud", "limit": 6})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["details"][0]["loc"] == ["query", "limit"]
    assert "cloud_traffic_lookup_max" in err["message"]


# ================================================================ the assistant flow tools
async def _set(rt: Runtime, **values: int) -> None:
    async with rt.sessionmaker() as session:
        for k, v in values.items():
            await settings_svc.put(session, k, v)
        await session.commit()


@requires_db
async def test_tool_rows_max_cuts_the_limit_and_marks_truncated(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    res = await call(rt, "flow_search", {"scope": "cloud", "limit": 5}, g=g(**CLOUD))
    assert res.ok, res.envelope
    assert "limit" not in res.envelope["data"] and res.truncated is False
    await _set(rt, assistant_flow_rows_max=3)
    res = await call(rt, "flow_search", {"scope": "cloud", "limit": 5}, g=g(**CLOUD))
    assert res.ok, res.envelope  # cut, not refused
    d = res.envelope["data"]
    assert d["limit"] == {"asked": 5, "used": 3, "setting": "assistant_flow_rows_max"}
    assert len(d["items"]) <= 3 and res.truncated is True
    assert "assistant_flow_rows_max" in res.envelope["note"]
    # the argument's own bound is the setting's code maximum
    res = await call(rt, "flow_search", {"scope": "cloud", "limit": 1001}, g=g(**CLOUD))
    assert res.error == "invalid_arguments"


@requires_db
async def test_tool_filter_errors_and_candidates_max(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    from tests.test_flowlogs_search import _inventory

    await feats(admin, cloud_traffic=True)
    bad = {"scope": "cloud", "filter": "port = x AND port = y AND port = z"}
    res = await call(rt, "flow_filter_check", bad, g=g(**CLOUD))
    d = res.envelope["data"]
    assert len(d["errors"]) == 3 and d["errors_total"] == 3 and res.truncated is False
    await _set(rt, assistant_flow_filter_errors_max=2)
    res = await call(rt, "flow_filter_check", bad, g=g(**CLOUD))
    d = res.envelope["data"]
    assert len(d["errors"]) == 2 and d["errors_total"] == 3 and res.truncated is True
    # the search's own cut below the tool's: the tool still gives the real total
    await _set(rt, cloud_traffic_filter_errors_max=1)
    res = await call(rt, "flow_filter_check", bad, g=g(**CLOUD))
    d = res.envelope["data"]
    assert len(d["errors"]) == 1 and d["errors_total"] == 3 and res.truncated is True
    rt.cloud_lookup = _inventory()
    try:
        dup = {"scope": "cloud", "filter": "instance = dup"}
        res = await call(rt, "flow_filter_check", dup, g=g(**CLOUD))
        (e,) = res.envelope["data"]["errors"]
        assert len(e["candidates"]) == 2 and e["candidates_total"] == 2
        await _set(rt, assistant_flow_candidates_max=1)
        res = await call(rt, "flow_filter_check", dup, g=g(**CLOUD))
        (e,) = res.envelope["data"]["errors"]
        assert len(e["candidates"]) == 1 and e["candidates_total"] == 2
        assert res.truncated is True
        # the search's own cut (the tool back at its default): the total still comes through
        await _set(rt, assistant_flow_candidates_max=10, cloud_traffic_filter_candidates_max=1)
        res = await call(rt, "flow_filter_check", dup, g=g(**CLOUD))
        (e,) = res.envelope["data"]["errors"]
        assert len(e["candidates"]) == 1 and e["candidates_total"] == 2
        assert res.truncated is True
    finally:
        rt.cloud_lookup = None


@requires_db
async def test_tool_resolved_items_max(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    await feats(admin, cloud_traffic=True)
    args = {"scope": "cloud", "filter": "port IN (1, 2, 3)"}
    res = await call(rt, "flow_filter_check", args, g=g(**CLOUD))
    (t,) = res.envelope["data"]["terms"]
    assert t["values"] == ["1", "2", "3"] and t["values_total"] == 3 and res.truncated is False
    await _set(rt, assistant_flow_resolved_items_max=2)
    res = await call(rt, "flow_filter_check", args, g=g(**CLOUD))
    d = res.envelope["data"]
    (t,) = d["terms"]
    assert t["values"] == ["1", "2"] and t["values_total"] == 3 and res.truncated is True
    assert d["terms_total"] == 1


def test_tool_windows_max_cut_helper() -> None:
    """`assistant_flow_windows_max` cuts each window list with its total (the database test
    of the setting is test_assistant_flow_tools::test_cloud_3343_through_the_rr_tool)."""
    from netmon.assistant import tools_flowsearch as tfs

    data: dict[str, Any] = {}
    assert tfs._cut(data, "red_windows", [1, 2, 3], 2) is True  # noqa: SLF001
    assert data == {"red_windows": [1, 2], "red_windows_total": 3}
    assert tfs._cut(data, "missing_windows", [1], 2) is False  # noqa: SLF001
    assert flowlimits.bounded({"assistant_flow_windows_max": 0})["assistant_flow_windows_max"] == 25
