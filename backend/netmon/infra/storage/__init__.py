"""[infra-S2] NetApp ONTAP / storage sources (data-model § [infra-S2]; architecture § IT.7).

The feature gate of every [infra-S2] route and write: `feature_infra_storage_enabled` (OFF by
default). While OFF every [infra-S2] endpoint answers `409 feature_disabled` with
`details: [{"feature": "infra_storage"}]`, before any validation (routers use `storage_gate`,
the S1 lesson: a dependency runs before FastAPI's body / path / query validation)."""

from __future__ import annotations

from typing import Any

from netmon.services.features import feature_error

FEATURE = "infra_storage"
SOURCE = "storage_api"  # the collector source (and the credential kind)


def storage_on(rt: Any) -> bool:
    features = getattr(rt, "features", None)
    return bool(features is not None and features.enabled(FEATURE))


def require_storage(rt: Any) -> None:
    """`409 feature_disabled` (`details: [{"feature": "infra_storage"}]`) while OFF."""
    if not storage_on(rt):
        raise feature_error(FEATURE)
