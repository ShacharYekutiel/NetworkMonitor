"""[infra] Owner test round: server-written texts that were English-only on Hebrew screens.

Each text has en and he; the Hebrew carries no English sentence — only the data values (a user,
group, role, account, database or node name, a key, a count) and product names stay as they are.
Every kind / code of each module is checked, so a new one cannot slip through untranslated:

1. vSphere power-off detail (`vsphere.poweroff.DETAIL_L10N`) and the other VM condition details
   (`vsphere.conditions.DETAILS`) → `InfraObject.conditions[].detail_l10n`;
2. privilege-report entries of WinRM (with the S4 cluster entry), ONTAP and SQL Server
   (`<module>.ENTRIES`) → `PrivilegeReport.excess[].privilege_l10n` and `message_l10n`;
3. the `infra_attr_change` event (the cluster role's OwnerNode change) → `Event.message_l10n`;
4. the privilege-report notes (WinRM / cluster access, SQL Agent) have their UI texts in
   `frontend/src/i18n/locales/infra.{en,he}.json` (`infra.s2.priv.note.<note>`);
5. owner item 58 (provisional default b): a login in a SQL Agent role gets the information note
   `agent_own_jobs` — never an excess entry, never blocking."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from netmon.infra.collector.interface import PowerOff
from netmon.infra.privileges import entries as E
from netmon.infra.rest import ontap_privileges as ontap
from netmon.infra.sets import attrs
from netmon.infra.sql import privileges as SP
from netmon.infra.sql import store as sql_store
from netmon.infra.sql.client import SqlError
from netmon.infra.storage import sources as st_sources
from netmon.infra.vsphere import conditions as cd
from netmon.infra.vsphere import poweroff
from netmon.infra.winrm import cluster_access
from netmon.infra.winrm import privileges as winrm
from netmon.services.serialize import event_out

REPO = Path(__file__).resolve().parents[2]
LIBRARY = REPO / "backend" / "netmon" / "templates" / "library"
LOCALES = REPO / "frontend" / "src" / "i18n" / "locales"
LATIN = re.compile(r"[A-Za-z]")
HEBREW = re.compile(r"[א-ת]")
SLOT = re.compile(r"\{(\w+)\}")


def assert_he(he: str, data: Iterable[Any] = (), allowed: Iterable[str] = ()) -> None:
    """`he` is Hebrew: once the data values and allowed product names are taken out, no Latin
    letter is left (no English word or sentence)."""
    assert HEBREW.search(he), he
    rest = he
    for v in sorted({str(x) for x in [*data, *allowed] if str(x)}, key=len, reverse=True):
        rest = rest.replace(v, "")
    assert not LATIN.search(rest), (he, rest)


def assert_pair(texts: dict[str, str]) -> None:
    assert set(texts) == {"en", "he"} and texts["en"] and texts["he"], texts
    assert set(SLOT.findall(texts["en"])) == set(SLOT.findall(texts["he"])), texts


# ------------------------------------------------------------------ 1. vSphere power-off detail
@pytest.mark.parametrize("kind", sorted(poweroff.DETAIL_L10N))
def test_every_power_off_detail_has_en_and_he(kind: str) -> None:
    t = poweroff.DETAIL_L10N[kind]
    assert_pair(t)
    assert_he(t["he"].format(user="USER"), ["USER"])
    assert poweroff.DETAIL[kind] == t["en"]


def test_power_off_detail_keeps_the_user_name() -> None:
    user = "VSPHERE.LOCAL\\dana.levi"
    t = poweroff.detail_l10n(PowerOff("user", user))
    assert t["en"] == f"powered off by {user}" and user in t["he"]
    assert_he(t["he"], [user])
    assert poweroff.detail(PowerOff("user", user)) == t["en"]
    assert poweroff.condition(PowerOff("user", user)) == (False, t["en"])
    for p, maint in ((PowerOff("guest"), False), (PowerOff("unknown"), True), (None, False)):
        t = poweroff.detail_l10n(p, maint)
        assert_he(t["he"])
        assert LATIN.search(t["en"])


def test_condition_details_have_en_and_he_for_every_condition() -> None:
    # power_off_unexpected's detail comes from the power-off table, every other from DETAILS
    assert set(cd.DETAILS) | {"power_off_unexpected"} == set(cd.CONDITIONS)
    values = {"days": 31, "tools": "toolsNotRunning", "pct": "93.5"}
    for cond, t in cd.DETAILS.items():
        assert_pair(t)
        assert_he(cd.detail_l10n(cond, **values)["he"], values.values(), ["VMware Tools"])


def test_condition_and_object_carry_detail_l10n() -> None:
    from datetime import UTC, datetime

    from netmon.infra.views import objects

    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    on = dict.fromkeys(cd.CONDITIONS, True)
    every = {"power_off_unexpected": {"alert_every_power_off": True}}
    facts = cd.Facts(powered_off_now=True, poweroff=PowerOff("user", "ops1"))
    got = cd.evaluate({"power": "off"}, {}, on, every, facts, now)["power_off_unexpected"]
    assert got["detail"] == "powered off by ops1"
    assert got["detail_l10n"]["en"] == got["detail"]
    assert_he(got["detail_l10n"]["he"], ["ops1"])
    o = SimpleNamespace(
        id=1, binding_id=2, source_device_id=3, type="vm", ref="vm-1", name="VM1",
        attributes={"power": "off"}, conditions={"power_off_unexpected": got}, device_id=None,
        first_seen=now, last_seen=now, deleted_at=None,
    )  # fmt: skip
    out = objects.serialize(o, {}, {}, now=now)["conditions"]["power_off_unexpected"]
    assert out["detail_l10n"] == got["detail_l10n"]


# ------------------------------------------------------------------ 2. privilege-report entries
TABLES = {"winrm": winrm.ENTRIES, "ontap": ontap.ENTRIES, "sql": SP.ENTRIES}
SAMPLE = {
    "key": "SYSTEM\\CurrentControlSet\\Services",
    "group": "Backup Operators",
    "role": "custom_role1",
    "grant": "/api/storage/volumes all",
    "query": "-vserver svm1",
    "permission": "ALTER ANY LOGIN",
    "db": "qa_app",
}


@pytest.mark.parametrize(("table", "kind"), [(n, k) for n, t in TABLES.items() for k in t.kinds])
def test_every_entry_kind_has_en_and_he_and_reads_back(table: str, kind: str) -> None:
    t = TABLES[table]
    assert_pair(dict(t.kinds[kind]))
    values = {s: SAMPLE[s] for s in SLOT.findall(t.kinds[kind]["en"])}
    entry = t.make(kind, **values)
    assert t.parse(entry) == (kind, values)  # the order of the kinds shadows none
    texts = t.l10n(entry)
    assert texts is not None and texts["en"] == entry
    assert_he(texts["he"], values.values(), ["HKLM"])


def test_winrm_report_entries_localised() -> None:
    rep = winrm.report(
        {winrm.KEYS[0]: True, winrm.KEYS[1]: False},
        ["Administrators", "Backup Operators"],
        cluster=([cluster_access.EXCESS], []),
    )
    out = st_sources.privileges_out(rep, True, True)
    assert [e["privilege"] for e in out["excess"]] == [e["privilege"] for e in rep["excess"]]
    data = ["Administrators", "Backup Operators", winrm.KEYS[0], "HKLM"]
    for e in out["excess"]:
        assert e["privilege_l10n"] and e["privilege_l10n"]["en"] == e["privilege"], e
        assert_he(e["privilege_l10n"]["he"], data)
    he = {e["privilege_l10n"]["he"] for e in out["excess"]}
    assert "חבר בקבוצה Administrators" in he and "גישה מלאה לאשכול" in he
    msg = out["message_l10n"]
    assert "member of Administrators" in msg["en"]
    assert_he(msg["he"], data)


def test_ontap_report_entries_localised() -> None:
    account = {
        "role": {"name": "admin"},
        "applications": [{"application": "http", "role": {"name": "netmon_ro"}}],
    }
    docs = {"netmon_ro": [{"path": "/api/storage/volumes", "access": "all", "query": "-vserver a"},
                          {"path": "volume snapshot", "access": "all"},
                          {"path": "/api/cluster", "access": "readonly"}]}  # fmt: skip
    rep = ontap.report(account, docs)
    privs = [e["privilege"] for e in rep["excess"]]
    assert privs == [
        "role admin (predefined)",
        "role netmon_ro: /api/storage/volumes all (query -vserver a)",
        "role netmon_ro: volume snapshot all",
    ]
    out = st_sources.privileges_out(rep, False, True)
    data = ["admin", "netmon_ro", "/api/storage/volumes all", "-vserver a", "volume snapshot all"]
    he = [e["privilege_l10n"]["he"] for e in out["excess"]]
    assert he == [
        "תפקיד admin (מובנה)",
        "תפקיד netmon_ro: /api/storage/volumes all (שאילתה -vserver a)",
        "תפקיד netmon_ro: volume snapshot all",
    ]
    for h in [*he, out["message_l10n"]["he"]]:
        assert_he(h, data, ["http"])
    # a report shown to a non-admin has no entries; an unknown entry falls back to the code
    assert st_sources.privileges_out(rep, False, False)["excess"] == []
    odd = E.with_l10n([{"privilege": "VirtualMachine.Interact.PowerOff"}], st_sources.entry_texts())
    assert odd[0]["privilege_l10n"] is None


def test_sql_report_entries_localised() -> None:
    srv = SP.server_entries(
        [{"role": "sysadmin", "is_member": 1}], [{"permission_name": "control server"}]
    )
    dbs = SP.database_entries("qa: odd", {"db_owner": 1}, [{"permission_name": "INSERT"}])
    out = sql_store.privileges_out(SP.report(srv + dbs), True, True)
    got = {e["privilege"]: e["privilege_l10n"]["he"] for e in out["excess"]}
    assert got == {
        "qa: odd: INSERT": "qa: odd: הרשאה INSERT",
        "qa: odd: role db_owner": "qa: odd: תפקיד מסד נתונים db_owner",
        "server permission CONTROL SERVER": "הרשאת שרת CONTROL SERVER",
        "server role sysadmin": "תפקיד שרת sysadmin",
    }
    data = ["qa: odd", "INSERT", "db_owner", "CONTROL SERVER", "sysadmin"]
    for h in [*got.values(), out["message_l10n"]["he"]]:
        assert_he(h, data, ["SQL"])


# ------------------------------------------------------------------ 3. infra_attr_change event
def _tracked_fields() -> set[str]:
    out: set[str] = set()
    for f in LIBRARY.rglob("*.yaml"):
        doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        for s in doc.get("instance_sets") or doc.get("sets") or []:
            out.update(s.get("track") or [])
    return out


def test_every_tracked_attribute_has_a_hebrew_name() -> None:
    fields = _tracked_fields()
    assert "OwnerNode" in fields and "mounted_on" in fields, fields  # the library was read
    assert fields <= set(attrs.FIELD_NAMES_HE), fields - set(attrs.FIELD_NAMES_HE)
    for name in attrs.FIELD_NAMES_HE.values():
        assert_he(name)


@pytest.mark.parametrize("kind", sorted(attrs.MESSAGES))
def test_every_attr_message_kind_has_en_and_he(kind: str) -> None:
    assert_pair(attrs.MESSAGES[kind])
    for field in sorted(_tracked_fields()):
        count = {"change": 1, "repeated": 5, "opening": 4}[kind]
        ev = attrs.AttrEvent(
            1, "k", "Role A: B", field, "N1", "N2", count, opening=kind == "opening"
        )
        msg = ev.message()
        t = attrs.message_l10n_of(msg)  # read back from the stored English message
        assert t == ev.message_l10n(), (kind, field, msg)
        assert_he(t["he"], ["Role A: B", "N1", "N2", count])


def test_owner_node_change_event() -> None:
    ev = attrs.AttrEvent(7, "FS", "QA-FS01", "OwnerNode", "NODE-2", "NODE-3")
    assert ev.message() == "QA-FS01: OwnerNode NODE-2 → NODE-3"  # the stored text, as before
    row = SimpleNamespace(
        id=1, time=None, kind="infra_attr_change", sensor_id=None, device_id=4, group_id=None,
        sensor_name=None, device_name="CLU", old_status=None, new_status=None,
        message=ev.message(), in_maintenance=False,
    )  # fmt: skip
    out = event_out(row)
    assert out["message"] == ev.message()
    assert out["message_l10n"] == {
        "en": "QA-FS01: OwnerNode NODE-2 → NODE-3",
        "he": "QA-FS01: התפקיד עבר מהצומת NODE-2 לצומת NODE-3",
    }
    assert_he(out["message_l10n"]["he"], ["QA-FS01", "NODE-2", "NODE-3"])
    # other kinds, and a message the server cannot read back: null (the client shows `message`)
    # a network event carries no infra key at all (api.md [infra-F0]: infra keys are absent from
    # network objects); the client then shows `message`
    assert "message_l10n" not in event_out(
        SimpleNamespace(**{**vars(row), "kind": "status_change"})
    )
    assert attrs.message_l10n_of("something else") is None


# ------------------------------------------------------------------ 4. note texts (UI)
def _note_texts(lang: str) -> dict[str, Any]:
    return json.loads((LOCALES / f"infra.{lang}.json").read_text(encoding="utf-8"))["s2"]["priv"][
        "note"
    ]


def test_cluster_access_notes_are_the_module_notes() -> None:
    assert cluster_access.classify([], None) == ([], [cluster_access.NOTE_UNKNOWN])
    group = cluster_access.Ace(cluster_access.ACCESS_ALLOWED, 0x3, "S-1-5-21-1-2-3-1105")
    assert cluster_access.classify([group], "S-1-5-21-1-2-3-1001")[1] == [
        cluster_access.NOTE_VIA_GROUP
    ]
    assert {cluster_access.NOTE_UNKNOWN, cluster_access.NOTE_VIA_GROUP} <= set(winrm.NOTES)


@pytest.mark.parametrize("note", [*winrm.NOTES, SP.NOTE_AGENT_JOBS, "broad_read"])
def test_every_privilege_note_has_ui_texts_in_en_and_he(note: str) -> None:
    en, he = _note_texts("en").get(note), _note_texts("he").get(note)
    assert en and he, note
    for part in ("title", "body"):
        assert en[part] and he[part], (note, part)
        assert HEBREW.search(he[part]) and not HEBREW.search(en[part]), (note, part)


# ------------------------------------------------------------------ 5. SQL Agent (owner item 58)
class AgentConn:
    """A connection at the adapter boundary for the per-database reads: msdb answers the SQL
    Agent roles as configured (`agent`: role → 0/1, None = refused)."""

    def __init__(self, agent: dict[str, int] | None) -> None:
        self.agent = agent
        self.db = "master"
        self.sent: list[str] = []

    def batch(self, sql: str, _san: Any) -> None:
        self.sent.append(sql)
        if sql.startswith("USE ["):
            self.db = sql[5:-2]

    def query(self, sql: str, _max: int, _san: Any) -> tuple[list[str], list[list[Any]], bool]:
        self.sent.append(sql)
        qid = next(k for k, v in SP.STATEMENTS.items() if v == sql)
        if qid == "db_roles":
            return ["database_name", *SP.DB_ROLES], [[self.db, *[0] * len(SP.DB_ROLES)]], False
        if qid == "db_permissions":
            return ["database_name", "permission_name"], [[self.db, "CONNECT"]], False
        assert qid == "agent_roles" and self.db == "msdb", (qid, self.db)
        if self.agent is None:
            raise SqlError("query", "", "permission denied", number=229)
        cols = list(SP.AGENT_ROLES)
        return ["database_name", *cols], [[self.db, *[self.agent.get(c, 0) for c in cols]]], False


@pytest.mark.parametrize(
    ("agent", "note"),
    [
        ({"SQLAgentUserRole": 1, "SQLAgentReaderRole": 1}, True),  # the setup guide's role
        ({"SQLAgentUserRole": 1}, True),  # SQLAgentUserRole alone
        ({"SQLAgentUserRole": 1, "SQLAgentReaderRole": 1, "SQLAgentOperatorRole": 1}, True),
        ({}, False),  # no Agent role
        (None, False),  # refused: no note, nothing else changes
    ],
)
def test_agent_role_is_an_information_note(agent: dict[str, int] | None, note: bool) -> None:
    conn = AgentConn(agent)
    got, notes = SP._read_databases(conn, ["master", "msdb", "qa_app"], "netmon_reader", None, True)
    assert got == []  # never an excess entry
    assert notes == ([SP.NOTE_AGENT_JOBS] if note else [])
    # asked in msdb only, after our USE
    asked = [i for i, s in enumerate(conn.sent) if s == SP.STATEMENTS["agent_roles"]]
    assert len(asked) == 1 and conn.sent[: asked[0]].count("USE [msdb];") == 1
    rep = SP.report(got, notes)
    assert rep["state"] == "read_only" and rep["excess"] == [] and rep["digest"] is None
    out = sql_store.privileges_out(rep, False, True)
    assert out["blocking"] is False and (SP.NOTE_AGENT_JOBS in out["notes"]) is note


def test_agent_roles_statement_passes_the_checker() -> None:
    from netmon.infra.kinds import sql_query

    sql_query.check(SP.STATEMENTS["agent_roles"])
    assert SP.agent_note([{"database_name": "msdb", "SQLAgentReaderRole": 1}])
    assert not SP.agent_note([{"database_name": "msdb", "SQLAgentReaderRole": None}])
