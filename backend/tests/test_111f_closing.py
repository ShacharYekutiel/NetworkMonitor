"""[1.11 F] Stage F closing items: the stable codes of the system's own messages (sensors and
events), the empty / collector `requires.feature` edge cases, the dashboard import wording, the
`/api/flows` top-list limit as a setting (design-1.11 §9) and the stage E collector details in
Hebrew."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from netmon.services import status_codes as sc
from tests.conftest import make_device, make_sensor, requires_db

ROOT = Path(__file__).resolve().parents[2]


# ================================================================ the codes table
def test_every_writer_constant_is_the_registry_text() -> None:
    """The writers keep their own constants; each one is exactly the text the code is read from."""
    from netmon.cloud import sensor as cloud_sensor
    from netmon.configbackup import runner as cb
    from netmon.infra import collectors, holds
    from netmon.infra.bindings import service as bsvc
    from netmon.infra.collector import cluster
    from netmon.infra.collector import runtime as crt
    from netmon.infra.inventory import conditions
    from netmon.ingest import event_sensors as es
    from netmon.links import nested
    from netmon.newdev import service as nd
    from netmon.poller.checks import snmp_interface as si
    from netmon.services import template_sync as ts
    from netmon.templates import apply

    pairs = {
        "sync_missing": ts.MISSING_MESSAGE,
        "sync_back": ts.BACK_MESSAGE,
        "apply_gone": apply.GONE,
        "apply_back": apply.BACK,
        "include_gone": nested.MESSAGE,
        "include_back": nested.BACK,
        "area_switch_removed": holds.HELD_MESSAGE,
        "binding_paused": bsvc.PAUSED_MESSAGE,
        "cmdlets_off": crt.CMDLETS_OFF_MESSAGE,
        "cluster_no_members": cluster.NO_MEMBERS_MESSAGE,
        "condition_off": conditions.OFF_MESSAGE,
        "if_wrap32": si.WRAP_MESSAGE,
        "events_off": es.OFF_MESSAGE,
        "flap_off": es.FLAP_OFF_MESSAGE,
        "cleared_by_admin": es.CLEARED_MESSAGE,
        "idle_trap": es.IDLE_MESSAGES["trap"],
        "idle_syslog": es.IDLE_MESSAGES["syslog"],
        "idle_port_flap": es.IDLE_MESSAGES["port_flap"],
        "idle_config_backup": es.IDLE_MESSAGES["config_backup"],
        "idle_new_mac": es.IDLE_MESSAGES["new_mac"],
        "config_backup_off": cb.OFF_MESSAGE,
        "newdev_off": nd.OFF_MESSAGE,
    }
    for code, const in pairs.items():
        assert sc.text(code) == const, code
    for c in collectors.LABELS:
        assert sc.code_of(collectors.off_message(c)) == {
            "code": "collector_off",
            "params": {"collector": collectors.LABELS[c]},
        }
    msg = si.blocked_message("Gi1/0/3", 12, 7)
    assert sc.code_of(msg, "snmp_interface") == {
        "code": "if_repoint_blocked",
        "params": {"name": "Gi1/0/3", "new": 12, "old": 7},
    }
    assert sc.code_of(msg, "http") is None  # a type-bound text is never read off another type
    assert cloud_sensor.NAMES == sc.CLOUD_NOUNS


def test_frontend_english_is_the_stored_text() -> None:
    """`statusMessages.<code>` in en.json says exactly what the server stores (the UI uses a code
    only while its English is the shown message); he.json has every key."""
    en = json.loads((ROOT / "frontend/src/i18n/locales/en.json").read_text())["statusMessages"]
    he = json.loads((ROOT / "frontend/src/i18n/locales/he.json").read_text())["statusMessages"]
    for code, stored in sc.all_codes().items():
        want = re.sub(
            r"\{(\w+)\}",
            lambda m: "{{" + ("resource_type" if m.group(1) == "noun" else m.group(1)) + "}}",
            stored,
        )
        assert en[code] == want, code
        assert isinstance(he.get(code), str) and he[code], code
    assert en["cloudNoun"] == sc.CLOUD_NOUNS and set(he["cloudNoun"]) == set(sc.CLOUD_NOUNS)


def test_codes_read_back_and_type_scope() -> None:
    assert sc.code_of("No longer present on the device") == {"code": "sync_missing", "params": {}}
    assert sc.code_of("No longer present on the device: paused")["code"] == "apply_gone"  # type: ignore[index]
    assert sc.code_of("Timed out") is None and sc.code_of("") is None and sc.code_of(None) is None
    stale = (
        "web (tgw-attach-1): available (may be out of date: the last inventory refresh could "
        "not read attachments)"
    )
    assert sc.code_of(stale, "cloud_resource_state") == {
        "code": "cloud_state_stale",
        "params": {
            "label": "web (tgw-attach-1)",
            "state": "available",
            "resource_type": "tgw_attachment",
        },
    }
    assert sc.code_of("vpn-a: available (tunnels up: 0 of 2)", "cloud_resource_state")[
        "params"
    ] == {  # type: ignore[index]
        "label": "vpn-a",
        "state": "available",
        "up": 0,
        "total": 2,
    }
    # "<label>: <state>" is the cloud sensor's only: an HTTP sensor's "x: y" has no code
    assert sc.code_of("vpn-a: available", "http") is None
    assert sc.code_of("Receiving traps", "syslog") is None


def test_event_codes() -> None:
    assert sc.event_code("status_change", "Present on the device again") == {
        "code": "sync_back",
        "params": {},
    }
    assert sc.event_code("status_change", "Timed out") is None
    names = "Gi1/0/1, Gi1/0/2"
    msg = f"Template HPE switch on core-sw: 1 added, 2 followed their renumbered row ({names})"
    assert sc.event_code("infra_sync", msg) == {
        "code": "sync_summary",
        "params": {
            "template": "HPE switch",
            "device": "core-sw",
            "parts": [
                {"code": "part_added", "params": {"count": 1}},
                {"code": "part_moved", "params": {"count": 2, "names": names}},
            ],
        },
    }
    # the same text under another kind, or with an unknown part: no code
    assert sc.event_code("system", msg) is None
    assert sc.event_code("infra_sync", "Template a on b: 2 added, 1 something else") is None
    from netmon.links import nested

    nmsg = nested.event_text(
        {"id": "p", "name": {"en": "Parent"}},
        "dev1",
        {"removed": [{"template_id": "child_a", "sensors": [1, 2]}], "back": []},
    )
    assert sc.event_code("system", nmsg) == {
        "code": "include_summary",
        "params": {
            "template": "Parent",
            "device": "dev1",
            "parts": [{"code": "part_not_included", "params": {"template": "child_a", "count": 2}}],
        },
    }


def test_stage_e_details_in_hebrew() -> None:
    from netmon.infra import sensor_texts

    l10n = sensor_texts.status_message_l10n(
        "No data: collection failed (No SSH answer from 192.0.2.7:22)"
    )
    assert l10n == {
        "en": "No data: collection failed (No SSH answer from 192.0.2.7:22)",
        "he": "אין נתונים: האיסוף נכשל (אין תשובת SSH מ-192.0.2.7:22)",
    }
    l10n = sensor_texts.status_message_l10n("Access denied (the BMC refused the login (401))")
    assert l10n is not None and l10n["he"] == "הגישה נדחתה (בקר ה-BMC דחה את ההתחברות (401))"
    # a target's own text stays verbatim
    l10n = sensor_texts.status_message_l10n("Query failed (cat: /proc/x: No such file)")
    assert l10n is not None and l10n["he"].endswith("(cat: /proc/x: No such file)")


# ================================================================ requires.feature edge cases
def test_empty_feature_needs_nothing_and_collector_counts() -> None:
    from netmon.dashboards import transfer
    from netmon.infra.safety import summary
    from netmon.services.features import FeatureManager

    f = FeatureManager.__new__(FeatureManager)  # the toggles only, no runtime
    f.values = {}
    assert f.enabled("") is True  # an empty `requires.feature` needs nothing
    assert f.enabled("infra_servers") is True  # a retired area: always available
    assert f.enabled("linux_ssh") is False
    infra = transfer.Infra(
        templates={
            "t_empty": {"name": {"en": "E"}, "requires": {"source": "x", "feature": ""}},
            "t_area": {
                "name": {"en": "A"},
                "requires": {"source": "x", "feature": "infra_servers"},
            },
            "t_coll": {
                "name": {"en": "L"},
                "requires": {"source": "ssh", "feature": "infra_servers", "collector": "linux_ssh"},
            },
        },
        feature_on=f.enabled,
    )
    definition = {
        "widgets": [
            {"id": f"w_{tid}", "bind": {"view": {"template": tid, "view": "v"}}}
            for tid in ("t_empty", "t_area", "t_coll")
        ]
    }
    got = {t["template"]: t["state"] for t in transfer.preview_templates(definition, {}, infra)}
    assert got == {"t_empty": "available", "t_area": "available", "t_coll": "feature_off"}
    lines = transfer.warnings_l10n(
        [], [{"template": "t", "state": "feature_off", "widgets": ["w"]}]
    )
    assert lines == [
        {
            "en": "1 widget needs a feature that is OFF (Settings › Features)",
            "he": "רכיב אחד דורש תכונה כבויה (הגדרות › תכונות)",
        }
    ]
    from netmon.templates import registry

    tpl = registry.current().service_by_id["linux_server"]
    assert summary(tpl, "builtin")["features_required"] == ["linux_ssh"]
    assert (
        summary(registry.current().service_by_id["windows_server"], "builtin")["features_required"]
        == []
    )


# ================================================================ API: codes in the answers
@requires_db
async def test_api_carries_the_codes(rt: Runtime, admin: httpx.AsyncClient) -> None:
    dev = await make_device(admin, name="core-sw")
    s = await make_sensor(admin, dev["id"], "ping", name="p1")
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE sensors SET status = 'paused', status_message = :m WHERE id = :i"
            ),  # a 1.10 row: the stored English text only
            {"m": "No longer present on the device", "i": s["id"]},
        )
        await session.execute(
            text(
                "INSERT INTO events (time, kind, message, sensor_id, device_id, old_status, "
                "new_status) VALUES (now(), 'status_change', :m, :s, :d, 'up', 'paused')"
            ),
            {"m": "No longer present on the device", "s": s["id"], "d": dev["id"]},
        )
        await session.commit()
    one = (await admin.get(f"/api/sensors/{s['id']}")).json()
    assert one["status_message"] == "No longer present on the device"  # unchanged for the API
    assert one["status_message_code"] == {"code": "sync_missing", "params": {}}
    listed = (await admin.get("/api/sensors", params={"device_id": dev["id"]})).json()
    items = listed["items"] if isinstance(listed, dict) else listed
    assert [x["status_message_code"] for x in items] == [{"code": "sync_missing", "params": {}}]
    evs = (await admin.get("/api/events", params={"kind": "status_change"})).json()
    evs = evs["items"] if isinstance(evs, dict) else evs
    mine = [e for e in evs if e["sensor_id"] == s["id"]]
    assert mine and mine[0]["message_code"] == {"code": "sync_missing", "params": {}}
    from tests.test_2b3_ingest import features

    await features(admin, timeline=True)
    tl = (await admin.get(f"/api/devices/{dev['id']}/timeline")).json()
    coded = [i for i in tl["items"] if i.get("message") == "No longer present on the device"]
    assert coded and coded[0]["message_code"] == {"code": "sync_missing", "params": {}}
    other = await make_sensor(admin, dev["id"], "ping", name="p2")
    two = (await admin.get(f"/api/sensors/{other['id']}")).json()
    # a message that is no system text: no key at all (a 1.10 answer stays as it was)
    assert "status_message_code" not in two


# ================================================================ /api/flows limit setting
TOPS = (
    "/api/flows/top/talkers",
    "/api/flows/top/applications",
    "/api/flows/top/conversations",
    "/api/flows/series",
)


@requires_db
async def test_flows_top_limit_is_a_setting(rt: Runtime, admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"feature_flows_enabled": True})
    assert r.status_code == 200, r.text
    st = (await admin.get("/api/settings")).json()
    assert st["flow_top_limit_max"] == 100  # the old fixed bound is the default
    for path in TOPS:
        assert (await admin.get(path, params={"limit": 100})).status_code == 200, path
        r = await admin.get(path, params={"limit": 101})
        assert r.status_code == 422, path
        assert "flow_top_limit_max" in r.text
    r = await admin.put("/api/settings", json={"flow_top_limit_max": 400})
    assert r.status_code == 200, r.text
    for path in TOPS:
        assert (await admin.get(path, params={"limit": 400})).status_code == 200, path
        assert (await admin.get(path, params={"limit": 401})).status_code == 422, path
    for bad in (9, 5001):
        r = await admin.put("/api/settings", json={"flow_top_limit_max": bad})
        assert r.status_code == 422, bad
    assert (await admin.get("/api/settings")).json()["flow_top_limit_max"] == 400


@pytest.mark.parametrize("limit", [0, -1])
@requires_db
async def test_flows_limit_floor_unchanged(
    rt: Runtime, admin: httpx.AsyncClient, limit: Any
) -> None:
    await admin.put("/api/settings", json={"feature_flows_enabled": True})
    assert (await admin.get(TOPS[0], params={"limit": limit})).status_code == 422


class _RecordingBind:
    """A stand-in for the migration's connection: records every `message` the event writers
    insert (the real code path of the migrations, no database)."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def execute(self, _sql: object, params: object = None) -> object:
        if isinstance(params, dict) and "m" in params:
            self.messages.append(str(params["m"]))

        class _R:
            rowcount = 1

            @staticmethod
            def scalar() -> int:
                return 1

        return _R()


