"""[infra-S3] Windows servers over WinRM: the feature gate and the start-up capabilities
(data-model / api.md § [infra-S3]). Feature `infra_servers`; OFF → `409 feature_disabled`
(`details: [{"feature": "infra_servers"}]`)."""

from __future__ import annotations

from typing import Any

from netmon.services.features import feature_error

FEATURE = "infra_servers"
SOURCE = "winrm"


def servers_on(rt: Any) -> bool:
    features = getattr(rt, "features", None)
    return bool(features is not None and features.enabled(FEATURE))


def require_servers(rt: Any) -> None:
    if not servers_on(rt):
        raise feature_error(FEATURE)
