"""[2b-3] Feature toggles (architecture section 12.0, data-model "Feature toggles").

Every 2b-3 feature is behind a `feature_<name>_enabled` setting (default false). `rt.features`
(`FeatureManager`) holds the current values and starts/stops the runtime parts of a feature
without a restart. Routers guard their endpoints with the `feature_disabled(...)` dependency:

    from netmon.services.features import feature_disabled
    router = APIRouter(dependencies=[Depends(feature_disabled("audit"))])
    @router.get("/api/x", dependencies=[Depends(feature_disabled("traps", "syslog"))])  # any-of

or call `require(rt, "lag")` / `rt.features.enabled("lag")` inline. A disabled feature
answers `409 feature_disabled` with `details: [{"feature": "<name>"}]`.

Other modules can react to a change with `rt.features.add_listener(callback)`; the callback
(sync or async) gets `(name, on)` after the built-in start/stop of that feature.

[3] Phase-3 runtime parts register as components (architecture § 13.1 startup order):

    rt.features.register(component)   # before rt.features.start(), e.g. in Runtime.start()

A component has `features: tuple[str, ...]` (the names it reacts to) and the async methods
`start(snapshot: dict[str, bool])` (startup, called in registration order after the 2b-3
ingest), `feature_changed(name, on)` (runtime toggle of one of its features) and `stop()`
(shutdown, reverse registration order, before the 2b-3 ingest stops).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import Request

from netmon.api.errors import ApiError

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.features")

FEATURES: tuple[str, ...] = (
    "traps",
    "syslog",
    "event_alerts",
    "lag",
    "ldap",
    "audit",
    "timeline",
    "flapping",
    "siem_forwarding",
    # [3] phase 3 (architecture § 13.0)
    "config_backup",
    "flows",
    "new_device_alerts",
    "sso_kerberos",
    "sso_oidc",
    "reports",
    "noc",
    "chat_ack",
    # [3b] assistant and AI features (architecture § 14.0.1; netmon.assistant.gates)
    "assistant",
    "ai_explain_alert",
    "ai_correlation",
    "ai_alert_notes",
    "ai_config_diff",
    "ai_syslog_digest",
    "ai_rule_drafts",
    "ai_template_drafts",
    "ai_knowledge",
    "ai_chat_ask",
    "ai_report_summary",
    # [severity] alert severity (netmon.services.severity)
    "alert_severity",
    # [1.10.0] part 2 (network line): VPC Flow Logs (netmon.aws.flowlogs); no FEATURE_REQUIRES.
    # Before the infra block: every network feature precedes the infra ones (test_infra_features)
    "aws_flow_logs",
    "dashboards",  # [dash-D1] dashboard builder (netmon.dashboards)
    "user_teams",  # [teams-T] teams (netmon.services.teams); not the 2b-3 `teams` key
    # [infra-F0] infrastructure areas: a schema-2 template's `requires.feature` names one
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
    # [infra-S6] option B of the applications area (management cmdlets, design § 9.1): not an
    # area of its own; it needs `infra_applications` and a per-organisation opt-in as well
    "infra_mgmt_cmdlets",
    # [1.10] AWS inventory and the cloud map (architecture § 15.2.3; docs/dev/aws-inventory-1.10.md)
    "aws_inventory",
    # [idea-S4] the connection health page (read only; services/connhealth.py)
    "connection_health",
)
# [infra] the infrastructure line's features (architecture § IT.4, IT-X1), append-only. Network
# tests count `FEATURES` without these, so neither line's additions break the other's count.
INFRA_FEATURES: tuple[str, ...] = (
    "dashboards",
    "user_teams",
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
    "infra_mgmt_cmdlets",  # [infra-S6] not an area (NON_AREA_FEATURES); needs infra_applications
    "aws_inventory",  # [1.10] not a template area (NON_AREA_FEATURES)
    "connection_health",  # [idea-S4] not a template area (NON_AREA_FEATURES)
)
# [infra-S6] a feature that runs only while another is ON: stored ON with that one OFF it is
# "inactive" (nothing runs; the setting is kept and comes back with the other one)
FEATURE_REQUIRES: dict[str, str] = {"infra_mgmt_cmdlets": "infra_applications"}


def dependents_of(feature: str, values: Any) -> list[str]:
    """The features stored ON that require `feature`."""
    return [
        n
        for n, req in FEATURE_REQUIRES.items()
        if req == feature and bool(values.get(f"feature_{n}_enabled"))
    ]


# [infra-F0] the area toggles (data-model § [infra-F0] Settings keys)
# [infra-S6] explicit exclusion: an area appended later is never dropped silently
NON_AREA_FEATURES: tuple[str, ...] = (
    "dashboards", "user_teams", "infra_mgmt_cmdlets", "aws_inventory", "connection_health",
)  # fmt: skip
INFRA_AREA_FEATURES: tuple[str, ...] = tuple(
    f for f in INFRA_FEATURES if f not in NON_AREA_FEATURES
)
PHASE3_FEATURES: tuple[str, ...] = FEATURES[
    FEATURES.index("config_backup") : FEATURES.index("chat_ack") + 1
]
PHASE3B_FEATURES: tuple[str, ...] = FEATURES[
    FEATURES.index("assistant") : FEATURES.index("ai_report_summary") + 1
]
# Teams notifications and API tokens were toggles before; they are now always available. A
# stored `feature_teams_enabled` / `feature_api_tokens_enabled` row is ignored (settings
# `get_all` only reads known keys) and `PUT /api/settings` ignores those keys like any other
# unknown key.
APPLY_TIMEOUT_S = 5.0

Listener = Callable[[str, bool], Awaitable[None] | None]


def setting_key(name: str) -> str:
    return f"feature_{name}_enabled"


SETTING_KEYS = {setting_key(n): n for n in FEATURES}


def feature_error(*names: str) -> ApiError:
    which = " or ".join(names)
    return ApiError(
        409,
        "feature_disabled",
        f"The feature {which} is turned off",
        [{"feature": n} for n in names],
    )


def require(rt: Any, *names: str) -> None:
    """Raise 409 feature_disabled unless at least one of `names` is ON."""
    features = getattr(rt, "features", None)
    if features is None or not any(features.enabled(n) for n in names):
        raise feature_error(*names)


def feature_disabled(*names: str) -> Callable[..., Any]:
    """Router dependency: 409 `feature_disabled` unless one of `names` is ON.

    [1.8.1] The caller is authenticated first (the `current_user` dependency, shared with the
    endpoint's own, so it runs once): an anonymous caller gets ``401`` whatever the feature
    state, and cannot tell from ``409`` / ``404`` which features are turned on."""
    from fastapi import Depends

    from netmon.api.deps import current_user

    for n in names:
        if n not in FEATURES:
            raise ValueError(f"unknown feature {n!r}")

    async def dependency(request: Request, _user: Any = Depends(current_user)) -> None:
        require(request.app.state.rt, *names)

    dependency.__name__ = f"feature_{'_or_'.join(names)}"
    return dependency


class FeatureManager:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.values: dict[str, bool] = dict.fromkeys(FEATURES, False)
        self._listeners: list[Listener] = []
        self._components: list[Any] = []  # [3]
        self._lock = asyncio.Lock()
        self.started = False

    # ---------------------------------------------------------------- read
    def enabled(self, name: str) -> bool:
        return bool(self.values.get(name, False))

    def snapshot(self) -> dict[str, bool]:
        return {n: bool(self.values.get(n, False)) for n in FEATURES}

    def add_listener(self, callback: Listener) -> None:
        self._listeners.append(callback)

    def register(self, component: Any) -> None:
        """[3] A phase-3 runtime component (see the module docstring)."""
        if component not in self._components:
            self._components.append(component)

    def component(self, cls_name: str) -> Any:
        for c in self._components:
            if type(c).__name__ == cls_name:
                return c
        return None

    async def load(self) -> dict[str, bool]:
        from netmon.services import settings as settings_svc

        async with self.rt.sessionmaker() as session:
            values = await settings_svc.get_all(session)
        self.values = {n: bool(values.get(setting_key(n), False)) for n in FEATURES}
        return self.snapshot()

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        """Startup: load the toggles and start what is ON (forwarders -> pipeline -> rules
        -> flapping -> receivers, see netmon.ingest.service)."""
        await self.load()
        ingest = getattr(self.rt, "ingest", None)
        if ingest is not None:
            await ingest.start(self.snapshot())
        for comp in list(self._components):  # [3] in registration order
            try:
                await comp.start(self.snapshot())
            except Exception:  # noqa: BLE001 - the server always starts
                log.exception("Starting %s failed", type(comp).__name__)
        self.started = True

    async def stop(self) -> None:
        for comp in reversed(self._components):  # [3]
            try:
                await comp.stop()
            except Exception:  # noqa: BLE001
                log.exception("Stopping %s failed", type(comp).__name__)
        ingest = getattr(self.rt, "ingest", None)
        if ingest is not None:
            await ingest.stop()
        self.started = False

    async def apply(self, changed: dict[str, bool]) -> None:
        """After `PUT /api/settings` committed: start/stop the changed features and broadcast
        `features.changed`. A failing start leaves the toggle ON (the error is reported by the
        component, e.g. the ingest status)."""
        changed = {n: bool(v) for n, v in changed.items() if n in FEATURES}
        if not changed:
            return
        async with self._lock:
            effective = {n: v for n, v in changed.items() if self.values.get(n) != v}
            self.values.update(changed)
            for name, on in effective.items():
                await self._apply_one(name, on)
        self.rt.hub.broadcast("features.changed", {"features": self.snapshot()})

    async def _apply_one(self, name: str, on: bool) -> None:
        ingest = getattr(self.rt, "ingest", None)
        if ingest is not None and self.started:
            try:
                await asyncio.wait_for(ingest.feature_changed(name, on), APPLY_TIMEOUT_S * 2)
            except TimeoutError:
                log.warning("Applying feature %s=%s took too long", name, on)
            except Exception:  # noqa: BLE001 - a toggle never breaks the request
                log.exception("Applying feature %s=%s failed", name, on)
        if self.started:
            for comp in list(self._components):  # [3]
                if name not in getattr(comp, "features", ()):
                    continue
                try:
                    await asyncio.wait_for(comp.feature_changed(name, on), APPLY_TIMEOUT_S * 2)
                except TimeoutError:
                    log.warning("Applying feature %s=%s took too long", name, on)
                except Exception:  # noqa: BLE001
                    log.exception("Applying feature %s=%s failed", name, on)
        for cb in list(self._listeners):
            try:
                res = cb(name, on)
                if inspect.isawaitable(res):
                    await asyncio.wait_for(res, APPLY_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                log.exception("Feature listener failed for %s", name)

    async def reset(self) -> None:
        """Tests: everything OFF (as on a fresh install)."""
        await self.apply(dict.fromkeys(FEATURES, False))
