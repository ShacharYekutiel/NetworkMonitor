"""[infra] IT-X1: the infrastructure line's features, asserted exactly (the network tests count
`FEATURES` without `INFRA_FEATURES`). Adding an infrastructure feature changes only this file."""

from __future__ import annotations

from netmon.services.features import FEATURES, INFRA_FEATURES, SETTING_KEYS, setting_key

EXPECTED = (
    "dashboards",
    "user_teams",
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
    "infra_mgmt_cmdlets",  # [infra-S6] option B (not an area)
    "aws_inventory",  # [1.10] AWS inventory (not a template area)
    "connection_health",  # [idea-S4] connection health page (not a template area)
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


def test_mgmt_cmdlets_is_not_an_area() -> None:
    """[infra-S6] `infra_mgmt_cmdlets` gates option B inside the applications area: a template's
    `requires.feature` can never name it, and it does not count as "an infra area is ON"."""
    from netmon.api import sensors
    from netmon.services.features import INFRA_AREA_FEATURES
    from netmon.templates import schema2

    assert INFRA_AREA_FEATURES == (
        "infra_servers", "infra_virtualization", "infra_storage", "infra_hardware",
        "infra_applications",
    )  # fmt: skip
    # the hard-coded copies can never drift from the registry
    assert tuple(sensors.INFRA_AREA_FEATURES) == INFRA_AREA_FEATURES
    assert tuple(schema2.INFRA_AREA_FEATURES) == INFRA_AREA_FEATURES


def test_no_legacy_teams_feature_name() -> None:
    """[teams-T] the 2b-3 Teams-channel toggle left `feature_teams_enabled` rows behind: the
    teams feature is `user_teams`, never `teams`."""
    assert "teams" not in FEATURES
