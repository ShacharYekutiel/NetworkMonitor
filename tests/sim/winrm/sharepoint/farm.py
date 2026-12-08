"""[infra-S7] S7-Q0 / Q1 / Q2 — the synthetic SharePoint farms shared by the S7 simulators (architecture § IT.12.13):
the WS-Man sim's server overlays (`build_overlays.py` → `<version>/<SERVER>.json`), the HTTP mock's sites
(`build_http.py` → `http_sites.json`, served by `tests/sim/sharepoint_http.py`) and the TDS stub's instances
(`tests/sim/tds/build_sharepoint.py` → `tests/sim/tds/fixtures/sharepoint_<version>.json`).

**SYNTHETIC.** Written from Microsoft's documentation as the team remembers it; nothing was recorded from a real
server. Every registry key / value, service, counter class / property, event source, header and database name is
**unverified** per version (IT.12.15). Names are invented (`QA-SPSE-01`, `QA-SPFARM-SE`), the domain is
`example.test`, there are no IP addresses in the data (the HTTP mock picks loopback addresses at run time), GUIDs are
uuid5 values of the names. Values the product must never read or keep carry `LEAK_MARKER` (the registry `dsn`, the
`Set-Cookie` values); the `dsn` password is generated per run by the WS-Man sim (`DSN_PASSWORD` placeholder).

Farms:
- `QA-SPFARM-SE` (Subscription Edition, build 16.0.20326.20278): QA-SPSE-01 and QA-SPSE-02 (web front ends with
  Distributed Cache), QA-SPSE-03 (application with search; Central Administration). Published address: the load
  balancer `spse-lb.example.test`. QA-SPSE-02 is the failing member: `SPTimerV4` (automatic) stopped, the
  `SP-Intranet` pool shutting down, ASP.NET requests rejected, `intranet` answers 503 with health score 10.
- `QA-SPFARM-SE2` (SE, one server QA-SPSE-11, `SingleServerFarm`): the "server of another farm" — same version,
  different `farm_id`.
- `QA-SPFARM-19` (2019, build 16.0.10417.20027): QA-SP19-01 and QA-SP19-02 (a two-server farm). LB
  `sp19-lb.example.test`.
- `QA-SPFARM-16` (2016, build 16.0.5565.1001, one server QA-SP16-01, `SingleServerFarm`; no load balancer: the
  published address is the server).
Pure module (no I/O).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

DOMAIN = "example.test"
NETBIOS = "EXAMPLE"
LEAK_MARKER = "QA-LEAK-MARKER"
DSN_PASSWORD = "{dsn_password}"  # replaced per run by tests/sim/winrm/server.py (never committed)
NS_UUID = uuid.UUID("3c1e7a52-8d0b-4f5e-9b7a-5e2a9c0d7f31")

# registry (IT.12.4; recollection, unverified)
WSE_KEY = "SOFTWARE\\Microsoft\\Shared Tools\\Web Server Extensions"
SP_KEY = WSE_KEY + "\\16.0"
WSS_KEY = SP_KEY + "\\WSS"
SECURE_KEY = SP_KEY + "\\Secure"
CONFIGDB_KEY = SECURE_KEY + "\\ConfigDb"
DLL_PATH = (
    "C:\\Program Files\\Common Files\\microsoft shared\\Web Server Extensions\\16\\ISAPI\\Microsoft.SharePoint.dll"
)

# versions: builds are believed-typical within the verified ranges of IT.12.5 (revisions invented)
VERSIONS = {
    "se": {"label": "SharePoint Server Subscription Edition", "build": "16.0.20326.20278", "os_fixture": "2025",
           "sql_fixture": "2022"},
    "2019": {"label": "SharePoint Server 2019", "build": "16.0.10417.20027", "os_fixture": "2019",
             "sql_fixture": "2019"},
    "2016": {"label": "SharePoint Server 2016", "build": "16.0.5565.1001", "os_fixture": "2016",
             "sql_fixture": "2016"},
}  # fmt: skip


def guid(name: str) -> str:
    return str(uuid.uuid5(NS_UUID, name))


def guid_hex(name: str) -> str:
    """SharePoint's database-name suffix form (32 hex, no dashes)."""
    return uuid.uuid5(NS_UUID, name).hex


