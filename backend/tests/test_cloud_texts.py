"""[1.11 cloud fixes] E: en / he of the cloud layer's server texts (netmon/cloud/texts.py): the
cloud device and flow-log source events read back from the stored English, and the Test steps'
`detail_l10n`."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from netmon.aws import testconn
from netmon.cloud import texts
from netmon.services.serialize import event_out

HEBREW = re.compile(r"[\u0590-\u05FF]")


@pytest.mark.parametrize("key", sorted(texts.EVENTS))
def test_every_event_round_trips(key: str) -> None:
    fam = texts.events()
    values = {k: fam.slot(k).sample for k in re.findall(r"\{(\w+)\}", texts.EVENTS[key]["en"])}
    out = texts.render(key, **values)
    assert texts.parse(out["en"]) == (key, values)  # the message code and its values
    assert texts.message_l10n(out["en"]) == out
    assert HEBREW.search(out["he"])


def test_types_ids_and_names_are_data() -> None:
    en = texts.render("gone_kept", type="vpn_connection", id="vpn-0qa1")["en"]
    he = texts.message_l10n(en)
    assert he is not None and "חיבור VPN vpn-0qa1" in he["he"]
    flow = texts.render("flow_source_error", name="prod 'logs'", code="AccessDenied")["en"]
    assert flow == "Flow-log source 'prod 'logs'' is in error (error AccessDenied)."
    assert "AccessDenied" in (texts.message_l10n(flow) or {})["he"]
    # not one of ours: None (the client shows the stored English)
    assert texts.message_l10n("Cloud widget w-1 is no longer in the inventory") is None
    assert texts.message_l10n("Something else") is None


def _event(kind: str, message: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=1, time=None, kind=kind, sensor_id=None, device_id=None, group_id=None,
        sensor_name=None, device_name=None, old_status=None, new_status=None, message=message,
    )  # fmt: skip


def test_cloud_system_events_carry_a_message_code() -> None:
    """[1.11 F] The cloud events read in the viewer's language from their message code (one
    mechanism for every system text); no `message_l10n` beside it. The flow-log source events
    have a code only while `cloud_traffic` is ON (OFF is today: as they were)."""
    from netmon.services import status_codes as sc

    msg = texts.render("gone_paused", type="instance", id="i-1")["en"]
    assert msg == "Cloud instance i-1 is no longer in the inventory; its device is paused"
    out = event_out(_event("system", msg))
    assert "message_l10n" not in out
    assert out["message_code"] == {
        "code": "cloud_gone_paused", "params": {"cloud_type": "instance", "id": "i-1"},
    }  # fmt: skip
    assert "message_code" not in event_out(_event("system", "Backup finished"))
    assert "message_code" not in event_out(_event("status_change", msg))
    flow = texts.render("flow_source_warning", name="logs", reasons="stale")["en"]
    try:
        sc.set_features(lambda name: False)
        out = event_out(_event("system", flow))
        assert "message_code" not in out and "message_l10n" not in out
        sc.set_features(lambda name: name == "cloud_traffic")
        assert event_out(_event("system", flow))["message_code"] == {
            "code": "flow_source_warning", "params": {"name": "logs", "reasons": "stale"},
        }  # fmt: skip
    finally:
        sc.set_features(None)


def test_step_detail_l10n() -> None:
    line = texts.join(
        [texts.detail("part_source", v="static"), texts.detail("part_role", v="arn:aws:iam::1:r")]
    )
    st = testconn.step("credentials", 0, True, line["en"], 0.0, l10n=line)
    assert st["detail"] == "source static, role arn:aws:iam::1:r"
    assert st["detail_l10n"] == {"en": st["detail"], "he": "מקור static, תפקיד arn:aws:iam::1:r"}
    assert "detail_l10n" not in testconn.step("hop", 1, False, "x", 0.0, "aws_network")
    regions = texts.detail("regions", n=2, list="eu-west-1, us-east-1")
    assert regions == {
        "en": "2 regions: eu-west-1, us-east-1",
        "he": "אזורים (2): eu-west-1, us-east-1",
    }
