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


def test_no_legacy_teams_feature_name() -> None:
    """[teams-T] the 2b-3 Teams-channel toggle left `feature_teams_enabled` rows behind: the
    teams feature is `user_teams`, never `teams`."""
    assert "teams" not in FEATURES
