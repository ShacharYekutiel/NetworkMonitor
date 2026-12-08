"""[win-preview] finding 3: the bind preview's notes in the reader's language. The owner's Hebrew
UI showed "Set services: 37 matching instances above the limit of 64 are kept as rows without
sensors" in English. `BindingPreview.warnings_l10n` (aligned with `warnings`) and
`queries[].message_l10n` carry en / he for every text the server writes in the preview path:
`bindings/preview.py` (version, set clamp / cap, query timeout / not run / not supported), the
per-source blocks (vSphere, ONTAP, Windows, cluster, SQL Server, Exchange), the items' notes
(`resolve.item_warnings`) and the WinRM kinds' own query notes. `sets/plan.py` and
`collector/bounds.py` write no text (counts and setting keys only; the UI words them)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import preview_texts as pt
from netmon.infra.collector.interface import DeviceRef, QueryResult

BACKEND = Path(__file__).resolve().parents[1]
HEBREW = re.compile(r"[֐-׿]")

SNAP_SETS = {
    "instance_sets": [
        {"id": "services", "name": {"en": "Services", "he": "שירותים"}},
        {"id": "volumes", "name": {"en": "Volumes", "he": "כוננים"}},
    ]
}

# every English line the preview path writes, with sample values (the writers' own f-strings)
LINES = [
    "The template has no version probe: the product version is not detected.",
    "The product version could not be detected.",
    "Version 10.0.14393 is outside the vendor-supported versions of this template: best effort.",
    'Version 10.0.26200 is newer than this template: queries that fail are marked "not supported '
    'on this version yet".',
    "Set volumes: at most 50 instances (setting infra_set_max_instances; the template allows 64).",
    "Set services: 37 matching instances above the limit of 64 are kept as rows without sensors.",
    "The privileges could not be checked: TimeoutError",
    "The privileges were not checked: the preview's time limit was reached.",
    "The inventory could not be read: connection reset",
    "The ONTAP cluster could not be read: no answer",
    "The Windows server could not be read: access denied",
    "The list of services could not be read.",
    "The cluster could not be read through the seed: no answer",
    "The SQL Server instance could not be read: The instance was not read",
    "Azure SQL is not in scope: the instance is read best effort",
    "The Exchange organisation could not be read: no LDAP answer",
    "intranet__web: not encrypted: plain HTTP (no credentials are sent)",
    # servers/cluster_bind.py: named constants (the scanner below reads literals only)
    "The cluster's own properties (MSCluster_Cluster) are not readable with read-only cluster "
    "access, as expected: the cluster's FQDN and functional level are not shown and the quorum "
    "type is derived from the witness resource. Monitoring does not need them.",
]


def test_cluster_bind_warnings_have_hebrew() -> None:
    """The two cluster-bind notes of the owner's DAG preview are constants (not literals the
    scanner sees): both match their template, and the per-service entry is the read-only one."""
    from netmon.infra.servers import cluster_bind as cb

    for w in (cb.CLASS_DENIED_WARNING, cb.CLUSSVC_HIDDEN_WARNING):
        [got] = pt.warnings_l10n([w])
        assert got is not None and got["en"] == w and HEBREW.search(got["he"]), w
    rights = cb.CLUSSVC_HIDDEN_WARNING.split("(A;;", 1)[1].split(";", 1)[0]
    # SDDL rights are two-letter tokens: CC query config, LC query status, RC read control only
    # (never RP / WP — start / stop on a service —, DT, DC, CR, SD, WD, WO; LO, SW not needed)
    assert [rights[i : i + 2] for i in range(0, len(rights), 2)] == ["CC", "LC", "RC"]


@pytest.mark.parametrize("line", LINES)
def test_every_preview_line_has_hebrew(line: str) -> None:
    [got] = pt.warnings_l10n([line], SNAP_SETS)
    assert got is not None, line
    assert got["en"] == line
    assert HEBREW.search(got["he"]), got
    assert "Set " not in got["he"] and "could not" not in got["he"]


def test_the_owners_line_names_the_set_in_hebrew() -> None:
    line = (
        "Set services: 37 matching instances above the limit of 64 are kept as rows without "
        "sensors."
    )
    [got] = pt.warnings_l10n([line], SNAP_SETS)
    assert got == {
        "en": line,
        "he": "שירותים: 37 פריטים תואמים מעבר למגבלה של 64 נשמרים כשורות בטבלה, ללא חיישנים.",
    }


def test_aligned_codes_and_unknown_lines_are_null() -> None:
    ws = [
        "kerberos_short_hostname",
        "something a remote said",
        "The list of services could not be read.",
    ]
    got = pt.warnings_l10n(ws, SNAP_SETS)
    assert len(got) == 3 and got[0] is None and got[1] is None
    assert got[2] == {"en": ws[2], "he": "לא ניתן לקרוא את רשימת השירותים."}


def test_a_blocks_own_error_text_keeps_its_hebrew() -> None:
    block = {"about_error": {"message_l10n": {"en": "The server refused the sign-in",
                                              "he": "השרת דחה את הכניסה"}}}  # fmt: skip
    [got] = pt.warnings_l10n(
        ["The Windows server could not be read: The server refused the sign-in"], {}, [block]
    )
    assert got == {
        "en": "The Windows server could not be read: The server refused the sign-in",
        "he": "לא ניתן לקרוא את שרת ה-Windows: השרת דחה את הכניסה",
    }


@pytest.mark.parametrize(
    ("message", "he"),
    [
        ("timed out after 30 s", "לא נענה תוך 30 שניות"),
        ("timed out after 12.5 s", "לא נענה תוך 12.5 שניות"),
        (
            "not run: the preview's 60 s limit was reached",
            "לא הורץ: מגבלת 60 השניות של התצוגה המקדימה הסתיימה",
        ),
        ("not supported on an unknown version", "לא נתמך בגרסה לא ידועה"),
        ("not supported on 10.0.9200", "לא נתמך ב-10.0.9200"),
        ("not on this version: DelayedAutoStart", "לא קיים בגרסה הזו: DelayedAutoStart"),
    ],
)
def test_query_messages(message: str, he: str) -> None:
    assert pt.message_l10n(message) == {"en": message, "he": he}


def test_remote_query_messages_have_no_text() -> None:
    assert pt.message_l10n("The WS-Management service cannot process the request") is None
    assert pt.message_l10n(None) is None and pt.message_l10n("") is None


def test_every_warning_string_in_the_preview_path_is_covered() -> None:
    """A new English warning in one of the preview writers needs its Hebrew here: each literal
    the writers append to `warnings` matches a template (f-string values as `3`)."""
    files = [
        "netmon/infra/bindings/preview.py",
        "netmon/infra/inventory/vsphere_bind.py",
        "netmon/infra/storage/bind.py",
        "netmon/infra/servers/bind.py",
        "netmon/infra/servers/cluster_bind.py",
        "netmon/infra/sql/store.py",
        "netmon/infra/exchange/org.py",
    ]
    fam = pt.warnings_family(SNAP_SETS)
    found = 0
    for f in files:
        src = (BACKEND / f).read_text(encoding="utf-8")
        lit = r"f?(?:\"[^\"]*\"|'[^']*')"
        for m in re.finditer(rf"warnings(?:\.append\(|\"\] = \[)\s*((?:{lit}\s*)+)", src):
            parts = re.findall(r"f?(?:\"([^\"]*)\"|'([^']*)')", m.group(1))
            text = re.sub(r"\{[^}]*\}", "3", "".join(a or b for a, b in parts))
            text = text.replace("Set 3:", "Set volumes:")
            assert fam.parse(text) is not None, (f, text)
            found += 1
    assert found >= 22, found


async def test_run_preview_carries_query_message_l10n() -> None:
    class Slow:
        async def run(self, q: Any, timeout_s: float) -> QueryResult:
            return QueryResult(q.query_id, 0, "timeout", message="timed out after 30 s")

        async def close(self) -> None:
            pass

    snap = {
        "template": {"id": "t", "version": 1, "version_probe": None},
        "params": {},
        "queries": [
            {"id": "cpu", "source": "winrm", "kind": "perf_counter", "fields": {}, "timeout_s": 30}
        ],
        "instance_sets": [],
    }
    inp = pv.PreviewInput(snap, DeviceRef(1, "s", "s.example"), "server", "he", 500, True)
    out = await pv.run_preview(inp, Slow())  # type: ignore[arg-type]
    [q] = out["queries"]
    assert q["message_l10n"] == {"en": "timed out after 30 s", "he": "לא נענה תוך 30 שניות"}
    assert out["warnings_l10n"] == [
        {
            "en": "The template has no version probe: the product version is not detected.",
            "he": "לתבנית אין בדיקת גרסה: גרסת המוצר אינה מזוהה.",
        }
    ]
