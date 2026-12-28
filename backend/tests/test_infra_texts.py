"""[infra-F0] Localised server-written texts of the collection state: `CollectionState.error_l10n`
and `credential_l10n` (additive; `error` / `credential` unchanged for older clients), computed at
read time from the stored step, class, message and pause end. Every class in both languages
(pure), then the REST read and the `infra.collection` frame against the HTTP appliance."""

from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.infra import texts
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_infra_backoff import (  # noqa: F401 - fixtures
    PW,
    _bound,
    _collect,
    _profile,
    appliance,
    coll,
    templates,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
OLD_KEYS = {
    "device_id",
    "source",
    "state",
    "last_success_at",
    "last_attempt_at",
    "error_step",
    "error_class",
    "error",
    "backoff_until",
    "credential",
}


def err(cls: str | None, *, step: str = "query", state: str = "failed", **kw: Any) -> Any:
    args: dict[str, Any] = {
        "source": "http",
        "state": state,
        "step": step,
        "cls": cls,
        "error": None,
        "pause_until": None,
        "now": NOW,
    }
    args.update(kw)
    return texts.collection_error(**args)


# ---------------------------------------------------------------- pure
def test_every_class_in_both_languages() -> None:
    cases = {
        ("auth_failed", "auth", None): (
            "HTTP authentication failed — check the credentials",
            "האימות מול HTTP נכשל — כדאי לבדוק את פרטי ההתחברות",
        ),
        ("no_credentials", "auth", "No http credentials"): (
            "No HTTP credentials are set for this device",
            "לא הוגדרו להתקן הזה פרטי התחברות עבור HTTP",
        ),
        ("timeout", "connect", "connect timed out"): (
            "The device did not answer in time (connecting timed out)",
            "ההתקן לא ענה בזמן (תם הזמן להתחברות)",
        ),
        ("timeout", "query", "timed out after 10 s"): (
            "The device did not answer in time",
            "ההתקן לא ענה בזמן",
        ),
        ("refused", "connect", "OSError: unreachable"): (
            "Could not connect to the device",
            "לא ניתן היה להתחבר להתקן",
        ),
        ("protocol", "query", "ConnectError: [Errno 111] Connection refused"): (
            "The device refused the connection",
            "ההתקן דחה את החיבור",
        ),
        ("protocol", "query", "ConnectError: All connection attempts failed"): (
            "Could not connect to the device",
            "לא ניתן היה להתחבר להתקן",
        ),
        (
            "protocol",
            "query",
            "ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
        ): (
            "The device's certificate is not trusted "
            "(add its CA to the credential, or pin this certificate)",
            "האישור של ההתקן אינו מהימן (אפשר להוסיף לפרטי ההתחברות את רשות האישורים שלו, "
            "או להצמיד את האישור)",
        ),
        (
            "protocol",
            "query",
            "ConnectError: certificate fingerprint does not match the pinned certificate",
        ): (
            "The device's certificate does not match the pinned certificate",
            "האישור של ההתקן אינו תואם לאישור המוצמד",
        ),
        ("tls", "connect", "handshake failure"): (
            "The secure connection (TLS) to the device failed",
            "החיבור המאובטח (TLS) להתקן נכשל",
        ),
        ("access_denied", "query", "HTTP 403"): (
            "The device denied access with these credentials",
            "ההתקן סירב לגישה עם פרטי ההתחברות האלה",
        ),
        ("not_present", "query", "HTTP 404"): (
            "The device does not have what this collection reads "
            "(not present, or an unsupported version)",
            "בהתקן אין את מה שהאיסוף הזה קורא (הוא לא קיים, או שהגרסה אינה נתמכת)",
        ),
    }
    for (cls, step, msg), (en, he) in cases.items():
        assert err(cls, step=step, error=msg) == {"en": en, "he": he}, cls
    # free-text and unknown classes: None (the client shows `error`)
    for cls in ("protocol", "internal", "something_new"):
        assert err(cls, error="unexpected HTTP status 500") is None
    assert err(None, state="ok") is None and err(None, state="disabled") is None
    # Hebrew source labels for the sources that are not protocol names
    assert err("auth_failed", source="db")["he"].startswith("האימות מול מסד הנתונים נכשל")
    assert err("auth_failed", source="winrm")["en"].startswith("WinRM authentication failed")


def test_paused_with_the_remaining_time() -> None:
    def paused(delta: timedelta, everywhere: bool = False) -> dict[str, str]:
        out = err(
            "auth_failed",
            step="auth",
            state="backoff",
            pause_until=NOW + delta,
            everywhere=everywhere,
        )
        assert out is not None
        return out

    one = paused(timedelta(hours=1))
    assert one["en"] == "HTTP authentication failed — paused 1 h to avoid locking the account"
    assert one["he"] == ("האימות מול HTTP נכשל, ולכן האיסוף מושהה לעוד שעה כדי לא לנעול את החשבון")
    spans = {
        timedelta(hours=2): ("2 h", "שעתיים"),
        timedelta(hours=4): ("4 h", "4 שעות"),
        timedelta(minutes=90): ("1.5 h", "1.5 שעות"),
        timedelta(minutes=40): ("40 min", "40 דקות"),
        timedelta(minutes=1): ("1 min", "דקה"),
        timedelta(seconds=1): ("1 s", "שנייה"),
        timedelta(seconds=30): ("30 s", "30 שניות"),
    }
    for d, (en, he) in spans.items():
        p = paused(d)
        assert f"paused {en} to avoid" in p["en"] and f"לעוד {he} כדי" in p["he"], d
    every = paused(timedelta(hours=1), everywhere=True)
    assert every["en"].endswith("(this credential is paused on every device)")
    assert every["he"].endswith("(פרטי ההתחברות האלה מושהים בכל ההתקנים)")
    # a pause that has ended reads as the plain failure
    assert err("auth_failed", state="backoff", pause_until=NOW - timedelta(seconds=1)) == err(
        "auth_failed"
    )


def test_credential_labels() -> None:
    assert texts.credential_label("profile", "API") == {"en": "API", "he": "API"}
    assert texts.credential_label("device", None) == {
        "en": "manual (device)",
        "he": "ידניים (בהתקן)",
    }
    assert texts.credential_label("group", "Site A") == {
        "en": "manual (group Site A)",
        "he": "ידניים (בקבוצה Site A)",
    }


def test_every_text_function_has_both_languages() -> None:
    """api.md "Server-written texts": every text function of the module returns non-empty en
    and he, whatever its inputs."""
    from netmon.dashboards import transfer
    from netmon.infra.bindings.service import SOURCE_LABELS

    produced: list[dict[str, str]] = []
    msgs = [
        None,
        "connect timed out",
        "ConnectError: [Errno 111] Connection refused",
        "ConnectError: All connection attempts failed",
        "certificate verify failed",
        "certificate fingerprint does not match the pinned certificate",
    ]
    for source in [*SOURCE_LABELS, "unknown_source"]:
        for cls in ("auth_failed", "no_credentials", "timeout", "refused", "tls"):
            for step in ("auth", "connect", "query"):
                for msg in msgs:
                    out = err(cls, source=source, step=step, error=msg)
                    assert out is not None, (source, cls, step, msg)
                    produced.append(out)
        for secs in (1, 30, 59, 60, 61, 3599, 3600, 5400, 7200, 86_400):
            for everywhere in (False, True):
                produced.append(
                    texts.paused(source, NOW + timedelta(seconds=secs), NOW, everywhere)
                )
    for code in texts.CONNECTION_STEP_CODES:
        produced.append(texts.connection_step(code, fp="ab" * 32, status=401))
    assert texts.connection_step("not_a_code") is None
    for kind, name in (("profile", "API"), ("device", None), ("group", "G")):
        produced.append(texts.credential_label(kind, name))
    produced += [w for n in (1, 2, 3) for w in _warnings(n)]
    for secs in (1, 2, 59, 60, 120, 3600, 5400, 7200, 10_800):
        assert texts.span_he(secs)
    for t in produced:
        assert set(t) == {"en", "he"} and t["en"].strip() and t["he"].strip(), t
        assert any("\u0590" <= ch <= "\u05ff" for ch in t["he"]) or t["he"] == t["en"], t
    assert transfer.warnings_l10n([], []) == []


def _warnings(n: int) -> list[dict[str, str]]:
    from netmon.dashboards import transfer

    refs = [
        {
            "wanted": {"kind": "binding"},
            "status": "unresolved",
            "used_by": [f"w{i}" for i in range(n)],
        }
    ]
    tpls = [
        {"state": "not_installed", "widgets": [f"m{i}" for i in range(n)]},
        {"state": "feature_off", "widgets": [f"o{i}" for i in range(n)]},
    ]
    return transfer.warnings_l10n(refs, tpls)


def test_backoff_text_at_two_moments() -> None:
    until = NOW + timedelta(hours=1)
    a = err("auth_failed", state="backoff", pause_until=until, now=NOW)
    b = err("auth_failed", state="backoff", pause_until=until, now=NOW + timedelta(minutes=4))
    assert "paused 1 h" in a["en"] and "לעוד שעה" in a["he"]
    assert "paused 56 min" in b["en"] and "לעוד 56 דקות" in b["he"]


def test_texts_hold_no_secret_or_address() -> None:
    """The error texts never carry the credential's name or the target's message: a name with
    a host and a password-like string, and a message with an address, appear in no text."""
    bad_name = "ops 192.0.2.10 pw=Hunter2!"
    msg = "ConnectError: [Errno 111] Connection refused to 192.0.2.10:443 pw=Hunter2!"
    outs = [
        err(cls, error=msg, state=state, pause_until=NOW + timedelta(hours=1))
        for cls in ("auth_failed", "no_credentials", "timeout", "refused", "tls", "protocol")
        for state in ("failed", "backoff")
    ]
    for o in outs:
        assert o is not None
        for v in o.values():
            assert "192.0.2.10" not in v and "Hunter2" not in v and bad_name not in v
    # a target's own message (not written by the product) is not translated
    assert err("protocol", error="HTTP 500: Internal error at 192.0.2.10") is None
    # a group's name is a value of the label; the label has no address of its own
    assert texts.credential_label("device", bad_name)["he"] == "ידניים (בהתקן)"


# ---------------------------------------------------------------- REST and frame
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def frames(rt: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    orig = rt.hub.broadcast

    def spy(kind: str, data: Any, *a: Any, **kw: Any) -> Any:
        if kind == "infra.collection":
            seen.append(data)
        return orig(kind, data, *a, **kw)

    monkeypatch.setattr(rt.hub, "broadcast", spy)
    return seen


async def _state(admin: httpx.AsyncClient, did: int) -> dict[str, Any]:
    items = (await admin.get(f"/api/devices/{did}/infra/collection")).json()["items"]
    assert len(items) == 1
    return items[0]


@requires_db
async def test_rest_and_frame_carry_l10n(
    rt: Any,
    admin: httpx.AsyncClient,
    appliance: Any,  # noqa: F811
    coll: Any,  # noqa: F811
    frames: list[dict[str, Any]],
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    pid = await _profile(admin, "wrong-pw", "API")
    did = await _bound(admin, appliance, "tx1", pid)
    await _collect(coll, rt)
    st = await _state(admin, did)
    # the older shape is unchanged: same keys, same English values
    # [1.10.0] owner item 3: + `cause` / `hints` (additive; None / [] for an auth failure)
    assert OLD_KEYS <= set(st) and set(st) - OLD_KEYS == {
        "error_l10n",
        "credential_l10n",
        "cause",
        "hints",
    }
    assert (st["cause"], st["hints"]) == (None, [])
    assert (st["error_class"], st["error"], st["credential"]) == (
        "auth_failed",
        "authentication failed",
        "API",
    )
    assert st["error_l10n"] == {
        "en": "HTTP authentication failed — check the credentials",
        "he": "האימות מול HTTP נכשל — כדאי לבדוק את פרטי ההתחברות",
    }
    assert st["credential_l10n"] == {"en": "API", "he": "API"}
    assert frames and frames[-1]["error_l10n"] == st["error_l10n"]
    assert frames[-1]["credential_l10n"] == st["credential_l10n"]
    # 2nd failure: backed off; the text carries the time left now
    await _collect(coll, rt)
    st = await _state(admin, did)
    assert st["state"] == "backoff"
    assert "paused 1 h to avoid locking the account" in st["error"]  # stored, unchanged
    assert st["error_l10n"]["en"].startswith("HTTP authentication failed — paused ")
    assert any(f"לעוד {s} כדי" in st["error_l10n"]["he"] for s in ("שעה", "59 דקות"))
    assert frames[-1]["state"] == "backoff" and "לעוד" in frames[-1]["error_l10n"]["he"]
    for f in frames:
        # [1.10.0] owner item 3: + `cause` / `hints` (additive)
        assert set(f) == OLD_KEYS | {"error_l10n", "credential_l10n", "cause", "hints"}
        assert PW not in str(f) and "wrong-pw" not in str(f) and "127.0.0.1" not in str(f)


@requires_db
async def test_manual_credentials_global_pause_and_refused(
    rt: Any,
    admin: httpx.AsyncClient,
    appliance: Any,  # noqa: F811
    coll: Any,  # noqa: F811
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    manual = {"credentials": {"auth": "basic", "username": "mon", "password": "wrong-pw"}}
    # manual on the device
    d1 = await make_device(admin, name="tx-dev", host="127.0.0.1")
    r = await admin.put(f"/api/devices/{d1['id']}/node-credentials/http_api", json=manual)
    assert r.status_code == 200, r.text
    r = await admin.post(
        f"/api/devices/{d1['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    # manual on a group
    root = await default_group_id(admin)
    g = (await admin.post("/api/groups", json={"name": "Site T", "parent_id": root})).json()
    r = await admin.put(f"/api/groups/{g['id']}/node-credentials/http_api", json=manual)
    assert r.status_code == 200, r.text
    d2 = await make_device(admin, name="tx-grp", host="127.0.0.1", group_id=g["id"])
    r = await admin.post(
        f"/api/devices/{d2['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    # nothing listens: the connection is refused
    d3 = await make_device(admin, name="tx-closed", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d3['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": _free_port()}},
    )
    assert r.status_code == 201, r.text
    await _collect(coll, rt)
    s1, s2, s3 = [await _state(admin, d["id"]) for d in (d1, d2, d3)]
    assert (s1["credential"], s1["credential_l10n"]) == (
        "manual (device)",
        {"en": "manual (device)", "he": "ידניים (בהתקן)"},
    )
    assert (s2["credential"], s2["credential_l10n"]) == (
        "manual (group Site T)",
        {"en": "manual (group Site T)", "he": "ידניים (בקבוצה Site T)"},
    )
    assert s3["state"] == "failed", s3
    # httpx reports "ConnectError: All connection attempts failed" (the cause is not kept)
    assert s3["error_l10n"] == {
        "en": "Could not connect to the device",
        "he": "לא ניתן היה להתחבר להתקן",
    }
    assert s3["credential_l10n"] is None and s3["credential"] is None

    # a credential paused on every device: the pair has no back-off of its own, the text
    # names the credential's pause in both languages
    pid = await _profile(admin, "wrong-pw", "shared")
    for i in range(6):
        await _bound(admin, appliance, f"tx-x{i}", pid)
    await _collect(coll, rt)
    seventh = await _bound(admin, appliance, "tx-x7", pid)
    await _collect(coll, rt)
    st = await _state(admin, seventh)
    assert st["state"] == "backoff" and "every device" in st["error"]
    assert st["error_l10n"]["en"].endswith("(this credential is paused on every device)")
    assert st["error_l10n"]["he"].endswith("(פרטי ההתחברות האלה מושהים בכל ההתקנים)")
    # "retry now" ends the credential's pause (no row is left behind for later tests: the
    # pause table is keyed by the credential ref, not truncated with the profiles)
    r = await admin.post(f"/api/devices/{seventh}/infra/collection/http/retry")
    assert r.status_code == 202
