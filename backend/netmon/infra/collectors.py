"""[1.11 stage E] The server and hardware collectors' switches (docs/design-1.11.md §13.4).

One toggle `server_collectors` ("Server and hardware collectors", OFF) with a nested switch per
collector (`hyperv`, `linux_ssh`, `redfish`, `ipmi`, each OFF): a collector is ON only while both
are ON (`FeatureManager.enabled`). A schema-2 template names its switch in `requires.collector`.
While the switch is OFF the template is not listed and cannot be linked (`409
feature_disabled`), and an existing link collects nothing: its sensors read unknown with
`off_message` (nothing is deleted; ON again resumes).

Pure apart from `rt.features`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.services.features import COLLECTOR_FEATURES, feature_error

PARENT = "server_collectors"
LABELS: dict[str, str] = {
    "hyperv": "Hyper-V",
    "linux_ssh": "Linux over SSH",
    "redfish": "Redfish",
    "ipmi": "IPMI",
}
# credential kind -> the collector that brings it (a kind only one collector uses)
KIND_COLLECTOR: dict[str, str] = {"ipmi": "ipmi"}
assert tuple(LABELS) == COLLECTOR_FEATURES


def collector_of(template_or_snapshot: Mapping[str, Any]) -> str | None:
    """The `requires.collector` of a normalised template or of a binding snapshot."""
    meta = template_or_snapshot.get("template") or template_or_snapshot
    c = (meta.get("requires") or {}).get("collector")
    return str(c) if c else None


def on(rt: Any, collector: str | None) -> bool:
    """True for a template without a collector switch; else the switch (with its parent)."""
    if collector is None:
        return True
    features = getattr(rt, "features", None)
    return features is not None and bool(features.enabled(collector))


def template_on(rt: Any, template_or_snapshot: Mapping[str, Any]) -> bool:
    return on(rt, collector_of(template_or_snapshot))


def require(rt: Any, template_or_snapshot: Mapping[str, Any]) -> None:
    """`409 feature_disabled` naming the collector (and its parent while that is OFF)."""
    c = collector_of(template_or_snapshot)
    if c is None or on(rt, c):
        return
    features = getattr(rt, "features", None)
    parent_on = features is not None and bool(features.enabled(PARENT))
    raise feature_error(*((c,) if parent_on else (PARENT, c)))


def off_message(collector: str) -> str:
    return f"{LABELS.get(collector, collector)} collector is off (Settings › Features)"
