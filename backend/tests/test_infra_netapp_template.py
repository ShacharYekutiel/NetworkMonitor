"""[infra-S2] S2-08 the shipped `netapp_ontap` template (architecture § IT.7.4 / IT.7.7 / IT.7.8):
it loads in every file-source context and through the shipped registry; version status by date
(9.12.1 supported in its limited phase until 2028-02-28, 9.19.1 supported, 9.8 best effort, a
9.20.1 string newer, 9.10.1 best effort from 2027-02-01 with one event from the support pass);
the bind preview against each mock release (every query ok; on 9.8 `cluster_perf` is "not
supported" and `takeover_check` not present); a collection fills the sets, `days_to_full` is on
aggregates and volumes, and the `volumes_full` rollup counts a volume that has no sensor; the
"NetApp cluster" dashboard copies and renders for one cluster."""

# ruff: noqa: E501  (tables read best one case per line)
from __future__ import annotations

import copy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import text

from netmon.infra.bindings import version as ver
from netmon.runtime import Runtime
from netmon.templates import registry, schema2
from tests.conftest import make_device, requires_db
from tests.conftest_ontap import OntapMock
from tests.schema2_cases import load

FILE = (
    Path(__file__).resolve().parents[1]
    / "netmon"
    / "templates"
    / "library"
    / "netapp"
    / "netapp_ontap.yaml"
)


def _data() -> dict[str, Any]:
    return yaml.safe_load(FILE.read_text(encoding="utf-8"))


def _extract(query_id: str, variant: int | None = None) -> list[dict[str, Any]]:
    from netmon.infra.kinds import rest_get

    q = next(q for q in _data()["queries"] if q["id"] == query_id)
    v = q["variants"][variant] if variant is not None else q
    fields = {k: v[k] for k in ("path", "select", "rows", "extract", "login")}
    return rest_get.validate_fields(fields, "q").fields["extract"]


@pytest.mark.parametrize("variant", [0, 1])
def test_volume_labels_are_svm_qualified_and_flexgroups_name_every_tier(variant: int) -> None:
    """Lead follow-up on S2-08: a name is unique per SVM (volumes, LUNs, LIFs) or per node
    (ports) only, so the set labels are `svm:name` / `node:name` (the set key stays the uuid);
    a FlexGroup's local tiers are all listed."""
    from netmon.infra.kinds import rest_get

    ex = _extract("volumes", variant)
    recs = [
        {"uuid": "u1", "name": "vol1", "svm": {"name": "svm1"}, "aggregates": [{"name": "aggr1_n1"}]},
        {"uuid": "u2", "name": "vol1", "svm": {"name": "svm2"},
         "aggregates": [{"name": "aggr1_n1"}, {"name": "aggr1_n2"}]},
    ]  # fmt: skip
    rows = [rest_get.extract_row(r, ex, 1024) for r in recs]
    assert [r["full_name"] for r in rows] == ["svm1:vol1", "svm2:vol1"]
    assert [r["name"] for r in rows] == ["vol1", "vol1"]
    assert [r["aggregates"] for r in rows] == ["aggr1_n1", "aggr1_n1,aggr1_n2"]


def test_set_labels_and_keys() -> None:
    from netmon.infra.kinds import rest_get

    sets = {s["id"]: s for s in _data()["instance_sets"]}
    for sid in ("volumes", "luns", "lifs", "ports"):
        assert (sets[sid]["key"], sets[sid]["label"]) == ("uuid", "full_name"), sid
        assert "name" in sets[sid]["attributes"], sid
    lun = rest_get.extract_row(
        {"name": "/vol/v1/lun1", "svm": {"name": "svm2"}}, _extract("luns"), 1024
    )
    lif = rest_get.extract_row({"name": "data1", "svm": {"name": "svm1"}}, _extract("lifs"), 1024)
    port = rest_get.extract_row({"name": "e0a", "node": {"name": "n2"}}, _extract("ports"), 1024)
    assert (lun["full_name"], lif["full_name"], port["full_name"]) == (
        "svm2:/vol/v1/lun1",
        "svm1:data1",
        "n2:e0a",
    )