def team_services(version: str) -> str:
    """`MicrosoftSharePointTeamServices` header value (format `16.0.0.<build>`: recollection, unverified)."""
    b = VERSIONS[version]["build"].split(".")
    return f"16.0.0.{b[2]}"


@dataclass(frozen=True)
class Server:
    name: str
    version: str
    farm: str
    role: str  # MinRole (`…\16.0\WSS` ServerRole)
    central_admin: bool = False
    search: bool = False

    @property
    def fqdn(self) -> str:
        return f"{self.name.lower()}.{DOMAIN}"


@dataclass(frozen=True)
class Answer:
    """One vhost's answer on one server: status, SharePoint health score (None = header absent)."""

    status: int
    health: int | None = 0
    duration_ms: int = 12


@dataclass(frozen=True)
class WebApp:
    id: str
    host: str
    scheme: str  # https | http
    cert: str | None  # valid | expiring | wrong_name | self_signed (https only)
    status: int  # default answer: 200 | 302 | 401 (503 per server below)
    keyword: str | None = None  # text in a 200 body
    content_db: str = ""
    per_server: dict[str, Answer] = field(default_factory=dict)  # server name → a different answer


@dataclass(frozen=True)
class Database:
    name: str
    kind: str  # config | admin_content | content | service | other
    size_mb: int = 2048
    state: str = "ONLINE"
    recovery: str = "FULL"


@dataclass(frozen=True)
class Farm:
    name: str
    version: str
    servers: tuple[Server, ...]
    lb: str | None  # the published address's name (None: the single server is the published address)
    web_apps: tuple[WebApp, ...]
    sql_instance: str | None
    databases: tuple[Database, ...]

    @property
    def farm_id(self) -> str:
        return guid(self.name)

    @property
    def published(self) -> str:
        return self.lb or self.servers[0].fqdn

    def content_dbs(self) -> list[str]:
        return [d.name for d in self.databases if d.kind in ("content", "admin_content")]


def _service_dbs(farm: str, *, ups: bool = True, sync: bool = False) -> list[Database]:
    g = guid_hex
    names = [
        f"Search_Service_Application_DB_{g(farm + 'search')}",
        f"Search_Service_Application_CrawlStoreDB_{g(farm + 'crawl')}",
        f"Search_Service_Application_LinksStoreDB_{g(farm + 'links')}",
        f"Search_Service_Application_AnalyticsReportingStoreDB_{g(farm + 'analytics')}",
        f"Managed Metadata Service_{g(farm + 'mms')}",
        f"Secure_Store_Service_DB_{g(farm + 'sss')}",
        f"AppMng_Service_DB_{g(farm + 'appmng')}",
        f"Bdc_Service_DB_{g(farm + 'bdc')}",
        "WSS_UsageApplication",
        f"StateService_{g(farm + 'state')}",
    ]
    if ups:
        names += [f"User Profile Service Application_ProfileDB_{g(farm + 'profile')}",
                  f"User Profile Service Application_SocialDB_{g(farm + 'social')}"]  # fmt: skip
    if sync:  # 2016 still has the synchronization database (recollection)
        names.append(f"User Profile Service Application_SyncDB_{g(farm + 'sync')}")
    return [Database(n, "service", size_mb=512, recovery="SIMPLE") for n in names]


def _farm_dbs(farm: str, content: list[Database], **kw: bool) -> tuple[Database, ...]:
    return (
        Database("SharePoint_Config", "config", size_mb=1024),
        Database(f"SharePoint_AdminContent_{guid_hex(farm + 'ca')}", "admin_content", size_mb=256),
        *content,
        *_service_dbs(farm, **kw),
    )


