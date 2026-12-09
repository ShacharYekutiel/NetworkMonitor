"""[hotfix 1.9.1] `exchange_endpoints` v3: an optional `service_name` for the HTTPS probes.

Owner finding in production: the 443 certificate of an Exchange server behind a load balancer is
issued to the service namespace (`mail.…`), not to each server's FQDN, so OWA / EWS /
autodiscover always failed "Hostname mismatch" with verification on. v3 takes `service_name`:
set, it is the `vhost` (SNI, the certificate name check, the Host header — the connection still
goes to the device's own address, no credential) of those three and the name the 443 certificate
is checked against; empty (the default) = exactly v2's requests. A `vhost` bound to an empty
parameter is dropped at substitution (`resolve.substitute_fields`). "Answered" counts the rows
whose `alive` is not 0: a plain answer (no `alive`) counts as in v2, a vhost answer only when it
was in `expect_status` over a verified connection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra.bindings import resolve
from netmon.infra.collector import writer
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import http_get
from tests.schema2_cases import load
from tests.test_infra_http_sni import DEVICE_NAME, OTHER, VHOST, Pki, _server_ctx, make_pki
from tests.test_infra_http_vhost import Rec, _serve, lookups  # noqa: F401 - fixture

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library"
PREV = Path(__file__).resolve().parent / "fixtures" / "templates_infra" / "previous"
HTTPS_QUERIES = ("owa", "ews", "autodiscover")
VHOST_QUERIES = (*HTTPS_QUERIES, "tls_443")


def _v3() -> dict[str, Any]:
    f = LIB / "generic" / "exchange_endpoints.yaml"
    return load(yaml.safe_load(f.read_text(encoding="utf-8")), "shipped")


def _v2() -> dict[str, Any]:  # the shipped v2, kept as a file (never git show)
    f = PREV / "exchange_endpoints-v2.yaml"
    return load(yaml.safe_load(f.read_text(encoding="utf-8")), "shipped")


def _defaults(t: dict[str, Any]) -> dict[str, Any]:
    return {p["key"]: p.get("default") for p in t["params"]}


def _by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {x["id"]: x for x in items}


# ---------------------------------------------------------------- the template diff
def test_v3_changes_only_the_service_name_parts() -> None:
    v2, v3 = _v2(), _v3()
    assert (v2["version"], v3["version"]) == (2, 3)
    p = {x["key"]: x for x in v3["params"]}["service_name"]
    assert (p["type"], p["default"], p["max_len"]) == ("string", "", 253)
    assert [x["key"] for x in v3["params"]] == [x["key"] for x in v2["params"]] + ["service_name"]
    q2, q3 = _by_id(v2["queries"]), _by_id(v3["queries"])
    assert set(q2) == set(q3)
    for qid in q2:
        f2, f3 = q2[qid]["fields"], q3[qid]["fields"]
        if qid in VHOST_QUERIES:
            assert f3["vhost"] == {"param": "service_name"}, qid
            assert {k: v for k, v in f3.items() if k != "vhost"} == f2, qid
        else:
            assert f3 == f2, qid
    s2, s3 = _by_id(v2["sensors"]), _by_id(v3["sensors"])
    assert set(s2) == set(s3)
    for sid in s2:
        if sid in HTTPS_QUERIES:
            (c2,), (c3,) = s2[sid]["channels"], s3[sid]["channels"]
            assert c2["compute"] == {"op": "count"}
            assert c3["compute"]["op"] == "count_where"
            assert {k: v for k, v in c3.items() if k != "compute"} == {
                k: v for k, v in c2.items() if k != "compute"
            }
        else:
            assert s3[sid] == s2[sid], sid
    strip = {"version", "params", "queries", "sensors"}
    assert {k: v for k, v in v2.items() if k not in strip} == {
        k: v for k, v in v3.items() if k not in strip
    }


def test_empty_service_name_sends_exactly_v2s_requests() -> None:
    """Empty (the default) → the vhost key is dropped: every query of the snapshot is v2's, so
    no vhost check (no credential guard) and the same requests as before."""
    from netmon.infra.kinds.http_get import snapshot_has_vhost

    v2, v3 = _v2(), _v3()
    s2 = resolve.resolve(v2, _defaults(v2))
    s3 = resolve.resolve(v3, _defaults(v3))
    assert [(q["id"], q["kind"], q["fields"]) for q in s3["queries"]] == [
        (q["id"], q["kind"], q["fields"]) for q in s2["queries"]
    ]
    assert not snapshot_has_vhost(s3) and not snapshot_has_vhost(s2)


def test_service_name_set_becomes_the_vhost_and_is_checked_at_bind() -> None:
    from netmon.infra.kinds.http_get import snapshot_has_vhost

    v3 = _v3()
    snap = resolve.resolve(v3, {**_defaults(v3), "service_name": "Mail.Example.Test"})
    q = _by_id(snap["queries"])
    for qid in VHOST_QUERIES:
        assert q[qid]["fields"]["vhost"] == "mail.example.test", qid
    for qid in ("smtp_25", "smtp_587"):
        assert "vhost" not in q[qid]["fields"]
    assert all(q[x]["fields"].get("http_auth") is False for x in HTTPS_QUERIES)
    assert snapshot_has_vhost(snap)  # the NL-V 5 credential guard applies
    for bad in ("10.0.0.5", "mail.example.test:443", "https://mail.example.test", "a b", "x/y"):
        with pytest.raises(resolve.ParamError) as exc:
            resolve.resolve(v3, {**_defaults(v3), "service_name": bad})
        assert exc.value.key == "service_name" and "host name" in exc.value.message


# ---------------------------------------------------------------- the channel
def _answered(rows: list[dict[str, Any]]) -> float | None:
    ch = _by_id(_v3()["sensors"])["owa"]["channels"][0]
    return writer.compute_channel(ch, rows, {}, 0.0).value


def test_answered_counts_like_v2_for_plain_rows_and_alive_for_vhost_rows() -> None:
    assert _answered([]) == 0.0  # the query failed: no row, down as in v2
    assert _answered([{"answered": 1}]) == 1.0  # a plain answer: as v2's count
    assert _answered([{"alive": 1, "tls_ok": 1, "status_code": 302}]) == 1.0
    assert _answered([{"alive": 0, "tls_ok": 0, "tls_error": "name", "status_code": None}]) == 0.0
    assert _answered([{"alive": 0, "tls_ok": 1, "status_code": 500}]) == 0.0


# ---------------------------------------------------------------- a real TLS server
@pytest.fixture
def pki() -> Pki:
    return make_pki(VHOST, OTHER, DEVICE_NAME)


async def _owa(fields: dict[str, Any], port: int, ca_pem: str) -> Any:
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "exse01", DEVICE_NAME), {"ca_pem": ca_pem})
    try:
        q = ResolvedQuery(1, "owa", "http_get", {**fields, "port": port}, timeout_s=5.0)
        return await http_get.execute(s, q, ExecCtx())
    finally:
        await s.close()


async def test_namespace_certificate_green_only_with_the_service_name(
    pki: Pki,
    lookups: list[str],  # noqa: F811 - the fixture
    tmp_path: Path,
) -> None:
    """The server's certificate names only the namespace (VHOST), as behind a load balancer.
    Without service_name the probe fails the name check (as today, never relaxed); with it the
    probe is green over a verified connection, SNI and Host are the namespace, the socket goes to
    the device's own address and no credential is sent."""
    v3 = _v3()
    rec = Rec()
    srv = await _serve(_server_ctx(pki, VHOST, tmp_path), rec)
    try:
        plain = _by_id(resolve.resolve(v3, _defaults(v3))["queries"])["owa"]["fields"]
        r = await _owa(plain, rec.port, pki.ca_pem)
        assert r.status != "ok" and rec.hosts == []  # no GET over a mismatched name
        assert _answered(r.rows or []) == 0.0

        snap = resolve.resolve(v3, {**_defaults(v3), "service_name": VHOST})
        named = _by_id(snap["queries"])["owa"]["fields"]
        r = await _owa(named, rec.port, pki.ca_pem)
        assert r.status == "ok", r.message
        row = r.rows[0]
        assert (row["tls_ok"], row["alive"], row["status_code"]) == (1, 1, 200)
        assert _answered(r.rows) == 1.0
        assert rec.sni[-1] == VHOST and rec.hosts == [f"{VHOST}:{rec.port}"]
        assert rec.paths == ["/owa/"] and rec.authorization == []
        assert VHOST not in lookups  # the namespace is never resolved
    finally:
        srv.close()
        await srv.wait_closed()