def test_cluster_scoped_lifs_are_kept() -> None:
    """Owner finding (9.12.1P5, 2026-12-07): "19 rows → 10 items: 9 are missing a name or key" —
    cluster / node-management / intercluster LIFs have no `svm`, so the `svm:name` label was null
    and the bind preview / set sync dropped them. The key stays the LIF uuid (SVM LIF instances
    keep their key and history); an SVM-less LIF is labelled by its name alone."""
    from netmon.infra.kinds import rest_get
    from netmon.infra.sets import plan

    t = load(_data(), "shipped")
    spec = next(s for s in t["instance_sets"] if s["id"] == "lifs")
    assert (spec["key"], spec["label"]) == ("uuid", "full_name")
    ex = _extract("lifs")
    recs = [
        {"uuid": "u-data1", "name": "svm1_data1", "svm": {"name": "svm1"}, "state": "up",
         "enabled": True, "location": {"is_home": True}},
        {"uuid": "u-clus1", "name": "n1_clus1", "state": "up", "enabled": True,
         "location": {"is_home": True}},
        {"uuid": "u-icl1", "name": "n2_icl1", "state": "down", "enabled": True,
         "location": {"is_home": True}},
        {"uuid": "u-cmgmt", "name": "cluster_mgmt", "state": "up", "enabled": True,
         "location": {"is_home": False}},
    ]  # fmt: skip
    failed: dict[str, int] = {}
    rows = [rest_get.extract_row(r, ex, 1024, failed) for r in recs]
    assert failed == {}  # no "could not be converted" note any more
    assert [r["full_name"] for r in rows] == [
        "svm1:svm1_data1",
        "n1_clus1",
        "n2_icl1",
        "cluster_mgmt",
    ]
    assert [r["svm"] for r in rows] == ["svm1", None, None, None]
    dropped, kept = plan.classify(spec, rows)
    assert dropped == {"duplicate_key": 0, "missing_key": 0, "excluded": 0}
    assert {c.key for c in kept} == {"u-data1", "u-clus1", "u-icl1", "u-cmgmt"}
    # the rollups see them: "LIFs down" / "LIFs not home"
    rolls = {r["id"]: r for r in t["rollups"]}
    assert rolls["lifs_down"]["set"] == rolls["lifs_not_home"]["set"] == "lifs"


# ------------------------------------------------- takeover_check per release (owner, 9.12.1P5)
def _takeover_variants() -> list[dict[str, Any]]:
    t = load(_data(), "shipped")
    return next(q for q in t["queries"] if q["id"] == "takeover_check")["variants"]


@pytest.mark.parametrize(
    ("detected", "status", "want"),
    [
        ("9.19.1", "supported", 0),
        ("9.14.1", "supported", 0),
        ("9.13.1", "supported", 1),  # appearance release unverified: the documented fields
        ("9.12.1", "supported", 1),  # the owner's 9.12.1P5 refused ha.takeover_check
        ("9.8", "best_effort", 1),
        ("9.6", "best_effort", 1),
        ("9.5", "best_effort", None),  # below the template's floor: not run
        ("9.20.1", "newer", 0),
        (None, "unknown", 0),
    ],
)
def test_takeover_check_variant_by_version(
    detected: str | None, status: str, want: int | None
) -> None:
    v = _takeover_variants()
    assert [x["when"]["version"] for x in v] == [">=9.14.1", ">=9.6"]
    assert "ha.takeover_check.takeover_possible" in v[0]["fields"]["select"]
    assert not [f for f in v[1]["fields"]["select"] if "takeover_check" in f]
    parsed = schema2.parse_version(detected) if detected else None
    assert ver.choose_variant(v, parsed, None, status) == want