def _migration(name: str) -> object:
    import importlib.util

    path = ROOT / "backend/netmon/migrations/versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_mig_{name}", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_upgrade_events_have_codes() -> None:
    """[1.11 F] The upgrade's own `system` events (0050, 0051, 0053), as the migrations write
    them, read back as a code with their counts and names (the events list shows them in the
    viewer's language)."""
    bind = _RecordingBind()
    m50 = _migration("0050_template_links")
    links = [{"schema": 1}, {"schema": 1}, {"schema": 2}]
    m50._finish(bind, {"links_created": links, "standalone": [{}], "paused_links": []})  # type: ignore[attr-defined]
    m51 = _migration("0051_device_kind")
    m51._report(bind, [{"device_id": 1}, {"device_id": 2}])  # type: ignore[attr-defined]
    m53 = _migration("0053_fewer_toggles")
    holds = [
        {"device_id": 1, "device_name": "sql-01", "kind": "link"},
        {"device_id": 1, "device_name": "sql-01", "kind": "sensor"},
        {"device_id": 2, "device_name": "vc-01", "kind": "link"},
        {"device_id": 3, "device_name": "fs-01", "kind": "sensor"},
    ]
    exc = [{"area": "sql", "from_key": "infra_sql_x"}]
    report = {"stage_d_event_ids": [], "protection_exceptions": exc, "area_holds": holds}
    m53._events(bind, report)  # type: ignore[attr-defined]
    got = [sc.event_code("system", m) for m in bind.messages]
    assert [g["code"] if g else None for g in got] == [
        "upgrade_links",
        "upgrade_kinds",
        "upgrade_protections",
        "upgrade_holds_both",
        "upgrade_holds_links",
        "upgrade_holds_sensors",
    ], bind.messages
    assert got[0]["params"] == {  # type: ignore[index]
        "version": "1.11",
        "total": 3,
        "device_templates": 2,
        "service_templates": 1,
        "standalone": 1,
        "paused": 0,
    }
    assert got[1]["params"] == {"version": "1.11", "count": 2}  # type: ignore[index]
    assert got[2]["params"]["areas"] == "sql (infra_sql_x)"  # type: ignore[index]
    assert got[3]["params"] == {"version": "1.11", "links": 1, "sensors": 1, "device": "sql-01"}  # type: ignore[index]
    # only as a `system` event
    assert sc.event_code("info", bind.messages[0]) is None