SE_FARM = Farm(
    name="QA-SPFARM-SE",
    version="se",
    servers=(
        Server("QA-SPSE-01", "se", "QA-SPFARM-SE", "WebFrontEndWithDistributedCache"),
        Server("QA-SPSE-02", "se", "QA-SPFARM-SE", "WebFrontEndWithDistributedCache"),
        Server("QA-SPSE-03", "se", "QA-SPFARM-SE", "ApplicationWithSearch", central_admin=True, search=True),
    ),
    lb="spse-lb.example.test",
    web_apps=(
        WebApp("intranet", "intranet.example.test", "https", "valid", 401, content_db="WSS_Content_Intranet",
               per_server={"QA-SPSE-02": Answer(503, health=10, duration_ms=0)}),
        WebApp("my", "my.example.test", "https", "expiring", 302, content_db="SP_Content_MySites"),
        WebApp("portal", "portal.example.test", "https", "wrong_name", 200, keyword="Welcome to the QA portal",
               content_db="SP_Content_Portal"),
        WebApp("legacy", "legacy.example.test", "https", "self_signed", 200, keyword="QA legacy site",
               content_db="WSS_Content_Legacy"),
        WebApp("teams", "teams.example.test", "http", None, 401, content_db="WSS_Content_Teams",
               per_server={"QA-SPSE-01": Answer(401, health=3, duration_ms=40)}),
    ),
    sql_instance="QA-SQLSP-01",
    databases=_farm_dbs("QA-SPFARM-SE", [
        Database("WSS_Content_Intranet", "content", size_mb=81920),
        Database("WSS_Content_Teams", "content", size_mb=30720),
        Database("WSS_Content_Legacy", "content", size_mb=235520),  # > 200 GB: owner item 34 warning
        Database("SP_Content_MySites", "content", size_mb=153600),
        Database("SP_Content_Portal", "content", size_mb=10240, state="RECOVERY_PENDING"),
    ]),
)  # fmt: skip

SE_OTHER_FARM = Farm(
    name="QA-SPFARM-SE2",
    version="se",
    servers=(Server("QA-SPSE-11", "se", "QA-SPFARM-SE2", "SingleServerFarm", central_admin=True, search=True),),
    lb=None,
    web_apps=(WebApp("other", "other.example.test", "https", "valid", 401, content_db="WSS_Content_Other"),),
    sql_instance=None,  # SQL of the other farm is not simulated
    databases=(),
)

FARM_19 = Farm(
    name="QA-SPFARM-19",
    version="2019",
    servers=(
        Server("QA-SP19-01", "2019", "QA-SPFARM-19", "WebFrontEnd"),
        Server("QA-SP19-02", "2019", "QA-SPFARM-19", "ApplicationWithSearch", central_admin=True, search=True),
    ),
    lb="sp19-lb.example.test",
    web_apps=(
        WebApp("intranet19", "intranet19.example.test", "https", "valid", 401, content_db="WSS_Content_Intranet19"),
        WebApp("projects19", "projects19.example.test", "https", "valid", 302, content_db="SP_Content_Projects19"),
    ),
    sql_instance="QA-SQLSP-19",
    databases=_farm_dbs("QA-SPFARM-19", [
        Database("WSS_Content_Intranet19", "content", size_mb=40960),
        Database("SP_Content_Projects19", "content", size_mb=20480),
    ]),
)  # fmt: skip

FARM_16 = Farm(
    name="QA-SPFARM-16",
    version="2016",
    servers=(Server("QA-SP16-01", "2016", "QA-SPFARM-16", "SingleServerFarm", central_admin=True, search=True),),
    lb=None,
    web_apps=(WebApp("intranet16", "intranet16.example.test", "http", None, 401, content_db="WSS_Content"),),
    sql_instance="QA-SQLSP-16",
    # the first web application's default content database is plain `WSS_Content` (recollection); the instance is
    # shared with a non-SharePoint application whose database name also contains "content" (owner item 33: the
    # default pattern `(?i)content` over-matches on a shared instance)
    databases=(
        *_farm_dbs("QA-SPFARM-16", [
            Database("WSS_Content", "content", size_mb=51200),
            Database("SP_Content_Projects16", "content", size_mb=8192),
        ], sync=True),
        Database("QA_ContentArchive", "other", size_mb=4096),
        Database("qa_hr_app", "other", size_mb=2048),
    ),
)  # fmt: skip

FARMS: tuple[Farm, ...] = (SE_FARM, SE_OTHER_FARM, FARM_19, FARM_16)


def farm(name: str) -> Farm:
    return next(f for f in FARMS if f.name.lower() == name.lower())


def servers() -> list[Server]:
    return [s for f in FARMS for s in f.servers]


def server(name: str) -> Server:
    return next(s for s in servers() if s.name.lower() == name.lower())


def farm_of(s: Server) -> Farm:
    return farm(s.farm)


# per-server failures (the farm's failing member)
STOPPED_AUTO = {"QA-SPSE-02": {"SPTimerV4"}}