def test_takeover_check_older_variant_mapping() -> None:
    """`ha.takeover.state` (documented 9.6+; read fine on the owner's 9.12.1P5) → takeover_possible:
    not_possible → false, not_attempted → true; a takeover under way / done / failed is the
    nodes set's Takeover channel, so null here (no second alarm, no false "possible")."""
    from netmon.infra.kinds import rest_get

    ex = _extract("takeover_check", 1)
    got = {}
    for state in ("not_possible", "not_attempted", "in_progress", "in_takeover", "failed", None):
        rec: dict[str, Any] = {"uuid": "u", "name": "n1", "ha": {"enabled": True}}
        if state is not None:
            rec["ha"]["takeover"] = {"state": state}
        got[state] = rest_get.extract_row(rec, ex, 1024)["takeover_possible"]
    assert got == {
        "not_possible": False,
        "not_attempted": True,
        "in_progress": None,
        "in_takeover": None,
        "failed": None,
        None: None,
    }
    # the newer variant reads the check itself
    new = rest_get.extract_row(
        {"uuid": "u", "name": "n1", "ha": {"takeover_check": {"takeover_possible": False}}},
        _extract("takeover_check", 0),
        1024,
    )
    assert new["takeover_possible"] is False
    # the rollup counts the same field whichever variant ran
    t = load(_data(), "shipped")
    roll = next(r for r in t["rollups"] if r["id"] == "takeover_not_possible")
    assert roll["set"] == "takeover"
    assert roll["channels"][0]["compute"]["where"] == [
        {"field": "takeover_possible", "op": "equals", "value": False}
    ]


# ------------------------------------------------------------------ loading
@pytest.mark.parametrize("source", ["shipped", "user", "community"])
def test_loads_in_every_file_source(source: str) -> None:
    t = load(copy.deepcopy(_data()), source)
    assert t["id"] == "netapp_ontap" and t["requires"] == {
        "source": "storage_api",
        "feature": "infra_storage",
    }
    assert t["verified"] is False and t["best_effort_below"] == "9.6"
    assert t["coverage_note"]["en"].startswith(
        "Dates from NetApp's support-dates knowledge-base article"
    )
    assert len(t["support_phases"]) == 14
    for q in t["queries"]:
        assert q["source"] == "storage_api"
        for v in q["variants"] or []:
            assert v["verified"] is False
    q = {x["id"]: x for x in t["queries"]}
    assert [v["when"]["version"] for v in q["volumes"]["variants"]] == [">=9.10.1", ">=9.6"]
    assert [v["when"]["version"] for v in q["cluster_perf"]["variants"]] == [">=9.10.1"]
    assert q["ems"]["events"]["prefix"] == "EMS" and q["ems"]["fields"]["cursor"]["param"] == "time"
    sets = {s["id"]: s for s in t["instance_sets"]}
    for sid in ("aggregates", "volumes"):
        assert "days_to_full" in [c["key"] for c in sets[sid]["sensor"]["channels"]], sid
    assert sets["volumes"]["purge_missing"] and sets["volumes"]["max"] == 500
    assert "purge_missing" not in sets["nodes"]
    assert [d["id"] for d in t["dashboards"]] == ["cluster"]


def test_shipped_registry_holds_it() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert "netapp_ontap" in {t["id"] for t in reg.service_templates}, reg.errors
    assert not [e for e in reg.errors if "netapp" in str(e)]
    # owner round §5: a cluster is also a storage array; `service` (design § 3.3, the S2 stop's
    # device) stays first, so it is the kind proposed for a device of no / another kind
    t = next(t for t in reg.service_templates if t["id"] == "netapp_ontap")
    assert t["applies_to"] == {"infra_kind": ["service", "storage"]}


