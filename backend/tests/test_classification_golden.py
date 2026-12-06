"""Regression guard for device classification (rules 1-18).

`fixtures/classification_golden.json` was generated from classify.py as it was BEFORE the 1.8.1
Mellanox / NVIDIA rules (script: the corpus is test_discovery_units.CASES, the sysDescr /
sysObjectID of every simulator .snmprec file, a grid of every vendor-table enterprise and Net-SNMP
sub-OID x typical sysDescrs including Linux servers named "cumulus" / "sonic-dev", and the
Mellanox UFM / NEO / non-switch arcs). Every device class and rule number must stay identical.
The only intended difference: the vendor of a Mellanox-enterprise (33049) device that is not a
switch is now "mellanox" (was None); its class does not change."""

from __future__ import annotations

import json
from pathlib import Path

from netmon.discovery.classify import classify_rule

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures" / "classification_golden.json").read_text("utf-8")
)


def test_no_existing_classification_changes() -> None:
    assert len(GOLDEN) > 500
    diffs = []
    for c in GOLDEN:
        cls, vendor, rule = classify_rule(
            c["sys_object_id"],
            c["sys_descr"],
            c["sys_name"],
            c["probes"],
            c["pf"],
            c["open_ports"],
            c["snmp_ok"],
        )
        want_cls, want_vendor, want_rule = c["expected"]
        if (c["sys_object_id"] or "").startswith("1.3.6.1.4.1.33049."):
            want_vendor = "mellanox"  # [1.8.1] vendor table entry; class unchanged
        if (cls, vendor, rule) != (want_cls, want_vendor, want_rule):
            diffs.append((c["source"], c["sys_object_id"], c["sys_descr"], c["expected"], cls))
    assert diffs == []
