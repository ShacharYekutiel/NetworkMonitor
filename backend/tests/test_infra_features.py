"""[infra] IT-X1: the infrastructure line's features, asserted exactly (the network tests count
`FEATURES` without `INFRA_FEATURES`). Adding an infrastructure feature changes only this file."""

from __future__ import annotations

from netmon.services.features import FEATURES, INFRA_FEATURES, SETTING_KEYS, setting_key

# [1.11 stage D] the five area toggles and `infra_mgmt_cmdlets` are removed (RETIRED_FEATURES)
EXPECTED = (
    "dashboards",
    "user_teams",
    "cloud_inventory",  # [1.10] AWS inventory
    # [1.11 stage E] one parent switch and the four collectors nested under it (E-Q1)
    "server_collectors",
    "hyperv",
    "linux_ssh",
    "redfish",
    "ipmi",
)
RETIRED = (
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
    "infra_mgmt_cmdlets",
)


def test_infra_features_exactly() -> None:
    assert INFRA_FEATURES == EXPECTED


def test_infra_features_registered_after_the_network_ones() -> None:
    """Append-only: every infra feature is registered, after every network feature."""
    assert set(INFRA_FEATURES) <= set(FEATURES)
    first = min(FEATURES.index(f) for f in INFRA_FEATURES)
    assert all(f in INFRA_FEATURES for f in FEATURES[first:])
    for f in INFRA_FEATURES:
        assert SETTING_KEYS[setting_key(f)] == f


def test_area_toggles_are_retired() -> None:
    """[1.11 stage D] the area toggles are no longer features (no setting, no API gate); a 1.10
    code path that still asks reads "available"; a template's `requires.feature` names an area
    (a label) and the copies never drift."""
    from types import SimpleNamespace

    from netmon.services.features import RETIRED_FEATURES, FeatureManager, require
    from netmon.templates import schema2

    assert RETIRED_FEATURES == RETIRED
    assert not set(RETIRED) & set(FEATURES)
    assert tuple(schema2.INFRA_AREAS) == RETIRED[:5]
    fm = FeatureManager(SimpleNamespace())
    assert all(fm.enabled(n) for n in RETIRED)
    assert not any(setting_key(n) in SETTING_KEYS for n in RETIRED)
    require(SimpleNamespace(features=fm), "infra_servers")  # never 409


def test_no_legacy_teams_feature_name() -> None:
    """[teams-T] the 2b-3 Teams-channel toggle left `feature_teams_enabled` rows behind: the
    teams feature is `user_teams`, never `teams`."""
    assert "teams" not in FEATURES
