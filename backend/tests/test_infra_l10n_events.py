"""[infra] Owner test round, leftover 1: every infra event kind in en and he.

`Event.message_l10n` (api.md [infra-F0] Type changes) covered `infra_attr_change` only; the other
infra kinds (`infra_object_change` "VM x: powered off (powered off by u)", `infra_sync`,
`infra_collection`, `infra_binding_version`, `infra_vendor_event`) were English on Hebrew screens.
`netmon/infra/event_texts.py` has the en / he templates of each; the writers render the stored
English from them, and `event_out` reads `message_l10n` back from the stored message:

- every infra event kind of the migrations has texts, every template has en and he with the
  same slots, and a rendered English message reads back to the same template and values;
- the Hebrew carries no Latin letter besides the data values (names, users, versions, counts,
  setting keys) and product names (the test_infra_l10n_owner_round.py rule);
- the writers' English is unchanged (golden texts of each writer);
- a message no template matches → the key is absent (`message_l10n` added only when non-null,
  30e058f8), as on network events."""

from __future__ import annotations

import importlib.util
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from netmon.infra import event_texts as ET
from netmon.infra.inventory.changes import Change, ObjectRef
from netmon.services.serialize import event_out
from tests.test_infra_l10n_owner_round import LATIN, SLOT, assert_he, assert_pair

MIGRATIONS = Path(__file__).resolve().parents[1] / "netmon" / "migrations" / "versions"
# product and protocol names that stay as they are in Hebrew
PRODUCTS = [
    "VMware Tools", "vCenter", "ESXi", "Exchange", "SharePoint", "SQL Server", "Windows",
    "ONTAP", "Storage API", "PowerShell", "WinRM", "vSphere", "pyvmomi", "HTTP", "LDAP", "SSH",
    "Redfish", "IPMI", "Exporter", "Read-only", "Hosts and Clusters", "Global Permissions",
    "Propagate to children",
]  # fmt: skip
# data inside a nested slot's sample (a power-off user, a tools state …)
NESTED_DATA = ["VSPHERE.LOCAL\\ops1", "ops1", "toolsNotRunning"]


