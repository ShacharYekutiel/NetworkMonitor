"""[infra-S6] S6-Q5 / S6-Q0 — the synthetic Exchange organisation shared by the S6 simulators
(architecture § IT.11.15): the PSRP stub's CLIXML (`build_clixml.py`), the LDAP sim's configuration-NC objects
(`tests/sim/ldap/exchange.yaml`) and the WS-Man sim's Exchange-server data (`tests/sim/winrm/exchange/`).

**SYNTHETIC.** Written from Microsoft's documentation as the team remembers it; nothing was recorded from a real
server. Every class, attribute, property, counter and build number is **unverified** per version. Names are invented
(`QA-ExOrg`, `QA-EXSE-01`, `DB-SE-01`), the domain is `example.test`, the only address is from TEST-NET-1
(192.0.2.0/24, RFC 5737). Values that must never reach a product output carry `LEAK_MARKER`.

One organisation of mixed versions (a migration in progress, which Exchange supports):
- `QA-DAG-SE`: QA-EXSE-01, QA-EXSE-02 (Subscription Edition); an administrative access point (cluster name =
  DAG name, address 192.0.2.50) → the S4 cluster binding by name. QA-EXSE-02 is **in maintenance**
  (`ServerWideOffline` Inactive) and DB-SE-02 is mounted on QA-EXSE-01, **not** its preferred server.
- `QA-DAG-19`: QA-EX19-01, QA-EX19-02 (2019); IP-less (no administrative access point → no cluster). The passive
  copy DB19-02 on QA-EX19-01 lags (copy 12, replay 140); QA-EX19-01 has 2 poison messages.
- QA-EX16-01 (2016), no DAG, one database; one of its certificates has expired.
Pure module (no I/O).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field

DOMAIN = "example.test"
NETBIOS = "EXAMPLE"
BASE_DN = "DC=example,DC=test"
CONFIG_DN = f"CN=Configuration,{BASE_DN}"
ORG = "QA-ExOrg"
ORG_DN = f"CN={ORG},CN=Microsoft Exchange,CN=Services,{CONFIG_DN}"
SITE = "Default-First-Site-Name"
SITE_ID = f"{DOMAIN}/Configuration/Sites/{SITE}"
LEAK_MARKER = "QA-LEAK-MARKER"
NS_UUID = uuid.UUID("6f0c9d7e-5a43-4e43-9a43-0e0e5ca1ab1e")

# Versions (rule b; architecture § IT.11.14). Build numbers are believed-typical, **unverified**.
VERSIONS = {
    "se": {
        "label": "Exchange Server Subscription Edition",
        "major": 15,
        "minor": 2,
        "build": 2562,
        "rev": 17,
    },
    "2019": {
        "label": "Exchange Server 2019 CU15",
        "major": 15,
        "minor": 2,
        "build": 1748,
        "rev": 10,
    },
    "2016": {
        "label": "Exchange Server 2016 CU23",
        "major": 15,
        "minor": 1,
        "build": 2507,
        "rev": 6,
    },
}


def guid(name: str) -> str:
    return str(uuid.uuid5(NS_UUID, name))


def thumbprint(name: str) -> str:
    return hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest().upper()


def admin_display_version(version: str) -> str:
    v = VERSIONS[version]
    return f"Version {v['major']}.{v['minor']} (Build {v['build']}.{v['rev']})"


def serial_number(version: str) -> str:
    """`serialNumber` of the server object: the build with a leading 3 (believed; **unverified**, IT.11.8)."""
    v = VERSIONS[version]
    return f"Version {v['major']}.{v['minor']} (Build 3{v['build']}.{v['rev']})"


def build_string(version: str) -> str:
    v = VERSIONS[version]
    return f"{v['major']}.{v['minor']}.{v['build']}.{v['rev']}"


@dataclass(frozen=True)
class Server:
    name: str
    version: str
    dag: str | None
    edition: str = "Enterprise"
    roles: str = "Mailbox"
    role_bits: int = 54  # msExchCurrentServerRoles believed for Mailbox (2016+), unverified
    maintenance: bool = False

    @property
    def fqdn(self) -> str:
        return f"{self.name.lower()}.{DOMAIN}"

    @property
    def dn(self) -> str:
        return f"CN={self.name},CN=Servers,CN=Exchange Administrative Group (FYDIBOHF23SPDLT),CN=Administrative Groups,{ORG_DN}"


@dataclass(frozen=True)
class Dag:
    name: str
    members: tuple[str, ...]
    ipv4: tuple[str, ...] = ()  # empty = IP-less (no administrative access point)
    witness: str = f"qa-fsw-01.{DOMAIN}"

    @property
    def dn(self) -> str:
        return f"CN={self.name},CN=Database Availability Groups,{ORG_DN}"


@dataclass(frozen=True)
class Copy:
    server: str
    preference: int
    status: str  # Mounted | Healthy | Failed | Suspended | ...
    copy_queue: int = 0
    replay_queue: int = 0
    content_index: str = "Healthy"


@dataclass(frozen=True)
class Database:
    name: str
    master: str  # DAG name or server name
    mounted_on: str | None
    copies: tuple[Copy, ...]
    size_bytes: int = 0
    free_bytes: int = 0
    last_full: str | None = "2026-12-03T01:30:00Z"
    last_incremental: str | None = None

    @property
    def dn(self) -> str:
        return f"CN={self.name},CN=Databases,CN=Exchange Administrative Group (FYDIBOHF23SPDLT),CN=Administrative Groups,{ORG_DN}"

    @property
    def preferred(self) -> str:
        return min(self.copies, key=lambda c: c.preference).server


@dataclass(frozen=True)
class Queue:
    server: str
    name: str  # the queue number / name after the backslash
    delivery_type: str
    status: str
    count: int
    next_hop: str
    last_error: str | None = None


@dataclass(frozen=True)
class Cert:
    server: str
    subject: str
    issuer: str
    not_before: str
    not_after: str
    services: str
    status: str = "Valid"
    self_signed: bool = False
    domains: tuple[str, ...] = ()

    @property
    def thumbprint(self) -> str:
        return thumbprint(f"{self.server}|{self.subject}|{self.not_after}")


@dataclass(frozen=True)
class Org:
    servers: tuple[Server, ...]
    dags: tuple[Dag, ...]
    databases: tuple[Database, ...]
    queues: tuple[Queue, ...]
    certs: tuple[Cert, ...]
    components: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)

    def server(self, name: str) -> Server:
        return next(s for s in self.servers if s.name.lower() == name.lower())


COMPONENTS = ("ServerWideOffline", "HubTransport", "FrontendTransport", "Monitoring", "RecoveryActionsEnabled",
              "AutoDiscoverProxy", "ActiveSyncProxy", "EcpProxy", "EwsProxy", "OwaProxy", "RpsProxy",
              "MapiProxy", "HighAvailability")  # fmt: skip


def _components(s: Server) -> tuple[tuple[str, str], ...]:
    out = []
    for c in COMPONENTS:
        if s.maintenance and c in ("ServerWideOffline", "HubTransport", "HighAvailability"):
            out.append((c, "Inactive"))
        else:
            out.append((c, "Active"))
    return tuple(out)


def _build() -> Org:
    servers = (
        Server("QA-EXSE-01", "se", "QA-DAG-SE"),
        Server("QA-EXSE-02", "se", "QA-DAG-SE", maintenance=True),
        Server("QA-EX19-01", "2019", "QA-DAG-19"),
        Server("QA-EX19-02", "2019", "QA-DAG-19"),
        Server("QA-EX16-01", "2016", None, edition="Standard"),
    )
    dags = (
        Dag("QA-DAG-SE", ("QA-EXSE-01", "QA-EXSE-02"), ("192.0.2.50",)),
        Dag("QA-DAG-19", ("QA-EX19-01", "QA-EX19-02")),
    )
    gb = 1024**3
    databases = (
        Database("DB-SE-01", "QA-DAG-SE", "QA-EXSE-01",
                 (Copy("QA-EXSE-01", 1, "Mounted"), Copy("QA-EXSE-02", 2, "Healthy")), 120 * gb, 3 * gb),
        Database("DB-SE-02", "QA-DAG-SE", "QA-EXSE-01",  # not on its preferred server (QA-EXSE-02, in maintenance)
                 (Copy("QA-EXSE-02", 1, "Healthy", 1, 4), Copy("QA-EXSE-01", 2, "Mounted")), 80 * gb, 2 * gb),
        Database("DB19-01", "QA-DAG-19", "QA-EX19-01",
                 (Copy("QA-EX19-01", 1, "Mounted"), Copy("QA-EX19-02", 2, "Healthy")), 200 * gb, 10 * gb,
                 last_incremental="2026-12-03T13:30:00Z"),
        Database("DB19-02", "QA-DAG-19", "QA-EX19-02",
                 (Copy("QA-EX19-02", 1, "Mounted"), Copy("QA-EX19-01", 2, "Healthy", 12, 140)), 150 * gb, gb),
        Database("DB16-01", "QA-EX16-01", "QA-EX16-01", (Copy("QA-EX16-01", 1, "Mounted"),), 60 * gb, gb // 2,
                 last_full=None),
    )  # fmt: skip
    queues: list[Queue] = []
    for s in servers:
        queues.append(Queue(s.name, "Submission", "Undefined", "Ready", 0, "Submission"))
        queues.append(
            Queue(s.name, "1", "SmtpDeliveryToMailbox", "Ready", 0, "db-mailbox-delivery")
        )
        queues.append(Queue(s.name, "Shadow\\2", "ShadowRedundancy", "Ready", 1, f"{s.fqdn}"))
    queues.append(Queue("QA-EXSE-01", "3", "DnsConnectorDelivery", "Retry", 57, "partner.example.net",
                        f"451 4.4.0 DNS query failed for {LEAK_MARKER}-rcpt@partner.example.net"))  # fmt: skip
    queues.append(Queue("QA-EX19-01", "Poison", "Undefined", "Ready", 2, "Poison Message"))
    certs: list[Cert] = []
    for s in servers:
        certs.append(Cert(s.name, f"CN={s.name}", f"CN={s.name}", "2026-01-05T00:00:00Z", "2031-01-05T00:00:00Z",
                          "IMAP, POP, SMTP", self_signed=True, domains=(s.name, s.fqdn)))  # fmt: skip
        certs.append(Cert(s.name, "CN=Microsoft Exchange Server Auth Certificate",
                          "CN=Microsoft Exchange Server Auth Certificate", "2025-06-01T00:00:00Z",
                          "2030-05-06T00:00:00Z", "SMTP", self_signed=True))  # fmt: skip
        if s.version != "2016":
            certs.append(Cert(s.name, "CN=mail.example.test", "CN=QA Test Issuing CA, DC=example, DC=test",
                              "2025-12-01T00:00:00Z", "2027-01-10T00:00:00Z", "IMAP, POP, IIS, SMTP",
                              domains=("mail.example.test", "autodiscover.example.test")))  # fmt: skip
    certs.append(Cert("QA-EX16-01", "CN=legacy.example.test", "CN=QA Test Issuing CA, DC=example, DC=test",
                      "2024-01-01T00:00:00Z", "2026-11-01T00:00:00Z", "IIS", status="DateInvalid",
                      domains=("legacy.example.test",)))  # fmt: skip
    return Org(
        servers,
        dags,
        databases,
        tuple(queues),
        tuple(certs),
        {s.name: _components(s) for s in servers},
    )


ORGANISATION = _build()