@pytest.mark.parametrize(
    ("detected", "today", "status"),
    [
        ("9.12.1", date(2026, 12, 3), "supported"),  # limited support until 2028-02-28
        ("9.12.1", date(2028, 2, 28), "supported"),
        ("9.12.1", date(2028, 2, 29), "best_effort"),
        ("9.19.1", date(2026, 12, 3), "supported"),
        ("9.10.1", date(2027, 1, 31), "supported"),
        ("9.10.1", date(2027, 2, 1), "best_effort"),
        ("9.9.1", date(2026, 12, 3), "best_effort"),
        ("9.8", date(2026, 12, 3), "best_effort"),
        ("9.5", date(2026, 12, 3), "best_effort"),
        ("9.20.1", date(2026, 12, 3), "newer"),
    ],
)
def test_version_status_by_date(detected: str, today: date, status: str) -> None:
    t = load(_data(), "shipped")
    assert ver.version_status(t, schema2.parse_version(detected), today, ver.phases_of(t)) == status


def test_support_view_names_the_limited_phase() -> None:
    t = load(_data(), "shipped")
    sup = ver.support(ver.phases_of(t), schema2.parse_version("9.12.1"), date(2026, 12, 3), 90)
    assert sup is not None and sup["phase"] == "limited" and sup["phase_ends"] == "2028-02-28"


# ------------------------------------------------------------------ against the mock
@pytest.fixture
async def storage(rt: Runtime, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


async def _cluster(admin: httpx.AsyncClient, mock: OntapMock, name: str) -> int:
    d = await make_device(admin, name=name, host=mock.host, infra_kind="service")
    cred = {
        "username": mock.username("ro"),
        "password": mock.password,
        "port": mock.port,
        "verify_tls": True,
        "ca_pem": mock.ca_pem,
    }
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/storage_api", json={"credentials": cred}
    )
    assert r.status_code == 200, r.text
    return int(d["id"])


EXPECTED = {"9.8": "best_effort", "9.12.1": "supported", "9.19.1": "supported"}


@requires_db
@pytest.mark.parametrize("release", list(EXPECTED))
async def test_bind_preview_per_release(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock_factory: Any, release: str
) -> None:
    mock = ontap_mock_factory(release=release)
    dev = await _cluster(storage, mock, f"ontap-{release}")
    t0 = datetime.now(UTC)
    r = await storage.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "netapp_ontap", "dry_run": True}
    )
    assert r.status_code == 200, r.text
    assert (datetime.now(UTC) - t0).total_seconds() < 60
    p = r.json()
    assert (p["detected_version"], p["version_status"]) == (release, EXPECTED[release]), p
    st = {q["id"]: (q["status"], q.get("message"), q["rows"]) for q in p["queries"]}
    # takeover_check: the older variant (ha.takeover.state) on 9.8 and 9.12.1, never a 400
    want_not_ok = {"cluster_perf"} if release == "9.8" else set()
    assert {k for k, v in st.items() if v[0] != "ok"} == want_not_ok, st
    assert st["takeover_check"][2] == 2, st["takeover_check"]
    if release == "9.8":
        assert st["cluster_perf"][0] == "unsupported_version"
    assert not [e for e in mock.log() if "takeover_check" in e["query"] and e["status"] != 200], (
        mock.log()
    )
    assert st["volumes"][2] == 40 and st["disks"][2] == 24 and st["ems"][2] >= 0
    assert {log["method"] for log in mock.log()} == {"GET"}
    async with rt.sessionmaker() as s:  # a dry run stores nothing
        n = (
            await s.execute(
                text("SELECT count(*) FROM template_bindings WHERE device_id = :d"), {"d": dev}
            )
        ).scalar_one()
    assert n == 0