def test_cloud_event_texts_come_from_one_place() -> None:
    """[1.11 F] The cloud layer's event templates are written once (netmon/cloud/texts.py, en +
    he); the frontend's catalogue says exactly them in both languages, and the cloud type names
    are its table."""
    from netmon.cloud import texts

    conv = lambda s: re.sub(r"\{(\w+)\}", lambda m: "{{" + m.group(1) + "}}", s)  # noqa: E731
    for lang in ("en", "he"):
        cat = json.loads((ROOT / f"frontend/src/i18n/locales/{lang}.json").read_text())
        sm = cat["statusMessages"]
        for code, txt in sc.cloud_codes(lang).items():
            assert sm[code] == conv(txt), (lang, code)
        want = {k: (k if lang == "en" else v) for k, v in texts.TYPE_HE.items()}
        assert sm["cloudType"] == want, lang


def test_flow_log_events_have_codes_only_with_their_feature_on() -> None:
    """[1.11 F] Flow-log limit / record-store events: the writers render the templates; read back
    as codes (the limit's own part a code of its own) only while `cloud_traffic` is ON."""
    from netmon.cloud import texts

    limit = texts.flow_limit_render(
        "prod logs", "cloud_traffic_max_partitions", 4, "partitions", cap=4, total=9
    )["en"]
    assert limit == (
        "Flow-log source 'prod logs' listed only the newest 4 of 9 partitions. Raise "
        "cloud_traffic_max_partitions (4)."
    )
    raw = texts.render("flow_raw_error", name="logs", n=3, code="23505")["en"]
    budget = texts.render("flow_raw_budget", name="logs", budget=1000, n=7)["en"]
    try:
        sc.set_features(lambda name: False)
        assert all(sc.event_code("system", m) is None for m in (limit, raw, budget))
        sc.set_features(lambda name: name == "cloud_traffic")
        assert sc.event_code("system", limit) == {
            "code": "flow_limit",
            "params": {
                "name": "prod logs", "key": "cloud_traffic_max_partitions", "value": "4",
                "parts": [{"code": "flow_limit_partitions", "params": {"cap": "4", "total": "9"}}],
            },
        }  # fmt: skip
        assert sc.event_code("system", raw) == {
            "code": "flow_raw_error", "params": {"name": "logs", "n": "3", "code": "23505"},
        }  # fmt: skip
        assert sc.event_code("system", budget)["code"] == "flow_raw_budget"  # type: ignore[index]
        for what, t in texts.FLOW_LIMIT_WHAT.items():
            values = {k: "5" for k in re.findall(r"\{(\w+)\}", t["en"])}
            if "object" in values:
                values["object"] = "AWSLogs/1/x.gz"
            msg = texts.flow_limit_render("s", "cloud_traffic_max_vpcs", 2, what, **values)["en"]
            got = sc.event_code("system", msg)
            assert got is not None and got["params"]["parts"][0]["code"] == f"flow_limit_{what}"
    finally:
        sc.set_features(None)


