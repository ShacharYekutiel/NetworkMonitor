"""[dash-D1] / [teams-T] D1-B9: the infrastructure keys of `PUT /api/settings`.

`InfraSettingsPut` is mixed into `SettingsPut`. The two toggles are written by the existing feature
loop of `api/settings.py` (it iterates the feature registry, so `feature_user_teams_enabled`
takes effect only once the `user_teams` feature is registered by T-B2; until then it is ignored).
The legacy 2b-3 key `feature_teams_enabled` is not a field: it stays ignored like any unknown key.
The [dash-D1] limit keys (data-model § [dash-D1] Limits) are written by `put_limits`, the
one call in `api/settings.py`. Ranges: `services.settings.DASHBOARD_LIMITS` (one source)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from netmon.services.settings import DASHBOARD_LIMITS, INFRA_FLAGS, TEAMS_SETTINGS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _limit(key: str) -> Any:
    _default, lo, hi = {**DASHBOARD_LIMITS, **TEAMS_SETTINGS}[key]
    return Field(default=None, ge=lo, le=hi, strict=True)  # strict: `true` is not 1


class InfraSettingsPut(BaseModel):
    feature_dashboards_enabled: bool | None = None
    feature_user_teams_enabled: bool | None = None  # [teams-T] (not the legacy 2b-3 key)
    # [infra-F0] the area toggles (written by the feature loop) and the boolean settings
    feature_infra_servers_enabled: bool | None = None
    feature_infra_virtualization_enabled: bool | None = None
    feature_infra_storage_enabled: bool | None = None
    feature_infra_hardware_enabled: bool | None = None
    feature_infra_applications_enabled: bool | None = None
    infra_user_sql_allowed: bool | None = Field(default=None, strict=True)
    dashboards_max_per_user: int | None = _limit("dashboards_max_per_user")
    dashboards_max_per_team: int | None = _limit("dashboards_max_per_team")
    dashboards_max_widgets: int | None = _limit("dashboards_max_widgets")
    dashboards_max_variables: int | None = _limit("dashboards_max_variables")
    dashboards_max_chart_series: int | None = _limit("dashboards_max_chart_series")
    dashboards_max_selector_items: int | None = _limit("dashboards_max_selector_items")
    dashboards_data_budget_ms: int | None = _limit("dashboards_data_budget_ms")
    dashboards_data_max_bytes: int | None = _limit("dashboards_data_max_bytes")
    dashboards_definition_max_bytes: int | None = _limit("dashboards_definition_max_bytes")
    dashboards_revisions_kept: int | None = _limit("dashboards_revisions_kept")
    dashboards_cache_s: int | None = _limit("dashboards_cache_s")
    dashboards_chart_max_points: int | None = _limit("dashboards_chart_max_points")
    kiosk_rotation_max: int | None = _limit("kiosk_rotation_max")
    ws_subscription_max_ids: int | None = _limit("ws_subscription_max_ids")
    teams_ldap_max_groups_per_login: int | None = _limit("teams_ldap_max_groups_per_login")


async def put_limits(body: Any, fields: set[str], session: AsyncSession) -> None:
    """Write the limit keys present in the request (null / omitted = keep)."""
    from netmon.services import settings as settings_svc

    for key in (*DASHBOARD_LIMITS, *TEAMS_SETTINGS):
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, int(getattr(body, key)))
    for key in INFRA_FLAGS:  # [infra-F0]
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, bool(getattr(body, key)))


async def after_put(rt: Any, before: dict[str, Any], after: dict[str, Any]) -> None:
    """[infra-F0] After the commit: a change of `infra_user_sql_allowed` reloads the template
    registry, so user templates with `sql_query` queries become errors (switch OFF) or load
    again (ON) — architecture § IT.3.5."""
    if bool(before.get("infra_user_sql_allowed")) == bool(after.get("infra_user_sql_allowed")):
        return
    from netmon.templates import registry

    await registry.reload(rt)
