# Infrastructure monitoring — design

> **Scheduled. Built by a second (infrastructure) team in parallel with the network line. Revision 2, 2026-12-02.**
> No version numbers are assigned here: each slice gets its number when it is ready to merge (§ 10.5). The network
> line owns 1.8.1 and 1.9.0. Nothing here is a contract yet: per slice, the normative parts move into
> `data-model.md` / `api.md` / `architecture.md` before code is merged (conventions). The owner answered all open
> questions of this revision on 2026-12-02 (§ 13). Hebrew owner summary: `infra-monitoring-summary.he.md`.
> `docs/roadmap.md` lists this work as a parallel line (section "Infrastructure monitoring and dashboard builder").
>
> **Revision 2.1 (2026-12-02, after the owner's final walk-through)** — four changes, marked **[2.1]** where they
> occur: (1) the dashboard editor supports **drag to move and resize in the first version, on desktop and on
> phone** (§ 5.10, decision D19); (2) the § 10.6 risk row on WebSocket volume now matches § 5.6; (3) scale-out
> beyond one server stays a later slice, **but if the F0 load harness measures a one-server ceiling below the design
> target, the decision returns to the owner before S1 starts** (§ 3.9, D20); (4) vendor support dates were checked
> against the vendor lifecycle pages where reachable (§ 4.7, § 12). The normative contracts of the first slices
> are now written: `[teams-T]`, `[dash-D1]`, `[infra-F0]` in `data-model.md`, `api.md` and `architecture.md`
> (§ IT); where they refine this design they say so, and this document points to them.

"Infrastructure monitoring" / "ניטור תשתיות": servers (Windows, Linux), virtualization (VMware vCenter / ESXi,
Hyper-V), storage arrays, server hardware (Redfish BMCs such as HPE iLO, Dell iDRAC, Lenovo XCC), and services /
applications (Microsoft SQL Server, Exchange, Active Directory, DNS, DHCP, other databases, certificates, internal
web sites, Windows services, scheduled tasks). NetworkMonitor is a vendor-neutral product for any organisation:
every area offers the common vendors and methods, and nothing assumes one customer's layout.

### What changed in revision 2

| Topic | Revision 1 (2026-11-29) | Revision 2 (this document) |
|---|---|---|
| Status | design for later, not scheduled | scheduled; parallel infrastructure team; versions per slice when ready (§ 10) |
| Collection default | agentless and agent both designed, owner undecided | **agentless is the default** (WinRM / SSH / vendor APIs); open exporters stay an option (§ 2.9) |
| What to read | a code-shipped query catalog per source; templates referenced catalog ids | **service templates** (§ 4): the existing device-template library, extended, declares queries, instance sets, sensors, inventory views and ready-made dashboards. Query *kinds* stay code; queries become template data |
| What the user sees | fixed hand-designed pages per product (AD, DHCP, databases, mail, storage, hardware) | a **dashboard builder** for the whole product, network included (§ 5); each service template can ship a dashboard the user copies and edits. Fixed pages kept only where a generic widget cannot do the job: server page and VM list (§ 6) |
| Data rule | implicit | **owner decision:** every value a template collects is an ordinary sensor or instance row; history, thresholds, alert rules, grouping, maintenance and reports apply; dashboards only display (D6) |
| Dashboard ownership | — | **owner decision:** personal (in the account) or team-owned (D7); teams line up with scoped permissions (§ 5.3) |
| "No PowerShell" | absolute | kept as the default; one bounded exception is laid out as an owner decision: a fixed, shipped list of read-only management cmdlets against Exchange's own restricted endpoint, OFF by default (§ 4.6) |
| Slice order | hardware → Linux → Windows → VMware → storage → applications | **Foundations → VMware → NetApp → Windows (WinRM) → SQL Server → Exchange**, with the dashboard builder as its own slice running from the start (§ 10); **confirmed by the owner 2026-12-02**, Failover Cluster and SharePoint added |
| Wording | referred to the owner's own office (an iLO in production, his account layout) | generic product behaviour; real-environment test stops are in one separate place (§ 11) |
| Verification | mixed recollection and code facts | every vendor / Windows claim marked verified (how) or unverified; register in § 12 |

## Owner decisions this revision is built on

| # | Decision (date) | Where |
|---|---|---|
| D1 | Infrastructure monitoring is pulled forward; a second team builds it in parallel with the network line (1.8.1, 1.9.0 stay network) (2026-12) | header, § 10 |
| D2 | Agentless is the default (WinRM / SSH / vendor APIs); open exporters stay an option; only free, open-source libraries | § 2.9, § 2.11 |
| D3 | The product is for the general public and vendor-neutral; no passage may depend on one organisation's equipment or accounts | whole document; § 11 is the only place that names the owner's test equipment |
| D4 | Equipment available for real-environment tests: VMware vCenter, NetApp storage, on-premises Exchange, Microsoft SQL Server, Windows servers (versions not yet known) | § 11 |
| D5 | "Not fixed pages per product: the user builds himself a dashboard with everything he wants in front of his eyes; the data definitions come from templates of common services, like the switch templates." Exchange was an example, not the goal | § 4, § 5 |
| D6 | Every value a service template collects is an ordinary sensor / instance row (history, thresholds, alert rules, grouping, maintenance apply); the dashboard only displays | § 4.5, § 5 |
| D7 | Dashboards are personal (stored in the user's account) or belong to a team and are shared by its members | § 5.3 |
| D8–D18 | The owner's answers to the revision-2 questions (2026-12-02): slice order, management cmdlets for Exchange, template authoring, script sensor, teams, Overview dashboard, sharing and kiosks with rotation, template upgrades, template dashboards, VMs | § 13 (summary), each in its section |
| R-a, R-b | Product rules (2026-12-02): "support any size"; "all versions under vendor support, never a specific version" | "Product rules" below, § 3.9, § 4.3.1, § 4.7 |

## Owner rules this design follows

| Rule | Where it is met |
|---|---|
| Every separate feature behind its own toggle, **OFF by default** (also after an upgrade) | five area toggles + `dashboards` + `infra_mgmt_cmdlets` + `custom_scripts` (§ 9.1) |
| The system **never changes** the configuration of monitored systems | query kinds are read operations; the safety class of each kind is explicit (§ 4.4); no free-form scripts on targets (§ 4.6 option D); the optional local script sensor is the one place where this cannot be guaranteed, said plainly in § 4.11; setup scripts that grant read rights are run by the customer's admin, never by NetworkMonitor |
| Least privilege; define exactly which accounts and rights are needed; **no domain admin**, no broad admin accounts reused for monitoring | § 2.2–2.8 privilege tables, § 4.6 (custom Exchange role), § 8.1 |
| Never store or display secrets: AES-GCM at rest, write-only | credentials in connection profiles (1.6.0) and `node_credentials` (§ 3.7); templates and dashboards never contain secrets (§ 4.9, § 5.10) |
| Credentials per group and device: inherit / manual / profile | new profile kinds on the 1.6.0 resolver (§ 3.7) |
| "Always give the user the choice"; vendor-neutral | methods per group/device (§ 2.10); template suggestion shows all alternatives (§ 4.2); upgrade, unbind and sharing actions offer the options instead of deciding (§ 4.8, § 5) |
| Every user preference in the account (`useAccountPref`), not the browser | dashboards themselves are account/team data; home dashboard, variable values and view settings are account preferences (§ 5.9, § 6.7) |
| Hebrew RTL + English, phone widths | every new screen and widget (§ 5.9, § 6.6, § 6.8) |
| Security baseline: RE2, `netguard` at save + egress guard at connect, roles, audit | § 8 |
| Protections ON by default with an off switch | § 8.8 table |

## Product rules (owner, 2026-12-02)

Two owner statements are binding design principles for every slice, for service templates **and** for the existing
device (switch) templates. They are product rules, not facts about one site.

**(a) "The system must know how to support any size."** See § 3.9 (principles, honest numbers, bottlenecks, the
path beyond one server) and § 5.6 (server-side WebSocket subscription).

**(b) "All versions that are under vendor support" ("never a specific version").** For every shipped template:
- it covers **every product version the vendor currently supports** (mainstream and extended support), detected
  automatically, with per-version query variants (§ 4.3.1);
- **what counts as vendor support (owner, 2026-12-03, S1 decision 6):** every phase in which the vendor still
  supports the version — general / mainstream, extended, technical guidance, limited support — counts, not only
  general support. Paid extended security updates (ESU) and self-service-only phases are **not** counted for now:
  **S1 decision 7 (owner, 2026-12-03):** neither counts — such versions are marked best effort and keep working (data-model § [infra-S1] Support phases). Each template records
  the support phases of every version range with their end dates, so a version leaves "supported" on its date with no
  code change;
- versions **past vendor support keep working best-effort** and are marked "out of vendor support — best effort";
  they are never blocked;
- a version **newer than the template knows** reads what it can with the newest variant, marks the rest "not
  supported on this version yet", and never fails as a whole;
- the template states its coverage as "all vendor-supported versions as of <template date>"; the concrete lists in
  § 4.7 are the current instance of this rule and are reviewed at every template version (support dates that could
  not be checked are marked unverified);
- device (switch) templates follow the same rule: the `version_probe` / `variants` mechanism is offered to schema-1
  templates as an additive key (coordinated with the network line, § 10.3).

"Verified on real equipment" is separate from "supported": a version is supported because the template covers it,
and verified only after a test on real equipment (§ 11).

---

## 1. What exists today and what is missing

### 1.1 What can already monitor a server (verified in code)

| Capability | Where | Server use today |
|---|---|---|
| Sensor types `ping`, `snmp_system`, `snmp_cpu`, `snmp_memory`, `snmp_interface`, `http`, `tcp_port`, `dns`, `snmp_custom`, `snmp_disk`, `snmp_walk_count` + passive `trap`, `syslog`, `port_flap`, `config_backup`, `new_mac` | `backend/netmon/poller/sensor_types.py:14-34` (`SENSOR_TYPES_ORDER`, `PASSIVE_TYPES`), plugins `backend/netmon/poller/checks/__init__.py:22-34` | Ping, uptime (sysUpTime), CPU (hrProcessorLoad), memory and disks (HOST-RESOURCES `hrStorageTable`, `poller/checks/snmp_disk.py:1-20`, Windows drive letters handled at `:19`), interfaces, HTTP(S) with keyword and `ssl_days_left`, TCP port, DNS answer |
| CHECK constraint on `sensors.type` | rewritten by every phase migration: `migrations/versions/0001_initial.py:64`, `0003_phase2a.py:29-30`, `0005_phase2b2.py:26-27`, `0006_phase2b3.py:40-41`, `0007_phase3.py:80-81` | a new sensor type needs a migration that rewrites `sensors_type_check` (and `ux_sensors_event_type` for passive types) |
| Poller: min-heap scheduler with bounded concurrency, one check = one sensor | `poller/scheduler.py:1-60`, semaphore `runtime.py:114`, `NETMON_MAX_CONCURRENT_CHECKS` default 100 (`config.py:86`) | every sensor polls on its own; there is **no shared per-device collection** (two disk sensors walk `hrStorageTable` twice) |
| Plugin contract `run(ctx) -> CheckResult` with `values`, `new_state`, `config_update`, `status_override` | `poller/types.py:22-46` | `state` jsonb per sensor is available for rate/forecast state (never exposed by the API) |
| Template library (YAML, `schema: 1`), entries `sensor` / `snmp_interfaces` / `snmp_table`, match rules, `probe`, `when`, `replaces`, suggested template | `templates/library.py`, `templates/apply.py`, `templates/selection.py`, `templates/builtin.py`; data-model § [2b-2] Template library | `generic/nas_server.yaml` (CPU, memory, disks `/`, `/volume1`, `C:\`, interfaces; **unverified**), `generic/generic_snmp.yaml`, `hpe/hpe_ilo.yaml` (health, PSU, fans, temperatures, Smart Array disks), `dell/dell_idrac.yaml` (status, PSU, fans, temperatures, disks), `generic/http_server.yaml` |
| `snmp_table` instances are created **once at apply time** | `templates/apply.py:358` (`_table_slots`) | a disk or fan added later is not picked up; a removed one stays as a failing sensor — the gap § 3.4 closes |
| Discovery classification: `device_class` enum `router, switch, access_point, printer, nas, server, workstation, unknown` | `discovery/classify.py:28-66` (enterprise 232 HPE and 674 Dell → `server`, net-snmp Linux → `server`, Windows via sysDescr `:167`, `:201`), fingerprints `:348-397`; `schemas/ports.py:11-13` | servers, iLO and iDRAC are recognised and get a suggested template. There is no `hypervisor`, `vm`, `storage` or `bmc` class; the class is not a device column (only `devices.identity` jsonb, data-model § [2b-1] Device identity) |
| Device tree, dependencies (one parent per device, inherit through groups, `unreachable` cascade, child-before-parent hold) | `models/inventory.py:62-120`, `services/dependencies.py`; data-model § [2b-1] Device dependencies | usable for "server behind switch"; no automatic parent (e.g. VM → current host) |
| Alerting: rules, delays, escalation, ack, maintenance, noise controls (debounce, flapping collapse, 1.7.0), per-device grouping (1.8.0), existing problems on rule create | `alerts/engine.py`, `services/event_noise.py`, `services/alert_grouping.py`, `services/maintenance.py` | applies unchanged to any new sensor type |
| Events, timeline, reports (availability), topology, flows, Find | `services/events.py`, `services/timeline.py`, `reports/`, `topology/`, `flows/`, `frontend/src/pages/FindPage.tsx` | generic; topology is LLDP/CDP (network only) |
| Connection profiles (1.6.0): kinds `snmp`, `ssh`; modes inherit / manual / profile per group and device; one resolver | `services/conn_profiles.py`, `models/profiles.py`, `migrations/versions/0019_connection_profiles.py`; `docs/connection-profiles.md` | the place for every new credential kind (§ 3.7) |
| SSH layer (asyncssh, host-key pinning, exec mode with fixed commands, legacy algorithms) | `configbackup/session.py:264` (`_exec_mode`), `:341` (`validate_host_public_key`) | reusable for Linux collection (no new dependency) |
| Kerberos: python-gssapi linked to MIT krb5 in the image and the Linux installer; the app writes its own `krb5.conf` under the data dir | `Dockerfile` (backend stage builds gssapi, runtime `libgssapi-krb5-2`), `auth/kerberos.py:156-175`, `deploy/linux/install.sh:503-526`; KDC simulator `tests/sim/kdc/` | today only the **acceptor** side (SSO). The same library can act as an **initiator** for WinRM (§ 2.2) |
| Secrets: AES-GCM secretbox, owners and AAD, `netmon secrets rekey` | `services/secretbox.py`, `services/crypto.py`, `services/rekey.py` | reused as is |
| Egress / SSRF guard: `netguard` rules + connect-time `GuardedTransport` for httpx, `open_checked_connection` for raw sockets | `util/netguard.py`, `util/egress.py:1-60, :226-247` | every new HTTPS collector (Redfish, vSphere REST, storage REST, exporters) goes through it |
| Feature toggles registry | `services/features.py:44-77` (`FEATURES`) | new toggles are entries there + `feature_<name>_enabled` settings keys |
| Assistant (read-only tool allow-list) | `assistant/tools.py:182-206` | new read-only tools can be added later (§ 8.5) |
| Hardened container: `cap_drop: [ALL]`, `no-new-privileges`, `read_only: true` + tmpfs, unprivileged UID 10001 | `deploy/docker-compose.yml:22-40`, `Dockerfile` runtime stage | every collector must be pure user-space TCP/UDP from an unprivileged process: true for all methods in § 2 (IPMI uses UDP 623 from an ephemeral port; no raw sockets) |
| Native installers | `deploy/linux/install.sh` (systemd, venv, gssapi extra optional), `deploy/windows/install.ps1` (NSSM service as LocalSystem, no gssapi) | § 2.11 fit table |

| **[rev 2]** Device-template authoring | user files in `${NETMON_DATA_DIR}/templates/` (override a built-in by id), `POST /api/device-templates/user` (admin, cookie session; `api/assistant_features.py:366`), `POST /api/device-templates/reload`; sensors record `origin = template:<id>` (`models/inventory.py:141`) | the model service templates extend (§ 4) |
| **[rev 2]** Dashboard and kiosk | one fixed dashboard (`frontend/src/pages/Dashboard.tsx`, `GET /api/dashboard`, `api/dashboard.py:16`); kiosk screens with a fixed widget set (data-model § [3] NOC kiosk screens) | no builder (§ 5) |
| **[rev 2]** Alert-rule scope (1.8.0, `rel-1.8.0`) | `alert_rules.scope_mode`, `scope_sensor_types`, `alert_rule_sensors/groups/devices` (`migrations/versions/0025_rule_scope.py` on `rel-1.8.0`) | rules can target the new sensor types, groups and devices unchanged |
| **[rev 2]** Users and roles | two roles `admin` / `viewer`; no teams (scoped permissions is a design only, `docs/scoped-permissions.md`) | team dashboards need teams (§ 5.3) |

Baseline: revision 1 was written against `rel-1.9.0`; the line numbers above are from that tree unless a row says
otherwise. Revision 2 rows were checked on `main` (`6dca6c7`) and `rel-1.8.0`.

### 1.2 What is missing

1. **Collection methods** other than SNMP / HTTP / TCP / DNS / ICMP: WinRM (WS-Management CIM), SSH metric
   collection, vSphere API, Hyper-V and failover-cluster CIM, Redfish, IPMI, storage REST / SMI-S, database
   protocols, Prometheus exporter scraping, SMTP/IMAP probes.
2. **Shared collection per device** (one remote call feeds many sensors) — today each sensor polls alone.
3. **Multi-instance lifecycle**: instances (disks, services, VMs, datastores, PSUs) discovered and kept in sync
   after apply, with auto-add rules and limits.
4. **Device kinds and relationships** beyond the single dependency parent: VM → host → cluster → datastore,
   BMC ↔ server, application → server; an automatic dependency parent that follows vMotion.
5. **Inventory objects that are not devices** (800 VMs should not have to be 800 devices).
6. **Credential kinds** WinRM, vSphere, Redfish, IPMI, database, storage API, exporter.
7. **Capacity forecast** (days until full) for disks, datastores, pools.
8. **Views**: a server page (the device page today is network-oriented: Ports tab, faceplate), a VM list, and
   tabular inventory views of whole environments (rev 2: template views, § 4.5, instead of fixed pages).
9. **Discovery sources**: AD computer import, vCenter inventory import, credential probing for WinRM / Redfish.
10. **Templates** for Windows / Linux / ESXi / storage / applications on the new methods — rev 2: **service
    templates** as data files, so new services need no release (§ 4).
11. **[rev 2] A dashboard builder** for the whole product (§ 5).
12. **[rev 2] Teams** for team-owned dashboards (§ 5.3).

---

## 2. Collection methods

### 2.1 Common model: collectors, sources, query kinds

- A **source** is a collection method: `snmp` (exists), `winrm`, `ssh`, `exporter`, `vsphere`, `redfish`, `ipmi`,
  `storage_api`, `smis`, `db`, `probe` (SMTP/IMAP/LDAP/DNS-SRV synthetic checks).
- **[rev 2]** A **query kind** (code) is one kind of read operation of a source (e.g. `wmi_class`, `sql_query`,
  `rest_get`, `ldap_read`), with a typed field schema and a **safety class** (R1 read-only by protocol, R2 read-only
  by account rights, X execution). A **query** (data) is an instance of a kind inside a **service template** (§ 4.3,
  § 4.4). Revision 1's code-shipped query catalog is replaced by this split; the SSH command list (X) and the
  optional cmdlet allow-list (R2, § 4.6) stay code-shipped and are referenced by id.
- **Only typed fields reach the remote side**, never free text: our code builds the WQL, LDAP filter, REST path or
  vSphere property spec from validated fields, with escaping. SQL text is the one exception (R2, shipped templates;
  user SQL only behind a switch that is OFF, § 4.10). Queries fetch whole sets where practical and the collector
  filters locally by instance key; instance names from user input are never interpolated (§ 8.3).
- A **collector** (`netmon.infra.collector`) owns connections per (device, source): one session, single-flight per
  query, result cached for `min(interval of the sensors that use it) / 2` (bounded 10–300 s). Every sensor of that
  device and query reads the cached snapshot. So 30 service sensors on a server cost **one** WinRM Enumerate per
  interval, not 30. The scheduler stays sensor-based (§ 3.1).
- Per target: at most one concurrent session per source (setting, protection), a per-source global concurrency
  limit, and **authentication back-off** (§ 8.6) so a wrong password never locks an account out.

### 2.2 Windows servers

| Method | Protocol / port | Library (free) | Auth options | Depth | Recommendation |
|---|---|---|---|---|---|
| **WinRM, WS-Management CIM Enumerate** (no shell, no PowerShell) | HTTPS **5986** (default); HTTP 5985 with Kerberos/NTLM message encryption as an option | `pypsrp` (MIT) for its `WSMan` transport, or a thin async WS-Man client on httpx + **`pyspnego`** (MIT); `pywinrm` (MIT) only as a fallback | **Kerberos** (gssapi on Linux / container, SSPI on native Windows via pyspnego), **NTLM** (pure Python; off by default, § 8.8), **certificate** (client cert mapped to a local account), **Basic over HTTPS** (local accounts; requires the admin to enable Basic on the WinRM service) | full: CPU, memory, disks/volumes, services, processes, uptime/last boot, NICs and counters, event log errors, pending reboot, scheduled tasks, Hyper-V, cluster, DHCP, DNS, AD replication classes | **default for Windows** |
| `windows_exporter` scraping (agent option, § 2.9) | HTTPS/HTTP **9182** | own Prometheus text parser (or `prometheus_client` parser, Apache-2.0) | TLS + Basic (exporter web config), or mTLS | very good for metrics; services and scheduled tasks via collectors; event log only as counts | offered per device/group |
| SNMP (Windows SNMP service) | UDP 161 | existing | community / v3 is **not** offered by the Windows service (v1/v2c only) | CPU, memory, disks, interfaces, uptime; services only as names (`svSvcTable` LanMgr MIB) | exists; deprecated by Microsoft (Feature on Demand); keep as an option, never recommended |
| WMI over DCOM | TCP 135 + dynamic RPC 49152–65535 | `impacket` (Apache-1.1-style licence, free) | NTLM (Kerberos possible) | same classes as WinRM | **on request only** (a later slice, § 10.1): firewall-unfriendly, larger attack surface |

WinRM details:

- **Queries are WS-Man `Enumerate` + `Pull` of CIM classes with a fixed property list** (resource URI
  `http://schemas.microsoft.com/wbem/wsman/1/wmi/<namespace>/*` with a WQL filter that our code builds from the template's typed `where` terms, § 4.4).
  No `Create`, `Put`, `Delete`, no `Invoke` except an allow-listed set of read-only methods: `StdRegProv`
  `EnumKey` / `GetDWORDValue` / `GetMultiStringValue` (pending reboot keys) and
  `Msvm_VirtualSystemManagementService.GetSummaryInformation` (Hyper-V). No PowerShell remoting endpoint (the one
  possible exception, Exchange's own restricted endpoint, is an owner decision, § 4.6), no `cmd` shell — the "shell" resource URI is never addressed.
- Classes (shipped templates, Windows Server 2016–2025; class availability per version **unverified**): `Win32_OperatingSystem` (uptime, memory, last boot),
  `Win32_PerfFormattedData_PerfOS_Processor` / `_Memory`, `Win32_LogicalDisk` / `Win32_Volume` (mount points),
  `Win32_Service` (state, start mode, process id), `Win32_Process` (name, count, working set; command lines are
  **not** read), `Win32_PerfFormattedData_Tcpip_NetworkInterface`, `Win32_NetworkAdapter`, `Win32_NTLogEvent`
  restricted to `System` / `Application` (+ named application logs) since the last cursor, pending reboot
  (registry keys `…\Component Based Servicing\RebootPending`, `…\WindowsUpdate\Auto Update\RebootRequired`,
  `PendingFileRenameOperations`), scheduled tasks (`root\Microsoft\Windows\TaskScheduler` `MSFT_ScheduledTask`
  state; last-run result where the class exposes it, else the TaskScheduler operational log events 101/103/201 —
  **verify on a lab server**).
- **Account (least privilege, no admin):** one dedicated domain user, e.g. `svc-netmon-read`, *not* in any admin
  group. Granted through one GPO linked to the servers' OU:
  - membership of the local groups **Remote Management Users** (WinRM access), **Performance Monitor Users**
    (perf classes), **Event Log Readers** (System/Application logs), **Distributed COM Users** only if DCOM is used;
  - **WMI namespace security**: *Enable Account* + *Remote Enable* (read) on `root\cimv2`, `root\default`
    (StdRegProv), and only where needed `root\virtualization\v2`, `root\MSCluster`,
    `root\Microsoft\Windows\TaskScheduler`, `root\Microsoft\Windows\DHCP`, `root\MicrosoftDNS`; set by a GPO
    startup script or the WMI Filter/"WMI Control" MMC — the document of the slice ships a script that **only
    adds read ACEs** and is run by the customer's admin, never by NetworkMonitor;
  - service control-manager read for non-admins is the default for `Win32_Service`; some hardened builds need
    `sc sdset SCMANAGER` read for Remote Management Users — documented as a check, not a requirement;
  - optional: Kerberos only (`Network security: Restrict NTLM`), HTTPS listener with a certificate from the
    internal CA (GPO auto-enrolment).
  - On the **native Windows install**, an alternative identity is a **gMSA** running the NetworkMonitor service:
    Kerberos with its own ticket, no stored password. Not available in the container or on Linux (offered as an
    option, documented).
- Kerberos as initiator: the account password (stored sealed in the profile) obtains a ticket in memory
  (`gssapi.raw.acquire_cred_with_password` into a `MEMORY:` ccache; no file on the read-only root); or an uploaded
  keytab sealed in the DB and materialised under `/data/run` only while used (same pattern as
  `auth/kerberos.py:156-175`). Realm/KDC from the profile, else from DNS SRV, else from the LDAP settings domain.
  Kerberos requires DNS names (SPN `HTTP/<fqdn>`) and clock sync; a device added by IP gets a clear hint ("Kerberos
  needs the server's DNS name; use NTLM or add the FQDN").

### 2.3 Linux / Unix servers

| Method | Port | Library | Auth | Depth | Recommendation |
|---|---|---|---|---|---|
| **SSH, fixed read-only commands** | TCP 22 | `asyncssh` (already a dependency; config-backup session engine) | key (recommended), password, keyboard-interactive; host key pinned on first use (as config backup) | full: `/proc/stat`, `/proc/meminfo`, `/proc/loadavg`, `/proc/uptime`, `/proc/net/dev`, `df -PT -B1` (+ `df -Pi` inodes), `systemctl show --type=service --all --property=Id,ActiveState,SubState,UnitFileState`, `ps -eo comm,pid,rss,etimes` (no arguments), `journalctl -p err --since=@<cursor> -o json --no-pager -n 500`, `/var/run/reboot-required` and `needs-restarting -r` if present, `lsblk -J`, mdraid `/proc/mdstat` | **default for Linux** |
| SNMP (net-snmp, HOST-RESOURCES + UCD-SNMP) | UDP 161 | existing | v2c / v3 | CPU, load, memory, disks, interfaces, process counts (`prTable`), uptime | exists; better templates in slice I-2 |
| `node_exporter` scraping (agent option) | 9100 | parser above | TLS + Basic / mTLS | excellent metrics (filesystems, CPU, memory, network, systemd collector, textfile) | offered per device/group |

- **Account:** an unprivileged local or directory user (e.g. `netmon-read`), shell allowed, **no sudo**. Group
  `systemd-journal` (or `adm` on Debian/Ubuntu) to read the journal. Everything else above is readable by any user.
- **Hardening options offered (all optional):** `authorized_keys` options `restrict,from="<NetworkMonitor IP>"`;
  strongest: a **forced command** (`command="/usr/local/lib/netmon/netmon-collect"`) — a tiny read-only shell
  script we ship as text, which prints the outputs of the catalog commands in one call and ignores
  `SSH_ORIGINAL_COMMAND`. Then the key can do nothing else. The collector supports both modes ("exec catalog
  commands" or "one forced-command call").
- Commands are constants in the catalog; one session per collection, commands run in exec mode (no PTY), output
  size and time limits per command (as config backup's `command_s`).
- Unix variants (FreeBSD, AIX, Solaris) are on request; the catalog is per OS family, detected by `uname -s`.

### 2.4 Virtualization

**VMware vCenter / ESXi**

| Method | Port | Library | Auth | Depth |
|---|---|---|---|---|
| **vSphere Web Services API (SOAP)** — PropertyCollector + PerformanceManager | HTTPS 443 | **`pyVmomi`** (Apache-2.0, pure Python) | user/password (SSO domain user or AD-joined identity source); session cookie reused; SAML token not needed | full: datacenters, clusters (HA/DRS enabled, admission control, DRS imbalance), hosts (connection state, power, maintenance mode, overall status, hardware sensors via `HostSystem.runtime.healthSystemRuntime`, CPU/mem usage, uptime), VMs (power state, guest heartbeat, tools status, CPU/mem usage, host, datastores, snapshots with create time), datastores (capacity, free, accessible, type), triggered alarms |
| vSphere Automation REST (`/api`, 7.0U2+) | 443 | httpx | session | inventory and some states, **no performance counters, no snapshots age, no hardware health** — used only where SOAP is unavailable (offered, not default) |
| SNMP on ESXi | UDP 161 | existing | v2c/v3 (ESXi agent must be enabled by the admin) | host CPU, memory, interfaces, hrStorage; no VM view |

- Recommendation: **pyVmomi against vCenter** when vCenter exists; directly against ESXi for standalone hosts
  (the same API). Inventory by `WaitForUpdatesEx` (incremental property collection; one long-poll per vCenter,
  re-synced on reconnect) so 800 VMs do not mean 800 requests; performance by `QueryPerf` batched (one call per
  20 s realtime or 5-minute historical interval for all hosts/VMs that have sensors or rollups).
- pyVmomi is synchronous: it runs in a dedicated bounded thread pool (default 4 threads; one session per
  vCenter). The egress guard is applied by resolving and checking the vCenter address at save and before each
  connect (pyVmomi uses its own HTTP stack; the collector passes the checked IP and the original host for TLS
  name verification).
- **Account:** a vCenter user with the built-in **Read-only** role, propagated from the vCenter root (or only on
  the folders/clusters the customer wants monitored — that scoping is also the visibility scope). No
  privileges beyond *System.Anonymous / System.Read / System.View* (implicit in Read-only). Standalone ESXi: a local
  user with the **Read-only** role (ESXi host client → Permissions). No root.
- **Account with more than read rights — decision (owner, 2026-12-03, S1 decision 4):** the connection test reads the
  connected account's effective privileges (vSphere `AuthorizationManager`, readable by a Read-only session —
  **unverified** per version) and lists every privilege beyond read. **Protection ON by default:** collection does not
  start with such an account until an admin explicitly accepts the risk for that vCenter ("I accept the risk"),
  which is audited and leaves a permanent warning mark on the vCenter device; the acceptance can be withdrawn. Where
  the privileges cannot be read reliably on a version, the behaviour there is warning-only, and the owner is told.
- Versions: see § 4.7.1 (vSphere 8.0 and 9.x supported; **7.0 supported until the end of technical guidance,
  2027-04-02 — S1 decision 6 (owner, 2026-12-03)**, then best effort automatically; secondary source, vendor page not
  reachable); 6.7 and older best effort.
  ESXi free editions restrict the API; reading may be refused depending on the licence — the test says so.

**Microsoft Hyper-V and failover clusters**

- Via the WinRM collector (§ 2.2): `root\virtualization\v2` (`Msvm_ComputerSystem` power/state/health,
  `Msvm_SummaryInformation` through the allow-listed `GetSummaryInformation`, `Msvm_VirtualSystemSettingData` for
  checkpoints and their creation time, `Msvm_Processor` / memory settings), Hyper-V perf classes
  (`Win32_PerfFormattedData_HvStats_*`), and `root\MSCluster` (`MSCluster_Node` state, `MSCluster_Resource` /
  `MSCluster_ResourceGroup` state, CSV volumes `MSCluster_DiskPartition` free space).
- **Account:** the same non-admin account + read ACEs on `root\virtualization\v2` and `root\MSCluster`, and cluster
  read access (`Grant-ClusterAccess -User <account> -ReadOnly`, run once by the customer's admin). **[rev 2]** The
  failover cluster is now its own template and slice, independent of Hyper-V (§ 4.7.4). **Not** "Hyper-V
  Administrators" (that group can change VMs). Whether the WMI ACE alone suffices for Hyper-V reads on every
  supported Windows Server version is to be **verified on a lab host** before the slice is declared done.
- SCVMM: not used (would need its PowerShell module).

Other hypervisors (Proxmox VE REST, XCP-ng/XAPI, Nutanix Prism REST, KVM/libvirt over SSH): on request, each a
`rest_get` template or SSH command set (later templates, § 4.7).

### 2.5 Storage

| Method | Port | Library | Typical vendors |
|---|---|---|---|
| SNMP (vendor MIBs) | UDP 161 | existing | Synology, QNAP, NetApp (legacy MIB), Dell EMC Unity/PowerVault (partial), HPE MSA (partial) |
| **Vendor REST, read-only, data-driven "REST profiles"** | HTTPS 443 (or vendor port) | httpx through the egress guard | NetApp ONTAP REST, Pure Storage FlashArray REST, Dell PowerStore / Unity REST, HPE Alletra / Primera / 3PAR WSAPI, HPE MSA, Synology DSM API, TrueNAS API; generic **DMTF Swordfish** (Redfish storage) |
| SMI-S (CIM-XML) | HTTPS 5989 | `pywbem` (LGPL-2.1, used unmodified) | arrays that only offer SMI-S providers (older EMC, HPE, Hitachi) — on request |

- **[rev 2]** First vendor: **NetApp ONTAP REST** (§ 4.7.2). A "REST profile" is now simply a service template
  using the `rest_get` kind (§ 4.4) plus a code-supported login style; the rest of this paragraph describes what
  such a template declares. Revision 1 text: a REST profile is a YAML data file: login method
  (basic, session token from a read-only login endpoint, API token), allowed **GET** paths, JSON pointers to
  instance lists and fields (pools, volumes/LUNs, disks, controllers, ports, replication, capacity), value maps for
  states. The loader rejects any method other than GET (or the vendor's documented login POST, which is listed per
  profile and never carries anything but credentials). User profiles in `${NETMON_DATA_DIR}/infra/storage/` like
  user templates (rev 2: the template user directory, § 4.10).
- **Accounts:** the vendor's read-only role: ONTAP `readonly` role (or a custom role with `readonly` on `/api`),
  Pure "readonly" user, PowerStore "Operator"/"VM Administrator"-free **Monitor** role (per vendor; listed per
  profile), 3PAR "browse", Synology a non-admin user with DSM "read" permissions where available. Profiles document
  the exact role per vendor; unverified profiles ship marked **unverified** like templates.
- Data: pools (capacity, used, free, data reduction), volumes/LUNs (size, used, state, mapped), physical disks
  (state, failed, spare, predicted failure), controllers/nodes (state, failover), replication (lag), capacity
  history → forecast (§ 7.1).

### 2.6 Server hardware (BMC)

| Method | Port | Library | Auth | Depth | Recommendation |
|---|---|---|---|---|---|
| **Redfish** (DMTF) | HTTPS 443 | httpx + egress guard (no SDK needed; DMTF `python-redfish-library` BSD-3 is optional) | Basic over HTTPS or a Redfish session (`X-Auth-Token`, deleted after use) | `Systems` (power, health, BIOS version), `Chassis/Thermal` + `Power` (or the newer `ThermalSubsystem` / `PowerSubsystem`), `Storage` (controllers, drives with `FailurePredicted`, `PredictedMediaLifeLeftPercent`, volumes/RAID state), `Memory` + `MemoryMetrics` (correctable/uncorrectable errors), `Managers` (BMC health, firmware), `LogServices` (SEL / IML entries since cursor) | **default** for iLO 4 (2.30+)/5/6/7, iDRAC 8 (2.40+)/9/10, Lenovo XCC, Supermicro, Fujitsu iRMC, Cisco CIMC |
| SNMP (existing templates `hpe_ilo`, `dell_idrac`) | UDP 161 | existing | v2c/v3 | condition per subsystem | kept; recommended where Redfish is not licensed/enabled |
| IPMI over LAN (v2.0, RMCP+) | UDP 623 | `pyghmi` (Apache-2.0) | user/password | sensors (SDR), SEL, chassis power | **legacy, OFF by default** (protection; IPMI 2.0 RAKP leaks a crackable password hash to anyone who asks — § 8.8) |

- **Accounts:** a dedicated BMC user with the **ReadOnly** role: iLO "Login" privilege only (no Remote Console,
  Virtual Media, Config, User or Power privileges); iDRAC role **Read Only**; generic Redfish role `ReadOnly`.
  Never the factory `Administrator`/`root`.
- Redfish service root `GET /redfish/v1` is readable without authentication on most BMCs → used by discovery to
  identify vendor/model (§ 6.5) with no credentials.
- BMC ↔ server link (§ 3.5): matched by serial number / UUID (Redfish `Systems/*/UUID`, `SerialNumber` vs
  `Win32_ComputerSystemProduct.UUID` / `IdentifyingNumber`; on Linux the DMI UUID/serial files are root-only, so
  the match uses the vSphere `hardware.systemInfo.uuid` (ESXi hosts), the host name, or a manual link.

### 2.7 Services and applications

| Application | Method | Account / rights | Notes |
|---|---|---|---|
| **Active Directory — DC health** | WinRM: services `NTDS`, `DNS`, `Netlogon`, `Kdc`, `DFSR`/`NtFrs`, `W32Time`; event logs *Directory Service*, *DFS Replication*, *DNS Server* errors; SYSVOL/NETLOGON shares present (`Win32_Share`); probes: LDAP/LDAPS bind on 389/636 (existing ldap3), Kerberos AS reachability (TCP/UDP 88), DNS SRV `_ldap._tcp.dc._msdcs.<domain>` (dnspython, no rights), Global Catalog 3268/3269 | the non-admin account above (Event Log Readers grants *Directory Service* log read on DCs via the log's channel ACL — verify); DCs are a separate OU → a separate GPO that grants **only** the read groups; **never Domain Admins** | `dcdiag` / `repadmin` are **not** used (would need remote command execution) |
| AD replication | WinRM `root\MicrosoftActiveDirectory` `MSAD_ReplNeighbor` (last success, consecutive failures, per partition) — available on DCs; fallback: LDAP read of `repsFrom` / `msDS-ReplAllInboundNeighbors` constructed attributes from the DC's RootDSE-relative objects | read on the namespace / directory (authenticated users can read most replication metadata; **verify** per DC version) | per DC × partner × naming context; rollup sensor per DC |
| DNS | existing `dns` sensor (answers, SRV records, response time); Windows DNS server: service + perf classes (`Win32_PerfFormattedData_DNS_DNS`), optional `root\MicrosoftDNS` zone list (read ACE) | as above | BIND/Unbound via SSH catalog (`rndc status` is not used — needs a key; read `named` stats channel HTTP if enabled) |
| DHCP (scope usage) | Windows: `root\Microsoft\Windows\DHCP` `PS_DhcpServerv4ScopeStatistics` / `…v4Scope` (free, in use, reserved, percent) — **verify enumerability over WS-Man**; account in the local **DHCP Users** group (read-only by design); ISC Kea: control agent `stat-lease4-get` (read command, HTTPS); ISC dhcpd: SSH read of the leases file + config pool sizes; routers/firewalls: existing SNMP | DHCP Users | scope = instance; failover state |
| PostgreSQL | `asyncpg` (already a dependency) | role with **`pg_monitor`** (built-in), `CONNECT` on the databases, `pg_hba` entry for the NetworkMonitor IP, TLS | connections vs max, replication lag (`pg_stat_replication`, `pg_last_xact_replay_timestamp`), database sizes, long transactions, locks waiting, cache hit, bloat estimate (optional), backup age if the customer exposes it |
| MS SQL Server | **`python-tds` (pytds, MIT, pure Python)**; `pymssql` (LGPL) as alternative | login (SQL or Windows/Kerberos where pytds supports it — verify; else SQL login) with **`VIEW SERVER STATE`** (2022+: `VIEW SERVER PERFORMANCE STATE`) and `VIEW ANY DEFINITION`; `CONNECT ANY DATABASE` for per-DB sizes; **no sysadmin** | services via WinRM (`MSSQLSERVER`, `SQLSERVERAGENT`); **[rev 2]** version range, topologies and the exact login are in § 4.7.5; AG health (`sys.dm_hadr_*`), database state, log space, blocked sessions, last backup age from `msdb.dbo.backupset` (needs `SELECT` on that view or `db_datareader` in msdb only), job failures (`msdb.dbo.sysjobhistory`, `SQLAgentReaderRole`) |
| MySQL / MariaDB | `PyMySQL` / `aiomysql` (MIT) | user with `PROCESS`, `REPLICATION CLIENT`, `SELECT` on `performance_schema` (8.0: role grants as documented) | threads vs max, replication IO/SQL threads and lag, InnoDB status counters, sizes |
| Exchange / mail flow | WinRM: services, perf classes `MSExchangeTransport Queues` (queue lengths), *MSExchange* event errors; probes: SMTP banner + EHLO + STARTTLS (TCP 25/587), certificates on 25/443/587 (4c `tls_cert`), OWA/ECP/EWS/autodiscover HTTP checks (existing `http`); **optional end-to-end mail-flow probe**: send a test mail via SMTP to a dedicated probe mailbox and confirm arrival via IMAP (or EWS/Graph later), measuring delivery time | the non-admin account (no Exchange RBAC role is needed for perf classes and services); probe mailbox credentials in a `mail_probe` profile | the end-to-end probe sends mail — opt-in per check, clearly labelled; it is not a configuration change. **[rev 2]** DAG / database / copy data: § 4.6 and § 4.7.6 (option A always; Exchange cmdlets option B approved, OFF by default). Exchange Online / Microsoft 365: on request (Graph) |
| Certificates | phase-4c `tls_cert` sensor and `certificates` inventory (data-model § [4] Certificates) on server endpoints (HTTPS, LDAPS, SMTP STARTTLS, RDP 3389 TLS, WinRM 5986, MS SQL TLS) | none | **overlap:** "certificates" of phase 4c and this scope are the same feature. Whichever is built first owns `tls_cert` and `feature_cert_monitor_enabled`; infrastructure templates only *use* it. Windows certificate stores (`Cert:` drive) are **not** read (would need PowerShell) |
| Internal web sites | existing `http` sensor (status, keyword, response time, `ssl_days_left`) + `tls_cert` | none | application template "Web site" |
| Windows services | WinRM `Win32_Service` (§ 2.2) | as above | instance set with auto-add rules (§ 3.4) |
| Scheduled tasks | WinRM TaskScheduler namespace (§ 2.2) | as above | instance set; Microsoft tasks under `\Microsoft\` excluded by default |
| Linux services / timers | SSH `systemctl show` (§ 2.3) | as above | instance set; `failed` units rollup |

### 2.8 Firewall ports (from the NetworkMonitor server to the targets)

| Target | Port(s) | Direction |
|---|---|---|
| Windows (WinRM) | TCP 5986 (5985 optional) | NM → server |
| Windows (DCOM, on request) | TCP 135 + 49152–65535 | NM → server |
| Linux (SSH) | TCP 22 | NM → server |
| Exporters | TCP 9100 (node), 9182 (windows), others as configured | NM → server |
| vCenter / ESXi | TCP 443 | NM → vCenter (and ESXi when standalone) |
| BMC Redfish | TCP 443 | NM → BMC network |
| BMC IPMI (legacy) | UDP 623 | NM → BMC network |
| Storage REST / SMI-S | TCP 443 / vendor port, TCP 5989 | NM → array management |
| Kerberos | TCP/UDP 88 (and 464 not needed) to the KDCs | NM → DCs |
| LDAP(S) for AD import / probes | TCP 389 / 636, 3268/3269 | NM → DCs |
| Databases | TCP 5432, 1433, 3306 | NM → DB |
| Mail probes | TCP 25/587, 993 | NM → mail |

Nothing inbound to NetworkMonitor is needed for any method (the "central server initiates" principle of the
deferred 4b remote probes).

### 2.9 Agentless vs agent — honest comparison

Agent options considered:

1. **Scrape existing Prometheus exporters** (`node_exporter` Apache-2.0, `windows_exporter` MIT, plus exporters
   for PostgreSQL, MySQL, MS SQL, etc.). The customer installs a widely used open binary; **no code of ours runs on
   the server**; NetworkMonitor pulls `/metrics` over HTTPS. Recommended agent option.
2. **Telegraf** (MIT) with `outputs.prometheus_client` — pulled by the same scraper. Offered as "any exporter that
   speaks the Prometheus text format"; no Telegraf-specific code.
3. **A NetworkMonitor agent** (our own binary, push or pull). **Not recommended now:** signed Windows/Linux
   builds, an update channel, a trust/enrolment protocol and a CVE process are a product of their own; push would
   need an inbound listener on NetworkMonitor. Revisit only if exporters prove insufficient.

| Aspect | Agentless (WinRM / SSH / APIs) | Exporter scraping (agent) |
|---|---|---|
| Install on the server | nothing; a GPO / an account / an SSH key | install and update a service (MSI / package); GPO or config management can deploy it |
| Privileges | a non-admin domain account with read groups + WMI read ACEs (Windows), an unprivileged user (Linux) — **one credential valid on many servers** (scope it by OU/GPO) | exporter runs locally (windows_exporter as LocalSystem by default; node_exporter as an unprivileged user); NetworkMonitor holds **no server credential**, only an optional scrape password / client cert |
| Blast radius if NetworkMonitor is compromised | attacker gets a read-only domain account usable on the in-scope servers (WinRM logon possible → mitigated: no admin, no shell, Kerberos-only, logon rights limited by GPO) | attacker can read metrics only |
| Blast radius if the agent is compromised | n/a | a vulnerable exporter running as LocalSystem is a local attack surface on every server |
| Firewall | 5986 / 22 | 9182 / 9100 (+ TLS config) |
| Load on the server | WinRM/WMI queries cost CPU on the target (WmiPrvSE): ≈ 0.1–0.5 s CPU per collection; fine at 60–300 s intervals; SSH: negligible | very low per scrape |
| Load on NetworkMonitor | sessions, Kerberos, XML parsing (moderate; § 3.9) | HTTP GET + text parse (low) |
| Depth | Windows: everything in § 2.2 incl. event log text, pending reboot, Hyper-V, cluster, DHCP, AD replication; Linux: everything in § 2.3 incl. journal text | excellent metrics; services/processes/scheduled tasks as gauges; **no event-log text**, pending reboot via collector or textfile; app depth depends on the exporter |
| Operations | credentials rotation (one account), GPO | exporter lifecycle on every server (versions, TLS certs) |
| Works for VMware / storage / BMC | yes (APIs) | no (those are appliances) — agentless anyway |

**Owner decision (D2): agentless is the default**, as revision 1 recommended (no software on the servers, one least-privilege account per OU,
deepest data, and appliances need agentless anyway), **exporter scraping offered** per group/device for
organisations whose policy forbids remote WMI/WinRM or that already run exporters. Both feed the same sensor
model and the same views.

### 2.10 Per-device / per-group method choice

Groups and devices get one setting per area, inheriting like the dependency and credential settings (resolver
`services/inherited.py`): `infra_method_windows` ∈ `auto`, `winrm`, `exporter`, `snmp`, `dcom` (on request),
`off`; `infra_method_linux` ∈ `auto`, `ssh`, `exporter`, `snmp`, `off`; `infra_method_hardware` ∈ `auto`,
`redfish`, `snmp`, `ipmi`, `off`. `auto` = the first method whose credentials resolve and whose test succeeds, in
the order shown (no automatic IPMI). Virtualization, storage and applications are chosen per object (vCenter
connection, storage profile, application check), so they need no method setting.

### 2.11 Fit with the hardened container and the native installers

| Library / need | Container (`cap_drop: ALL`, read-only, UID 10001) | Native Linux | Native Windows |
|---|---|---|---|
| pypsrp / pyspnego (WinRM) | pure Python; Kerberos via the gssapi already in the image; ccache `MEMORY:`; `krb5.conf` under `/data/run` (as SSO) | gssapi when the `kerberos` extra was built (installer warns otherwise → NTLM / certificate / Basic still work) | **SSPI** via pyspnego (no gssapi needed); gMSA option |
| pyVmomi | pure Python | ok | ok |
| asyncssh | already present | ok | ok |
| httpx (Redfish, REST, exporters) | present | ok | ok |
| pyghmi (IPMI) | pure Python, UDP from an ephemeral port: no capability | ok | ok |
| python-tds, PyMySQL, asyncpg | pure Python / asyncpg present | ok | ok |
| pywbem (SMI-S, on request) | pure Python (+ lxml wheels) | ok | ok |
| Thread pools for sync libraries | bounded per source; no fork | ok | Proactor loop compatible (threads only) |

Image growth estimate: pyVmomi (~10 MB installed), pypsrp + pyspnego (~2 MB), python-tds + PyMySQL (~2 MB),
pyghmi (~2 MB) — about 15–20 MB, no new apt packages. Versions to be pinned at implementation (each release ships on
the latest packages that break nothing; not verified here: no downloads in this design round).

---

## 3. Data model

### 3.1 Sensor types: typed per source (recommended) vs one type per metric

Options:

- **(a) One sensor type per metric** (`win_cpu`, `win_disk`, `win_service`, `vm_state`, …): ~60 types, a CHECK
  rewrite for every addition, many plugins.
- **(b) One generic "check plugin" type** with free-form config: one CHECK entry, but channels and validation
  become untyped and the catalog is hidden in config.
- **(c) Recommended: one sensor type per source** — `win_query`, `ssh_query`, `exporter`, `vsphere`, `redfish`,
  `ipmi`, `storage_api`, `db_query`, `app_probe` (9 values added to `sensors_type_check` once) — with config
  `{query: "<catalog id>", instance: "<instance key>|null", params: {...validated by the catalog}}`. Channels come
  from the catalog entry (created into `sensor_channels` at create time, like `snmp_custom` takes its unit from
  config). New metrics = new catalog entries, **no migration**. `tls_cert` comes from phase 4c (§ 2.7).
  **[rev 2]** The config becomes `{binding_id, query, instance}` (§ 4.5): the query is resolved from the binding's
  snapshot of its service template, not from a code catalog, and channels come from the template. The list of
  types is fixed per release (a new *type* needs a migration, a new *template* does not).

`SensorTypeDef` gains `catalog_channels: bool`; `validate_config` calls the catalog validator for these types.
`requires_snmp` stays false; a new `requires_source: str` drives the "credentials missing" status: `down` with a
distinct message ("No WinRM credentials"), as an SNMP sensor without usable credentials fails today.

### 3.2 Multi-instance and rollup sensors

- **Per-instance sensors** for what people alert on individually: filesystems/volumes, important services,
  datastores, pools, PSUs/fans/drives (rolled up when many), DHCP scopes, DB instances.
- **Rollup sensors** for big homogeneous sets, one sensor with fixed channels: "VMs" per cluster/host
  (`running`, `powered_off`, `heartbeat_lost`, `tools_not_running`, `snapshots_over_age`, `max_snapshot_age_d`),
  "Services (automatic, stopped)" per server (`count` + the names in the status message), "Failed units"
  (Linux), "Drives" per BMC (`failed`, `predicted`, `total`), "Event log errors" per server (`errors_15m`,
  `critical_15m`), "Pending reboot" (0/1 + reason). Rollups give coverage without hundreds of sensors; any member
  can be promoted to its own sensor from the view.

### 3.3 Device kinds

New nullable column `devices.infra_kind` ∈ `server`, `hypervisor`, `vm`, `storage`, `bmc`, `service` — set by
template binding, discovery/import or the user; drives which page layout is shown (§ 6.1). **[rev 2]** `service`
replaces revision 1's `vcenter` and `cluster`: any logical endpoint a service template is bound to (vCenter, ONTAP
cluster, failover cluster, Exchange organisation, SharePoint farm, SQL availability group; § 4.2). The 2a `device_class` enum
(discovery) gains `hypervisor`, `storage`, `bmc` (VMs are discovered from vCenter/Hyper-V, not by scan).

### 3.4 Instance sets: discovery and sync without flooding

Lessons applied from 1.7.0 (noise) and 1.8.0 (grouping): never let a sync create a burst of alerts; bound every
count; summarise instead of listing; never delete history silently.

Table `infra_instance_sets` (rev 2: one per binding × instance set declared by the template, with `binding_id` and
the set id; attributes refresh at every collection, the sync below keeps its own interval, § 4.5):

| Column | Meaning |
|---|---|
| `device_id`, `query` | the set |
| `auto_add` | `off` / `rules` (default `rules` for the template's own rules; `off` for user-created sets) |
| `rules` | jsonb list ≤ 20: `{field, op, value}` with `op` ∈ `equals`, `in`, `regex` (RE2, ≤ 200 chars), e.g. services `start_mode = Auto`, exclude regex `^(gupdate|edgeupdate|sppsvc|MapsBroker|RemoteRegistry)$` (delayed/trigger-start services), filesystems type not in `tmpfs,overlay,squashfs,devtmpfs`, VMs folder/tag |
| `max_instances` | default per query (filesystems 32, services 64, datastores 64, scopes 128, BMC drives 32), hard cap 500 |
| `missing_policy` | `alert` (instance sensor becomes `down` "Instance no longer present"), `warning`, or `pause_after_days` (default **7**: down for 7 days, then auto-paused with an event, never auto-deleted) |
| `sync_interval_s` | default 3600 (min 600) |
| `last_sync_at`, `last_sync_result` | |

Table `infra_instances`: `set_id`, `key` (stable: volume GUID / mount point, service name, VM instance UUID / moref,
datastore URL, Redfish `@odata.id`), `label`, `attributes` jsonb (bounded 4 KiB), `present`, `first_seen`,
`last_seen`, `sensor_id` NULL, `ignored` (user "never add").

Sync rules:
1. The first sync (apply) creates sensors for matching instances up to `max_instances`; the rest are listed as
   "not monitored (limit)" in the view, never silently dropped.
2. New sensors start in `unknown` and **do not alert until their first real result** (existing behaviour) and get
   a **grace of one interval** before `down` counts for alerting (debounce, 1.7.0 `noise_debounce` applies).
3. A later sync that adds N > 5 instances at once writes **one** `infra_sync` event ("12 services added on SRV1"),
   not N events; a sync that would add more than `max_instances` adds nothing beyond the cap and raises a single
   warning on the set.
4. Disappearing instances follow `missing_policy`; a whole set disappearing at once (e.g. WMI broken) is treated as
   a **collection failure** (the collector's own status), not as N missing instances — protection against floods.
5. Renamed labels update sensor names only when the user did not rename the sensor.
6. Every auto change is audited as `system` actor with the set id.

### 3.5 Relationships

Table `infra_relations (id, from_device_id, to_device_id NULL, to_object_id NULL, kind, source, updated_at)`:

| kind | from → to | source | used for |
|---|---|---|---|
| `runs_on` | VM device → host device | vCenter / Hyper-V (updates on vMotion / live migration) | dependency (§ 7.3), views |
| `member_of` | host → cluster device | vCenter / MSCluster | views, cluster rollups |
| `uses_storage` | VM / host → datastore object (or storage device) | vCenter | views, impact |
| `managed_by` | server / host → BMC device | serial / UUID match, or manual | hardware tab on the server page; "server down + BMC says power off / PSU failed" enrichment |
| `hosts_app` | application check (sensor) → server device | template / manual | application health pages |
| `backed_by` | datastore → storage volume/LUN | NAA id / WWN match where both sides expose it | capacity view, impact |

Dependency integration: new `dependency_mode = 'infra'` (devices only): the effective parent is the current
`runs_on` host; recomputed when the relation changes (no user action after vMotion); cycles impossible by kind.
Groups can set `infra` too (meaning "each VM below depends on its own host").

### 3.6 Inventory objects that are not devices

Table `infra_objects` (per vCenter / Hyper-V host / storage device): `source_device_id`, `type` (`vm`, `host`,
`cluster`, `datastore`, `resource_pool`, `folder`, `pool`, `volume`, `disk`), `ref` (moref / UUID / id),
`name`, `parent_ref`, `attributes` jsonb (state, CPU/mem, guest OS, IPs, tools, snapshots summary, capacity — bounded
8 KiB), `device_id` NULL (when promoted), `first_seen`, `last_seen`, `deleted_at`. 800 VMs = 800 small rows,
refreshed incrementally, **no sensors** unless promoted. Rollup sensors and the VM list read from it.

**ESXi hosts as devices — decision (owner, 2026-12-03, S1 decision 2):** when a vCenter is bound, every ESXi host
it reports becomes a device (`infra_kind = hypervisor`, template `vmware_esxi_host`, `member_of` its cluster) **after
a preview**: the user sees the hosts found, picks the target group and confirms. A host added to vCenter later is
added automatically with one `infra_sync` event; a host removed from vCenter is marked "source object no longer
exists" and is never deleted automatically (keep / pause / delete is the user's choice). A per-vCenter cap applies
(setting, default 200, reason: "a mistaken binding must not create a flood of devices"). Rationale: VM ↔ host
dependency (§ 7.3) and maintenance-mode follow need the host to be a device.

**VMs as devices — decision (owner, 2026-12-02):**
- **Inventory list + manual promote** per VM, and **promotion rules** (folder / tag / name pattern (RE2) / power
  state) that promote matching VMs into a chosen group with chosen templates and `dependency_mode = infra`. Rules are
  **OFF by default**; each rule shows a preview count before it is enabled; a per-vCenter cap applies (setting,
  default 200, with the reason "a mistaken rule must not create thousands of devices"; raising it is allowed).
- **Alerts on the inventory itself, without promoting.** The VM list is not only a display: inventory alert
  conditions are evaluated per object at every inventory update and feed ordinary rollup sensors on the vCenter
  service device (D6: every value is a sensor or instance row), so alert rules, grouping and maintenance apply.
  Shipped conditions (each on / off, thresholds editable): unexpected power-off (power state on → off without a
  matching vCenter task by a user and not in maintenance; the task check is **unverified** feasibility, fallback
  "any power-off"), snapshot older than N days, VMware Tools not running, heartbeat lost, guest disk above N %
  (when guest info is available). The rollup sensor's status text names the objects; each object's row in the list
  shows its own condition state; an `infra_object_change` event is written per object state change (debounced).
- **"Unexpected power-off" — definition (owner, 2026-12-03, S1 decision 3):** a VM that was on and is now off alerts
  unless (a) the power-off was initiated by a vCenter user (a task / event with a user name), (b) the VM or its host
  was in maintenance, or (c) a clean guest shutdown is recognisable (VMware Tools). When the source cannot be
  determined, it **alerts** and the text says "power-off source unknown". A per-condition switch "alert on every
  power-off" restores the plain behaviour. Telling the sources apart is **unverified** against vCenter: checked on
  vcsim first and at the owner's 7.0.3 test stop; where it is not possible, every power-off is "source unknown".
- **Deleted in vCenter ⇒ "no longer exists", not removed.** The row gets `deleted_at` and stays visible (filter
  "include removed") for `infra_inventory_removed_retention_days` (setting, default 30); a promoted device whose VM
  disappeared is marked "source object no longer exists" and is never deleted automatically (the user chooses:
  keep, pause, delete).
- **Same principle for other inventories:** SQL Server databases, NetApp volumes, and any instance set (§ 3.4
  `missing_policy`): disappearance is shown and alerted per policy, never silently removed.

### 3.7 Credentials: new connection-profile kinds

Register in `conn_profiles.KINDS` (no change to `connection_profiles` / `connection_profile_assignments`,
data-model § [profiles] Kinds): `winrm` (username, domain/realm, password, auth `kerberos|ntlm|certificate|basic`,
transport `https|http`, port, CA / `verify_tls`, optional client cert + key, optional keytab), `vsphere` (username,
password, `verify_tls`, CA), `redfish` (username, password, `verify_tls`, session or basic), `ipmi` (username,
password, cipher suite ≥ 3, privilege `user`), `db` (engine `postgres|mssql|mysql`, username, password, TLS mode,
database), `storage_api` (profile id, username/password or API token, `verify_tls`), `exporter` (Basic user/password
or client cert, `verify_tls`, CA), `mail_probe` (SMTP/IMAP credentials of the probe mailbox).

Manual mode needs a node column per kind today (`<kind>_credentials`). Adding 8 kinds × 2 tables of columns is
clumsy; **recommended deviation**: one generic table `node_credentials (kind, group_id | device_id, data,
updated_at)` with the same one-owner check and uniqueness as the assignment table; the resolver reads manual data
from the column for `snmp`/`ssh` (unchanged) and from `node_credentials` for new kinds. Same modes, same dormant
manual rule (Q2 of 1.6.0), same "copy into manual", same write-only API, same AAD owner pattern
(`node_credential:<id>`). Tests and "used by" follow `connection-profiles.md`.

Connection objects that are not per device (a vCenter, a storage array) are devices themselves
(`infra_kind = service` / `storage`), so they use the same inherit/manual/profile choice.

### 3.8 Measurements, intervals and retention

Default intervals (template-level; user-adjustable):

| Data | Interval |
|---|---|
| CPU, memory, host/VM performance rollups | 60 s (vSphere realtime samples are 20 s, read as one 60 s average) |
| Services, processes, scheduled tasks, DB health | 120 s |
| Filesystems, datastores, pools, volumes | 300 s |
| Hardware (Redfish/SNMP subsystems) | 300 s; SEL/IML cursor 300 s |
| Event log / journal error counts | 300 s |
| Pending reboot, certificates, snapshots age | 3600 s |
| Instance sync | 3600 s |

Retention: measurements share the global `retention_days` (default 90) and the existing hypertable + compression
after 7 days (`db/timescale.py:140-172`). Proposed (when scheduled): an hourly continuous aggregate for capacity
channels (`*_used_bytes`, `*_free_bytes`) kept 2 years for trends (`infra_capacity_1h`; plain-PostgreSQL fallback =
the hourly maintenance rollup as flows do), and `infra_objects` change history 30 days.

### 3.9 Scale: product rule (a) "support any size"

**Owner rule (2026-12-02), binding:** "The system must know how to support any size." The design reads this as:
no hard-coded scale ceilings; defaults that adapt to the installation instead of numbers sized for one site; every
limit that exists is a **setting with a stated reason**; honest numbers on what one server does; visible
degradation, never silent loss of data; and a path beyond one server that nothing designed now blocks. The design
does **not** promise unlimited scale on one server.

**Principles applied in every slice**

| Principle | How |
|---|---|
| No hard-coded ceilings | every cap in this document (instances per set, rows per view, widgets, selector size, VM auto-promote cap, concurrency, thread pools, payload sizes) is a setting with a default and a one-line reason shown next to it; the code has only safety maxima that protect memory (stated in the settings help) |
| Adaptive defaults | concurrency and thread pools default from the host's CPU count and the database mode; collection batching groups all sensors of one (device, source) into one remote call (§ 2.1); intervals are template defaults, and when the poller falls behind it stretches intervals of the lowest-priority sensors (inventory sync, capacity, certificates first; availability last) **and says so**; retention defaults differ by DB mode (TimescaleDB with compression and rollups vs plain PostgreSQL with a shorter raw window and hourly rollups) |
| Visible degradation | the poller measures lag (scheduled vs actual start) per sensor; above a threshold the system health page and a built-in "monitoring load" sensor go to warning, a banner tells admins which sensors are late and by how much, and stretched intervals are marked on the sensor ("collected every 180 s instead of 60 s: system overloaded") |
| Never drop data silently | results are written in batches through a bounded queue; when the database cannot keep up the queue applies back-pressure to the poller (checks start later, visibly late) instead of discarding results; a result that cannot be written after retries is counted and reported, never ignored |

**What one server handles (designed for, estimated; nothing measured yet).** The worked example below (200
servers, 20 hosts, 800 VMs ≈ 6 200 sensors, ≈ 73 rows/s) is an **estimate**. No infrastructure load test exists yet,
and the network line has published no measured ceiling either. The design target for one server is stated as
"≈ 20 000 sensors / ≈ 250 measurement rows per second with TimescaleDB on 8 vCPU and SSD storage" — an **estimate
to be confirmed**. F0 includes a load harness (simulated targets: vcsim, WS-Man sim, ONTAP mock) that measures
small / medium / large profiles; the measured numbers replace these estimates in the documentation and the release
notes state "tested up to".

**First bottlenecks, in expected order**

| Bottleneck | Why | Design answer |
|---|---|---|
| Database write rate and growth | every channel value is a row; plain PostgreSQL has no compression (≈ 10× the TimescaleDB size, § below) | batched writes; TimescaleDB recommended for large sites (the setup and health page say so with numbers); hourly rollups for long ranges; retention by DB mode |
| Poller concurrency and remote sessions | one session per target per source; synchronous libraries (pyVmomi) in thread pools | per-(device, source) batching; pools sized from CPUs; lag measurement and interval stretching (above) |
| WebSocket fan-out | today every socket receives every `sensor.update` (api.md § WebSocket); at ≈ 45 runs/s that is ≈ 45 frames/s per open tab, growing with size | **server-side subscription is part of the design** (§ 5.6), not deferred |
| Target-side limits | vCenter session limits, WMI provider CPU, ONTAP API rate | one session per target, incremental vSphere updates, intervals per template |
| View and dashboard queries | large aggregated views | server-side paging, caches, per-call budget (§ 5.10) |

**Beyond one server.** Scaling out is **not in these slices**. It belongs to the planned "process roles from one
image" work (roadmap, designed with phase 4a high availability: separate poller / ingest / web roles from the same
image) and to the deferred remote probes (phase 4b). What these slices must do now so that path is not blocked:
- the collector is a module with a narrow, serialisable interface (job in: binding snapshot + device + resolved
  credential handle; result out: channel values + instance rows), with no direct database access from collector
  code;
- bindings already carry their resolved snapshot (§ 4.8), so a job can be handed to another process;
- the collector cache and session pool are keyed by (device, source) and hold no state another poller would need;
  scheduling can be partitioned by device id;
- credential decryption happens in one place (the resolver), so a later remote collector can receive
  per-job secrets over an authenticated channel instead of the key (that key-distribution design is part of the
  later slice);
- the WebSocket subscription model (§ 5.6) works unchanged when results come from several processes.

**[2.1] Condition on scale-out (owner, 2026-12-02, decision D20).** Scale-out stays a later slice. The F0 load
harness (architecture § IT.3.10) measures the one-server ceiling on the reference profile (8 vCPU, SSD, TimescaleDB;
plus plain PostgreSQL). **If the measured ceiling is below the design target (≈ 20 000 sensors / ≈ 250 rows/s), the
result goes back to the owner before S1 starts**, with the measured numbers, the bottleneck that limited them and the
options (tune and re-measure; bring the process-roles work forward; accept a lower published "tested up to"). S1
does not start until the owner has decided. F0's "done" includes this report.

**D20 owner decision 2026-12-03: S1 is no longer gated.** The owner chose to start building S1 now and not to
make the reference run at this time; the measurement is deferred (no date set). Until it is made, the design target
stays an estimate and no "tested up to" figure is published.

**D20 status (2026-12-02, after F0-10): open — the reference run has not been made; S1 stayed gated (superseded by the 2026-12-03 decision above).** The harness
is built (`netmon infra-harness`, architecture § IT.3.10) and one **smoke run** exists (`docs/dev/infra-load-results.md`,
Run 1): the `small` profile (2 000 template sensors, 5 sockets), 900 s measured, both database modes, on the shared
4-vCPU development container — **not** the reference machine.
- *What it shows:* at that size the collector keeps up exactly (runs achieved = due), lag p95 ≤ 0.2 s (limit 30 s),
  no write failures and no back-pressure waits, the load state stayed `ok`, the process used ≈ 7 % of one core and
  ≈ 330 MB; the two database modes behave alike; WebSocket filtering works (≈ 0.26 frames/s on a filtered socket vs
  ≈ 21 unfiltered); dashboard data and `GET /api/tree` p95 ≈ 0.55 s, well inside the 3 s budget. The pipeline (lag
  measurement, load states, back-pressure, report) works end to end.
- *What it does not show:* any ceiling. It is 15 minutes (a hold needs 30) of the smallest profile on a shared
  machine; collection is synthetic (no TLS, no real payload parsing, no WinRM / vSphere thread pools); no network
  sensors; no load-drop / recovery phase; one run per mode. Extrapolating it to 20 000 sensors is not evidence and
  is not offered as such. **The design target (≈ 20 000 sensors / ≈ 250 rows/s) remains an estimate.**
- *Found and acted on:* a burst of first collections (400 binds within a minute) dropped every WebSocket once →
  first collections are spread within their first interval (data-model § Lag measurement "First-collection spread",
  task IT-X27); event-loop stalls up to ≈ 0.5 s (p95 2 ms) → to be profiled in the reference run; a stalled collector
  would not show as late → lag also counts runs that are due and not started (task IT-X28).
- *Still required before S1:* the reference run (profiles `small` … `xlarge`, both modes, 30 minutes measured each,
  8 vCPU / 32 GB / SSD, PostgreSQL 16 + TimescaleDB on the same host) on a machine the owner provides, after IT-X27
  and IT-X28 have landed; then the architect's report to the owner (this paragraph's rule) if the largest held
  profile is below `large`.

**Worked example (estimate): 200 servers, 20 hosts, 800 VMs**

| Item | Sensors | Avg channels | Interval | rows/s |
|---|---|---|---|---|
| 200 servers × (ping, CPU, memory, uptime, pending reboot, event-log rollup, services rollup, NIC ×2) = 9 | 1 800 | 2 | 60–3600 (avg ≈ 150) | 24 |
| 200 servers × filesystems ≈ 3 | 600 | 4 | 300 | 8 |
| 200 servers × important services ≈ 8 | 1 600 | 1 | 120 | 13 |
| 200 BMCs × (health, PSU rollup, fans rollup, temps ≈ 3, drives rollup, memory errors) ≈ 8 | 1 600 | 2 | 300 | 11 |
| 20 hosts × 12 | 240 | 3 | 60 | 12 |
| clusters / vCenter rollups (VMs, HA/DRS, alarms) | 30 | 6 | 300 | 1 |
| datastores 40 | 40 | 4 | 300 | 1 |
| 800 VMs (inventory only) | 0 | — | — | 0 (inventory rows) |
| storage 2 arrays × 50 | 100 | 3 | 300 | 1 |
| applications (AD 4 DCs, DHCP 50 scopes, 6 DBs, mail, 30 web sites) | ≈ 200 | 2 | 120–300 | 2 |
| **Total** | **≈ 6 200** | | | **≈ 73 rows/s ≈ 6.3 M rows/day** |

- Storage: ≈ 6.3 M rows/day ≈ 0.5 GB/day uncompressed (~80 B/row incl. index); TimescaleDB compression ≈ 10–15× →
  ≈ 40–50 MB/day, **≈ 4 GB for 90 days**. Plain PostgreSQL (native Windows install): ≈ 45 GB for 90 days — the
  health page shows this projection from the real row rate and recommends TimescaleDB or a shorter raw window (a
  recommendation with numbers, not a limit).
- If all 800 VMs were promoted with 5 sensors each: +4 000 sensors, ≈ +30 rows/s (≈ +2 GB / 90 days compressed).
- Poller: ≈ 6 200 sensors → ≈ 45 sensor runs/s; remote calls are fewer thanks to the collector cache: ≈ 200
  WinRM/SSH collections per 60 s (3.3/s), 200 Redfish collections per 300 s, 1 vSphere long-poll + 1 `QueryPerf`
  per minute. Fits the default 100 concurrent checks; WinRM/vSphere thread pools default 8 / 4 (sized from CPUs,
  settings).
- Remote load: one WinRM collection ≈ 3–6 Enumerate calls (CPU+memory+OS in one, disks, services, NIC, event log
  cursor every 5 min) → negligible at 60–300 s on modern servers.

---

## 4. Service templates

### 4.1 The idea, and what changes versus revision 1

The list of services people want to watch is open-ended (owner: "and lots more services"). The design therefore
does not enumerate products. It splits the problem in two:

- **Code (a release):** a *collector* per protocol and a *query kind* per kind of read operation (§ 4.4). There are
  about a dozen. Each one is reviewed, has a simulator in CI and has a fixed safety class.
- **Data (a template file, no release):** everything that is specific to a product: which classes, counters, SQL
  statements, REST paths, LDAP objects to read; which rows become instances; which values become sensors, with
  which thresholds; which tables ("inventory views") and which ready-made dashboard to offer.

So **a new service costs a template, not a release slice**, as long as it can be read with the query kinds that
already exist. What still needs code is listed in § 4.4.1.

This is the model the product already uses for network equipment: the device-template library
(`backend/netmon/templates/library/<vendor>/<id>.yaml`, data-model § [2b-2] Template library) where a template
declares what to read over SNMP and yields sensors and per-row (`snmp_table`) sensors. A **service template** is a
template file in that same library, read by the same loader, listed on the same Templates page, overridable from the
same user directory, carrying the same `verified` flag, and suggested by the same suggestion engine, with new keys for
queries, instance sets, views and dashboards.

Changes versus revision 1:

| Revision 1 | Revision 2 | Why |
|---|---|---|
| A code-shipped query catalog per source (`infra/catalog/<source>/*.yaml`); templates referenced catalog ids | Query **kinds** are code; **queries** live in the template (typed fields per kind, § 4.4). The SSH command list and the optional cmdlet allow-list stay code-shipped and are referenced by id | a new service must not need a release; the safety guarantee moves from "only our catalog" to "only these kinds, each with a stated safety class" |
| `instance_set` entry in templates | kept, generalised: an instance set reads any row-set query; its rows' attributes refresh at every collection (not only at the hourly sync) | inventory views (e.g. which server a database is mounted on) must be current |
| — | **views**: tables declared by the template over instance rows | the "full report of the environment" the owner asked for, without a page per product |
| — | **dashboards** shipped inside templates, copied by the user | "build himself a dashboard" with a good starting point |
| — | **bindings**: a row per (device, template) with the template version and parameters | several templates per device (Windows + SQL + Failover Cluster), upgrades with preview |
| Fixed pages per application (rev-1 § 5.4–5.7) | dropped; replaced by template views + dashboards (§ 6.3) | owner decision D5 |
| Collectors, session cache, per-source sensor types, instance-set sync rules, relations, inventory objects, credentials (§ 2, § 3) | **unchanged** | they already fit |

### 4.2 Device templates, service templates and service devices

| | Device template (today, `schema: 1`) | Service template (`schema: 2`) |
|---|---|---|
| Files | `templates/library/<vendor>/<id>.yaml`, user dir `${NETMON_DATA_DIR}/templates/` | the same places; vendor folders gain `microsoft`, `vmware`, `netapp`, `generic` (exists) |
| Reads | SNMP get/walk, HTTP, TCP, DNS, ping (sensor entries) | everything a schema-1 file can, plus `queries:` of the kinds in § 4.4 |
| Yields | sensors (and `snmp_table` rows as sensors) at apply time; sensor `origin = template:<id>` | sensors, instance sets with sync, views, optional dashboards; a **binding** row (§ 4.8) |
| Applied | once per device ("apply template"), suggestion from identify/discovery | to a device, several per device; suggestion from identify/discovery and from a *probe query* (e.g. "service `MSExchangeIS` exists") |
| Loader | `templates/library.py` | same loader; `schema: 2` adds keys; **every schema-1 file loads unchanged** (the 2b-2 identity test is kept) |

**Service device.** Things that are not one server (a vCenter, an ONTAP cluster, a Windows failover cluster, an
Exchange organisation, a SharePoint farm, a SQL Server availability group) are bound to a *service device*: an
ordinary device with `infra_kind = service` (§ 3.3) whose host is the endpoint to query (vCenter FQDN, cluster
management address, cluster name, one or more member servers). It uses inherit / manual / profile credentials like
any device, has its own sensors (org-wide rollups) and is the scope of its views. Member servers keep their own
per-server bindings. Relations (`member_of`, `runs_on`, `hosts_app`, § 3.5) link them.

The suggestion engine shows **every** matching template with its `verified` state, never applies one silently
(owner rule: offer the options).

### 4.3 File format (`schema: 2`) — example

A shortened shipped template. Every key is validated (§ 4.9); unknown keys are errors, as in schema 1.

```yaml
schema: 2
id: windows_server
version: 3
vendor: microsoft
verified: false                 # true only after a test on real equipment (+ verified_note)
verified_note: ""
name: {en: "Windows Server", he: "שרת Windows"}
description: {en: "OS, CPU, memory, volumes, services, event log errors", he: "מערכת הפעלה, מעבד, זיכרון, כוננים, שירותים, שגיאות ביומן"}
requires: {source: winrm, feature: infra_servers}
applies_to: {infra_kind: [server]}
priority: 60
match:                          # for suggestion; schema-1 rule keys plus probe queries
  - {any_open_ports: [5985, 5986]}
params:                         # values the user may set per binding (validated, typed)
  - {key: critical_services, type: string_list, default: [], max_items: 64,
     label: {en: "Services that must always run", he: "שירותים שחייבים לרוץ תמיד"}}
  - {key: cpu_warn, type: number, default: 80, min: 1, max: 100, label: {en: "CPU warning %", he: "אזהרת מעבד %"}}
queries:
  - id: os
    kind: wmi_class
    namespace: root/cimv2
    class: Win32_OperatingSystem
    properties: [Caption, Version, LastBootUpTime, TotalVisibleMemorySize, FreePhysicalMemory]
    interval_s: 60
  - id: services
    kind: wmi_class
    namespace: root/cimv2
    class: Win32_Service
    properties: [Name, DisplayName, State, StartMode]
    interval_s: 120
sensors:
  - id: memory
    name: {en: Memory, he: זיכרון}
    query: os
    channels:
      - {key: used_pct, unit: '%', compute: {op: pct_used, total: TotalVisibleMemorySize, free: FreePhysicalMemory},
         warning_max: 85, down_max: 95}
instance_sets:
  - id: services
    query: services
    key: Name
    label: DisplayName
    attributes: [StartMode, State]
    auto_add:                   # OR of rule lists; each list is an AND
      - [{field: StartMode, op: equals, value: Auto}]
      - [{field: Name, op: in, value: {param: critical_services}}]
    exclude: [{field: Name, op: regex, value: '^(gupdate|edgeupdate|sppsvc|MapsBroker|RemoteRegistry)$'}]
    max: 64
    missing_policy: pause_after_days
    sensor:
      name: {en: "Service {label}", he: "שירות {label}"}
      channels:
        - {key: state, from: State, value_map: {Running: up, Stopped: down, Paused: warning}, value_map_default: warning}
rollups:
  - {id: auto_stopped, name: {en: "Automatic services stopped", he: "שירותים אוטומטיים שנעצרו"}, set: services,
     channels: [{key: count, compute: {op: count_where, where: [{field: StartMode, op: equals, value: Auto},
                                                               {field: State, op: ne, value: Running}]},
                 warning_min: 1}]}
views:
  - id: services
    title: {en: Services, he: שירותים}
    set: services
    columns:
      - {field: label, title: {en: Name, he: שם}}
      - {field: attr.StartMode, title: {en: Start mode, he: אופן הפעלה}}
      - {field: channel.state, title: {en: State, he: מצב}}
    default_sort: [{field: status, dir: desc}]
dashboards:
  - id: server
    title: {en: "Windows server", he: "שרת Windows"}
    variables: [{key: server, type: binding, template: windows_server}]
    widgets:
      - {type: gauge, w: 3, h: 2, bind: {template_sensor: memory, channel: used_pct, scope: {var: server}}}
      - {type: table, w: 12, h: 6, bind: {view: services, scope: {var: server}}}
```

`compute` takes one of a fixed list of operations: `pct_used`, `pct`, `rate` (from raw counters and the sample
time), `delta`, `age_s` (from a timestamp), `count`, `count_where`, `sum`, `min`, `max`, `first`, `value_map`.
There is deliberately **no expression language**: validation stays total and there is no evaluator to attack.

#### 4.3.1 Several product versions per template: query variants by detected version

Product rule (b): every shipped template covers all vendor-supported versions, older ones best-effort, newer ones
read as far as possible. Every product changes classes, columns, counters and API paths between versions, so the
template format has a general mechanism instead of one template per version:

```yaml
version_probe:                     # how to learn the product version on this binding
  query: product_version           # any query of the template; one row, one field
  field: ProductVersion            # e.g. "16.0.4135.4"
  parse: dotted                    # dotted | semver | regex: '<RE2 with a group>'
queries:
  - id: log_space
    variants:                      # first matching variant wins; no match = query skipped with reason "not supported on <version>"
      - when: {version: ">=13.0.5026"}         # 2016 SP2 and later
        kind: sql_query
        statement: "SELECT d.name, ls.total_log_size_mb, ls.active_log_size_mb FROM sys.databases d CROSS APPLY sys.dm_db_log_stats(d.database_id) ls"
      - when: {version: ">=11.0"}           # also serves 2012 / 2014: out of vendor support, best effort
        kind: sql_query
        statement: "SELECT instance_name, cntr_value FROM sys.dm_os_performance_counters WHERE counter_name IN ('Log File(s) Size (KB)','Log File(s) Used Size (KB)')"
```

- The probe runs at bind, then daily and after every collection failure that looks like "class / column / path not
  found". The detected version is stored on the binding (`detected_version`, `detected_at`).
- A version change (an upgrade of the monitored product) re-resolves the variants and writes one
  `infra_binding_version` event ("SQL Server on DB1 is now 16.0.4135; 3 queries switched variant"). Sensors keep their
  keys, so history continues; a channel that no variant can feed any more stays and shows "not supported on this
  version" (never deleted).
- Template header keys `supported_versions` (the vendor-supported list as of `coverage_date`; **since S1 decision 6
  each range may carry its support phases with end dates**, so the status changes by date — data-model § [infra-S1]
  Support phases) and `best_effort_below`; the binding shows "vendor-supported", "out of vendor support — best effort" or "newer than
  this template — partial" next to the detected version. A newer version uses the newest matching variant and only
  the queries that fail are marked; the binding never fails as a whole.
- `when` takes version ranges (`>=`, `<`, `,` for AND) and optional `edition` / `platform` facts that the probe also
  returns (e.g. SQL Server edition, vCenter vs ESXi, ONTAP personality). Variants can also differ by kind (REST
  path in one version, another path in the next).
- The preview at bind shows the detected version and which variant each query uses; the template page shows, per
  query, the version ranges it covers and whether each range is `verified` (tested on real equipment) — the
  `verified` flag is per variant, not only per template.

### 4.4 Query kinds and their safety classes

**Safety classes** (each kind has exactly one):

- **R1 — read-only by protocol.** The protocol operation that is sent cannot change state on the target, whatever
  the account's rights (WS-Man Enumerate/Pull, SNMP get/walk, HTTP GET, LDAP search, vSphere property retrieval,
  Redfish GET). Template authors may write their own queries of these kinds (subject to § 4.10).
- **R2 — read-only by account rights.** The operation *could* change state if the account were privileged (SQL,
  management cmdlets). Read-only rests on the least-privilege account (the real control) plus a syntactic check
  (defence in depth). Shipped queries only; user-written SQL only behind a switch that is OFF by default; cmdlets
  never user-written.
- **X — execution.** A program runs on the target (SSH commands, scripts). Only fixed shipped commands referenced
  by id; no user-defined command; free-form scripts are not offered (§ 4.6 option D).

| Kind | Source / collector | What it does | Typed fields (no free text reaches the target) | Class | User-authorable |
|---|---|---|---|---|---|
| `snmp_get`, `snmp_walk` | snmp (exists) | the schema-1 entries | OIDs | R1 | yes (as today) |
| `wmi_class` | winrm | WS-Man Enumerate + Pull of one CIM class | `namespace` (path syntax), `class`, `properties` (≤ 32, identifier syntax), `where` terms `{property, op ∈ eq ne lt gt prefix in, value}` built into WQL by our code with escaping | R1 | yes |
| `perf_counter` | winrm | shorthand for `Win32_PerfFormattedData_<provider>_<object>` or `…PerfRawData…` (raw for rates computed locally) | provider/object, counters, instance filter | R1 | yes |
| `wmi_method_read` | winrm | an allow-listed read-only method (`StdRegProv` `EnumKey`/`GetDWORDValue`/`GetStringValue`/`GetMultiStringValue` under allow-listed key roots; `Msvm_VirtualSystemManagementService.GetSummaryInformation`) | method id + typed arguments | R1 (allow-list in code) | reference only |
| `service_state` | winrm / ssh | shorthand: Windows `Win32_Service`; Linux the shipped `systemctl show` command | name filter | R1 (Windows) / X-shipped (Linux) | yes |
| `event_log` | winrm | `Win32_NTLogEvent` since a cursor | log name (allow-list: System, Application, plus names declared by the template), levels, event ids, max 200 rows per poll, message truncated to 1 KiB | R1 | yes |
| `process` | winrm / ssh | `Win32_Process` (name, id, working set; **never** `CommandLine`) / shipped `ps` command | name filter | R1 / X-shipped | yes |
| `ssh_command` | ssh | a command from the code-shipped list (`linux.*`, § 2.3) | command id | X | reference only |
| `sql_query` | db | one statement on a fresh read-only connection | engine, database, statement text, column map; row cap 5 000 | R2 | shipped; user only with `infra_user_sql_allowed` (OFF) |
| `http_get` | http | GET on the **bound device's own host** (no other host), path with parameter substitution from validated params | scheme/port, path, headers allow-list (no `Authorization` text; auth comes from the profile), JSON pointer or RE2 extraction | R1 | yes |
| `rest_get` | storage_api / vendor REST | GET paths of a vendor REST API with profile login (ONTAP, Pure, PowerStore, …) | path, query parameters (typed), JSON pointers, paging | R1 | yes |
| `vsphere` | vsphere | PropertyCollector retrieval / `WaitForUpdatesEx`, `QueryPerf` | managed-object type (allow-list), property paths, counter names | R1 | yes |
| `redfish` | redfish | GET under `/redfish/v1` | path, pointers | R1 | yes |
| `ldap_read` | ldap | paged search | base = `domain` / `configuration` / `schema` naming context or RootDSE + relative DN; scope; filter terms (escaped per RFC 4515 by our code); attributes (deny-list below); size ≤ 2 000 | R1 | yes |
| `exporter_metric` | exporter | parse `/metrics` of the device's exporter | metric names, label filters | R1 | yes |
| `probe` | probe | TCP connect, TLS certificate, SMTP banner/EHLO/STARTTLS, LDAP bind, DNS query | target port and expectation | R1 (the optional mail-flow probe sends a mail: opt-in per check, § 2.7) | yes |
| `mgmt_cmdlet` | psrp | **owner decision § 4.6**: a cmdlet from a code-shipped read-only allow-list, against a product's own restricted endpoint | cmdlet id + typed parameters | R2 | **never** |
| (free-form script on targets) | — | — | — | X | **not offered** (§ 4.6 D); local script sensor: separate decision, § 4.11 |

Deny-lists that apply to every query, shipped or user-written (code, not data):
- WMI properties: `CommandLine`, any property whose name contains `Password`, `Secret`, `Key` (except an allow-list
  such as `KeyLength`), `ExecutablePath` arguments are not read.
- LDAP attributes: `unicodePwd`, `userPassword`, `supplementalCredentials`, `ms-Mcs-AdmPwd`, `msLAPS-Password`,
  `msLAPS-EncryptedPassword`, `msLAPS-EncryptedDSRMPassword`, `ms-FVE-RecoveryPassword`, `msDS-ManagedPassword`,
  `msPKIAccountCredentials`, `msPKIDPAPIMasterKeys`, `msPKIRoamingTimeStamp` (most of these are not readable by a
  normal account anyway; the deny-list makes it independent of the customer's ACLs).
- SQL: columns are mapped by name; result text cells capped at 1 KiB; the statement checker rejects more than one
  statement and the tokens `EXEC`, `EXECUTE`, `INTO`, `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `DROP`, `ALTER`,
  `CREATE`, `GRANT`, `REVOKE`, `DENY`, `DECLARE`, `OPENROWSET`, `OPENQUERY`, `OPENDATASOURCE`, `BULK`, `xp_`, `sp_`,
  `COPY`, `pg_`-functions outside a read allow-list, `LOAD`, `CALL`, `DO` outside string literals (a tokeniser,
  not a regex). PostgreSQL connections run `SET TRANSACTION READ ONLY` and `statement_timeout`; SQL Server and MySQL
  have no equivalent session switch that guarantees read-only, so for them the login's rights are the control and the
  connection test warns if the login is `sysadmin`, `db_owner` or has write grants (`IS_SRVROLEMEMBER`,
  `HAS_PERMS_BY_NAME`).

#### 4.4.1 What needs code and what is template-only

| Needs code (a reviewed change in a release) | Template-only (a data file, any time) |
|---|---|
| a new collector / protocol (e.g. Proxmox API auth, SMI-S, IPMI, WMI over DCOM, PSRP for cmdlets) | any product readable with existing kinds: new WMI classes, perf counters, event logs, services, processes, SQL statements, REST paths of a supported login style, LDAP objects, Redfish paths, exporter metrics, SNMP OIDs |
| a new query kind or a new `compute` operation | new instance sets, rollups, thresholds, views, dashboards |
| a new REST **login style** (e.g. a vendor's proprietary token exchange) | a new vendor REST profile that uses an existing login style (basic, session-token-from-login-endpoint, API token header) |
| a new entry in the SSH command list or the cmdlet allow-list (X / R2) | a template that uses existing SSH command ids |
| relations of a new kind (§ 3.5), special alert behaviour (§ 7) | relations of existing kinds declared by the template (`member_of`, `hosts_app`, `runs_on` from an attribute) |

#### 4.4.2 Generic "any Windows-hosted service" pattern (day one)

So that any Windows-hosted product can be watched before a dedicated template exists, the library ships one generic
template, `windows_app_generic`, that is configured only through its `params`:

| Param | What it creates |
|---|---|
| `services` (names or RE2 regex) | an instance set over `Win32_Service` with a sensor per matching service (state, start mode) and a rollup "stopped" |
| `processes` (names) | per process: running count, working set, handle count (`Win32_Process`, no command line) |
| `counters` (list of `{object, counter, instance filter, unit, warning, down}`) | one sensor per counter, raw or formatted (`perf_counter`) |
| `event_logs` (log names, levels, event ids, sources) | an "event errors" rollup with the last messages in the status text |
| `tcp_ports`, `urls` | `probe` / `http_get` checks on the same host |

The user binds it, picks the services from a list read live from the server (the bind dialog runs the `services`
query once and shows the names), and gets sensors, a view and a small dashboard. A dedicated template later can
replace it (`replaces` already exists for sensor types; § 4.8 offers to move history-carrying sensors over when the
channel keys match, else keeps the old ones paused).

### 4.5 From query results to sensors, instances and views

- **Scalar query → sensors.** `sensors:` entries map fields or `compute` results to channels with thresholds. A
  sensor is an ordinary sensor of one of the per-source types (§ 3.1) with config
  `{binding_id, query, instance: null}`; history, thresholds, alert rules, grouping, maintenance and reports apply
  (D6).
- **Row-set query → instance set** (§ 3.4 semantics: auto-add rules, caps, missing policy, flood protection).
  - Every row is an `infra_instances` row: stable `key`, `label`, `attributes` (≤ 16 declared fields, each ≤ 256
    characters, row ≤ 4 KiB).
  - **Attributes refresh at every collection of the query** (only changed rows are written, one batched UPDATE);
    revision 1 refreshed them only at the hourly sync. The sync (adding/removing instances and their sensors) keeps
    its own interval.
  - A set may create a sensor per instance (`sensor:`), or be **attributes-only** (inventory rows without per-row
    sensors, e.g. database copies when the user only wants the table); rollup sensors over the set still alert.
  - `track: event` on an attribute writes an `infra_attr_change` event when it changes (e.g. "database DB03 now
    mounted on EX2, was EX1"), debounced and collapsed like flapping (1.7.0). Event rules can notify on it.
- **Rollups** (`rollups:`): sensors computed over a set (`count_where`, `max`, `sum`) — e.g. "database copies not
  healthy", "datastores above 85 %", "automatic services stopped".
- **Views** (`views:`): a table over one set, optionally with one lookup into another set of the same binding by a
  key field (e.g. copies → databases). Columns: `label`, `key`, `attr.<field>`, `channel.<key>` (latest value and
  status), `status`, `since`, `device` (for multi-device views), `address` (flagged so it can be hidden on kiosks).
  A view is evaluated over one binding, over a service device and its members, or **aggregated across every binding
  of the template inside a group** (e.g. "stopped automatic services on all Windows servers in group X"), paged,
  capped at 5 000 rows server-side.
- **Alert rules** can already scope by sensor type, group, device and sensor (1.8.0 `[scope]`,
  `alert_rule_*` tables, migration `0025_rule_scope` on `rel-1.8.0`). Proposed addition (network-line contract change,
  coordinated in § 10.4): scope "sensors created by template X" via the existing `sensors.origin = template:<id>`.

**How the cluster, DAG and AG facts relate (collected once).** A Windows failover cluster underlies both an Exchange
DAG and SQL Server failover-cluster instances / Always On availability groups.

| Fact | Collected by | Shown in |
|---|---|---|
| cluster nodes and their state, quorum and witness, cluster networks, resource groups (roles) and owner node, CSV, cluster events | `windows_failover_cluster`, bound to the **cluster** service device (`root\MSCluster`, § 4.7) | cluster view; referenced by the DAG and AG views through `member_of` |
| DAG membership, databases, copies, mounted-on, queues | `exchange_org` (service device for the organisation) and `exchange_server` (per server) | Exchange views; "cluster" column links to the cluster binding when the DAG has one |
| AG replicas, synchronisation state, database replica state, listener; FCI owner node | `mssql_instance` (DMVs `sys.dm_hadr_*`) | SQL views; the FCI owner node is *not* re-read from the SQL side: it is the cluster binding's resource-group owner, joined by name |

Rule: a fact has one owning template; others reference it by relation (§ 3.5) and lookup, never re-collect it. The
bind dialog of `exchange_org` / `mssql_instance` offers to bind `windows_failover_cluster` when it finds a cluster
and none is bound (a choice, not automatic).

### 4.6 Management cmdlets (decided 2026-12-02)

**The problem.** Some of the "full report of the environment" exists only behind a product's management cmdlets.
The clearest case is Exchange database-copy health: `Get-MailboxDatabaseCopyStatus` returns status and health of
mailbox database copies; without parameters it returns all copies in the organisation; it exists only for
on-premises Exchange (2010, 2013, 2016, 2019 and Subscription Edition) and needs Exchange RBAC permissions
(**verified**: Microsoft Learn cmdlet reference, page metadata "applicable: Exchange Server 2010 … Exchange Server
SE", read 2026-12-02). SharePoint has the same issue for timer jobs and search topology (§ 4.7.7). Active Directory
replication and Hyper-V, named as similar cases, have WMI providers already used in revision 1
(`MSAD_ReplNeighbor`, `root\virtualization\v2`), so they do not need cmdlets (availability per Windows version
**unverified**, lab check per slice).

On the premise "Exchange removed almost all WMI in 2013": what could be checked is that **Exchange 2007 already did
not ship the Exchange 2003 WMI providers** and Microsoft pointed to the Exchange Management Shell for management and
monitoring (Microsoft Learn, Exchange 2007 developer documentation, read 2026-12-02). No statement about 2013 was
found. The conclusion is the same: there is no supported Exchange WMI provider for DAG / copy state; Windows WMI
(services, perf counters, cluster) still works on Exchange servers.

**What a cmdlet-free path gives for Exchange (option A).**

| Data | Source without cmdlets | Status |
|---|---|---|
| DAG list and member servers | LDAP, configuration naming context: objects of class `msExchMDBAvailabilityGroup`; "the directory object stores DAG information such as server membership" | class and membership storage **verified** (Microsoft Learn, *Manage database availability groups*); attribute names **unverified**; Microsoft also states some DAG properties live only in the cluster database |
| mailbox databases, their configured copies and activation preference | LDAP, configuration NC: database objects and their copy child objects (class believed `msExchMDBCopy`) | **unverified** |
| where each database is mounted now | perf counters on each Mailbox server (believed `MSExchange Active Manager(<db>)\Database Mounted`, or presence of a `MSExchangeIS Store(<db>)` instance) | **unverified** |
| copy queue and replay queue per passive copy | perf counters `MSExchange Replication(<db>)\CopyQueueLength`, `ReplayQueueLength` on the passive copy's server | counters **verified for Exchange 2007** (Microsoft Learn, *Monitoring Continuous Replication*); presence on 2016/2019/SE **unverified** |
| copy *status* (Healthy, Failed, FailedAndSuspended, Seeding, …), content-index state, last inspected log | as far as known only `Get-MailboxDatabaseCopyStatus` | "only source" **unverified** |
| services, transport queues, event log errors, certificates, OWA/EWS/SMTP/autodiscover reachability | WMI classes, perf counters, probes (§ 2.7) | per-version class names **unverified** |
| the DAG's cluster (nodes, quorum, witness) | `root\MSCluster` through `windows_failover_cluster` | **unverified** for DAGs without an administrative access point |

So A plausibly yields membership, databases, configured copies, mounted location and queues: an approximation that
can show "DB03 has a copy queue of 400 on EX2", but not "copy on EX2 is FailedAndSuspended". It must be lab-verified
on Exchange SE before the Exchange slice is declared done.

**Options that were considered** (background to the decision below).

| Option | What | Read-only guarantee | Risk | Effort |
|---|---|---|---|---|
| **A. No cmdlets** | LDAP (configuration NC) + perf counters + services + event log + probes | R1 by protocol | partial data (above) | in the Exchange slice |
| **B. Shipped read-only cmdlet allow-list against the product's own restricted endpoint** | for Exchange: its remote PowerShell virtual directory (`/PowerShell`, configuration `Microsoft.Exchange`, Kerberos), reached with `pypsrp` (MIT) as a PSRP client; only cmdlets from a code-shipped list, each with typed parameters, sent as a pipeline (no script text) | two layers: Exchange RBAC on the server (a **custom management role** with only the listed `Get-*` entries) and our allow-list on the client | the endpoint is an attack surface of Exchange itself; reaching it needs it open to NetworkMonitor; Microsoft's direction for remote PowerShell on Exchange SE is **unverified**; whether `pypsrp`'s pipeline API works against the Exchange endpoint and its language mode is **unverified** | M (new collector + kind + lab work) |
| **C. Windows JEA endpoint** configured by the customer from a shipped role-capability file | generic constrained PowerShell endpoint on any server | JEA `VisibleCmdlets` | JEA usually runs as a virtual account that is a local administrator: any flaw or side-effecting cmdlet runs as admin; also a target-side configuration the customer must maintain | M–L |
| **D. Free-form user scripts** | user writes PowerShell / shell run on servers | none: this **is** remote command execution | whoever can edit a template (or takes over a NetworkMonitor admin account) runs code on every server the account can log on to; breaks "never changes configuration" in practice | S to build, unbounded to secure |
| E. Exporter route | a community exporter on the Exchange server exposes the data | depends on the exporter | software on the server; DAG copy coverage of existing exporters **unverified** | — |

**Decision (owner, 2026-12-02): A always, plus B for Exchange only**, bounded hard:
- own toggle `infra_mgmt_cmdlets`, **OFF** by default, plus a per-service-device opt-in;
- the allow-list is code (reviewed like code, never extended by a template): for Exchange
  `Get-MailboxDatabaseCopyStatus` (`-Server` / `-Identity`), `Get-MailboxDatabase -Status`,
  `Get-DatabaseAvailabilityGroup -Status`, `Get-ExchangeServer`, `Get-ServerComponentState`, `Get-Queue`,
  `Get-ExchangeCertificate` (certificate metadata only). No `Test-*` cmdlets (some create test objects), no
  `Set-`/`New-`/`Remove-`/`Enable-`/`Disable-`/`Mount-`/`Move-`/`Resume-`/`Suspend-`/`Update-`;
- parameter values are only identifiers that came from our own LDAP reads and match a strict name syntax;
- the account is a dedicated user in a custom role group whose custom role is derived from **View-Only
  Configuration** and reduced to exactly those entries; **not** the built-in *View-Only Organization Management*,
  which also contains *View-Only Recipients* and so reads every mailbox's properties (role-group composition
  **verified**: Microsoft Learn, *View-only Organization Management*, Exchange 2013 documentation; whether each listed
  cmdlet can be put in a role derived from View-Only Configuration is **unverified**). The slice ships the
  customer-run script that creates the role and the setup guide; NetworkMonitor never runs it;
- connection test: lists the cmdlets the account can run and **warns** if it can run anything beyond the list
  (readable with `Get-ManagementRoleEntry` for the account's roles — **unverified** that a restricted account may
  read its own role entries);
- firewall guidance: the endpoint reachable from NetworkMonitor only; Kerberos only.

**C and D are not offered (decided).** D was presented honestly: it would make the product a remote-execution tool. Note also
what is *already* true without D: an account in *Remote Management Users* can open a non-admin remote PowerShell
session as itself; NetworkMonitor not doing so is a self-restriction, not a server-side control. That is why the
Windows account must stay non-admin (§ 8.1) and why D would remove the last client-side limit.

### 4.7 Shipped library: the first set (small, testable) and how it grows

The first shipped set is matched to the equipment the owner can test (§ 11): VMware, NetApp, Windows server, Failover
Cluster, SQL Server, Exchange, SharePoint, plus the generic Windows pattern. Everything else in § 2 stays in the
design and is added later as templates (and, where needed, collectors).

| Slice | Template id | Bound to | Reads (kinds) | Sensors / sets / views (headline) | Ships dashboard |
|---|---|---|---|---|---|
| VMware | `vmware_vcenter` | service device (vCenter) | `vsphere` | vCenter health, triggered alarms rollup; sets: clusters (HA/DRS, failover capacity), hosts (connection, power, maintenance, overall status, hardware health), datastores (capacity 85/95 %, `days_to_full`), VMs (attributes-only by default; rollups: powered off, heartbeat lost, tools not running, snapshots > 3/14 days); views: clusters, hosts, datastores, VMs, snapshots, alarms | "VMware overview" |
| | `vmware_esxi_host` | hypervisor device (standalone ESXi or promoted host) | `vsphere` | state, CPU 80/95 %, memory 85/95 %, hardware sensors, VMs on host | — |
| NetApp | `netapp_ontap` | service device (cluster management address; a `storage` device is accepted too) | `rest_get` (ONTAP REST, `/api/...`) | nodes and HA (takeover possible), aggregates / local tiers (80/90 %, forecast), volumes (85/95 %, forecast, state), LUNs, disks (broken, spares), SVMs, network ports/LIFs (home/up), SnapMirror relationships (healthy, lag), EMS events (errors) | "NetApp cluster" |
| Windows | `windows_server` | server | `wmi_class`, `perf_counter`, `event_log`, `wmi_method_read` | CPU, memory, volumes (+ forecast), services set + "automatic stopped" rollup, uptime, pending reboot, event-log errors, NICs | "Windows server" |
| | `windows_app_generic` | server | as § 4.4.2 | user-chosen services, processes, counters, logs | "Service on Windows" |
| Failover Cluster | `windows_failover_cluster` | service device (cluster name) | `wmi_class` on `root\MSCluster` (`MSCluster_Cluster`, `MSCluster_Node`, `MSCluster_ResourceGroup`, `MSCluster_Resource`, `MSCluster_Network`, `MSCluster_NetworkInterface`, CSV classes), `event_log` (`Microsoft-Windows-FailoverClustering/Operational`, System source FailoverClustering) | nodes (up / down / paused / joining), quorum type and witness resource state, roles (resource groups) with owner node and state, resources failed, networks and interfaces, CSV free space and redirected state, recent cluster errors; `member_of` relations node → cluster | "Failover cluster" |
| SQL Server | `mssql_instance` | server (one binding per instance; `params.instance`) | `sql_query` (DMVs and catalog views), `service_state`, `perf_counter` | databases set (state, recovery model, log used %, size + forecast, last full/log backup age), AG replicas and databases (`sys.dm_hadr_*`: role, synchronisation health, send/redo queue), blocked sessions, long transactions, Agent job failures (`msdb`), memory/buffer, connections; services `MSSQLSERVER`/`SQLAgent` | "SQL Server instance" |
| Exchange | `exchange_server` | server | `wmi_class`, `perf_counter`, `event_log`, `probe` | Exchange services set, transport queue lengths, replication counters (where present), certificates on 443/25/587, OWA/EWS/autodiscover/SMTP probes | — |
| | `exchange_org` | service device (organisation; hosts = Mailbox servers) | `ldap_read` (configuration NC), lookups into `exchange_server` bindings; with option B also `mgmt_cmdlet` | DAGs and members, databases, copies (configured; mounted on; queues; status with option B), rollups "databases not mounted", "copies over queue threshold", "copies unhealthy" (option B) | "Exchange organisation" |
| SharePoint | `sharepoint_server` | server | `wmi_class`, `perf_counter`, `event_log`, `service_state`, IIS (`root\WebAdministration` or perf counters), `http_get` | SharePoint services (`SPTimerV4`, `SPAdminV4`, `SPTraceV4`, search services), IIS application pools and sites state, SharePoint perf counters, event-log errors, web application URL checks | — |
| | `sharepoint_farm` | service device (farm) | `sql_query` (**not** the configuration database — see § 4.7.7), `http_get`, lookups into `sharepoint_server` and `mssql_instance` | web applications / sites availability (HTTP), content database sizes and state via the SQL binding, farm servers (from bindings and relations); option B would add roles, service applications, timer jobs, search topology | "SharePoint farm" |

Later templates (design kept from revision 1, thresholds as there): `linux_server` (SSH / SNMP / exporter variants),
`redfish_*` hardware (HPE, Dell, Lenovo, Supermicro, generic) and the existing SNMP `hpe_ilo` / `dell_idrac` converted
to instance sets, `hyperv_host`, `ad_domain_controller`, `dns_server_windows`, `dhcp_server_windows`, `postgresql`,
`mysql`, `web_site`, other storage vendors (`storage_<vendor>` REST profiles), `ipmi_generic` (legacy, OFF).

#### 4.7.1 VMware (vCenter / ESXi)

REST is not enough (no performance counters, snapshot age or hardware health in vSphere Automation REST, § 2.4,
**unverified** recollection); the template uses the SOAP API through pyVmomi. Inventory with `WaitForUpdatesEx`
(the documented incremental-synchronisation method, **verified**: VMware vSphere Web Services programming guide,
read 2026-12-02; only one caller may wait on one PropertyCollector at a time per govmomi documentation, so the
collector keeps one waiter per vCenter). Read-only role at vCenter root or on the chosen folders/clusters; the exact
privilege list of the built-in Read-only role is **unverified** (the vSphere reference lists `System.Read` for
`RetrievePropertiesEx`). **Versions (rule b, as of 2026-12-02; [2.1] re-checked):** the Broadcom product
lifecycle page (`support.broadcom.com/web/ecx/productlifecycle`) refused the request (HTTP 403), so the vendor page
could **not** be read. The secondary source endoflife.date (entries citing Broadcom release notes, read 2026-12-02)
gives: vSphere/ESXi **9.1** released 2026-05-12, end of general support 2028-08-12; **9.0** 2025-06-17 → 2027-09-17;
**8.0** 2022-10-11 → 2027-10-11; **7.0** end of general support **2025-10-02** (technical guidance until 2027-04-02);
6.7 ended 2022-10-15. Until checked at the vendor (task F0-14, architecture § IT.4.3) the template treats 8.0, 9.0
and 9.1 as vendor-supported; **7.0 as vendor-supported until 2027-04-02** (S1 decision 6, below), then best effort;
6.7 best effort. 8-only and 9-only properties are always behind a variant. Status **unverified at the vendor**.

**Support until the end of technical guidance — decision (owner, 2026-12-03, S1 decision 6):** vCenter / ESXi 7.0
is **vendor-supported until the end of VMware's technical guidance, 2027-04-02**; the owner counts technical guidance
/ extended vendor support as vendor support for rule (b). The template records the end-of-support date per version
range in its metadata, so after 2027-04-02 7.0 becomes best effort automatically, with no code change; 6.7 and older
stay best effort. The dates stay **unverified at the vendor** until F0-14. Mechanism: data-model § [infra-S1] Support
phases (architecture § IT.6.8).

**vCenter's own alarms — decision (owner, 2026-12-03, S1 decision 5):** triggered vCenter alarms feed one rollup
sensor on the vCenter service device that **alerts**, except alarms that duplicate our own sensors (datastore usage,
host connection / power, hardware health, host and VM CPU / memory), which are **excluded by default** through an
editable exclude list on the binding; every triggered alarm (excluded or not) is always shown in the "alarms" view
and on the dashboard. One problem → one alert. The built-in alarm identifiers used for the default exclude list are
**unverified** (taken from vcsim and VMware documentation; checked at the owner's 7.0.3 test stop).

#### 4.7.2 NetApp ONTAP

ONTAP REST (`/api/...`; REST exists from ONTAP 9.6 per NetApp's per-version REST reference sites, which start at
9.6 — **verified** by the documentation URLs `ontap-restapi-96`…; the older ZAPI/ONTAPI is not used). **Versions
(rule b):** every ONTAP 9 release in NetApp's full or limited support as of the template date. **[2.1]** NetApp's
version-support page (`mysupport.netapp.com/site/info/version-support`) is a script-rendered application and could
not be read; the secondary source endoflife.date (read 2026-12-02) lists end dates 9.12.1 → 2026-02-28,
9.13.1 → 2026-06-30, 9.14.1 → 2027-01-31, 9.15.1 → 2027-07-31, 9.16.1 → 2028-02-26, 9.17.1 → 2028-09-30,
9.18.1 → 2029-01-31, 9.19.1 → 2029-07-31 — which support stage "end" means there (end of limited support, or of
self-service support) is not stated. **After S1 decision 6:** limited support counts as vendor support, self-service
(documentation only) is **not counted** (S1 decision 7, owner, 2026-12-03); if these dates are the end of
limited support nothing changes below, if they are the end of self-service support the limited-support ends (earlier)
apply and more releases are best effort — F0-14 settles it. So, provisionally, **9.14.1 onward** are treated as supported and older 9.x
REST releases as best effort; **unverified at the vendor** (task F0-14, architecture § IT.4.3). **[S2, 2026-12-03]
Superseded:** NetApp's own knowledge-base article "What are the ONTAP Software Version Support dates" (`kb.netapp.com`)
was readable and lists, per release, the end of full, limited and self-service support; the endoflife.date dates are
the end of **full** support. With limited support counted and self-service not (S1 decisions 6 / 7), **9.10.1 to
9.19.1 are vendor-supported** on 2026-12-03 (9.10.1 until 2027-01-31; 9.12.1 until 2028-02-28), 9.9.1 and older best
effort; the table and its source are in architecture § IT.7.7. Variants where endpoints or
fields were added (version probe `GET /api/cluster` → `version`); older REST-capable releases (9.6 onward) best
effort; pre-9.6 cannot be read by REST and is not covered. Predefined cluster roles include
`admin`, `backup`, `readonly`, and predefined roles cannot be modified (**verified**: NetApp ONTAP REST API docs,
*Manage security roles*, read 2026-12-02). Recommended: a dedicated user with the predefined `readonly` role, or a
custom REST role with read-only access to exactly the paths the template reads (NetApp documents such a custom
read-only reporting role; **verified** that the example exists, exact path list per ONTAP version **unverified**).
Authentication: HTTP Basic over HTTPS per request (believed supported by ONTAP REST — **unverified**), TLS
verification on. The REST profile engine of revision 1 (§ 2.5) is the `rest_get` kind with a `login: basic` style.

#### 4.7.3 Windows server

As revision 1 § 2.2 (WinRM, non-admin domain account through a GPO, WMI namespace read ACEs). The template's
classes are listed in § 2.2. **Versions (rule b, as of 2026-12-02; [2.1] verified):** Windows Server 2016, 2019,
2022, 2025 are vendor-supported. Microsoft Lifecycle pages (read 2026-12-02): 2016 extended support ends
**2027-01-12** (paid ESU years follow until 2030-01); 2019 extended support ends **2029-01-09**; 2022 mainstream ended
**2026-10-13**, extended ends **2031-10-14**; 2025 mainstream ends **2029-11-13**, extended **2034-11-14**. 2012 R2 and
older best effort. (The pages give end times in UTC, e.g. "1/13/2027 6:59:59 AM"; the dates here are the last day of
support in US time.) With support phases (S1 decision 6) 2016 leaves "supported" by itself after 2027-01-12
(mainstream / extended are both counted, as before); its paid ESU years are not counted unless the owner decides
otherwise (open, data-model § [infra-S1] Support phases).

#### 4.7.4 Windows Server Failover Clustering

Plain CIM reads of `root\MSCluster`: no management cmdlets are needed for nodes, quorum, groups, resources, networks
and CSV (class names from revision 1 and Microsoft's MSCluster provider; per-class availability **unverified** per
Windows version). **Rights for a non-admin account:** reading `root\MSCluster` needs, besides the WMI namespace read
ACE, cluster read access granted with `Grant-ClusterAccess -User <account> -ReadOnly` (run once by the customer's
admin; read-only is the cmdlet's default level — **verified**: Microsoft Learn cmdlet reference; that this grant is
what makes `root\MSCluster` queries succeed is reported by community answers and third-party monitoring guides, not by
official documentation — **unverified**, lab check in the slice). Not *Hyper-V Administrators*, not local admin.
Cluster events: the FailoverClustering operational log may need its own channel read ACL beyond *Event Log Readers*
(**unverified**).

#### 4.7.5 SQL Server

General support, never a specific version (rule b). TDS with `python-tds` (pytds, MIT). **Versions (as of
2026-12-02; [2.1] verified against the Microsoft Lifecycle pages, read 2026-12-02):** vendor-supported SQL Server
2017 (extended support until **2027-10-12**), 2019 (mainstream ended 2025-02-28, extended until **2030-01-08**), 2022
(mainstream until 2028-01-11, extended until **2033-01-11**), 2025 (released **2025-11-18**, mainstream until
2031-01-06, extended until **2036-01-06**); **2016** reached the end of extended support on **2026-07-14** (paid
Extended Security Updates run until 2029-07-17; ESU is not counted as vendor support for rule (b) — **re-flagged after
S1 decision 6**: technical guidance counts; paid ESU **not counted** — S1 decision 7, owner, 2026-12-03) and is
best-effort-marked but keeps its variants; 2012 / 2014 best effort. its major version number 17 is recollection (**unverified**). The version probe is
`SERVERPROPERTY('ProductVersion')`, `'Edition'`, `'EngineEdition'`, `'IsClustered'`, `'IsHadrEnabled'`,
`'InstanceName'`.

**Topologies.**
- *Default and named instances:* one binding per instance (`params.instance`); a named instance is reached by its
  TCP port (the user enters it, or the template reads it from the SQL Browser over UDP 1434 — a read, offered as an
  option, OFF when the user gives a port).
- *Failover cluster instance (FCI):* bound to the instance's virtual network name; owner node comes from the
  `windows_failover_cluster` binding (§ 4.5), not re-read.
- *Always On availability groups:* each replica's `mssql_instance` binding reads its local `sys.dm_hadr_*` state;
  an optional service device per AG (host = the listener) holds the AG-wide view (replicas, synchronisation health,
  databases × replicas), assembled from the member bindings, so nothing is read twice.

**Queries and the oldest version each works on** (all from recollection of Microsoft documentation, **unverified**;
the slice confirms each against a container image per major version in CI where images exist — 2017 and later run
on Linux containers; 2016 only on Windows, so 2016 is checked on a lab VM):

| Data | Query source | Oldest version | Variant for older versions |
|---|---|---|---|
| version, edition, clustered, HADR enabled | `SERVERPROPERTY(...)` | 2012 (HADR property) | — |
| database state, recovery model, `log_reuse_wait_desc` | `sys.databases` | 2005 | — |
| log size / used | `sys.dm_db_log_stats` | 2016 SP2 | `sys.dm_os_performance_counters` (2005) |
| file sizes, volume free space | `sys.master_files` + `sys.dm_os_volume_stats` | 2008 R2 SP1 | — |
| AG replicas, sync health, send/redo queue | `sys.availability_groups`, `sys.dm_hadr_availability_replica_states`, `sys.dm_hadr_database_replica_states` | 2012 | — (no AG before 2012) |
| last backup per database and type | `msdb.dbo.backupset` | all | — |
| Agent job failures | `msdb.dbo.sysjobs`, `msdb.dbo.sysjobhistory` | all (not on Express: no Agent) | skipped when `EngineEdition` = Express |
| blocked sessions, long transactions | `sys.dm_exec_requests`, `sys.dm_tran_active_transactions`, `sys.dm_exec_sessions` | 2005 | — |
| buffer cache, page life expectancy, batch requests | `sys.dm_os_performance_counters` | 2005 | — |
| service state and account | `sys.dm_server_services` | 2008 R2 SP1 | WinRM `Win32_Service` |
| host OS (Windows / Linux) | `sys.dm_os_host_info` | 2017 | assume Windows |

**Minimum-privilege monitoring login (never sysadmin):**
- server level: `VIEW SERVER STATE` (covers the server DMVs; on 2022 and later it remains valid and includes the
  newer split permissions `VIEW SERVER PERFORMANCE STATE` / `VIEW SERVER SECURITY STATE` — recollection,
  **unverified**), `VIEW ANY DEFINITION` (metadata of all databases), `CONNECT ANY DATABASE` (2014 and later; on
  2012 a user per database instead);
- `msdb`: a user with `SELECT` on `dbo.backupset`, `dbo.sysjobs`, `dbo.sysjobhistory` (all three are needed: the
  built-in `SQLAgentReaderRole` does not grant `SELECT` on the `sysjobs` / `sysjobhistory` base tables, owner
  finding 2026-12; the setup guide keeps the role as well, owner item 58);
- per-database DMVs (`sys.dm_db_*`) need `VIEW DATABASE STATE`, which `VIEW SERVER STATE` is believed to imply
  (**unverified**; if not, the connection test says which database denied which view);
- the connection test warns when the login is `sysadmin`, `db_owner` anywhere, or holds write permissions.

Authentication: SQL authentication over TLS is the tested path; Windows/Kerberos through pytds is **unverified**.
Version-specific connection behaviour of 2022 / 2025 (TDS 8 / strict encryption defaults) is **unverified**; the
connection test reports the negotiated TLS state and offers "verify certificate" (ON) with a pinned-fingerprint
fallback.

#### 4.7.6 Exchange

**Versions (rule b, as of 2026-12-02):** Exchange Server Subscription Edition is the only vendor-supported
on-premises version (in support since 2025-07-01, Modern Lifecycle; **[2.1] verified**); **2016 and 2019** ended
extended support on **2025-10-14** (**[2.1] verified**, Microsoft Lifecycle pages, read 2026-12-02) and are best-effort-
marked but keep full variants because they are still widely deployed; 2013 and older best effort without dedicated
variants. Version probe: the Exchange server object in the configuration NC
(attribute believed `serialNumber`, e.g. "Version 15.2 (Build …)") or the Setup registry key via `wmi_method_read`
(`HKLM\SOFTWARE\Microsoft\ExchangeServer\v15\Setup`) — both **unverified**. Only SE is available for a real test
(§ 11): **2016 and 2019 are not verified against real equipment** and their variants ship with `verified: false`.

| Data item | Source (option A unless marked) | 2016 | 2019 | SE | Verified? |
|---|---|---|---|---|---|
| Exchange services on each server | `Win32_Service` | yes | yes | yes | WMI class yes; service names **unverified** per version |
| transport queues | perf `MSExchangeTransport Queues` | expected | expected | expected | **unverified** |
| DAG and members | LDAP `msExchMDBAvailabilityGroup` | expected | expected | expected | class verified (Microsoft Learn, DAG management, pages for 2016/2019); attributes **unverified** |
| databases, configured copies, activation preference | LDAP database / copy objects | expected | expected | expected | **unverified** |
| mounted on (now) | perf counters (§ 4.6 A) | expected | expected | expected | **unverified** |
| copy / replay queue | perf `MSExchange Replication` | expected | expected | expected | 2007 counters verified; these versions **unverified** |
| copy status, content index | option B `Get-MailboxDatabaseCopyStatus` | yes | yes | yes | cmdlet applicability to 2016/2019/SE **verified** (Microsoft Learn reference metadata); remote endpoint behaviour on SE **unverified** |
| OWA / EWS / autodiscover / SMTP / certificates | `probe`, `http_get` | yes | yes | yes | standard protocols |
| event-log errors | `event_log` (Application, MSExchange* sources) | yes | yes | yes | source names **unverified** |

#### 4.7.7 SharePoint Server

| Data | Plain read path | Status |
|---|---|---|
| SharePoint and IIS services on each server | `Win32_Service` | standard WMI; service names **unverified** per version |
| IIS application pools and sites state | `root\WebAdministration` (needs the IIS "Management Scripts and Tools" feature on the server — a target-side prerequisite the customer may not want) or the `APP_POOL_WAS` / `W3SVC_W3WP` perf counters | **unverified** |
| web applications / site availability, response time, certificates | `http_get` + `probe` on the URLs the user lists (or reads from the bindings) | standard HTTP |
| content database sizes, state, last backup | through the `mssql_instance` binding of the farm's SQL instance (catalog views, `msdb`) | standard SQL |
| SharePoint perf counters (requests, queues, search gatherer) | `perf_counter` | object names **unverified** |
| event-log errors (SharePoint Foundation, Search) | `event_log` | standard |
| farm topology: servers and their roles (MinRole), service applications, service instances, timer-job history and failures, search topology / component health, Health Analyzer reports | SharePoint management cmdlets (`Get-SPServer`, `Get-SPServiceApplication`, `Get-SPTimerJob`, `Get-SPEnterpriseSearchStatus`) or Central Administration pages. **Reading the configuration database with SQL is unsupported by Microsoft** and is not used | cmdlet names: recollection, **unverified** |

So SharePoint is a second case for § 4.6, and a harder one: unlike Exchange there is no role-restricted remote
endpoint; SharePoint cmdlets run in a full PowerShell session on a farm server, with an account that needs
`SharePoint_Shell_Access` on the configuration database and usually local administrator rights (**unverified**,
recollection). **Versions (rule b, as of 2026-12-02):** SharePoint Server Subscription Edition vendor-supported;
2016 and 2019 out of support since **2026-07-14** (**[2.1] verified**, Microsoft Lifecycle pages: SharePoint Server
2016 and 2019 extended end 2026-07-14, Subscription Edition in support since 2021-11-02), best-effort-marked with
variants; only SE is
available for a real test, so 2016 / 2019 variants ship `verified: false`. **Decision (owner, 2026-12-02): no
cmdlets for SharePoint**; the farm
template uses the plain paths above, and the Health Analyzer list could be read over HTTP from Central
Administration with a read-only account (feasibility **unverified**, a later template revision). SharePoint
Subscription Edition specifics are **unverified**.

#### 4.7.8 How the library grows

- **Folders.** `templates/library/<vendor>/` (shipped, reviewed, tested in CI against simulators or recorded
  responses) and a separate **community folder** in the repository, `templates/community/<vendor>/`, for templates
  contributed by users and not tested by the team. Community templates are **not** loaded by default: the Templates
  page lists them under "Community (not verified)" and an admin imports one explicitly (copied into the user
  directory, § 4.10).
- **Markers.** `verified: false` (default) until tested on real equipment, with `verified_note` naming product and
  version; `maturity: shipped | community` derived from the folder; the UI shows both on the template, on each
  binding and on the dashboards copied from it.
- **Versions.** `version` (integer) is bumped on every change; bindings record the version they use (§ 4.8).
  Each release's notes list template additions and version changes.
- **Promotion.** A community template becomes shipped after review (safety classes, deny-lists, caps), a recorded
  fixture test, and ideally one real-equipment report.

### 4.8 Bindings, parameters, upgrades and removal

Table `template_bindings`: `id`, `device_id`, `template_id`, `template_version`, `template_source`
(`builtin` | `user`), `params` jsonb (validated against the template's `params`), `detected_version`,
`detected_facts` jsonb (edition, platform), `detected_at` (§ 4.3.1), `resolved` jsonb (the template's
queries / sets / sensors / views **as bound**, ≤ 256 KiB), `state` (`active` | `paused`), `created_at`, `updated_at`.
Unique `(device_id, template_id, params->>'instance')` (one binding per instance, e.g. SQL named instances).
Sensors of a binding have `origin = template:<id>` (existing column) and `config.binding_id`.

- **The collector reads `resolved`, not the registry.** A template file that changes or disappears never changes
  monitoring silently.
- **Upgrade** (registry has a newer version): the binding shows "update available"; *Preview* lists queries changed,
  sensors and sets to add, sensors that would no longer be fed (kept and paused, never deleted), channel thresholds
  changed (thresholds the user edited are kept unless he ticks "take the new defaults"). The user applies or skips.
  **Decision (owner, 2026-12-02):** manual with preview is the default. Setting `templates_auto_upgrade` (OFF by
  default) auto-applies only upgrades whose preview **only adds** things (new queries, sets, sensors, views,
  dashboards); an upgrade that changes or removes anything always waits for manual approval. A user-edited copy or
  override is **never overwritten**. The same rule applies to device (switch) templates: their apply records the
  template version, and a newer shipped version is offered with the same preview (network-line coordination,
  § 10.3).
- **User override of a shipped template** (same id in the user directory, as today): the override records
  `based_on_version`; when the shipped version moves past it, the Templates page says so and offers a diff.
- **Unbind** offers the choices: keep the sensors (as manual sensors with their history), pause them, or delete them.

### 4.9 Validation and limits

At load (file errors reject the whole file, as in 2b-2; the server always starts):
- schema keys and types; ids `^[a-z][a-z0-9_]{1,31}$`; references resolve (sets → queries, sensors → queries,
  views → sets, dashboards → views / sensors / params);
- per-kind field schemas (§ 4.4), identifier syntax for classes / properties / attributes, deny-lists, RE2 regexes
  ≤ 200 characters, safety-class rules for the file's source (§ 4.10);
- counts: queries ≤ 40, sets ≤ 20, sensors ≤ 100, rollups ≤ 40, views ≤ 20, dashboards ≤ 5, widgets per dashboard
  ≤ 60, params ≤ 30; file ≤ 256 KiB; nesting ≤ 32 (as 1.5.1);
- no secrets: a template has no credential fields; `http_get` headers cannot carry `Authorization`, `Cookie` or
  `*-Key` / `*-Token` names.

At bind (dry run, nothing created until confirmed): feature ON and credentials resolved; each query is run once;
the preview shows per query ok / access denied (with the right or ACE to grant, from the template's `requires`
notes) / not present, and the sensors, instances and views that would be created, with the caps applied.

At run time: per-query timeout, response cap 4 MiB, row cap 5 000, sensor caps per set (§ 3.4), one session per
target per source, authentication back-off (§ 8.6).

### 4.10 Who may author, import and share service templates (decided 2026-12-02)

Today (verified in code): device templates are files under `${NETMON_DATA_DIR}/templates/` written by the operator,
or saved through `POST /api/device-templates/user` (admin, cookie session only; `api/assistant_features.py:366`),
reloaded with `POST /api/device-templates/reload` (admin). A user file with the id of a built-in template replaces it.
There is no template editor in the UI (roadmap "Later / ideas").

**Decision (owner, 2026-12-02):** system administrators author templates from scratch, import and export them,
within these limits:
- user templates may define only **R1** (read-only by protocol) queries;
- user-written SQL only when the separate switch `infra_user_sql_allowed` is ON (OFF by default);
- no user-defined commands or cmdlets (`ssh_command` / `mgmt_cmdlet` only by reference to shipped ids);
- the deny-lists for secret-bearing WMI properties and LDAP attributes apply to every template;
- queries go only to the bound device's own host;
- a **safety summary** is shown and confirmed before an imported template is saved (kinds and classes used, what it
  reads, the host = the bound device only); every save is audited;
- community templates are loaded only on explicit import.

The options that were considered:

| Option | Who | What they can do | Validation and security limits | Pros | Cons |
|---|---|---|---|---|---|
| **1. Shipped only** | nobody | bind shipped templates and set their params | — | smallest attack surface | every new service waits for a release: contradicts "lots more services" and the switch-template precedent |
| **2. Clone and edit** | system administrators | copy a shipped template to a new id (or override it), change thresholds, sets, views, dashboards, and add or remove **R1** queries | all § 4.9 checks; R2/X queries can only be kept as shipped (by reference), not changed | covers most real needs; mirrors device templates | a product the library does not know at all still needs a starting point (the generic pattern § 4.4.2 is that) |
| **3. Author and import / export** (chosen) | system administrators | write templates from scratch, import files (also from the community folder), export their own; R1 kinds freely; `sql_query` only with `infra_user_sql_allowed` ON; `ssh_command` / `mgmt_cmdlet` by reference to shipped ids only | all § 4.9 checks; import shows a **safety summary** before saving (kinds and classes used, hosts it will contact = only the bound device, namespaces / tables / paths read); audit of every save; files ≤ 256 KiB, ≤ 200 files | a new service costs a file, shareable between organisations; same trust model as device templates (admin input) | an admin can still write a template that reads more than needed (but only reads, only from bound devices, never deny-listed fields) |

Scoped administrators (when scoped
permissions exist) may *bind* templates in their scope (`templates.apply`) but not author them (`templates.library` is
system-wide, scoped-permissions D3). A UI editor is not needed for the first slices (file + import + validation
errors with paths, as today); a form-based editor can follow the roadmap's "Template editor in the UI" item.


### 4.11 Custom script sensor (requested by an infrastructure engineer; decided 2026-12-02)

The request (translated): "As an action I can plant a simple script and act on the result that comes back — whether
the script sends a ping, checks ports, or runs another command such as `get-cluster` or `get-service`." This is the
PRTG EXE/Script sensor or Nagios-plugin model. It is different from everything above: a script is **code**, not a
declared read, so none of the safety classes of § 4.4 can be checked on it.

**What already makes most scripts unnecessary** (the script sensor is for the long tail only):

| The engineer's example | Native answer |
|---|---|
| send a ping | `ping` sensor (exists) |
| check ports | `tcp_port` sensor (exists), `probe` kind (§ 4.4) |
| `Get-Service` | `windows_server` services set, `windows_app_generic` (§ 4.4.2), WinRM `Win32_Service` |
| `Get-Cluster` | `windows_failover_cluster` template (§ 4.7.4), `root\MSCluster` |
| performance counters, event logs, processes | `perf_counter`, `event_log`, `process` kinds in a template |
| an HTTP endpoint that returns a value | `http` sensor (exists), `http_get` kind |

**(1) Where the script runs.**

| Variant | What | Consequence |
|---|---|---|
| **L — locally, on the NetworkMonitor server** | the script runs next to NetworkMonitor and reaches out itself (ping, ports, its own API calls) | the product container is hardened Linux (`cap_drop: ALL`, read-only root, UID 10001): no Windows cmdlets. PowerShell 7 for Linux could be added, but `Get-Cluster` (FailoverClusters module) is Windows-only (recollection, **unverified**), so a Windows cmdlet means either remote execution (R below) or the native template. Raw ICMP from a script needs a capability the container does not grant (the native ping sensor already works within the current setup) |
| **R — remotely, on the target** over SSH or WinRM (`Invoke-Command`) | NetworkMonitor sends script text and runs it with stored credentials | this **is** remote command execution: whatever the script does, it does on the server with that account's rights; the credential needs logon + execution rights on every target, not just read rights |

**(2) The trust boundary.** Whoever can author a script gets code execution: in variant L on the server that holds
every credential NetworkMonitor stores (and `secret.key`, the database password), in variant R on the targets.

| Who places the script | Boundary | Assessment |
|---|---|---|
| **an operating-system administrator places files in a directory** that the NetworkMonitor process cannot write (container: a read-only bind mount, e.g. `/etc/netmon/scripts`; native Linux: root-owned directory; native Windows: `Program Files` subfolder writable only by Administrators). The web UI only **selects** a file and sets its parameters (PRTG's boundary) | code execution requires OS-level access to the NetworkMonitor host, which already means full control | acceptable: no new privilege is created by the web application |
| an admin pastes a script in the web UI | a stolen admin session, a CSRF / XSS bug, or a malicious insider with a web account becomes code execution on the monitoring server and, through its stored credentials, on the network | **not acceptable**; not approved |

**(3) Contract, limits and sandbox (variant L with OS-admin files).**
- **Result contract**, both accepted, detected per run:
  - *Nagios plugin*: exit code 0 = up, 1 = warning, 2 = down, 3 = unknown; first line of stdout = message;
    performance data after `|` in the plugin format (`'label'=value[unit];warn;crit;min;max`) → channels.
  - *JSON* on stdout: `{"status": "up|warning|down|unknown", "message": "…", "channels": [{"key": "…", "value": 1.5,
    "unit": "ms"}]}`. Channel thresholds are then set in NetworkMonitor like any sensor; script-reported
    `warn`/`crit` are used as defaults only.
  - Anything else → `unknown` "unparseable output" (first 200 characters shown).
- **Execution:** no shell (`execve` with an argument list); arguments from typed sensor params and placeholders
  (`{host}`, `{device_name}`); environment cleared except `PATH`, `LANG`, `TZ` and the declared secret variables;
  working directory a fresh temporary directory, removed after the run.
- **Secrets:** a script may declare that it needs credentials from a connection profile chosen on the sensor; they
  are passed through environment variables or stdin, **never on the command line** (visible in process lists), never
  logged, and every occurrence of the secret value is masked in captured output before it is stored or shown.
- **Limits:** timeout default 30 s (max 120 s), stdout cap 64 KiB, stderr 8 KiB (kept only in the debug log,
  masked), global concurrency 4 (setting, max 16), at most one run per sensor at a time, minimum interval 60 s,
  CPU-time and memory limits (`setrlimit`), process group killed on timeout.
- **Sandbox:** the script must **not** run as the NetworkMonitor user, because that user can read the data directory
  (`secret.key`, sealed credentials) and the database URL. Design: a separate **script runner** with its own identity
  and no access to the app's data volume or database — in Docker a sidecar container (own unprivileged UID, read-only
  scripts mount, no data volume, network as the customer allows) reached over a local socket; on native Linux a
  systemd service with `DynamicUser=` and `ProtectSystem=strict`; on native Windows a separate service running as a
  low-privilege virtual account. Without such a runner the feature is not offered on that platform.
- **Script integrity:** each file's SHA-256 is recorded when an admin approves it in the UI; a changed file stops
  running ("script changed — approve again") until re-approved (protection ON).

**(4) What the product can and cannot promise.** The standing rule "the system never changes configuration on
monitored targets" can be **guaranteed** for every native sensor and every template query (§ 4.4), because
NetworkMonitor itself only sends read operations. It **cannot be guaranteed for a script**: NetworkMonitor runs it
but cannot know what it does. With a script sensor the honest promise becomes: "NetworkMonitor never sends a write
by itself; custom scripts are code that your OS administrator installed, run under his responsibility, and every
script sensor is marked as such." In variant R the rule would be broken by design (the product itself would execute
arbitrary code on the target).

**(5) Controls.** Own toggle `custom_scripts`, **OFF** by default; enabling it is audited with who and when; creating,
editing or deleting a script sensor and approving a script file are **system-administrator** actions, each audited
(file name, hash, parameters, never secret values); script sensors carry a visible "custom script" badge everywhere
they appear (sensor page, dashboards, reports); scoped administrators (later) cannot create them.

**Decision (owner, 2026-12-02).**
- **Approved, conservative form:** variant L — scripts are files an OS administrator places in a directory the
  application cannot write; they run locally on the monitoring server under a separate runner identity; feature
  `custom_scripts` OFF by default; system administrators only; every script approval, sensor change and the toggle
  itself audited; Nagios-plugin-compatible result contract (JSON also accepted). It does not run Windows cmdlets.
- **Not approved:** pasting scripts in the web UI.
- **Not approved for now:** running scripts on targets (variant R); to be revisited later with real examples. The
  engineer's Windows examples are covered by the native templates (services, failover cluster).

---

## 5. Dashboard builder

The builder is a product-wide feature (network and infrastructure alike), behind its own toggle `dashboards`, OFF by
default. With the toggle OFF the product behaves exactly as today.

### 5.1 What exists today (verified in code, `main`)

- One fixed dashboard: `frontend/src/pages/Dashboard.tsx` (598 lines) fed by `GET /api/dashboard`
  (`backend/netmon/api/dashboard.py:16`): status counts, recent status changes, problem and acknowledged sensors,
  unreachable devices, maintenance (api.md § Dashboard, § [2b-1] Dashboard). After a WebSocket reconnect the client
  refetches it (api.md § WebSocket).
- NOC kiosk screens (`kiosk_screens`, data-model § [3] NOC kiosk screens; architecture § 13.7): admin-managed, token
  in the URL fragment, IP allow-list, optional scope group, a **fixed** ordered subset of widgets `summary`,
  `down_devices`, `problems`, `recent_alerts`, `map`, `group_tiles`, served by one curated endpoint
  `GET /api/kiosk/view`.
- Account preferences: `users.preferences` jsonb with a server-side whitelist (`netmon.services.preferences`), ≤ 32
  KiB (data-model § [prefs]).
- No dashboard builder, no dashboard table, no teams.

### 5.2 Concepts

- **Dashboard**: a name, an owner (§ 5.3), optional variables, and an ordered list of widgets on a 12-column grid.
- **Widget**: a type (§ 5.4), a position (`x`, `y`, `w`, `h` in grid units), a title (he/en or free text), a
  **binding** (§ 5.5) and type-specific options.
- **Variable** (optional, ≤ 3 per dashboard): a picker at the top of the dashboard — `device`, `group`, or
  `binding` (a template binding / service device, e.g. "which Exchange organisation"). Widgets bind to `{var: key}`
  instead of a fixed id, so one dashboard serves many servers. Each viewer's chosen values are an account preference.
  **Recommended**: yes, limited to these three types; no free-text variables, no query language.
- **Built-in dashboard "Overview"**: today's dashboard expressed as widgets (§ 5.8).

### 5.3 Ownership, teams and sharing

Owner decision D7: a dashboard is **personal** (stored with the user's account) or **belongs to a team** and is
shared by its members.

**Teams do not exist today.** The scoped-permissions design (`docs/scoped-permissions.md` § 2.2, § 9.1; design only,
not scheduled) defines them: tables `teams` (name, description, `source` `local` | `ldap` | `oidc`,
`directory_ref`, …) and `team_members` (`origin` `manual` | `directory`, refreshed at login). The dashboard builder
must use **those** teams, not a second grouping of users.

**Decision (owner, 2026-12-02):** build the teams tables **now, exactly as scoped-permissions § 9.1 defines them**
(`teams`, `team_members`; sources local / LDAP group / OIDC claim; directory membership refreshed at login).
Teams are managed by system administrators only (Settings → Users → Teams). **A team is membership only for now**:
no roles, assignments or scopes — those arrive with scoped permissions on top of the same tables, with no migration
of dashboard data. The scoped-permissions owner reviews the tables (shared contract, § 10.3).

What the builder needs from scoped permissions, whichever option: the `teams` / `team_members` tables, directory
membership refresh, and later the per-user principal (`Principal`, scoped-permissions § 4.1) to filter widget data.

**Rights** (with today's two roles; in brackets the scoped-permissions mapping later):

| Action | Viewer | Admin (System administrator) |
|---|---|---|
| Create, edit, delete own personal dashboards | yes | yes |
| View a team dashboard | if member | if member, or any (admin console) |
| Create a team dashboard | if member | yes |
| Edit a team dashboard | the creator; other members only when the dashboard's `team_can_edit` is ON (default **OFF**, protection) | yes |
| Mark a dashboard "shared with everyone" (read-only for others, anyone may duplicate it) | no | yes |
| Choose the dashboard(s) a kiosk screen shows, with rotation (§ 5.11) | no | yes (`kiosk.manage`) |
| Import / export | own and team dashboards they may edit | yes |

**Data visibility rule.** A dashboard never grants data. Every widget is evaluated with the **viewer's** principal:
today that means what any signed-in user can already read through the API (secrets never; `reveal_secrets` only as
the existing API allows for admins); once scoped permissions exist, only in-scope objects, with out-of-scope items
counted as "n items outside your access" or hidden per the scoped-permissions visibility setting (§ 3.1 there). A
shared dashboard can therefore look different to two viewers; that is intended.

### 5.4 Widget types

| Type | Shows | Binding | Limits |
|---|---|---|---|
| `value` | one channel's latest value with unit and status colour, optional sparkline (last 1 h) | one sensor channel | — |
| `gauge` | one channel as a gauge with the channel's warning/down thresholds as bands | one channel (numeric, with `max` or percent) | — |
| `status_grid` | tiles of devices, groups, sensors or instances coloured by status, with counts | selector or view | ≤ 2 000 items, grouped when more |
| `status_list` | problems-first list (name, status, since, acknowledged) | selector or view | ≤ 200 rows |
| `table` | an inventory view (§ 4.5) with chosen columns, filter, sort, paging | view | 25–100 rows per page, ≤ 5 000 rows total server-side |
| `chart` | time series of channels over a range (1 h … 90 d; long ranges from the existing rollups) | ≤ 8 channels (sensor channels or a selector's top members) | ≤ 8 series, ≤ 2 000 points per series after downsampling |
| `top_n` | top / bottom N items by a channel (e.g. datastores by used %, interfaces by utilisation) | selector + channel | N ≤ 25 |
| `text` | heading and notes, limited Markdown (bold, italic, lists, links), **no HTML**, no images | — | ≤ 4 KiB |
| `builtin` | today's blocks: `status_counts`, `problems`, `acknowledged`, `recent_events`, `unreachable`, `maintenance`, `group_tiles`, `topology_map` | scope (group, optional) | as today |

### 5.5 Bindings

```json
{"sensor":   {"sensor_id": 812, "channel": "used_pct"}}
{"selector": {"scope": {"group_id": 4} , "template": "windows_server", "sensor_type": null,
              "name_regex": null, "status": ["down","warning"], "channel": "used_pct"}}
{"view":     {"template": "exchange_org", "view": "db_copies", "scope": {"var": "org"}}}
{"template_sensor": {"template": "windows_server", "sensor": "memory", "scope": {"var": "server"}, "channel": "used_pct"}}
{"builtin":  {"block": "problems", "scope": {"group_id": null}}}
```

- `scope` is `{group_id}`, `{device_id}`, `{binding_id}` or `{var}`; a group scope includes subgroups.
- `selector` resolves at read time to a sensor set (≤ 2 000); `name_regex` is RE2 ≤ 200 characters.
- `template_sensor` / `view` resolve through the bindings in scope, so a dashboard copied from a template works on
  any device that has the template bound.
- References are ids inside the stored JSON (no foreign keys); a deleted target renders the widget as "not found —
  edit or remove" (never an error page). Device and group deletes do not rewrite dashboards.

### 5.6 Live updates

- Initial data: one batch call per dashboard, `POST /api/dashboards/{id}/data` with the viewer's variable values →
  per-widget payloads, computed with the viewer's principal, plus the list of sensor ids each widget depends on.
  Payload ≤ 2 MiB; server-side cache 5 s per (dashboard revision, variables, visibility class).
- Live: the existing `/ws` stream, no new subscription protocol. The client applies `sensor.update` frames to the
  widgets whose dependency list contains the sensor (value, gauge, status, top-N, chart append),
  `device.status` / `group.status` to tiles, and refetches a widget's data on `config.changed` or the new debounced
  `infra.instances` message (per binding, ≥ 5 s apart) for tables.
- **Server-side subscription (part of this design, rule a, § 3.9).** Today every authenticated socket receives
  every `sensor.update` (api.md § WebSocket); at infrastructure sizes that grows without bound per open tab. The D1
  slice adds a client message `{"type":"subscribe","topics":[…]}` with topics `sensors:<id,…>` (the dependency
  list returned by the data call), `devices`, `groups`, `bindings:<id,…>`, `events`. A socket that subscribes
  receives only matching `sensor.update` / `infra.instances` frames; a socket that never subscribes keeps today's
  behaviour (backward compatible for older clients and the network pages until they adopt it). The server keeps
  per-socket topic sets (bounded by a setting, default 5 000 ids, reason: memory per socket) and filters in the
  broadcaster; the same filter later carries the per-user visibility of scoped permissions
  (scoped-permissions § 3.8). This is an `api.md` contract change coordinated with the network line (§ 10.3).
- **[2.1] Refinements made when the contract was written** (normative text: api.md § [dash-D1] WebSocket). Two
  facts in the code changed the sketch above: (1) `subscribe` / `unsubscribe` / `subscribed` **already exist** for
  the 2b-3 live topics `syslog` / `trap` (`api/ws.py`), so subscribing to a live log must not switch a socket into
  filtering; (2) the SPA has **one** shared socket whose `sensor.update` frames also patch the inventory tree, the
  sensor lists and today's home page (`frontend/src/lib/liveCache.ts`), so a dashboard page cannot narrow the socket
  for everyone. The contract therefore adds an explicit opt-in topic `filtered`; only **value-only** frames
  (`status_changed: false`) are filtered, status changes reach every socket; topic families are `sensors:<ids>`,
  `devices:<ids>` and (F0) `bindings:<ids>`; `devices` / `groups` / `events` as whole-stream topics are not needed
  (those messages are rare and stay unfiltered until scoped permissions add per-user visibility). The SPA opts in
  only while a dashboard is the visible page and no other live consumer (the docked tree) needs every value.
- Fallback polling every 60 s when the socket is down; "updated hh:mm:ss" and a stale banner as on kiosks.

### 5.7 Data model and API sketch

```sql
CREATE TABLE dashboards (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name varchar(128) NOT NULL,
  owner_user_id integer NULL REFERENCES users(id) ON DELETE CASCADE,   -- personal
  team_id integer NULL REFERENCES teams(id) ON DELETE CASCADE,         -- team (§ 5.3 option ii)
  builtin_key varchar(48) NULL UNIQUE,                                 -- 'overview' (read-only, shipped)
  shared_all boolean NOT NULL DEFAULT false,                           -- admin: visible to every user, read-only for others
  team_can_edit boolean NOT NULL DEFAULT false,
  definition jsonb NOT NULL,          -- {"schema":1,"variables":[…],"widgets":[…]}, validated, ≤ 256 KiB
  source jsonb NULL,                  -- {"template":"exchange_org","template_version":4,"dashboard":"org"} when copied
  revision integer NOT NULL DEFAULT 1,
  created_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (num_nonnulls(owner_user_id, team_id, builtin_key) = 1));
CREATE TABLE dashboard_revisions (       -- last 20 per dashboard, for "restore"
  dashboard_id integer REFERENCES dashboards(id) ON DELETE CASCADE, revision integer,
  definition jsonb NOT NULL, saved_by integer NULL, saved_at timestamptz NOT NULL,
  PRIMARY KEY (dashboard_id, revision));
```

- Widgets live in `definition` (one atomic save, simple export); ≤ 60 widgets; unknown widget types or keys → 422.
- Personal dashboards are deleted with their user (`ON DELETE CASCADE`), offered for transfer to a team or another
  user first in the user-delete dialog ("always give the choice").
- Account preferences (new whitelist keys, data-model § [prefs]): `dashboard.home` (id or `overview`),
  `dashboard.order` (≤ 50 ids), family `dashvars.<id>` (variable values, ≤ 30 entries).
- Concurrency: `PUT` carries `If-Match: <revision>`; a stale write → `409 dashboard_changed` with the current
  revision (two team members editing at once).

| Method & path | Who | Notes |
|---|---|---|
| `GET /api/dashboards` | any user | dashboards visible to the caller: own, team, shared-all, built-in |
| `POST /api/dashboards` | any user (team: member) | `{name, team_id?, definition}` |
| `GET /api/dashboards/{id}` | visible | definition + revision + rights (`can_edit`, `can_share`) |
| `PUT /api/dashboards/{id}` | may edit | whole definition, `If-Match` |
| `DELETE /api/dashboards/{id}` | may edit (team: creator or admin) | |
| `POST /api/dashboards/{id}/duplicate` | visible | into personal or a team |
| `POST /api/dashboards/{id}/share` | admin | `{shared_all: bool}` |
| `GET /api/dashboards/{id}/revisions`, `POST …/revisions/{n}/restore` | may edit | |
| `POST /api/dashboards/{id}/data` | visible | batch data (§ 5.6) |
| `GET /api/dashboards/{id}/export` / `POST /api/dashboards/import` | may edit / any user | § 5.10 |
| `GET /api/templates/{id}/dashboards`, `POST /api/templates/{id}/dashboards/{dash}/copy` | any user | copy a template's dashboard (§ 5.9) |

WebSocket: `config.changed` gains entity `dashboard` (sent only to users who can see it), plus `infra.instances`
(§ 5.6). Audit (when `audit` is ON): create / delete / share / kiosk attach / import; ordinary edits are not audited
(revisions keep them).

### 5.8 The existing fixed dashboard

**Decision (owner, 2026-12-02):** option (b) below. Today's dashboard becomes the built-in, read-only
**"Overview"** that users can duplicate; each user picks his default dashboard (account preference
`dashboard.home`); with the builder OFF nothing changes.

| Option considered | What | Pros | Cons |
|---|---|---|---|
| (a) Keep it as is; the builder adds further dashboards | `Dashboard.tsx` untouched; a dashboard switcher next to it | zero risk | two rendering paths forever; users cannot adapt the main page |
| **(b) Re-express it as the built-in "Overview" dashboard** (chosen) | a shipped, read-only dashboard whose widgets are the `builtin` blocks in today's arrangement; "Duplicate to edit"; the user chooses a home dashboard (account preference) | one rendering path; today's page is the starting point people copy | must reproduce today's page faithfully (E2E comparison test); `GET /api/dashboard` stays for compatibility and the kiosk |
| (c) Replace it with an editable default | everyone's home becomes editable | flexible | changes what existing users see; breaks "OFF = unchanged" unless gated |

With `dashboards` OFF, (b) still renders the old page exactly (the old component stays until the builder is ON).

**[2.1]** Today's page has more blocks than the `builtin` list in § 5.4 named: the headline with the site picker,
the overview map ("home map"), the quick actions, the counters, the maintenance banner, the assistant incidents, the
problems list (with severity chips and the `?rule=` filter), acknowledged, unreachable, the "network" screen list and
recent events. The contract (api.md § [dash-D1] Built-in blocks) lists every one of them as a `builtin` block, and the
Overview is defined as exactly that arrangement. Parity is enforced by building both the old page and the Overview
from the **same block components** (extracted from `pages/Dashboard.tsx`), plus an E2E comparison.

### 5.9 Ready-made dashboards shipped with templates

Each template may ship up to five dashboards (§ 4.3). **Decision (owner, 2026-12-02): copy, not live link.**
"Create from template" copies the definition; at that moment the user chooses where it goes — **personal**, a
**team** he belongs to, or **shared with everyone** (system administrators only) — and the copy records `source`
(template, version, dashboard id). One copied dashboard serves several devices through its device / binding
variable (§ 5.2); there is no need for one copy per server. Later template versions never change the
user's copy; the dashboard shows "the template has a newer dashboard" with a diff and "apply" / "dismiss" (choice).
A live link (option rejected) would let a template upgrade rearrange a user's screen without asking.

### 5.10 Phone, RTL, import / export, performance

- **Phone** (< 640 px): one column; widgets in reading order (`y`, then `x`) unless the dashboard has its own
  phone order; tables become cards (label, status, two chosen columns); charts full width; `value` / `gauge` two per
  row. **[2.1]** Editing on a phone: drag to reorder and drag to change the height (below), plus add, remove and the
  same buttons as on desktop.
- **Grid / RTL:** positions are logical (start/end), so the grid mirrors in Hebrew; numbers, hosts and paths keep
  `dir="ltr"` / `<bdi>` per conventions; chart time axes follow the existing chart convention.
- **[2.1] Drag to move and resize, desktop and phone (owner, 2026-12-02: "drag in both modes"; decision D19).**
  The revision-2 recommendation (presets only, a library later) is replaced. Two ways were compared:

  | | A maintained open-source layout library | **Our own pointer-events implementation on a CSS grid (chosen)** |
  |---|---|---|
  | Candidates (checked on the npm registry 2026-12-02) | `react-grid-layout` 2.4.0 (MIT, published 2026-12-01; depends on `react-draggable` 4.7.2 MIT, `react-resizable` 4.0.2 MIT, `fast-equals`, `clsx`), `gridstack` 14.1.1 (MIT, published 2026-11-17, no dependencies), `@dnd-kit/core` 6.3.1 + `@dnd-kit/sortable` 10.0.0 (MIT, last published 2024-12) | — |
  | RTL | none found in the `react-grid-layout` README (absolute positioning from the left; mirroring is ours to add); `gridstack` has an `rtl` option according to recollection — **unverified** (not in its README) | free: CSS grid places `grid-column` from the start edge, so Hebrew mirrors with no code; pointer deltas are negated in RTL (one line) |
  | Content height | fixed `rowHeight`; content that grows (today's problem lists) must be measured and fed back | `grid-auto-rows: minmax(<row>, auto)`: lists grow in view mode, the Overview keeps today's behaviour |
  | Touch / phone | `react-grid-layout` and `gridstack` support touch; neither has a single-column phone editing mode with its own order | handle-only drag (`touch-action: none` on the handle, nothing else), so page scroll and drag never conflict; a phone order of its own |
  | Keyboard / accessibility | none found in either README (`@dnd-kit` is believed to have a keyboard sensor — **unverified** — but has no grid resize) | built in: pick up / arrows / drop, buttons, live-region announcements |
  | New npm package | yes (needs an install we cannot do in this environment) | **none** |
  | Cost | integration + RTL + keyboard work on top | about 600 lines: pure layout functions (move, resize, push-down, compaction) unit-tested in Vitest, one pointer hook, one keyboard hook |

  **Chosen: our own implementation.** It needs no new package, mirrors in RTL by construction, keeps content-sized
  rows (Overview parity) and makes keyboard editing first-class. Behaviour (normative in architecture § IT.2.6):
  - *Desktop (≥ 640 px), edit mode:* every widget shows a drag handle (grip, top-start corner, 32 × 32 px; 44 × 44 px
    touch target) and a resize handle (bottom-end corner, i.e. bottom-left in Hebrew). Pointer Events with pointer
    capture; the widget follows the pointer and snaps to cells; other widgets are pushed down and the layout is
    compacted upwards on drop; Escape cancels; the page auto-scrolls near the top / bottom edge.
  - *Phone (< 640 px), edit mode:* one column. The handle drags a widget up / down in the phone order; a bottom-edge
    handle drags its height. Only the handles capture touches (`touch-action: none` on them), the rest of the page
    scrolls normally — no long-press, so there is no scroll-versus-drag ambiguity and no conflict with text
    selection. The phone order and heights are stored separately from the desktop layout
    (`definition.mobile`), so editing on a phone never rearranges the desktop layout.
  - *Keyboard only (both widths):* the handle is a button; Space / Enter picks the widget up, arrow keys move it one
    cell (Left / Right follow the screen, so they are mirrored in Hebrew), Shift + arrows resize, Enter / Space drops,
    Escape cancels; every step is announced in an `aria-live` region in the UI language. The widget menu keeps
    buttons for the same actions (move up / down / to start / to end, wider / narrower, taller / shorter, size
    presets full / half / third / quarter), so nothing requires a pointer.
- **Import / export:** JSON `{"netmon_dashboard": 1, "name", "variables", "widgets"}`. Ids are replaced by natural
  references (sensor → device name + host + sensor name; group → path; template / view / binding by template id and
  service device name). Import shows a mapping preview; unresolved references become "not found" widgets. Exports
  never contain data, secrets or user names.
- **Bounds:** ≤ 60 widgets, ≤ 3 variables, ≤ 8 chart series, ≤ 2 000 items per selector, ≤ 5 000 rows per view
  (paged), batch payload ≤ 2 MiB, data call budget 3 s server-side (slow widgets return "still loading" and fill in
  through a second call), ≤ 100 dashboards per user, ≤ 200 per team.

### 5.11 Kiosk screens and rotation

**Decision (owner, 2026-12-02):** a system administrator chooses which dashboard each kiosk screen shows — **any
dashboard** — or a **rotation** between several dashboards on one screen with a configurable interval. The kiosk
keeps its screen scope, hides addresses unless allowed, and is read-only.

- Data model: table `kiosk_screen_dashboards (screen_id → kiosk_screens ON DELETE CASCADE, position, dashboard_id →
  dashboards ON DELETE CASCADE, dwell_s NULL)`, primary key `(screen_id, position)`, ≤ 20 rows per screen (setting,
  reason: a wall rotation longer than that is unreadable); `kiosk_screens.rotation_s` (default 30, 10–3600) is the
  interval when a row has no own `dwell_s`. No rows = today's fixed widgets.
- A kiosk has no user, so its principal is the screen itself: its `scope_group_id` limits every widget; view columns
  flagged `address` and device hosts are blanked unless `show_addresses`; `text` widgets render as plain text; no
  controls.
- A dashboard shown on any kiosk carries a badge "shown on kiosk screens: …" for everyone who can edit it, and its
  delete dialog warns; a deleted dashboard drops out of the rotation (the screen continues with the others, or
  falls back to the fixed widgets).
- Rotation is client-side: the kiosk page loads the next dashboard's data shortly before switching; each step is
  one `GET /api/kiosk/view?step=<n>` computed with the kiosk principal. `GET /api/kiosk/view` gains the
dashboard payload, computed exactly like `POST /api/dashboards/{id}/data` with the kiosk principal; `/ws/kiosk` keeps
sending only `kiosk.refresh`.


---

## 6. Screens

Revision 1 designed one fixed page per area (virtualization, storage capacity, hardware health, application pages
for AD, DNS, DHCP, databases, mail). Revision 2 replaces them with template views (§ 4.5) and dashboards (§ 5). Two
fixed screens stay, because a generic widget cannot do their job well, and both are generic (driven by `infra_kind`
and bindings, not by product).

### 6.1 Server page (kept)

Why kept: the device page today is network-oriented (faceplate, Ports tab); a server needs a different default
layout, and per-device actions (bind a template, promote, retry collection, unbind) belong on the device, not on a
dashboard.

Device page layout by `infra_kind` ∈ `server`, `hypervisor`, `service` (no faceplate, no Ports tab unless SNMP
interfaces exist):
- **Header strip:** OS and version (or product and detected version for a service device), last boot / uptime,
  collection method in use with status ("collected 20 s ago" or the error with the step that failed), pending-reboot
  badge, BMC link (`managed_by`), hypervisor link (`runs_on`), cluster / service links (`member_of`).
- **Health strip** (2b-2 strip pattern): one item per binding with its worst status.
- **Tabs:** *Overview* (charts from the bound templates' main sensors, with forecast lines), **Views** (every view of
  every binding on this device, as tables — this is where "the full report" of a product appears without a dashboard),
  *Bindings* (templates bound, version, detected product version, update available, params, unbind with choices),
  *Logs* (event-log / journal errors, last 24 h), *Sensors* (existing list), *Timeline* (existing).

### 6.2 VM list (kept)

Why kept: 800+ rows from `infra_objects` (§ 3.6) need a virtualised list, server-side filtering and a per-row
**Promote** action; a dashboard table caps at 5 000 rows server-side and has no actions. Columns: name, power, host,
cluster, guest OS, IP, CPU/memory usage, tools/heartbeat, snapshots (count, oldest age), datastores, device link or
Promote. Filters by cluster / host / folder / tag / state; column layout in the account (`table.infra_vms`).

### 6.3 Dropped fixed pages and where their content went

| Revision-1 page | Now |
|---|---|
| Virtualization (cluster cards, host table) | `vmware_vcenter` views + "VMware overview" dashboard; Hyper-V template later |
| Storage capacity (bars, trends, days to full) | storage template views + `top_n` / `chart` widgets in "NetApp cluster" |
| Hardware health grid | Redfish template views (later slice) + `status_grid` widget |
| Application pages (AD, DNS, DHCP, databases, mail) | each application template's views and dashboard |
| "Infrastructure" cards on the fixed dashboard | template dashboards; the built-in Overview stays as today (§ 5.8) |

### 6.4 Templates page

The existing Templates page gains a *Service templates* filter, the safety summary per template (kinds, classes,
what it reads), per-variant version coverage and `verified` marks, the community list (§ 4.7.8), import / export
(§ 4.10), and per template "bound on N devices, M with update available".

### 6.5 Discovery of servers

1. **IP scan** (existing) with new optional probes: WinRM 5986/5985 (unauthenticated `Identify`, returns product
   vendor/version without credentials — **unverified** that every Windows version answers it unauthenticated), SSH
   banner (exists), Redfish service root (no auth), vSphere `GET /sdk/vimServiceVersions.xml` (no auth,
   **unverified**), ONTAP `GET /api/cluster` (needs auth; only with a selected profile), exporters `/metrics`.
   Credential tests only with the profiles the user selects (as 1.6.0), with the lockout warning.
2. **AD computer import** (read-only LDAP over the existing ldap3 code): base DN / OU picker, editable filter
   (escaped), skip disabled and stale accounts (option), preview → import into a chosen group, bind chosen templates.
3. **vCenter inventory import**: hosts become devices (`hypervisor`); VMs stay inventory unless promoted.
4. **Paste list** "host, name" into a chosen group with chosen templates (there is no device CSV import today).
5. **Template suggestion** after identify: every matching template with `verified` and maturity shown; the user picks.

### 6.6 Find, phone layout

- Find searches VM names, service and instance labels, serial numbers, BMC names, inventory IPs, in addition to
  today's search.
- Phone widths: server page tabs collapse into a select; tables become cards; health strip wraps; charts full width.
  All new pages RTL-safe (`ms-/me-`, `dir="ltr"` for hosts/IPs/paths, `<bdi>` for names).

### 6.7 Account preferences (`useAccountPref`)

New whitelisted keys (data-model § [prefs]): `infra.server.tab`, `infra.vms.filters`, `table.infra_vms`,
`infra.views.<template>.<view>` (family: column choice, sort; ≤ 30), `dashboard.home`, `dashboard.order`,
`dashvars.<id>` (family, ≤ 30). Nothing in browser storage.

### 6.8 Hebrew terms

| English | Hebrew |
|---|---|
| Infrastructure monitoring | ניטור תשתיות |
| Server / host (hypervisor) / virtual machine / cluster | שרת / שרת מארח / מכונה וירטואלית / אשכול |
| Datastore / snapshot | מאגר נתונים (Datastore) / תמונת מצב |
| Storage array / pool / volume (LUN) | מערך אחסון / מאגר / נפח (LUN) |
| Management controller (BMC) | בקר ניהול (BMC) |
| Service / process / scheduled task | שירות / תהליך / משימה מתוזמנת |
| Pending reboot / event log / days until full | ממתין לאתחול / יומן אירועים / ימים עד מילוי |
| Agentless / agent / collection method | ללא סוכן / סוכן / שיטת איסוף |
| Service template | תבנית שירות |
| Binding (template applied to a device) | שיוך תבנית |
| Inventory view | תצוגת מלאי |
| Instance set / auto-add | קבוצת מופעים / הוספה אוטומטית |
| Dashboard / widget | לוח מחוונים / רכיב תצוגה |
| Personal / team dashboard | לוח אישי / לוח צוות |
| Variable (dashboard picker) | בורר |
| Promote to device | הפוך להתקן |
| Not verified on real equipment | לא נבדק על ציוד אמיתי |
| Community template | תבנית קהילה |
| **[2.1]** Dashboards (menu) / Overview (built-in dashboard) | לוחות מחוונים / סקירה |
| Home dashboard | לוח הבית |
| Edit / Done / Discard changes | עריכה / סיום / ביטול השינויים |
| Add widget / Remove widget | הוספת רכיב / הסרת רכיב |
| Drag to move / Drag to resize | גרירה להזזה / גרירה לשינוי גודל |
| Move up / Move down / Wider / Narrower / Taller / Shorter | למעלה / למטה / רחב יותר / צר יותר / גבוה יותר / נמוך יותר |
| Full width / Half / Third / Quarter | רוחב מלא / חצי / שליש / רבע |
| Duplicate / Duplicate to edit | שכפול / שכפול לעריכה |
| Shared with everyone | משותף עם כולם |
| Team members may edit | חברי הצוות רשאים לערוך |
| Revisions / Restore | גרסאות קודמות / שחזור |
| Import / Export / Mapping preview | ייבוא / ייצוא / תצוגה מקדימה של ההתאמה |
| Not found — edit or remove | לא נמצא — יש לערוך או להסיר |
| Changed by someone else (conflict) | שונה על ידי משתמש אחר |
| Rotation (kiosk) / Seconds per dashboard | סבב / שניות לכל לוח |
| Teams / Team members / Directory group | צוותים / חברי צוות / קבוצת מדריך (Directory) |
| User teams (the feature toggle `user_teams`; not Microsoft Teams) | צוותי משתמשים |

---


## 7. Alerting specifics

### 7.1 Disk-full forecast

Capacity sensors (filesystems, datastores, pools, volumes) get a channel `days_to_full` (d; `warning_min 30`,
`down_min 7`, user-adjustable). Computed by the plugin from a ring of daily maxima kept in `sensors.state` (30
points; never exposed): least-squares slope over the last 14 days (option 7/14/30); NULL (= ignored, `unknown`)
when fewer than 3 days of data, slope ≤ 0, or R² < 0.5 (too noisy to trust). Capacity charts and top-N widgets (§ 5.4) use
the hourly aggregate. The forecast never replaces the percentage thresholds; both exist.

### 7.2 Service down and auto-recovery

- A monitored service that stops → `down` after the debounce (1.7.0 `noise_debounce`, default for service sensors:
  2 polls) — so a service restarted by its Windows recovery actions or systemd `Restart=` within one interval does
  not page.
- A restart detected in between (process id / start time changed, Windows event 7031/7034 "terminated
  unexpectedly", systemd `NRestarts` increased) sets channel `restarts` (+1) → **warning** "restarted
  automatically" (configurable to off), never down.
- NetworkMonitor itself **never** starts, stops or restarts anything (owner rule); the alert text says so.

### 7.3 VM ↔ host dependency suppression

- `dependency_mode = infra` on VM devices (§ 3.5): host down → VM sensors `unreachable`, no VM alerts (existing
  cascade, data-model § [2b-1] Status evaluation with a dependency). vMotion updates the parent without user action.
- vSphere HA restarts VMs on other hosts: when the host goes down, VMs are suppressed; when HA restarts them
  elsewhere, the `runs_on` change re-parents them and the scheduler re-checks (`run_soon`) — a VM still down after
  that alerts normally.
- **Host in maintenance mode** (vSphere `inMaintenanceMode`, Hyper-V node paused/drained): option "treat as a
  maintenance window for the host and its VMs" — **ON by default** (protection) with an off switch; written as a
  maintenance event so reports and the timeline show it.
- Datastore inaccessible → one datastore sensor alert; VM sensors that fail at the same time join via the
  per-device incident only on their own device. A cross-device "impact" list (VMs on that datastore) is shown on the
  alert page from `uses_storage` (no extra notifications).

### 7.4 Hardware predictive failures

`FailurePredicted = true`, drive media life below threshold, memory correctable error rate above threshold, iLO /
iDRAC condition `degraded` → **warning** with the component and location (bay, DIMM slot); failed → down.
SEL/IML critical entries since the last cursor → an event; repeated identical entries collapse (1.7.0 flapping
collapse pattern).

### 7.5 Integration with 1.8.0 device grouping

- A server with many instance sensors that goes down produces one "DEVICE PROBABLY DOWN" (ping down or every sensor
  down) per channel: grouping works unchanged, because instance sensors are ordinary sensors of that device.
- **Collection failure** (WinRM auth failure, SSH unreachable) makes every collector-backed sensor fail at once:
  the collector marks them `down` with the same message and **one** extra sensor per (device, source) — the
  "collection status" sensor (`win_query` / `ssh_query` query `collector.status`) — carries the real cause. With
  grouping ON this becomes one "MULTIPLE PROBLEMS — WinRM authentication failed" message; with grouping OFF the
  member sensors are set `unknown` ("no data: collection failed") instead of `down`, so only the collection-status
  sensor alerts (protection against floods; option).
- BMC and server are separate devices: a failed PSU alerts on the BMC; the server page shows it.

---

## 8. Security review

### 8.1 Credentials scope

- One read-only identity per area, scoped by OU/GPO (Windows), per host user (Linux), vCenter Read-only role on
  the chosen scope, BMC ReadOnly users, DB monitoring roles, storage read-only roles. **No domain admin, no local
  admin, no vCenter admin, no BMC Administrator, no sysadmin** — the setup guides say so and the connection test
  **warns** when it detects excessive rights where that can be read safely (e.g. WinRM identity is in
  `BUILTIN\Administrators` via `Win32_GroupUser` — warning "this account is an administrator; use a read-only
  account").
- Separate profiles per tier (e.g. DCs vs member servers) are encouraged; inherit / manual / profile per group and
  device as in 1.6.0.

### 8.2 WinRM hardening

HTTPS 5986 with a certificate from the internal CA is the default; HTTP 5985 only with Kerberos/NTLM message
encryption and an explicit per-profile switch; Basic only over HTTPS; NTLM off by default (switch); TLS
verification on (per-profile off with a warning and the certificate fingerprint pinned on first use, like SSH host
keys); `MaxEnvelopeSize`, operation timeouts and a response size cap (4 MiB) per call; one session per target.

### 8.3 No remote command execution

- **[rev 2]** Only the query kinds of § 4.4, each with a stated safety class. R1 kinds (read-only by protocol) may be
  written by template authors; R2 (SQL, cmdlets) only shipped, except user SQL behind `infra_user_sql_allowed`
  (OFF); X (SSH commands) only by reference to the code-shipped list. Free-form scripts are not offered (§ 4.6 D).
  WS-Man operations limited to `Enumerate`/`Pull`/`Release`/`Get` + the allow-listed read-only methods (§ 2.2).
  SSH commands are constants, exec mode, no PTY; with a forced command the key can only run the shipped script. SQL
  runs on a fresh connection, single statement, statement checker, timeouts, row caps; PostgreSQL additionally in a
  read-only transaction (§ 4.4). The only remote-PowerShell use is the optional, OFF-by-default Exchange cmdlet
  allow-list (§ 4.6 B).
- No instance name or user text is interpolated into a remote request (§ 2.1); filtering is local; user regexes are
  RE2.
- Redfish / REST: GET only (plus the vendor login POST listed in the profile and the session DELETE for logout).

### 8.4 SSRF

Every admin-supplied host (devices, vCenter, BMC, storage, exporter URL, DB host, mail probe) is checked by
`netguard` at save and by the egress guard at connect (`util/egress.py` `GuardedTransport` for httpx,
`open_checked_connection` for raw sockets; pyVmomi / pytds / asyncssh / pyghmi connect to the **checked IP**
with the original name for TLS/SNI and Kerberos SPN). Redirects are not followed for API sources. Cloud metadata
and link-local are always blocked.

### 8.5 Secrets

AES-GCM sealing per owner (profiles `conn_profile:<id>`, new `node_credential:<id>`); write-only API (`*_set`
flags); never in logs, audit values, WebSocket, assistant context (redaction rules apply); keytabs and Kerberos
caches only in memory or under `/data/run` with 0600 while used; `netmon secrets rekey` covers the new table.
Remote error texts are sanitised (they can echo usernames; never passwords).

### 8.6 Account-lockout protection

Authentication failures per (credential, target) are counted; after 2 consecutive failures the collector backs off
(1 h, doubling to 24 h) for that pair and the collection-status sensor says "authentication failed — paused to
avoid locking the account"; a profile edit or "retry now" resets it. Across targets: if one credential fails on > 5
targets within 10 minutes, it is paused everywhere (a changed password must not lock the domain account through
200 servers). ON by default.

### 8.7 Agent trust model (exporter scraping)

NetworkMonitor only pulls; it holds no secret that grants anything on the server. Recommended exporter config: TLS
with a certificate from the internal CA, Basic auth or client-certificate auth, firewall limited to the
NetworkMonitor address. Metrics are treated as untrusted input: text parser with size (8 MiB), line and series
limits (50 000 series), label length caps; values outside float range rejected.

### 8.8 Protections ON by default (each with an off switch)

| Protection | Default |
|---|---|
| WinRM over HTTPS only | ON |
| NTLM allowed | OFF (switch to allow) |
| TLS verification for WinRM / vSphere / Redfish / REST / exporters | ON (per profile off + pinned fingerprint) |
| IPMI over LAN | OFF (needs an explicit per-device enable and shows the RAKP warning) |
| Account-lockout back-off (§ 8.6) | ON |
| Auto-add limits per set (§ 3.4) | ON |
| Members `unknown` instead of `down` on collection failure without grouping (§ 7.5) | ON |
| Host maintenance mode = maintenance window (§ 7.3) | ON |
| Mail-flow probe | OFF per check (sends mail) |
| Excess-privilege warning in connection tests | ON |
| One session per target per source | ON |
| **[rev 2]** User-written SQL in templates (`infra_user_sql_allowed`) | OFF |
| **[rev 2]** Management cmdlets (`infra_mgmt_cmdlets`, § 4.6 B) | OFF, plus per-device opt-in |
| **[rev 2]** Custom script sensors (`custom_scripts`, § 4.11) | OFF; a changed script file stops until re-approved |
| **[rev 2]** Community templates loaded | OFF until an admin imports one (§ 4.7.8) |
| **[rev 2]** Safety summary before saving an imported template | ON |
| **[rev 2]** Template upgrades only with preview (`templates_auto_upgrade` OFF) | ON |
| **[rev 2]** Team members may edit a team dashboard (`team_can_edit`) | OFF per dashboard (creator and admins only) |
| **[rev 2]** Kiosk hides addresses in dashboard widgets unless `show_addresses` | ON |

### 8.9 Roles and audit

Admin only: profiles, methods, template authoring / import / reload, bindings and their params, instance-set rules,
promotions, imports, sharing a dashboard with everyone, kiosk dashboards. Any signed-in user: personal dashboards,
team dashboards of his teams (§ 5.3). Viewers see data and profile names only. With scoped permissions later:
binding a template = `templates.apply` in scope; authoring = `templates.library` (system-wide). Audit (when the `audit` feature is ON): every credential / profile / method / rule
change, imports, promotions, connection tests, auto-add / auto-pause actions (actor `system`), feature toggles; **[rev 2]** template import / save / delete with
the safety summary, bindings, upgrades, unbinds, dashboard create / delete / share / kiosk attach / import.

### 8.10 Service templates and user-built dashboards [rev 2]

| Threat | Mitigation |
|---|---|
| A template (user-written, imported, community) reads more than it should | safety classes (§ 4.4); R2/X definitions impossible in user files; deny-lists for secret-bearing WMI properties and LDAP attributes; queries only to the **bound device's own host** (no URL / host field in any kind); import safety summary; admin-only; audit |
| A template becomes an SSRF tool | no host fields; every connection goes through `netguard` + the egress guard of the device; `http_get` / `rest_get` follow no redirects |
| WQL / LDAP / SQL injection through params or instance names | typed fields, our own WQL / RFC 4515 builders with escaping; params validated by type; instance names never interpolated into SQL (SQL text has no parameter substitution except typed numeric params) |
| Template evaluator abuse | no expression language; fixed `compute` operations; YAML `safe_load`; size, count and nesting caps (§ 4.9) |
| A silent template change alters monitoring | bindings use a snapshot; upgrades need preview + click (§ 4.8) |
| Dashboard shows data the viewer may not see | every widget evaluated with the viewer's principal (kiosk: the screen's scope); sharing never grants data (§ 5.3) |
| Stored XSS through dashboard titles / text widgets / template labels | text rendered as text; the `text` widget's Markdown subset is rendered by a sanitising renderer without HTML; no images; links `http(s)` only with `rel="noopener noreferrer"` |
| Dashboard export leaks data | exports carry definitions with natural references only, never values, secrets or user names (§ 5.10) |
| Denial of service through heavy dashboards or views | caps per widget, per dashboard and per batch call; 3 s server budget; 5 s cache (§ 5.10) |
| Cmdlet option abused | code allow-list, typed identifiers from our own reads, custom minimal Exchange role, warning on excess rights, OFF by default (§ 4.6) |

---

## 9. API, migration, toggles and settings (sketch)

### 9.1 Feature toggles (all OFF by default; runtime switch without restart; OFF keeps data)

| Key | ON | OFF means |
|---|---|---|
| `feature_infra_servers_enabled` | WinRM / SSH / exporter collectors for servers, server page, AD import | collectors stopped; their sensors `unknown` "feature off"; data kept |
| `feature_infra_virtualization_enabled` | vSphere / Hyper-V / cluster collectors, inventory, VM list | stopped; inventory kept (marked stale) |
| `feature_infra_storage_enabled` | storage REST / SMI-S collectors, capacity view | stopped |
| `feature_infra_hardware_enabled` | Redfish / IPMI collectors, hardware view | stopped (SNMP iLO/iDRAC templates are **not** affected: they exist today) |
| `feature_infra_applications_enabled` | application templates (SQL Server, Exchange, SharePoint, …), `sql_query`, `ldap_read`, `probe` kinds | stopped (existing `http`/`dns`/`tls_cert` sensors unaffected) |
| **[rev 2]** `feature_dashboards_enabled` | dashboard builder (§ 5) for the whole product | today's fixed dashboard and kiosk exactly as now; dashboards kept |
| **[rev 2]** `feature_custom_scripts_enabled` | local script runner and script sensors (§ 4.11, approved conservative form) | script sensors `unknown` "feature off"; files and approvals kept |
| **[rev 2]** `feature_infra_mgmt_cmdlets_enabled` | PSRP collector and `mgmt_cmdlet` kind for Exchange (§ 4.6 B, approved), plus per-device opt-in | stopped; dependent sensors `unknown` "feature off" |

A template declares the area toggle it needs (`requires.feature`); a binding of a template whose toggle is OFF is
kept but not collected. Hyper-V depends on WinRM collection: `infra_virtualization` alone runs only the WinRM queries needed for Hyper-V
hosts (no `422 feature_dependency`, consistent with phase 4).

### 9.2 Settings keys (selection)

`infra_collect_threads_winrm` (8), `infra_collect_threads_vsphere` (4), `infra_auth_backoff_enabled` (true),
`infra_ntlm_allowed` (false), `infra_winrm_https_only` (true), `infra_ipmi_allowed` (false),
`infra_unknown_on_collection_failure` (true), `infra_maintenance_follows_host` (true), `infra_forecast_days` (14),
`infra_capacity_retention_days` (730), `infra_inventory_change_retention_days` (30), `infra_vm_autopromote_cap`
(200, reason: a mistaken rule must not create thousands of devices); **[rev 2]** `infra_inventory_removed_retention_days`
(30), `ws_subscription_max_ids` (5 000), `infra_user_sql_allowed` (false), `templates_auto_upgrade` (false), `dashboards_max_per_user`
(100).

### 9.3 API (sketch; normative shapes go to api.md when scheduled)

- **[rev 2]** `GET /api/infra/kinds` — query kinds, their field schemas and safety classes (read).
- **[rev 2]** Service templates through the existing `/api/device-templates` routes (`schema` field tells them apart);
  `POST /api/device-templates/import` (admin; returns the safety summary first with `dry_run: true`),
  `GET /api/device-templates/{id}/export`.
- **[rev 2]** Bindings: `GET /api/devices/{id}/bindings`, `POST /api/devices/{id}/bindings` (`{template_id, params,
  dry_run}` → preview or create), `PATCH /api/bindings/{id}` (params, state), `GET /api/bindings/{id}/upgrade`
  (preview), `POST /api/bindings/{id}/upgrade`, `DELETE /api/bindings/{id}?sensors=keep|pause|delete`.
- **[rev 2]** Views: `GET /api/bindings/{id}/views/{view}?filter=&sort=&cursor=`, aggregated
  `GET /api/views?template=&view=&group_id=&cursor=`.
- **[rev 2]** Dashboards: § 5.7.
- `GET/PUT /api/devices/{id}/infra/methods`, `GET/PUT /api/groups/{id}/infra/methods` — method choice + effective
  (with origin, like `effective_snmp`).
- `GET /api/devices/{id}/infra/collection` — per source: last success, last error step, back-off until.
  `POST …/collection/retry`.
- `GET /api/devices/{id}/infra/sets`, `PATCH /api/infra/sets/{id}` (rules, max, missing policy),
  `POST /api/infra/sets/{id}/sync`, `GET /api/infra/sets/{id}/instances`, `POST …/instances/{key}/monitor|ignore`.
- `GET /api/infra/objects?source_device_id=&type=vm&q=&cursor=` (VM list), `POST /api/infra/objects/{id}/promote`,
  auto-promote rules `GET/PUT /api/infra/sources/{device_id}/promote-rules`.
- `GET /api/infra/relations?device_id=`; `PUT /api/devices/{id}/infra/relations` (manual `managed_by` /
  `hosts_app`).
- `GET /api/infra/capacity?scope=&range=` (series + forecast). Revision 1's `GET /api/infra/hardware` and
  `GET /api/infra/apps/{kind}` are dropped (template views instead).
- `POST /api/discovery/ad-import/preview`, `POST /api/discovery/ad-import`; `POST /api/infra/sources/{id}/import`
  (vCenter hosts).
- Connection profiles: kinds added to the existing endpoints; tests per kind (WinRM: `Identify` → auth → one
  Enumerate of `Win32_OperatingSystem`, steps reported; vSphere: login + `CurrentTime`; Redfish: service root →
  auth → `Systems`; DB: connect + `SELECT 1` + privilege check; exporter: GET + parse) — read-only, nothing pinned
  by a profile test (as 1.6.0).
- WebSocket: `infra.collection` (status changes), `infra.inventory` (debounced object changes),
  `config.changed` entities `infra_set`, `infra_relation`, `node_credential`; **[rev 2]** `binding`, `dashboard`
  (only to users who can see it), `templates.reloaded` (exists), `infra.instances` (debounced per binding).

### 9.4 Migration sketch (one migration per slice that needs it; numbers per § 10.4)

1. Foundations: `sensors_type_check` + the 9 types; `devices.infra_kind`; `device_class` additions;
   `dependency_mode` CHECK + `infra`; tables `infra_instance_sets`, `infra_instances`, `infra_relations`,
   `infra_objects`, `node_credentials`, `infra_collection_state`; events kind CHECK + `infra_sync`,
   `infra_collection`, `infra_attr_change`, `infra_binding_version`; method override columns on groups/devices
   (`infra_method_*` text DEFAULT `inherit`); **[rev 2]** `template_bindings`; `infra_instance_sets.binding_id`.
   Builder slice: `dashboards`, `dashboard_revisions` (+ `kiosk_screen_dashboards`, `kiosk_screens.rotation_s`). Teams
   slice: `teams`, `team_members` exactly per scoped-permissions § 9.1.
   **[2.1] As contracted** (data-model § [teams-T], § [dash-D1], § [infra-F0]): three migrations chained
   `0031_infra_teams` → `0032_infra_dashboards` → `0033_infra_foundations` (provisional numbers, § 10.4). Teams come
   first because `dashboards.team_id` references `teams`. F0 holds bindings, instance sets / instances, node
   credentials, collection state, `devices.infra_kind`, the per-source sensor types and the new event kinds;
   `infra_relations` and `infra_objects` move to the S1 migration (no F0 code uses them), and the method-override
   columns to S3.
2. Capacity aggregate (Timescale continuous aggregate or fallback table) — created in `db/timescale.py`
   bootstrap, not in Alembic (as today).
- Plain DDL, idempotent, both DB modes; `downgrade()` drops the new tables/columns and deletes sensors of the new
  types (history rows age out), like `0006`/`0007` did for their passive types. Upgrade changes nothing for
  existing devices (all toggles OFF, all columns default/NULL).

### 9.5 Assistant (later, optional)

Read-only tools `infra_server_summary`, `infra_vm_find`, `infra_capacity_forecast`, gated by the `assistant` toggle
and the area toggle, through the existing redaction and audit.


---

## 10. Slicing, team plan, integration with the network line

### 10.1 Slices (order confirmed by the owner 2026-12-02)

Principle: the shared machinery first, then one product per slice in the order the owner can test it, each slice
delivering templates + views + a dashboard. The dashboard builder runs from the start because it needs nothing from
infrastructure (it serves network sensors on day one). Effort: S ≈ 1–2 weeks, M ≈ 3–4, L ≈ 5–8 for the slice's
owner developer, before QA hardening.

| # | Slice | Contents | Depends on | Effort | Tests / simulators | Real-environment stop (§ 11) |
|---|---|---|---|---|---|---|
| F0 | **Foundations** | collector framework + session cache, query-kind registry, template `schema: 2` loader (queries, variants, sets, rollups, views, dashboards, params, safety classes, deny-lists), bindings + dry-run preview + upgrade preview, instance-set sync with attribute refresh, view engine, per-source sensor types (CHECK), `infra_kind`, `node_credentials` + new profile kinds, toggles, auth back-off, collection-status sensor, server page skeleton with *Views* and *Bindings* tabs, template import / export with safety summary | — | L | unit: loader validation (table-driven, every error message), variant selection, sync rules, compute ops, back-off; migration in both DB modes; schema-1 identity test | — |
| D1 | **Dashboard builder** | `dashboards` / `dashboard_revisions`, API, batch data endpoint, widget types over existing sensors and selectors, built-in Overview = today's page, personal dashboards, variables, import / export, phone + RTL, live updates | — (views widget after F0) | L | E2E: Overview identical to today (he/en, phone), editing, concurrency 409, visibility | owner tries it on the network side |
| T | **Teams foundation** (membership only, admin-managed) | `teams`, `team_members` per scoped-permissions § 9.1, local / LDAP / OIDC membership refresh at login, Teams screen, team dashboards | D1 | M | LDAP / OIDC simulators exist (`tests/sim/ldap`, OIDC sim) | — |
| S1 | **VMware** | pyVmomi collector (`vsphere` kind), incremental inventory, `vmware_vcenter` / `vmware_esxi_host`, VM list + promote, `dependency_mode = infra`, maintenance-mode follow, "VMware overview" dashboard | F0 | L | **vcsim** (govmomi, Apache-2.0) in CI only, variants 7.x / 8.x | vCenter |
| S2 | **NetApp** | `rest_get` kind with basic login, `netapp_ontap` template, capacity forecast, "NetApp cluster" dashboard | F0 | M | recorded ONTAP REST responses per version (9.8, 9.12, latest), static mock server | NetApp |
| S3 | **Windows servers (WinRM)** | WS-Man client (Kerberos / NTLM / certificate / Basic over HTTPS), kinds `wmi_class`, `perf_counter`, `event_log`, `wmi_method_read`, `service_state`, `process`; `windows_server`, `windows_app_generic`; GPO + WMI-ACL setup guide and read-only script; AD computer import | F0 | L | **WS-Man simulator** (`tests/sim/winrm/`, canned Enumerate/Pull), Kerberos against `tests/sim/kdc` | Windows servers |
| S4 | **Failover Cluster** | `windows_failover_cluster` (`root\MSCluster`), cluster service device, `member_of` relations, cluster events, "Failover cluster" dashboard | S3 | M | WS-Man sim with MSCluster responses | failover cluster |
| S5 | **SQL Server** | `sql_query` kind (pytds; PostgreSQL/MySQL engines follow later), statement checker, `mssql_instance` (standalone, named, FCI via S4, AG), per-version variants, "SQL Server instance" dashboard | F0 (S3 for services, S4 for FCI) | M | SQL Server Linux containers per major version in a nightly CI job (large images, not on the dev box), protocol stub for unit tests | SQL Server |
| S6 | **Exchange** (option A) | `ldap_read` kind, `exchange_server`, `exchange_org` (service device), DAG / database / copy views, probes, "Exchange organisation" dashboard | S3, S4 | M | WS-Man sim + LDAP sim with Exchange configuration-NC fixtures | Exchange SE |
| S6b | **Exchange management cmdlets** (approved, OFF by default) | PSRP collector (`pypsrp`), `mgmt_cmdlet` kind, Exchange allow-list, custom-role setup script, connection test | S6 | M | recorded PSRP exchanges; lab only for the real endpoint | Exchange SE |
| S7 | **SharePoint** | `sharepoint_server`, `sharepoint_farm` (plain read paths, § 4.7.7), "SharePoint farm" dashboard | S3, S5 | M | WS-Man sim, HTTP mock, SQL fixtures | SharePoint SE |
| S8 | **Custom script sensor** (approved, local files only) | script runner (sidecar / service identity), contract parser, approvals, limits | F0 | M | unit: Nagios / JSON parsing, limits, masking; runner isolation test (cannot read the data dir) | owner's engineer tries his scripts |
| later | hardware (Redfish + SNMP instance sets), Linux (SSH / SNMP / exporter), AD / DNS / DHCP, Hyper-V, PostgreSQL / MySQL, other storage vendors, web sites, IPMI (OFF), SMI-S, WMI over DCOM | as revision 1 | F0 (+ S3 for Windows-based ones) | S–L each | as revision 1 | as equipment allows |

Each slice: backend + frontend + QA E2E specs in he (RTL) and en, phone width, docs (contract sections + a Hebrew
how-to for the account setup), and "feature OFF by default" verified by an upgrade test.

### 10.2 Who does what (second team: architect, two backend, one frontend, one QA)

| Period | Architect | Backend 1 | Backend 2 | Frontend | QA |
|---|---|---|---|---|---|
| F0 + D1 | F0 / D1 contract sections; lab verification plan (§ 12) | F0 collector, kinds registry, sync, view engine | F0 loader, bindings, profiles; D1 API and batch data | D1 builder UI, Overview parity; server page skeleton | simulators: vcsim harness, ONTAP mock, WS-Man sim skeleton; D1 E2E |
| after F0 | S1–S2 contracts; S6b custom-role and lab plan | S1 VMware | S2 NetApp, then S3 Windows | Views tab, VM list, VMware / NetApp dashboards; T Teams screen | S1 / S2 E2E, real-environment stop scripts |
| next | S3–S5 contracts | S5 SQL Server (statement checker) | S3 → S4 Failover Cluster | Bindings / upgrade preview UI, import / export, template dashboards | S3–S5 E2E |
| next | S6 / S7 contracts | S7 SharePoint | S6 Exchange (+ S6b if chosen) | Exchange / SharePoint dashboards, phone polish | S6 / S7 E2E |

Parallel after F0: S1 and S2 are independent; S3 can start as soon as Backend 2 finishes S2 (or in parallel with a
smaller S2 scope); D1 and T run beside all of them. The critical path is F0 → S3 → S4 → S6.

### 10.3 What is shared with the network line (integration points)

| Shared piece | Risk | Rule |
|---|---|---|
| `sensors_type_check` and `ux_sensors_event_type` (rewritten by every migration that adds a type) | two lines each rewriting the full list | the line that merges second includes the other's types; a unit test compares the CHECK with `SENSOR_TYPES_ORDER` |
| events kind CHECK, feature registry (`services/features.py`), prefs whitelist, connection-profile `KINDS` | merge conflicts, silent loss of a value | append-only, one line per value; reviewers of both lines check |
| alert engine: rule scope (1.8.0 `[scope]`: sensor types, groups, devices, sensors), grouping, send log, noise | new sensor types must be selectable in rule scope; collection-status sensor must group correctly | infra types registered in the same type list the scope UI reads; F0 E2E covers a grouped collection failure |
| template library loader (`templates/library.py`) | schema 2 must not change schema-1 behaviour the network line relies on | schema-1 identity test stays green on both lines; schema-2 code paths only behind `schema: 2` |
| `Dashboard.tsx`, kiosk, `/ws` | the builder replaces the home page | `dashboards` OFF = old component; network-line changes to the old page are ported into the Overview definition |
| `api.md` / `data-model.md` / `architecture.md` | concurrent edits | infra sections tagged `[infra-…]`, appended; no edits to network sections without the network architect |
| i18n files | conflicts | infra strings in their own namespace file |
| proposed: alert-rule scope by template (`origin = template:<id>`) | contract change on the network side | proposed to the network architect; not required for the first slices |

### 10.4 Migration numbering

- `rel-1.8.0` ends at `0027_backup_run_report` (verified: `git ls-tree origin/rel-1.8.0`). `rel-1.9.0` currently has
  its own `0025_phase4_aws_connections`, which the network line renumbers when the branches meet (as
  `0025_rule_scope.py` on `rel-1.8.0` states). 1.8.1 may add one more.
- Infra migrations carry the next free number above **main's head at the infra branch's last refresh**, named
  `00NN_infra_<slice>.py`. At every refresh from main, the infra branch renumbers its own unreleased migrations
  (file name, `revision`, `down_revision`) to follow main's new head. Released migrations are never renumbered.
- One migration per slice that needs one; plain DDL, idempotent, both DB modes; `downgrade()` drops the slice's
  tables / columns and deletes sensors of its new types (history ages out), as `0006`/`0007` did.
- **[2.1] Numbers now** (main = 1.8.0, head `0027`; `rel-1.8.1` has no migration yet as of 2026-12-02 but is expected
  to add `0028` and possibly more): T `0028_infra_teams`, D1 `0029_infra_dashboards`, F0 `0030_infra_foundations`.
  When 1.8.1 reaches main with N migrations, the merge of main into `infra` renumbers them to `0028+N` …, keeping
  their order, in one commit by the architect. Tests never hard-code the numbers (they look revisions up by slug).
  An infra build given to the owner before its slice is released runs on a throw-away database.
- **[1.8.1 merge]** 1.8.1 added 3 (`0028_security_181`, `0029_config_mask_rev`, `0030_dropped_sources`): the
  infra chain is now `0031_infra_teams` … `0041_infra_sharepoint` (+3, same order); S8 takes `0042`.

### 10.5 Branch strategy and version numbers

- Create a long-lived **`infra`** branch from `main` **after 1.8.0 is merged** to main.
- Slice work happens on short branches from `infra` and is merged into `infra` by pull request with QA green.
- After **every network release** reaches main (1.8.1, 1.9.0, …), merge `main` into `infra` (merge, not rebase:
  the infra team's history stays intact), renumber unreleased infra migrations (§ 10.4), run the full suite.
- When a slice (and everything before it on `infra`) is accepted by the owner, it gets the next version number from
  the release owner at that moment, a release branch is cut from `main`, `infra` is merged into it, and the release
  follows the usual process. Version numbers are not reserved in advance; the network line keeps 1.8.1 and 1.9.0.
- A slice whose feature toggle is OFF can be released early (dark) if the release owner prefers smaller merges; the
  owner rule "OFF by default" makes that safe.

### 10.6 Risks

| Risk | Mitigation |
|---|---|
| WMI read rights for non-admins differ by Windows version / hardening baseline | lab verification per class before a slice is done; the bind preview lists each query as ok / access denied with the right to grant |
| Exchange / SharePoint data behind cmdlets only | option A first; option B only if chosen (§ 4.6); SharePoint without cmdlets |
| User-authored templates reading too much | safety classes, deny-lists, bound-host only, import safety summary, admin-only, audit (§ 4.10, § 8.10) |
| Version drift of monitored products | variants by detected version, per-variant `verified`, re-detection daily (§ 4.3.1) |
| Kerberos from the container (DNS, SPN, clock, realm) | clear test steps, NTLM / certificate fallbacks, KDC sim in CI |
| pyVmomi synchronous + large inventories | dedicated thread pool, incremental `WaitForUpdatesEx`, property specs limited to what templates read |
| Alert floods from instance sync or collection failure | § 3.4 rules, § 7.5 collection-status design, 1.7.0 debounce, 1.8.0 grouping |
| WebSocket volume with many more sensors | **[2.1]** server-side subscription is part of D1 (§ 5.6; api.md § [dash-D1] WebSocket): a socket that opts in (`filtered`) receives value-only `sensor.update` frames only for the sensors / devices it subscribed; status changes always reach every socket; sockets that never opt in behave as today. The F0 load harness measures frames per socket with and without the filter. The full gain on the network pages needs the network line to adopt the subscription in the tree and lists (a later network-line change, § 10.3) |
| Two lines editing shared contracts | § 10.3 rules, merge of main into infra after each release |
| Teams built before scoped permissions diverge from its design | tables exactly per scoped-permissions § 9.1, reviewed by its owner (§ 5.3) |
| Overlap with 4c certificates | single owner of `tls_cert` (§ 2.7) |
| Rule (b) is a standing maintenance cost: every vendor release can need new variants, and most versions cannot be tested on real equipment | `coverage_date` per template, review at each template version, recorded fixtures per version, "supported" and "verified" shown separately |
| Rule (a) on one server has a ceiling | honest measured numbers from the F0 harness, visible degradation, scale-out path kept open (§ 3.9); **[2.1]** a measured ceiling below the design target goes back to the owner before S1 starts (D20) |

---

## 11. Real-environment test stops (the owner's test equipment)

This is the only section that names the owner's own environment. The design above is generic; these are the places
where a slice is tried on real equipment before it is declared done.

| Equipment (owner, 2026-12) | Version | Slice | What is verified there | Notes |
|---|---|---|---|---|
| VMware vCenter | 7.0.3 | S1 | Read-only role at the chosen scope, inventory, perf, snapshots, HA/DRS, maintenance follow | 7.0 is past end of general support since 2025-10-02 but **vendor-supported until the end of technical guidance, 2027-04-02** (S1 decision 6, owner 2026-12-03; secondary source), so the real test target is a supported version until then; 8.x / 9.x are covered by vcsim only |
| NetApp ONTAP | 9.12 | S2 | `readonly` role over REST, aggregates / volumes / SnapMirror / EMS | REST available on 9.12; ZAPI not used. **[S2, 2026-12-03]** 9.12.1 is in NetApp's **limited** support until 2028-02-28 (vendor KB; full support ended 2026-02-28), so it is a **vendor-supported** test target under S1 decision 6; script: `docs/dev/infra-s2-stop.md` (S2-Q3) |
| Windows servers | not yet known | S3 | GPO + read ACEs, each WMI class as non-admin, Kerberos | versions unknown; affects only the "verified" marks |
| Windows Server Failover Clustering | not yet known | S4 | `root\MSCluster` with `Grant-ClusterAccess -ReadOnly` + namespace ACE, as non-admin | confirms the unverified rights claim of § 4.7.4 |
| Microsoft SQL Server | **unconfirmed** (owner: "2025 if it exists"; 2025 exists, GA 2025-11-18, but the installed version is not confirmed) | S5 | least-privilege login, DMV variants for the detected version, AG / FCI if present | other versions via containers / lab |
| Exchange Server | Subscription Edition (on-premises) | S6, S6b | option A data on SE; the cmdlet endpoint and the custom role (S6b) | 2016 / 2019 not verified on real equipment |
| SharePoint Server | Subscription Edition (on-premises) | S7 | plain read paths (§ 4.7.7) | 2016 / 2019 not verified on real equipment |
| HPE iLO (already monitored by SNMP with the `hpe_ilo` template) | — | later hardware slice | Redfish read-only user | from revision 1 |

---

## 12. Verification register

"Verified" means checked in this revision against the source named (code in this repository, or vendor documentation
fetched on 2026-12-02). "Unverified" means recollection or inference, to be checked in the slice's lab work before
the slice is declared done. Revision-1 statements in § 2 that are not listed here are unverified unless they cite
code.

| Claim | Status | How / source |
|---|---|---|
| Device templates: YAML library, user dir override, reload, admin-only user-template save | verified | `templates/library.py`, data-model § [2b-2], `api/assistant_features.py:366` |
| Fixed dashboard and its endpoint; kiosk fixed widget set | verified | `api/dashboard.py:16`, `pages/Dashboard.tsx`, data-model § [3] NOC kiosk screens |
| Rule scope by sensor types / groups / devices on 1.8.0; migration head 0027 | verified | `git show origin/rel-1.8.0:…/0025_rule_scope.py`, `git ls-tree` |
| `sensors.origin = template:<id>` | verified | `models/inventory.py:141`, data-model § [template-switch] |
| Teams exist only as a design | verified | `docs/scoped-permissions.md` status line and § 1.1 |
| `Get-MailboxDatabaseCopyStatus`: on-prem only, Exchange 2010–SE, all copies when no parameter, RBAC needed | verified | Microsoft Learn cmdlet reference |
| View-Only Organization Management = View-Only Configuration + View-Only Recipients | verified (2013 documentation) | Microsoft Learn, Exchange 2013 help pages; for 2016/2019/SE unverified |
| Exchange 2007 did not ship the Exchange 2003 WMI providers | verified | Microsoft Learn, Exchange 2007 developer docs |
| "Exchange removed almost all WMI in 2013" | unverified (no source found) | conclusion unaffected |
| DAG is an `msExchMDBAvailabilityGroup` object storing membership; some DAG properties only in the cluster database | verified | Microsoft Learn, *Manage database availability groups* |
| Database copy objects in AD, activation preference attributes, mounted-state and replication counters on 2016+/SE | unverified | lab on SE |
| `MSExchange Replication` CopyQueueLength / ReplayQueueLength counters | verified for Exchange 2007 only | Microsoft Learn previous-versions |
| Exchange remote PowerShell endpoint behaviour on SE; pypsrp against it; custom role from View-Only Configuration with those cmdlets | unverified | lab on SE (S6b) |
| SharePoint cmdlet names and their rights; config-DB SQL unsupported; Health Analyzer over HTTP | unverified (recollection) | lab on SE |
| `Grant-ClusterAccess -ReadOnly` gives read-only cluster access (default level) | verified | Microsoft Learn cmdlet reference |
| That this grant is what non-admin `root\MSCluster` WMI reads need | unverified (community and third-party guides only) | lab |
| SQL Server 2025 GA 2025-11-18 | verified | Microsoft SQL Server blog, lifecycle page |
| SQL DMV oldest versions, permission split in 2022, VIEW SERVER STATE implying VIEW DATABASE STATE, version 17 for 2025 | unverified (recollection) | CI containers per version + lab |
| ONTAP predefined roles include `readonly`; predefined roles immutable; custom read-only REST role pattern | verified | NetApp ONTAP REST docs |
| ONTAP REST from 9.6; Basic auth per request | 9.6: verified by the per-version doc sites; Basic auth: unverified | **[S2]** paging (`max_records`, `_links.next.href`, default 10 000 records, `return_timeout` 0–120 s, default 15 s) seen only in search-result extracts of NetApp's REST documentation (docs.netapp.com answers 403 here) — unverified in full; ONTAP mock + 9.12 stop (architecture § IT.7.13) |
| vSphere `WaitForUpdatesEx` incremental sync; one waiter per PropertyCollector (govmomi) | verified | VMware programming guide, govmomi docs |
| vCenter Read-only role privilege list; REST lacks perf / snapshots / hardware health | unverified | (the vSphere 7 date: see the lifecycle rows below) |
| WinRM `Identify` unauthenticated; vSphere `vimServiceVersions.xml` unauthenticated | unverified | |
| **[2.1]** Windows Server lifecycle: 2016 extended end 2027-01-12; 2019 extended end 2029-01-09; 2022 mainstream end 2026-10-13, extended end 2031-10-14; 2025 mainstream end 2029-11-13, extended end 2034-11-14 | **verified** 2026-12-02 | Microsoft Lifecycle pages `learn.microsoft.com/en-us/lifecycle/products/windows-server-2016` (… `-2019`, `-2022`, `-2025`); end times are given in UTC (06:59:59 of the following day) |
| **[2.1]** SQL Server lifecycle: 2016 extended end 2026-07-14 (paid ESU to 2029-07-17); 2017 extended end 2027-10-12; 2019 mainstream end 2025-02-28, extended end 2030-01-08; 2022 mainstream end 2028-01-11, extended end 2033-01-11; 2025 start 2025-11-18, mainstream end 2031-01-06, extended end 2036-01-06 | **verified** 2026-12-02 | Microsoft Lifecycle pages `…/lifecycle/products/sql-server-2016` … `sql-server-2025` |
| **[2.1]** Exchange Server lifecycle: 2016 and 2019 extended end 2025-10-14; Subscription Edition in support since 2025-07-01 (Modern Lifecycle, no fixed end) | **verified** 2026-12-02 | Microsoft Lifecycle pages `…/exchange-server-2016`, `…-2019`, `…/exchange-server-subscription-edition` |
| **[2.1]** SharePoint Server lifecycle: 2016 and 2019 extended end 2026-07-14; Subscription Edition in support since 2021-11-02 | **verified** 2026-12-02 | Microsoft Lifecycle pages `…/sharepoint-server-2016`, `…-2019`, `…/sharepoint-server-subscription-edition` |
| **[2.1]** vSphere lifecycle: 7.0 end of general support 2025-10-02 (technical guidance to 2027-04-02 — **counted as vendor support, S1 decision 6, 2026-12-03**); 8.0 general to 2027-10-11 (technical-guidance end not known); 9.0 to 2027-09-17; 9.1 (released 2026-05-12) to 2028-08-12 | **unverified at the vendor** (Broadcom lifecycle page answered HTTP 403); secondary source only | endoflife.date `api/vcenter.json`, `api/esxi.json` (read 2026-12-02); vendor check is F0 task F0-14 |
| **[2.1]** ONTAP release support windows (9.12.1 → 2026-02-28 … 9.19.1 → 2029-07-31; meaning of the end date not stated) | **[S2] verified at the vendor, 2026-12-03** (read through a page summariser; S2-08 re-reads it and F0-14 signs it off): the dates are the end of **full** support; limited and self-service ends per release are in the same table | NetApp KB *What are the ONTAP Software Version Support dates* (`kb.netapp.com/on-prem/ontap/Ontap_OS/OS-KBs/…`); policy terms: NetApp KB *What are the Software Version Support Definitions*; table copied into architecture § IT.7.7 |
| Design target "≈ 20 000 sensors / ≈ 250 rows/s on one 8-vCPU server" | estimate, not measured | F0 load harness |
| Library licences (pyVmomi Apache-2.0, pypsrp / pyspnego MIT, python-tds MIT, …) | unverified in this round (recollection, revision 1) | checked when pinned; list in architecture § IT.5 |
| **[2.1]** Dashboard layout libraries: `react-grid-layout` 2.4.0 MIT (published 2026-12-01), `gridstack` 14.1.1 MIT (2026-11-17), `@dnd-kit/core` 6.3.1 / `@dnd-kit/sortable` 10.0.0 MIT (2024-12); no RTL or keyboard support found in the `react-grid-layout` / `gridstack` READMEs | **verified** (registry metadata and README text) 2026-12-02; `gridstack`'s `rtl` option **unverified** | `registry.npmjs.org/<package>`; not used (D19: own implementation) |

---

## 13. Owner decisions of 2026-12-02 (the former open questions)

All questions of this revision were answered by the owner on 2026-12-02. They are written into the sections named
below; this table is the summary.

| # | Topic | Decision | Where |
|---|---|---|---|
| D8 (Q1) | Slice order | **Confirmed:** F0 Foundations → S1 VMware → S2 NetApp → S3 Windows → S4 Failover Cluster → S5 SQL Server → S6 Exchange → S7 SharePoint; dashboard builder (D1) and teams (T) in parallel from the start | § 10.1 |
| D9 (Q2) | Management cmdlets | **Option B approved for Exchange only:** A (no cmdlets) always available, plus the code-shipped `Get-*` list against Exchange's own remote endpoint; OFF by default; opted in per device; custom minimal role (not View-Only Organization Management); the connection test warns when the account has more rights than needed. Nothing for SharePoint | § 4.6, § 4.7.7 |
| D10 (Q3) | Template authoring | Admins author from scratch, import and export; R1 (read-only-by-protocol) kinds only; user SQL behind a separate switch, OFF by default; no user commands or cmdlets; deny-lists for secret-bearing properties; queries only to the bound device's own host; safety summary before saving an import; community templates only on explicit import | § 4.10 |
| D11 (Q11) | Script sensor | **Approved, conservative form:** files an OS administrator places in a directory the application cannot write; run locally under a separate runner identity; OFF by default; admin only; audited; Nagios-plugin-compatible contract. **Not approved:** scripts pasted in the web UI; scripts run on targets (to be revisited later with real examples) | § 4.11 |
| D12 (Q4) | Teams | Build the teams tables now, exactly as scoped permissions defines them; admin-only management; a team is membership only for now | § 5.3 |
| D13 (Q5) | Existing dashboard | Built-in read-only "Overview" that users can duplicate; each user picks his default dashboard (account preference); builder OFF = nothing changes | § 5.8 |
| D14 (Q6) | Sharing and kiosks | An admin can mark a dashboard "shared with everyone" (read-only for others, duplicable); an admin chooses any dashboard for each kiosk screen, or a rotation between several dashboards with a configurable interval; the kiosk keeps its screen scope, hides addresses, is read-only | § 5.3, § 5.11 |
| D15 (Q7) | Template upgrades | Manual with preview by default; optional setting (OFF) to auto-apply upgrades that only add things; any change or removal always waits for approval; a user-edited copy is never overwritten; applies to device (switch) templates too | § 4.8 |
| D16 (Q8) | Dashboards in templates | Copied to the user, who chooses personal / team / shared at apply time; not live-linked; one dashboard serves several devices through a device variable | § 5.9 |
| D17 (Q10) | VMs | Inventory list + manual promote, plus promotion rules (folder / tag / name pattern), rules OFF by default; alerts on the inventory itself without promoting; a VM deleted in vCenter is marked "no longer exists", not removed at once; same principle for SQL databases and NetApp volumes | § 3.6 |
| D18 (Q9 replaced) | Size and versions | Replaced by product rules (a) "support any size" and (b) "all vendor-supported versions, never a specific version" | "Product rules", § 3.9, § 4.3.1, § 4.7 |
| D19 (walk-through) | Dashboard editor | **[2.1]** Drag to move and resize from the first version, on desktop **and** phone ("drag in both modes"); keyboard and buttons remain as alternatives. Architect's choice of approach: own pointer-events implementation on a CSS grid, no new npm package | § 5.10, architecture § IT.2.6 |
| D20 (walk-through) | Scale-out | **[2.1]** Scale-out beyond one server stays a later slice; if the F0 load harness measures a one-server ceiling below the design target, the decision returns to the owner before S1 starts. *Status 2026-12-02:* smoke run only (small profile, dev container). **2026-12-03 (owner):** S1 starts without the reference run; the run is deferred, no date | § 3.9, § 10.6 |

Carried over from revision 1 with unchanged recommendations (no answer needed unless the owner disagrees):
end-to-end mail-flow probe allowed as an opt-in per check; host maintenance mode counts as a NetworkMonitor maintenance
window (ON, with an off switch); certificates built once, shared with phase 4c; Windows account model = one non-admin
domain account per tier through a GPO, Kerberos only.

Still unknown, and not a design question: the owner's exact Windows Server and SQL Server versions and the size of
his environment. They affect only what is marked "verified on real equipment" (§ 11), not the design.