@requires_db
async def test_support_pass_event_for_9_10_1(rt: Runtime, storage: httpx.AsyncClient) -> None:
    """A 9.10.1 binding read on 2027-02-01 (the day after its limited support ended): best
    effort by date alone, one `infra_binding_version` event."""
    from netmon.infra.bindings import service as svc
    from netmon.templates import registry as reg

    d = await make_device(storage, name="ontap-old", host="192.0.2.50", infra_kind="service")
    t = reg.current().service_by_id["netapp_ontap"]
    snap = svc.snapshot_or_error(
        t, {"ems_exclude": [], "lag_warning_s": 86400, "lag_down_s": 172800}, 10_000_000
    )
    import json

    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, template_source, "
                "resolved, resolved_digest, detected_version, version_status) VALUES (:d, 'netapp_ontap', 1, "
                "'builtin', CAST(:r AS jsonb), repeat('a', 64), '9.10.1', 'supported')"
            ),
            {"d": d["id"], "r": json.dumps(snap)},
        )
        await s.commit()
    async with rt.sessionmaker() as s:
        evs = await svc.support_pass(s, rt, datetime(2027, 1, 31, 12, tzinfo=UTC))
        assert evs == []
        evs = await svc.support_pass(s, rt, datetime(2027, 2, 1, 12, tzinfo=UTC))
        await s.commit()
    assert (
        len(evs) == 1
        and "out of vendor support" in evs[0].message
        and "limited ended 2027-01-31" in evs[0].message
    )
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text("SELECT version_status FROM template_bindings WHERE device_id = :d"),
                {"d": d["id"]},
            )
        ).scalar_one()
    assert st == "best_effort"


@requires_db
async def test_collection_sets_rollup_and_dashboard(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock: OntapMock
) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    dev = await _cluster(storage, ontap_mock, "ontap-dash")
    r = await storage.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "netapp_ontap", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = r.json()["id"]
    # a small sensor cap on volumes: the rollup still counts the volumes left without a sensor
    sets = (await storage.get(f"/api/bindings/{binding}/sets")).json()["items"]
    vol = next(s for s in sets if s["set_key"] == "volumes")
    r = await storage.patch(f"/api/infra/sets/{vol['id']}", json={"max_instances": 2})
    assert r.status_code == 200, r.text
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    rt.features.values["dashboards"] = True
    try:
        for _ in range(3):  # inventory, then sets sync, then the rollups over the rows
            await c.reload()
            await c.idle()
            now[0] += 4000
            await c.reload()
            await c.run_due()
            await c.writer.flush()
            await rt.drain()
        async with rt.sessionmaker() as s:
            rows = {
                r.set_key: r.n
                for r in await s.execute(
                    text(
                        "SELECT s.set_key, count(i.id) AS n FROM infra_instance_sets s LEFT JOIN infra_instances i "
                        "ON i.set_id = s.id WHERE s.binding_id = :b GROUP BY 1"
                    ),
                    {"b": binding},
                )
            }
            sensors = {
                r.name: dict(r._mapping)  # noqa: SLF001
                for r in await s.execute(
                    text("SELECT name, status, status_message FROM sensors WHERE device_id = :d"),
                    {"d": dev},
                )
            }
        assert rows["volumes"] == 40 and rows["aggregates"] == 4 and rows["nodes"] == 2, rows
        # 8 SVM LIFs + 9 cluster-scoped (cluster, node management, intercluster, cluster_mgmt)
        assert rows["disks"] == 24 and rows["lifs"] == 17 and rows["snapmirror"] == 3, rows
        async with rt.sessionmaker() as s:
            labels = {
                (r.set_key, r.label): r.attributes
                for r in await s.execute(
                    text(
                        "SELECT s.set_key, i.label, i.attributes FROM infra_instances i "
                        "JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.binding_id = :b"
                    ),
                    {"b": binding},
                )
            }
        by_set: dict[str, list[str]] = {}
        for sk, label in labels:
            by_set.setdefault(sk, []).append(label)
        for sk in ("volumes", "luns"):
            assert all(label.split(":", 1)[0].startswith("svm") for label in by_set[sk]), by_set[sk]
        svm_lifs = [label for label in by_set["lifs"] if ":" in label]
        assert len(svm_lifs) == 8 and all(x.startswith("svm") for x in svm_lifs), by_set["lifs"]
        assert {"qa-cluster-01-n1_clus1", "qa-cluster-01-n2_icl1", "cluster_mgmt"} <= set(
            by_set["lifs"]
        ), by_set["lifs"]
        # the cluster-scoped LIFs count in the rollups: one is down, one is not home
        assert sensors["LIFs down"]["status"] == "down", sensors["LIFs down"]
        assert sensors["LIFs not home"]["status"] == "warning", sensors["LIFs not home"]
        assert all(":" in label for label in by_set["ports"]), by_set["ports"]
        assert ("volumes", "svm1:vol_svm1_001") in labels
        assert labels[("volumes", "svm1:vol_svm1_001")]["aggregates"] == "aggr2_n1"
        vol_sensors = [n for n in sensors if n.startswith("Volume ")]
        assert len(vol_sensors) == 2, vol_sensors  # capped
        # finding 9 (verify): the instance sensors' iops / latency_ms channels read the query's
        # row (executor.rollup_row = the raw row + the attributes), not only the set's
        # `attributes`, so they get values although iops / latency_ms are not attributes
        async with rt.sessionmaker() as s:
            perf = {
                (r.name, r.key): r.last_value
                for r in await s.execute(
                    text(
                        "SELECT s.name, c.key, c.last_value FROM sensor_channels c "
                        "JOIN sensors s ON s.id = c.sensor_id WHERE s.device_id = :d "
                        "AND c.key IN ('iops', 'latency_ms') "
                        "AND (s.name LIKE 'Volume %' OR s.name LIKE 'Local tier %')"
                    ),
                    {"d": dev},
                )
            }
        assert perf and all(v is not None for v in perf.values()), perf
        assert {n.split(" ")[0] for n, _ in perf} == {"Volume", "Local"}, perf
        full = sensors["Volumes nearly full"]
        assert full["status"] == "down", full  # two volumes above 95 %, with or without a sensor
        assert sensors["Broken disks"]["status"] == "down"
        assert sensors["SnapMirror unhealthy"]["status"] == "down"
        r = await storage.get("/api/device-templates/netapp_ontap/dashboards")
        assert r.status_code == 200, r.text
        assert [d["id"] for d in r.json()["items"]] == ["cluster"]
        r = await storage.post(
            "/api/device-templates/netapp_ontap/dashboards/cluster/copy",
            json={"owner": {"kind": "personal"}},
        )
        assert r.status_code == 201, r.text
        dash = r.json()
        r = await storage.post(
            f"/api/dashboards/{dash['id']}/data", json={"variables": {"cluster": binding}}
        )
        assert r.status_code == 200, r.text
        w = r.json()["widgets"]
        assert w["volumes"]["state"] == "ok" and w["volumes"]["data"]["total"] == 40, w["volumes"]
        assert w["aggregates"]["state"] == "ok" and w["aggregates"]["data"]["total"] == 4
        assert (
            w["disks_broken"]["state"] == "ok"
            and w["disks_broken"]["data"]["channel"]["value"] >= 1
        )
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("dashboards", None)