def test_deleted_cloud_resource_messages_have_codes_on_any_row() -> None:
    """[1.11 cloud fixes] A + [1.11 F]: the resource-state sensor's deleted / missing texts
    (rendered from the codes' own text) read back on the sensor and on its status-change event."""
    from netmon.cloud import sensor as cloud_sensor

    src = Path(cloud_sensor.__file__).read_text()
    for code in ("cloud_not_found", "cloud_deleted_gone", "cloud_deleting"):
        assert f'status_codes.text("{code}"' in src, code
    gone = sc.text("cloud_deleting", label="egress (nat-1)", state="deleted", account="1111")
    assert gone == "egress (nat-1): deleted (deleted or being deleted in cloud account 1111)"
    for kind_code in (
        sc.code_of(gone, "cloud_resource_state"),
        sc.event_code("status_change", gone),
    ):
        assert kind_code == {
            "code": "cloud_deleting",
            "params": {"label": "egress (nat-1)", "state": "deleted", "account": "1111"},
        }
    assert sc.event_code("status_change", "nat-1 was not found in cloud account 1")["code"] == (  # type: ignore[index]
        "cloud_not_found"
    )
    assert sc.code_of("egress (nat-1): available", "cloud_resource_state")["code"] == "cloud_state"  # type: ignore[index]
