from netmon.models.alerts import (
    AlertRule,
    AlertRuleChannel,
    AlertRuleDevice,
    AlertRuleGroup,
    AlertRuleSensor,
    DeviceIncident,
    DeviceIncidentMember,
    NotificationChannel,
)
from netmon.models.base import Base
from netmon.models.dashboards import (  # [dash-D1]
    Dashboard,
    DashboardRevision,
    KioskScreenDashboard,
)
from netmon.models.discovery import (
    DiscoveryKnownHost,
    DiscoveryProfile,
    DiscoveryResult,
    DiscoveryScan,
)
from netmon.models.infra import (  # [infra-F0]
    InfraCollectionState,
    InfraCredentialBackoff,
    InfraInstance,
    InfraInstanceSet,
    NodeCredential,
    TemplateBinding,
)
from netmon.models.infra_cluster import InfraClusterSource  # noqa: F401 [infra-S4]
from netmon.models.infra_exchange import InfraExchangeOrg  # noqa: F401 [infra-S6]
from netmon.models.infra_netapp import InfraQueryCursor, InfraStorageSource  # noqa: F401 [infra-S2]
from netmon.models.infra_sharepoint import InfraSharepointFarm  # noqa: F401 [infra-S7]
from netmon.models.infra_sql import InfraSqlSource  # noqa: F401 [infra-S5]
from netmon.models.infra_vmware import (  # [infra-S1]
    InfraInventoryCondition,
    InfraObject,
    InfraPromotionRule,
    InfraRelation,
    InfraVsphereSource,
)
from netmon.models.infra_windows import InfraVendorEventFields, InfraWinrmHost  # noqa: F401 [infra-S3]
from netmon.models.inventory import (
    Device,
    DeviceTemplateSync,  # [idea-S5]
    Event,
    Group,
    Sensor,
    SensorChannel,
)
from netmon.models.links import DiscoveredObject, DiscoveryRule, UpgradeReport  # [1.11]
from netmon.models.operations import Operation, OperationFailure, OperationResult  # [ops]
from netmon.models.phase2b import MaintenanceWindow, TopologyLayout, TopologyLink, TopologyNeighbor
from netmon.models.profiles import (
    ConnectionProfile,
    ConnectionProfileAssignment,
    CredentialAccount,  # [idea-S9]
)
from netmon.models.settings import Setting
from netmon.models.teams import Team, TeamMember  # [teams-T]
from netmon.models.users import ApiToken, User

__all__ = [
    "AlertRule",
    "ApiToken",
    "AlertRuleChannel",
    "AlertRuleDevice",
    "AlertRuleGroup",
    "AlertRuleSensor",
    "Base",
    "ConnectionProfile",
    "CredentialAccount",
    "ConnectionProfileAssignment",
    "Dashboard",
    "DashboardRevision",
    "Device",
    "DeviceTemplateSync",
    "DiscoveredObject",  # [1.11]
    "DiscoveryRule",  # [1.11]
    "DeviceIncident",
    "DeviceIncidentMember",
    "DiscoveryKnownHost",
    "DiscoveryProfile",
    "DiscoveryResult",
    "DiscoveryScan",
    "Event",
    "Group",
    "InfraCollectionState",
    "InfraCredentialBackoff",
    "InfraInstance",
    "InfraInstanceSet",
    "InfraInventoryCondition",
    "InfraObject",
    "InfraPromotionRule",
    "InfraRelation",
    "InfraVsphereSource",
    "KioskScreenDashboard",
    "MaintenanceWindow",
    "NodeCredential",
    "NotificationChannel",
    "Operation",
    "OperationFailure",
    "OperationResult",
    "Sensor",
    "SensorChannel",
    "Setting",
    "Team",
    "TeamMember",
    "TemplateBinding",
    "TopologyLayout",
    "TopologyLink",
    "TopologyNeighbor",
    "UpgradeReport",  # [1.11]
    "User",
]

# [1.11] ORM statements see schema-2 links only unless they opt in (netmon.links.guard)
from netmon.links import guard as _links_guard  # noqa: E402, F401

# [1.11 stage B] `devices.kind` follows the 1.10 writes of infra_kind / identity (links.kind)
from netmon.links import kind as _device_kind  # noqa: E402, F401