def _upgrade(prev_file: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    from types import SimpleNamespace

    from netmon.infra.bindings import resolve, upgrade

    prev = Path(__file__).resolve().parent / "fixtures/templates_infra/previous" / prev_file
    old = load(yaml.safe_load(prev.read_text(encoding="utf-8")), "shipped")
    params = {p["key"]: p.get("default") for p in old["params"]}
    b = SimpleNamespace(
        id=1, resolved=resolve.resolve(old, params), params=params,
        template_version=old["version"], upgrade=None,
    )  # fmt: skip
    new = load(_data(), "shipped")
    pv, _snap = upgrade.preview(b, [], new)
    return old, new, pv


QUIET = ("sensors_added", "sensors_unfed", "thresholds_changed", "sets_added", "sets_changed",
         "views_changed", "dashboards_changed", "params_added", "params_removed", "params_changed")  # fmt: skip


def test_upgrade_from_v2_changes_takeover_check_and_lifs_only() -> None:
    """The template bumps of the 9.12.1P5 round (v3: takeover_check variants; v4: the LIF label
    of a cluster-scoped LIF): a v2 binding's upgrade changes those two queries and nothing else
    — no sensor unfed, no threshold, set, view, dashboard or param changed."""
    old, new, pv = _upgrade("netapp_ontap-v2.yaml")
    assert (old["version"], new["version"]) == (2, 4)
    assert sorted(pv["queries_changed"], key=lambda x: x["id"]) == [
        {"id": "lifs", "change": "changed"},
        {"id": "takeover_check", "change": "changed"},
    ]
    for k in QUIET:
        assert pv[k] == [], (k, pv[k])


def test_upgrade_from_v3_changes_lifs_only() -> None:
    old, new, pv = _upgrade("netapp_ontap-v3.yaml")
    assert (old["version"], new["version"]) == (3, 4)
    assert pv["queries_changed"] == [{"id": "lifs", "change": "changed"}]
    for k in QUIET:
        assert pv[k] == [], (k, pv[k])


@requires_db
async def test_ems_failing_does_not_put_the_cluster_sensor_in_error(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock: OntapMock
) -> None:
    """Owner finding 7 (9.12.1P5): the "Cluster" sensor showed EMS's error (the 400 on the time
    filter). Cause: a job whose queries were served from the result cache except EMS ran EMS
    alone; it failed, so the job's outcome was `failed` with EMS's message, the cached `about`
    result was appended to that failed result and every target — the Cluster sensor too — read
    "No data: collection failed (<EMS's error>)". One failing query must not put an unrelated
    sensor in error: the Cluster sensor stays up, only the EMS sensor is down."""
    from netmon.infra.collector.runtime import InfraCollector

    dev = await _cluster(storage, ontap_mock, "ontap-ems-fail")
    r = await storage.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "netapp_ontap", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = r.json()["id"]
    ontap_mock.set_faults({"fault": "unavailable", "path": "/api/support/ems/events"})
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c

    async def sensors() -> dict[str, dict[str, Any]]:
        async with rt.sessionmaker() as s:
            return {
                r.name: dict(r._mapping)  # noqa: SLF001
                for r in await s.execute(
                    text("SELECT name, status, status_message FROM sensors WHERE device_id = :d"),
                    {"d": dev},
                )
            }

    try:
        for _ in range(2):  # every query once (the sensors exist after the first sync)
            await c.reload()
            await c.idle()
            now[0] += 4000
            await c.reload()
            await c.run_due()
            await c.writer.flush()
            await rt.drain()
        assert (await sensors())["Cluster"]["status"] == "up"
        # a job of every unit of the binding within the cache's life: all but EMS are cached
        units = [u for u in c.plan.units.values() if u.binding_id == binding]
        gk = (units[0].device_id, units[0].source)
        result = await c._collect(gk, units)  # noqa: SLF001
        st = {x.query_id: x.status for x in result.results}
        assert st["about"] == "ok" and st["ems"] == "error", st
        assert result.outcome == "partial", (result.outcome, result.error)
        await c._enqueue(gk, units, result)  # noqa: SLF001
        await c.writer.flush()
        await rt.drain()
        got = await sensors()
        assert got["Cluster"]["status"] == "up", got["Cluster"]
        assert "503" not in (got["Cluster"]["status_message"] or ""), got["Cluster"]
        assert got["EMS events"]["status"] == "down", got["EMS events"]
        assert "503" in got["EMS events"]["status_message"], got["EMS events"]
        # finding 8: the message in both languages (the server's detail verbatim)
        r = await storage.get(f"/api/sensors?device_id={dev}")
        assert r.status_code == 200, r.text
        body = r.json()
        items = body["items"] if isinstance(body, dict) else body
        ems = next(x for x in items if x["name"] == "EMS events")
        assert ems["status_message_l10n"]["en"] == ems["status_message"]
        assert ems["status_message_l10n"]["he"].startswith("השאילתה נכשלה ("), ems
        assert "503" in ems["status_message_l10n"]["he"]
    finally:
        ontap_mock.clear_faults()
        rt.infra_collector = old
        await c.end()