def _event_kinds() -> set[str]:
    """The infra kinds of `events_kind_check` (the last migration that lists the kinds)."""
    path = next(MIGRATIONS.glob("0036_*.py"))
    spec = importlib.util.spec_from_file_location("m0036", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    kinds = {k for k in mod.EVENT_KINDS_0033 if k.startswith("infra_")}
    later = [p for p in MIGRATIONS.glob("*.py") if p.name > path.name]
    for p in later:  # a later migration that adds a kind must be listed here too
        added = re.findall(r'"(infra_[a-z_]+)"', p.read_text(encoding="utf-8"))
        kinds |= {k for k in added if k in ET.KINDS}
    return kinds


def test_every_infra_event_kind_has_texts() -> None:
    kinds = _event_kinds()
    assert {"infra_object_change", "infra_sync", "infra_vendor_event"} <= kinds, kinds
    assert kinds == set(ET.KINDS)


CASES = [(kind, key) for kind in ET.FAMILIES for key in ET.family(kind).templates]


def _sample(kind: str, key: str) -> dict[str, str]:
    fam = ET.family(kind)
    return {s: fam.slot(s).sample for s in SLOT.findall(fam.templates[key]["en"])}


@pytest.mark.parametrize(("kind", "key"), CASES)
def test_every_template_has_en_he_and_reads_back(kind: str, key: str) -> None:
    fam = ET.family(kind)
    assert_pair(fam.templates[key])
    values = _sample(kind, key)
    texts = fam.render(key, **values)
    assert fam.parse(texts["en"]) == (key, values), texts["en"]  # no template shadows it
    assert ET.message_l10n(kind, texts["en"]) == texts
    # data: every value but those a table translates (a callable keeps the data inside)
    data = [v for s, v in values.items() if not isinstance(fam.slot(s).he, dict)] + NESTED_DATA
    assert_he(texts["he"], data, PRODUCTS)
    assert LATIN.search(texts["en"])


@pytest.mark.parametrize("kind", ET.KINDS)
def test_unknown_messages_read_as_none(kind: str) -> None:
    for msg in ("", "something else", "VM x: " + "y" * 4000):
        assert ET.message_l10n(kind, msg) is None
    assert ET.message_l10n("status_change", "Ping down") is None


# ------------------------------------------------------------------ infra_object_change
def _change(field: str, old: Any, new: Any, detail: str = "", **kw: Any) -> Change:
    obj = ObjectRef(1, 2, "vm-1", kw.pop("type", "vm"), kw.pop("name", "web01"), 3)
    return Change(obj, field, old, new, detail, **kw)


OBJECT_CHANGES = [
    (
        _change("power", "on", "off", "powered off by u"),
        "VM web01: powered off (powered off by u)",
        "מכונה וירטואלית web01: מצב ההפעלה: כבוי (כובה על ידי u)",
    ),
    (
        _change("power", "off", "on"),
        "VM web01: powered on",
        "מכונה וירטואלית web01: מצב ההפעלה: פועל",
    ),
    (
        _change("power", "on", "standby", type="host", name="esx1"),
        "Host esx1: power standby",
        "מארח esx1: מצב ההפעלה: המתנה",
    ),
    (
        _change("host_ref", "host-1", "host-2", "esx2"),
        "VM web01 moved to host esx2",
        "מכונה וירטואלית web01: כעת במארח esx2",
    ),
    (
        _change("connection", "connected", "not_responding", type="host", name="esx1"),
        "Host esx1: not responding",
        "מארח esx1: מצב החיבור: לא מגיב",
    ),
    (
        _change("maintenance", False, True, type="host", name="esx1"),
        "Host esx1: in maintenance mode",
        "מארח esx1: במצב תחזוקה",
    ),
    (
        _change("condition:snapshot_age", None, "warning", "oldest snapshot 31 days"),
        "VM web01: Old snapshots warning (oldest snapshot 31 days)",
        "מכונה וירטואלית web01: תמונות מצב ישנות: אזהרה (תמונת המצב הישנה ביותר בת 31 ימים)",
    ),
    (
        _change("condition:heartbeat_lost", "down", None),
        "VM web01: Heartbeat lost cleared",
        "מכונה וירטואלית web01: אובדן דופק: הסתיים",
    ),
    (
        _change("power", "on", "off", "power-off source unknown", count=4, opening=True),
        "VM web01: changing often: 4 changes in the last hour, now powered off (power-off source "
        "unknown); further changes are summarised",
        "מכונה וירטואלית web01: משתנה לעתים קרובות: 4 שינויים בשעה האחרונה, כעת מצב ההפעלה: כבוי "
        "(מקור הכיבוי לא ידוע); שינויים נוספים יסוכמו",
    ),
    (
        _change("host_ref", "host-1", "host-2", "esx: 2", count=6, name="db: 1"),
        "VM db: 1: changed 6 times in the last hour, now on host esx: 2",
        "מכונה וירטואלית db: 1: 6 שינויים בשעה האחרונה, כעת במארח esx: 2",
    ),
]


@pytest.mark.parametrize(("change", "en", "he"), OBJECT_CHANGES)
def test_object_change_messages(change: Change, en: str, he: str) -> None:
    assert change.message() == en  # the stored English, as before
    assert change.message_l10n() == {"en": en, "he": he}
    assert ET.message_l10n("infra_object_change", en) == {"en": en, "he": he}


def test_object_change_every_field_and_form_reads_back() -> None:
    fields = [
        ("power", ["on", "off", "suspended", "standby", "unknown"], ["", "powered off by a user"]),
        ("maintenance", [True, False], [""]),
        ("host_ref", ["host-9"], ["", "esx9"]),
        ("connection", ["connected", "disconnected", "not_responding"], [""]),
        ("condition:power_off_unexpected", ["down", None], ["", "shut down from the guest"]),
        ("condition:tools_not_running", ["warning"], ["VMware Tools toolsNotRunning"]),
        ("condition:guest_disk_full", ["down"], ["guest disk 97 %"]),
    ]
    types = ["vm", "host", "cluster", "datastore", "datacenter", "folder", "resource_pool"]
    for t in types:
        for field, news, details in fields:
            for new in news:
                for detail in details:
                    for count, opening in ((1, False), (4, True), (5, False)):
                        c = _change(field, "x", new, detail, count=count, opening=opening, type=t)
                        got = ET.message_l10n("infra_object_change", c.message())
                        assert got == c.message_l10n(), c.message()
                        assert_he(
                            got["he"],
                            ["web01", "esx9", "host-9", "97", "toolsNotRunning"],
                            PRODUCTS,
                        )


# ------------------------------------------------------------------ infra_sync
def test_set_sync_message_unchanged_and_localised() -> None:
    from netmon.infra.sets import sync

    plan = sync.SyncPlan(insert=[sync.NewInstance(f"k{i}", "l", {}, True) for i in range(7)],
                         missing=[1, 2], pause=[3], capped=4)  # fmt: skip
    msg = sync._message(plan, "SRV1", "Windows services", 500, "infra_set_max_instances")
    assert msg == (
        "Instance sync on SRV1 (Windows services): 7 added, 2 no longer present, 1 paused "
        "(missing for too long), 4 not monitored (over the limit of 500, setting "
        "infra_set_max_instances)"
    )
    he = ET.message_l10n("infra_sync", msg)["he"]
    assert he == (
        "סנכרון מופעים ב-SRV1 (Windows services): 7 נוספו, 2 כבר לא קיימים, 1 הושהו (חסרים זמן "
        "רב מדי), 4 לא מנוטרים (מעבר למגבלה של 500, הגדרה infra_set_max_instances)"
    )
    plain = sync._message(sync.SyncPlan(capped=2), "SRV1", "Disks", 10)
    assert plain == "Instance sync on SRV1 (Disks): 2 not monitored (over the limit of 10)"
    assert ET.message_l10n("infra_sync", plain) is not None


@pytest.mark.parametrize(
    ("key", "values", "en"),
    [
        ("ag_gone", {"ag": "AG1"}, "Availability group AG1 is no longer reported by any replica "
         "(the device is kept)"),
        ("ag_added_one", {"ag": "AG1", "count": 1}, "Availability group AG1 added as a device "
         "(1 replica)"),
        ("ag_added", {"ag": "AG1", "count": 0}, "Availability group AG1 added as a device "
         "(0 replicas)"),
        ("rule_disabled", {"rule": "web", "vc": "VC1"}, 'Promotion rule "web" of vCenter VC1 was '
         "disabled: its target group was deleted"),
        ("rule_capped", {"rule": "web", "vc": "VC1", "count": 3, "cap": 200,
                         "setting": "infra_vm_autopromote_cap"},
         'Promotion rule "web" of vCenter VC1: 3 matching VMs not promoted, limit of 200 VM '
         "devices (setting infra_vm_autopromote_cap)"),
        ("rule_promoted_one", {"rule": "web", "vc": "VC1", "count": 1}, 'Promotion rule "web" '
         "promoted 1 VM of vCenter VC1"),
        ("rule_promoted", {"rule": "web", "vc": "VC1", "count": 2}, 'Promotion rule "web" '
         "promoted 2 VMs of vCenter VC1"),
        ("hosts_added_one", {"vc": "VC1", "count": 1}, "1 ESXi host added from vCenter VC1"),
        ("hosts_added", {"vc": "VC1", "count": 3}, "3 ESXi hosts added from vCenter VC1"),
        ("hosts_capped", {"vc": "VC1", "count": 2, "cap": 50,
                          "setting": "infra_vsphere_host_device_cap"},
         "2 ESXi hosts of vCenter VC1 not added: limit of 50 host devices (setting "
         "infra_vsphere_host_device_cap)"),
        ("nodes_new", {"count": 2, "cluster": "CLU", "nodes": "N1, N2"}, "2 new nodes in cluster "
         "CLU: N1, N2 (add or link them on the cluster card)"),
        ("nodes_new_one", {"count": 1, "cluster": "CLU", "nodes": "N1"}, "1 new node in cluster "
         "CLU: N1 (add or link them on the cluster card)"),
    ],
)  # fmt: skip
def test_sync_texts_as_the_writers_wrote_them(key: str, values: dict, en: str) -> None:
    """The English the writers stored before the templates (golden): unchanged."""
    texts = ET.render("infra_sync", key, **values)
    assert texts["en"] == en
    assert ET.message_l10n("infra_sync", en) == texts


def test_member_notices_unchanged() -> None:
    from netmon.infra.exchange.org import notice_text as exchange
    from netmon.infra.sharepoint.store import notice_text as sharepoint

    assert exchange("EX2", "new", "CORP") == {
        "en": "New Exchange server in organisation CORP: EX2 (add or link it on the organisation "
        "card)",
        "he": "שרת Exchange חדש בארגון CORP: EX2 (אפשר להוסיף או לקשר אותו בכרטיס הארגון)",
    }
    assert sharepoint("SP2", "auto", "Farm") == {
        "en": "SharePoint server SP2 was linked to farm Farm automatically",
        "he": "שרת SharePoint SP2 קושר לחווה Farm באופן אוטומטי",
    }
    for t in (exchange("EX2", "removed", "CORP"), sharepoint("SP2", "new", "Farm"),
              sharepoint("SP2", "removed", "Farm")):  # fmt: skip
        assert ET.message_l10n("infra_sync", t["en"]) == t


# ------------------------------------------------------------------ infra_collection
def test_collection_backoff_message_reads_back() -> None:
    from netmon.infra import credentials as cr

    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    for secs, span in ((3600, "שעה"), (7200, "שעתיים"), (5400, "1.5 שעות"), (300, "5 דקות"),
                       (60, "דקה"), (30, "30 שניות")):  # fmt: skip
        msg = cr.paused_message("WinRM", now + timedelta(seconds=secs), now) + " (SRV1)"
        got = ET.message_l10n("infra_collection", msg)
        assert got is not None and span in got["he"], (msg, got)
        assert_he(got["he"], ["SRV1"], PRODUCTS)
    everywhere = cr.paused_message("HTTP", now + timedelta(hours=1), now)
    everywhere += " (this credential is paused on every device) (WEB1)"
    assert ET.message_l10n("infra_collection", everywhere)["he"] == (
        "האימות מול HTTP נכשל, ולכן האיסוף מושהה לעוד שעה כדי לא לנעול את החשבון (פרטי ההתחברות "
        "האלה מושהים בכל ההתקנים) (WEB1)"
    )


def test_collection_blocked_messages_read_back() -> None:
    from netmon.infra.privileges import state
    from netmon.infra.vsphere import privileges as vp

    for src in state.SOURCES.values():
        for n in (1, 3):
            rep = {"excess": [{"privilege": f"p{i}"} for i in range(n)]}
            err = state.blocked_message(src, rep)
            if src.source == "vsphere":
                assert err == vp.blocked_message(rep)
            msg = ET.render("infra_collection", "blocked", source="WinRM", device="D1", error=err)
            got = ET.message_l10n("infra_collection", msg["en"])
            assert got == msg and got["he"].startswith("האיסוף מול WinRM נחסם ב-D1: האיסוף נחסם:")
            assert_he(got["he"], ["D1", src.system_name], PRODUCTS)


def test_collection_failed_with_a_foreign_error_is_none() -> None:
    known = ET.render("infra_collection", "failed", source="vSphere", device="VC1",
                      error="The host no longer exists in vCenter")  # fmt: skip
    assert ET.message_l10n("infra_collection", known["en"])["he"] == (
        "האיסוף מול vSphere נכשל ב-VC1: המארח כבר לא קיים ב-vCenter"
    )
    # an error text the remote side or a library wrote: not ours to translate
    foreign = "WinRM collection failed on SRV1: HTTPSConnectionPool(host='srv1'): Read timed out"
    assert ET.message_l10n("infra_collection", foreign) is None


# ------------------------------------------------------------------ binding version / vendor
def test_binding_version_and_vendor_summary() -> None:
    from netmon.infra import vendor_events as ve

    msg = "Acme DB on DB1 is now 16.0.4135 (was 16.0.1000); 2 queries switched variant"
    got = ET.message_l10n("infra_binding_version", msg)
    assert got["he"] == (  # a template name the registry does not know stays as it is
        "Acme DB ב-DB1: כעת בגרסה 16.0.4135 (קודם 16.0.1000); 2 שאילתות עברו לחלופה אחרת"
    )
    msg = "Acme DB 10.0.17763 on SRV1: support status supported → best_effort"
    assert ET.message_l10n("infra_binding_version", msg)["he"] == (
        "Acme DB 10.0.17763 ב-SRV1: מצב התמיכה היה נתמך על ידי היצרן, כעת מחוץ לתמיכת "
        "היצרן — במאמץ סביר"
    )
    decl = ve.Declaration("t", "l", {}, "n", "x", None, "System")
    summary = ve.summary_text(decl, 12)
    assert summary == "System: 12 more events in this collection, not stored individually"
    assert ET.message_l10n("infra_vendor_event", summary)["he"] == (
        "System: עוד 12 אירועים באיסוף הזה, שלא נשמרו כל אחד בנפרד"
    )
    # a vendor's own event is its record: kept as it is
    assert ET.message_l10n("infra_vendor_event", "System critical 7000 on SCM: x") is None


# ------------------------------------------------------------------ event_out
def _row(kind: str, message: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=1, time=None, kind=kind, sensor_id=None, device_id=4, group_id=None,
        sensor_name=None, device_name="VC1", old_status=None, new_status=None,
        message=message, in_maintenance=False,
    )  # fmt: skip


def test_event_out_carries_message_l10n_for_infra_kinds() -> None:
    en = "VM x: powered off (powered off by u)"
    out = event_out(_row("infra_object_change", en))
    assert out["message"] == en
    assert out["message_l10n"] == {
        "en": en,
        "he": "מכונה וירטואלית x: מצב ההפעלה: כבוי (כובה על ידי u)",
    }
    out = event_out(_row("infra_sync", "1 ESXi host added from vCenter VC1"))
    assert out["message_l10n"]["he"] == "1 מארח ESXi נוסף מ-vCenter VC1"
    # unmatched infra message and network events: the key is absent (30e058f8)
    assert "message_l10n" not in event_out(_row("infra_object_change", "older wording"))
    assert "message_l10n" not in event_out(_row("infra_vendor_event", "System info 1 on X: y"))
    assert "message_l10n" not in event_out(_row("status_change", en))
