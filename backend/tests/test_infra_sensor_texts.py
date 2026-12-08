"""Owner's ONTAP 9.12.1P5 round, finding 8: an infra sensor's status message was English only in
the Hebrew UI ("Not present on the target (HTTP 400: …)"). The writer's messages are stored in
English (notifications use them as they are); `status_message_l10n` ({en, he}) is read back from
the stored message at read time (`netmon.infra.sensor_texts`), like `Event.message_l10n`. The
server's detail in parentheses stays verbatim (never re-worded, nothing added)."""

from __future__ import annotations

import re

import pytest

from netmon.infra import sensor_texts as st
from netmon.infra.collector import writer
from netmon.infra.sets import sync


def test_every_reason_has_he() -> None:
    assert set(writer.QUERY_PROBLEM.values()) <= {r.en for r in st.REASONS.values()}
    for key, r in st.REASONS.items():
        assert r.en and r.he, key
        assert re.search(r"[֐-׿]", r.he), key  # Hebrew, not a copy
        assert set(re.findall(r"\{(\w+)\}", r.en)) == set(re.findall(r"\{(\w+)\}", r.he)), key
    # the writer's fixed texts are the module's
    assert sync.MISSING_MESSAGE == st.REASONS["instance_missing"].en


@pytest.mark.parametrize(
    ("message", "he"),
    [
        (
            'Not present on the target (HTTP 400: a field is not known to this release (The value '
            '"ha.takeover_check.takeover_possible" is invalid for field "fields"))',
            'לא קיים ביעד — ההתקן לא מציע את זה (HTTP 400: a field is not known to this release '
            '(The value "ha.takeover_check.takeover_possible" is invalid for field "fields"))',
        ),
        ("Not present on the target", "לא קיים ביעד — ההתקן לא מציע את זה"),
        ("Access denied (HTTP 403: the account may not read this)",
         "הגישה נדחתה (HTTP 403: the account may not read this)"),
        ("Timed out (timed out after 60 s)", "תם הזמן (timed out after 60 s)"),
        ("Query failed (HTTP 400: bad)", "השאילתה נכשלה (HTTP 400: bad)"),
        ("No data: collection failed (connect timed out)",
         "אין נתונים: האיסוף נכשל (connect timed out)"),
        ("No data: the query did not run", "אין נתונים: השאילתה לא רצה"),
        ("No data: the query returned no rows", "אין נתונים: השאילתה לא החזירה שורות"),
        ("No data: the instance was not in the last collection",
         "אין נתונים: הפריט לא הופיע באיסוף האחרון"),
        ("not supported on 9.8", "לא נתמך בגרסה 9.8"),
        ("Instance no longer present", "הפריט כבר לא קיים"),
        ("Some queries failed: ems, takeover_check", "חלק מהשאילתות נכשלו: ems, takeover_check"),
        ("New instance, confirming at the next collection: Not present on the target",
         "פריט חדש, יאומת באיסוף הבא: לא קיים ביעד — ההתקן לא מציע את זה"),
    ],
)  # fmt: skip
def test_status_message_l10n(message: str, he: str) -> None:
    got = st.status_message_l10n(message)
    assert got == {"en": message, "he": he}


@pytest.mark.parametrize("message", ["", None, "stopped 3 > 0", "Not present on the targets"])
def test_other_messages_have_none(message: str | None) -> None:
    assert st.status_message_l10n(message) is None


def test_sensor_out_carries_it() -> None:
    from types import SimpleNamespace

    from netmon.services.serialize import status_message_l10n_of

    s = SimpleNamespace(status_message="Timed out", config={"binding_id": 3})
    assert status_message_l10n_of(s) == {"en": "Timed out", "he": "תם הזמן"}
    assert status_message_l10n_of(SimpleNamespace(status_message="Timed out", config={})) is None
