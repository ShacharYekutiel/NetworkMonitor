# Infrastructure monitoring — design notes

> **Design for later — not scheduled; not part of the roadmap.**
> The owner decided (2026-11-29) to finish the network part first. This document is kept ready for later. It
> proposes **no version numbers and no position in the release order**; § 9 gives only a relative order among
> its own slices. `docs/roadmap.md` is intentionally not changed. Nothing here is a contract yet: when the work is
> scheduled, the normative parts move into `data-model.md` / `api.md` / `architecture.md` as usual (conventions),
> and the open questions of § 10 must be answered first.

"Infrastructure monitoring" / "ניטור תשתיות": servers (Windows, Linux), virtualization (VMware vCenter / ESXi,
Hyper-V), storage arrays, server hardware (HPE iLO, Dell iDRAC, generic Redfish / IPMI) and services /
applications (Active Directory, DNS, DHCP, databases, Exchange / mail flow, certificates, internal web sites,
Windows services, scheduled tasks). The owner chose all five areas. He has not yet decided how the system may
connect to servers, so both **agentless** collection and an **optional agent** are designed, compared honestly
(§ 2.9) and selectable **per group and per device**.

Baseline written against branch `rel-1.9.0` (release 1.9.0, migration head `0025_phase4_aws_connections`). File
references are to that tree.

## Owner rules this design follows

| Rule | Where it is met |
|---|---|
| Every separate feature behind its own toggle, **OFF by default** (also after an upgrade) | five toggles, one per area (§ 8.1) |
| The system **never changes** the configuration of monitored systems; read-only queries only | fixed query catalog (§ 2.1), no remote shell / PowerShell / method that writes (§ 7.3) |
| Least privilege; define exactly which accounts and rights are needed; **no domain admin** (a broad workstation-admin account was flagged as a risk in a past review) | § 2.2–2.8 privilege tables, § 7.1 |
| Never store or display secrets: AES-GCM at rest, write-only | credentials live in connection profiles (1.6.0) and new node credential rows, same sealing (§ 3.7, § 7.5) |
| Credentials per group and device: inherit / manual / profile | new profile kinds on the 1.6.0 resolver (§ 3.7) |
| "Always offer all the options and let the user choose"; do not assume one organisation's layout or vendor | every method per area is selectable per group/device (§ 2.10); vendor-neutral catalogs; Kerberos, NTLM, certificate and Basic-over-HTTPS all offered |
| Every user preference in the account (`useAccountPref`) | § 5.10 |
| Hebrew RTL + English, phone widths | § 5.9, § 5.11 |
| Security baseline: RE2, `netguard` at save + egress guard at connect for admin-supplied hosts, roles, audit | § 7 |
| Protections ON by default with an off switch | § 7.8 table |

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

Production note: the owner's production already has a device whose name marks it as an iLO management interface,
monitored by SNMP with the `hpe_ilo` template. Hardware monitoring therefore starts from a working baseline.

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
8. **Views**: a server page (the device page today is network-oriented: Ports tab, faceplate), hypervisor /
   cluster views, VM list, storage capacity, hardware health, application health pages.
9. **Discovery sources**: AD computer import, vCenter inventory import, credential probing for WinRM / Redfish.
10. **Templates** for Windows / Linux / ESXi / storage / applications on the new methods.

---

## 2. Collection methods

### 2.1 Common model: collectors, sources and the query catalog

- A **source** is a collection method: `snmp` (exists), `winrm`, `ssh`, `exporter`, `vsphere`, `redfish`, `ipmi`,
  `storage_api`, `smis`, `db`, `probe` (SMTP/IMAP/LDAP/DNS-SRV synthetic checks).
- A **query** is an entry of a **code-shipped, versioned catalog** (`backend/netmon/infra/catalog/<source>/*.yaml`,
  loaded with `yaml.safe_load` like the template library). Each query has an id (e.g. `win.disks`,
  `linux.filesystems`, `vsphere.vms`, `redfish.power`), the exact remote request (a WQL class + property list, a
  fixed SSH command, a Redfish path, a SQL statement, a vSphere property spec), a parser, the instance key, and the
  channel definitions (key, unit, default thresholds).
- **Only catalog queries are ever sent.** Users cannot add WQL, shell commands or SQL; there is no "custom
  command" sensor. Read-only HTTP sources (Redfish, exporters, storage REST) additionally allow a user-defined
  *read* (a Redfish path / a metric name / a JSON pointer) because a GET cannot change anything — still RE2 and
  length-validated, still behind the egress guard.
- **No user input reaches the remote side** except the host and the credentials: a query always fetches the whole
  set (all services, all filesystems) and the collector filters locally by instance key. This removes WQL / shell /
  SQL injection as a class (§ 7.3).
- A **collector** (`netmon.infra.collector`) owns connections per (device, source): one session, single-flight per
  query, result cached for `min(interval of the sensors that use it) / 2` (bounded 10–300 s). Every sensor of that
  device and query reads the cached snapshot. So 30 service sensors on a server cost **one** WinRM Enumerate per
  interval, not 30. The scheduler stays sensor-based (§ 3.1).
- Per target: at most one concurrent session per source (setting, protection), a per-source global concurrency
  limit, and **authentication back-off** (§ 7.6) so a wrong password never locks an account out.

### 2.2 Windows servers

| Method | Protocol / port | Library (free) | Auth options | Depth | Recommendation |
|---|---|---|---|---|---|
| **WinRM, WS-Management CIM Enumerate** (no shell, no PowerShell) | HTTPS **5986** (default); HTTP 5985 with Kerberos/NTLM message encryption as an option | `pypsrp` (MIT) for its `WSMan` transport, or a thin async WS-Man client on httpx + **`pyspnego`** (MIT); `pywinrm` (MIT) only as a fallback | **Kerberos** (gssapi on Linux / container, SSPI on native Windows via pyspnego), **NTLM** (pure Python; off by default, § 7.8), **certificate** (client cert mapped to a local account), **Basic over HTTPS** (local accounts; requires the admin to enable Basic on the WinRM service) | full: CPU, memory, disks/volumes, services, processes, uptime/last boot, NICs and counters, event log errors, pending reboot, scheduled tasks, Hyper-V, cluster, DHCP, DNS, AD replication classes | **default for Windows** |
| `windows_exporter` scraping (agent option, § 2.9) | HTTPS/HTTP **9182** | own Prometheus text parser (or `prometheus_client` parser, Apache-2.0) | TLS + Basic (exporter web config), or mTLS | very good for metrics; services and scheduled tasks via collectors; event log only as counts | offered per device/group |
| SNMP (Windows SNMP service) | UDP 161 | existing | community / v3 is **not** offered by the Windows service (v1/v2c only) | CPU, memory, disks, interfaces, uptime; services only as names (`svSvcTable` LanMgr MIB) | exists; deprecated by Microsoft (Feature on Demand); keep as an option, never recommended |
| WMI over DCOM | TCP 135 + dynamic RPC 49152–65535 | `impacket` (Apache-1.1-style licence, free) | NTLM (Kerberos possible) | same classes as WinRM | **on request only** (§ 9 slice I-12): firewall-unfriendly, larger attack surface |

WinRM details:

- **Queries are WS-Man `Enumerate` + `Pull` of CIM classes with a fixed property list** (resource URI
  `http://schemas.microsoft.com/wbem/wsman/1/wmi/<namespace>/*` with a WQL filter that is a catalog constant).
  No `Create`, `Put`, `Delete`, no `Invoke` except an allow-listed set of read-only methods: `StdRegProv`
  `EnumKey` / `GetDWORDValue` / `GetMultiStringValue` (pending reboot keys) and
  `Msvm_VirtualSystemManagementService.GetSummaryInformation` (Hyper-V). No PowerShell remoting endpoint, no
  `cmd` shell — the "shell" resource URI is never addressed.
- Classes (catalog, Windows Server 2016–2025): `Win32_OperatingSystem` (uptime, memory, last boot),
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
- Versions: vSphere 7.0 and 8.0 (and 9 when available); 6.7 is out of support — accepted on a best-effort basis.
  ESXi free editions restrict the API; reading may be refused depending on the licence — the test says so.

**Microsoft Hyper-V and failover clusters**

- Via the WinRM collector (§ 2.2): `root\virtualization\v2` (`Msvm_ComputerSystem` power/state/health,
  `Msvm_SummaryInformation` through the allow-listed `GetSummaryInformation`, `Msvm_VirtualSystemSettingData` for
  checkpoints and their creation time, `Msvm_Processor` / memory settings), Hyper-V perf classes
  (`Win32_PerfFormattedData_HvStats_*`), and `root\MSCluster` (`MSCluster_Node` state, `MSCluster_Resource` /
  `MSCluster_ResourceGroup` state, CSV volumes `MSCluster_DiskPartition` free space).
- **Account:** the same non-admin account + read ACEs on `root\virtualization\v2` and `root\MSCluster`, and cluster
  read access (`Grant-ClusterAccess -User <account> -ReadOnly`, run once by the customer's admin). **Not** "Hyper-V
  Administrators" (that group can change VMs). Whether the WMI ACE alone suffices for Hyper-V reads on every
  supported Windows Server version is to be **verified on a lab host** before the slice is declared done.
- SCVMM: not used (would need its PowerShell module).

Other hypervisors (Proxmox VE REST, XCP-ng/XAPI, Nutanix Prism REST, KVM/libvirt over SSH): on request, each a
`storage_api`-style REST profile or SSH catalog (§ 10 Q2).

### 2.5 Storage

| Method | Port | Library | Typical vendors |
|---|---|---|---|
| SNMP (vendor MIBs) | UDP 161 | existing | Synology, QNAP, NetApp (legacy MIB), Dell EMC Unity/PowerVault (partial), HPE MSA (partial) |
| **Vendor REST, read-only, data-driven "REST profiles"** | HTTPS 443 (or vendor port) | httpx through the egress guard | NetApp ONTAP REST, Pure Storage FlashArray REST, Dell PowerStore / Unity REST, HPE Alletra / Primera / 3PAR WSAPI, HPE MSA, Synology DSM API, TrueNAS API; generic **DMTF Swordfish** (Redfish storage) |
| SMI-S (CIM-XML) | HTTPS 5989 | `pywbem` (LGPL-2.1, used unmodified) | arrays that only offer SMI-S providers (older EMC, HPE, Hitachi) — on request |

- A REST profile is a YAML data file (`backend/netmon/infra/catalog/storage/<vendor>.yaml`): login method
  (basic, session token from a read-only login endpoint, API token), allowed **GET** paths, JSON pointers to
  instance lists and fields (pools, volumes/LUNs, disks, controllers, ports, replication, capacity), value maps for
  states. The loader rejects any method other than GET (or the vendor's documented login POST, which is listed per
  profile and never carries anything but credentials). User profiles in `${NETMON_DATA_DIR}/infra/storage/` like
  user templates.
- **Accounts:** the vendor's read-only role: ONTAP `readonly` role (or a custom role with `readonly` on `/api`),
  Pure "readonly" user, PowerStore "Operator"/"VM Administrator"-free **Monitor** role (per vendor; listed per
  profile), 3PAR "browse", Synology a non-admin user with DSM "read" permissions where available. Profiles document
  the exact role per vendor; unverified profiles ship marked **unverified** like templates.
- Data: pools (capacity, used, free, data reduction), volumes/LUNs (size, used, state, mapped), physical disks
  (state, failed, spare, predicted failure), controllers/nodes (state, failover), replication (lag), capacity
  history → forecast (§ 6.1).

### 2.6 Server hardware (BMC)

| Method | Port | Library | Auth | Depth | Recommendation |
|---|---|---|---|---|---|
| **Redfish** (DMTF) | HTTPS 443 | httpx + egress guard (no SDK needed; DMTF `python-redfish-library` BSD-3 is optional) | Basic over HTTPS or a Redfish session (`X-Auth-Token`, deleted after use) | `Systems` (power, health, BIOS version), `Chassis/Thermal` + `Power` (or the newer `ThermalSubsystem` / `PowerSubsystem`), `Storage` (controllers, drives with `FailurePredicted`, `PredictedMediaLifeLeftPercent`, volumes/RAID state), `Memory` + `MemoryMetrics` (correctable/uncorrectable errors), `Managers` (BMC health, firmware), `LogServices` (SEL / IML entries since cursor) | **default** for iLO 4 (2.30+)/5/6/7, iDRAC 8 (2.40+)/9/10, Lenovo XCC, Supermicro, Fujitsu iRMC, Cisco CIMC |
| SNMP (existing templates `hpe_ilo`, `dell_idrac`) | UDP 161 | existing | v2c/v3 | condition per subsystem | kept; recommended where Redfish is not licensed/enabled |
| IPMI over LAN (v2.0, RMCP+) | UDP 623 | `pyghmi` (Apache-2.0) | user/password | sensors (SDR), SEL, chassis power | **legacy, OFF by default** (protection; IPMI 2.0 RAKP leaks a crackable password hash to anyone who asks — § 7.8) |

- **Accounts:** a dedicated BMC user with the **ReadOnly** role: iLO "Login" privilege only (no Remote Console,
  Virtual Media, Config, User or Power privileges); iDRAC role **Read Only**; generic Redfish role `ReadOnly`.
  Never the factory `Administrator`/`root`.
- Redfish service root `GET /redfish/v1` is readable without authentication on most BMCs → used by discovery to
  identify vendor/model (§ 5.8) with no credentials.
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
| MS SQL Server | **`python-tds` (pytds, MIT, pure Python)**; `pymssql` (LGPL) as alternative | login (SQL or Windows/Kerberos where pytds supports it — verify; else SQL login) with **`VIEW SERVER STATE`** (2022+: `VIEW SERVER PERFORMANCE STATE`) and `VIEW ANY DEFINITION`; `CONNECT ANY DATABASE` for per-DB sizes; **no sysadmin** | services via WinRM (`MSSQLSERVER`, `SQLSERVERAGENT`); AG health (`sys.dm_hadr_*`), database state, log space, blocked sessions, last backup age from `msdb.dbo.backupset` (needs `SELECT` on that view or `db_datareader` in msdb only), job failures (`msdb.dbo.sysjobhistory`, `SQLAgentReaderRole`) |
| MySQL / MariaDB | `PyMySQL` / `aiomysql` (MIT) | user with `PROCESS`, `REPLICATION CLIENT`, `SELECT` on `performance_schema` (8.0: role grants as documented) | threads vs max, replication IO/SQL threads and lag, InnoDB status counters, sizes |
| Exchange / mail flow | WinRM: services, perf classes `MSExchangeTransport Queues` (queue lengths), *MSExchange* event errors; probes: SMTP banner + EHLO + STARTTLS (TCP 25/587), certificates on 25/443/587 (4c `tls_cert`), OWA/ECP/EWS/autodiscover HTTP checks (existing `http`); **optional end-to-end mail-flow probe**: send a test mail via SMTP to a dedicated probe mailbox and confirm arrival via IMAP (or EWS/Graph later), measuring delivery time | the non-admin account (no Exchange RBAC role is needed for perf classes and services); probe mailbox credentials in a `mail_probe` profile | the end-to-end probe sends mail — opt-in per check, clearly labelled; it is not a configuration change. Exchange Management Shell is **not** used. Exchange Online / Microsoft 365: on request (Graph) |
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
   need an inbound listener on NetworkMonitor. Revisit only if exporters prove insufficient (§ 10 Q1).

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

**Recommendation:** agentless as the default (no software on the servers, one least-privilege account per OU,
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

### 3.1 Sensor types: typed per source with a query catalog (recommended) vs one type per metric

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

New nullable column `devices.infra_kind` ∈ `server`, `hypervisor`, `vm`, `storage`, `bmc`, `vcenter`,
`cluster` (a logical device for a vSphere / Windows failover cluster, host = the cluster name or vCenter) — set by
template apply, discovery/import or the user; drives which page layout is shown (§ 5). The 2a `device_class` enum
(discovery) gains `hypervisor`, `storage`, `bmc` (VMs are discovered from vCenter/Hyper-V, not by scan).

### 3.4 Instance sets: discovery and sync without flooding

Lessons applied from 1.7.0 (noise) and 1.8.0 (grouping): never let a sync create a burst of alerts; bound every
count; summarise instead of listing; never delete history silently.

Table `infra_instance_sets` (one per device × catalog query that has instances):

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
| `runs_on` | VM device → host device | vCenter / Hyper-V (updates on vMotion / live migration) | dependency (§ 6.3), views |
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

**VMs as devices:** never automatic by default. Options: (1) list only (default); (2) "promote" per VM (button);
(3) **auto-promote rules** (folder / tag / name regex / power state, OFF by default, capped at 200 per vCenter),
creating devices in a chosen group with a chosen template and `dependency_mode = infra` (§ 10 Q8).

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
(`infra_kind = vcenter` / `storage`), so they use the same inherit/manual/profile choice.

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

### 3.9 Scale estimate (200 servers, 20 hosts, 800 VMs)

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
  slice docs recommend 30-day retention or TimescaleDB for this size.
- If all 800 VMs were promoted with 5 sensors each: +4 000 sensors, ≈ +30 rows/s (≈ +2 GB / 90 days compressed).
- Poller: ≈ 6 200 sensors → ≈ 45 sensor runs/s; remote calls are fewer thanks to the collector cache: ≈ 200
  WinRM/SSH collections per 60 s (3.3/s), 200 Redfish collections per 300 s, 1 vSphere long-poll + 1 `QueryPerf`
  per minute. Fits the default 100 concurrent checks; WinRM/vSphere thread pools bounded (8 / 4).
- Remote load: one WinRM collection ≈ 3–6 Enumerate calls (CPU+memory+OS in one, disks, services, NIC, event log
  cursor every 5 min) → negligible at 60–300 s on modern servers.

---

## 4. Templates

Templates stay YAML (`schema: 1`), extended additively to **`schema: 1` + new entry kind `instance_set`** (query,
default rules, max, missing policy, per-instance channel overrides) and sensor entries of the new types. Match rules
gain `infra_kind`, `os_family` (`windows`, `linux`, `esxi`, …), `redfish_vendor`, `os_version_regex` (RE2).

| Template | Method | Contents and default thresholds |
|---|---|---|
| `windows_server` | WinRM | CPU (80/95 % over 5 min avg), memory (85/95 %), filesystems instance set (85/95 %, `days_to_full` warning < 30 / down < 7), services set (Auto start mode, excluded trigger/delayed list), "Automatic services stopped" rollup, uptime (warning < 600 s = just rebooted), pending reboot (warning after 7 days pending), event-log errors rollup (warning ≥ 5 errors / 15 min, down ≥ 1 critical), NIC set (errors, utilisation 80/95 %) |
| `windows_server_exporter` | windows_exporter | the same channels from exporter metrics |
| `linux_server` | SSH | CPU, load per core (warning > 2, down > 4), memory (available < 15 % / 5 %), swap, filesystems set (+ inodes 90/95 %), systemd services set (enabled units), "failed units" rollup, journal errors rollup, reboot required, NIC set, mdraid |
| `linux_server_snmp` | SNMP | improved `nas_server`: hrStorage set via `instance_set` over `snmp_disk`, UCD load, process table |
| `linux_server_exporter` | node_exporter | same channels |
| `vmware_vcenter` | vSphere | vCenter health, alarms rollup, cluster rollups (HA/DRS enabled, failover capacity, DRS imbalance), datastores set (85/95 %, forecast), VMs rollup (snapshots over 3 days warning / 14 days down, tools not running, heartbeat lost) |
| `vmware_esxi_host` | vSphere | connection/power state, maintenance mode, overall status, hardware health sensors, CPU 80/95 %, memory 85/95 %, uptime, VMs on host count |
| `hyperv_host` | WinRM | Hyper-V VMs rollup (state, heartbeat, checkpoints age), host perf, CSV free space set |
| `failover_cluster` | WinRM | nodes set, resource groups set (online/offline/failed), CSV |
| `hpe_ilo_redfish`, `dell_idrac_redfish`, `redfish_generic` | Redfish | system health, PSU/fan/temperature (vendor thresholds read from Redfish `UpperThresholdCritical` etc. → no guessed numbers), drives set (failed → down, predicted failure → warning, media life < 10 % warning), RAID volumes (degraded → warning, failed → down), memory errors (correctable > N/day warning, uncorrectable → down), BMC health, SEL critical entries |
| `hpe_ilo`, `dell_idrac` (exist) | SNMP | kept; `snmp_table` entries converted to `instance_set` for sync |
| `ipmi_generic` | IPMI | SDR sensors with the BMC's own thresholds; legacy |
| `storage_<vendor>` | REST / SNMP | pools (80/90 %, forecast), volumes, disks (failed → down, spare count low warning), controllers, replication lag |
| `ad_domain_controller` | WinRM + probes | DC services, replication (last success > 1 h warning, > 24 h down; consecutive failures ≥ 3 down), LDAP/LDAPS/GC/Kerberos probes, SRV records, Directory Service errors |
| `dns_server_windows`, `dhcp_server_windows` | WinRM | services, perf; scopes set (80/95 % in use) |
| `postgresql`, `mssql`, `mysql` | db | connections (80/95 % of max), replication lag (30 s / 300 s), long transactions (> 15 min warning), DB sizes (trend), last backup age (> 26 h warning, > 50 h down, optional) |
| `exchange_server` | WinRM + probes | services, transport queues (100 / 500), SMTP/OWA/EWS probes, certificates |
| `web_site` | http + tls_cert | status, keyword, response time 1000/5000 ms, certificate 30/7 days |

**Suggested template detection:** discovery and "identify" already compute a suggestion (`classify.suggest_template`,
`templates/selection.py`). Additions: open port 5985/5986 + Windows sysDescr / HTTP `Microsoft-HTTPAPI` →
`windows_server`; SSH banner `OpenSSH … Ubuntu|Debian|el\d` → `linux_server`; port 9100/9182 answering
`/metrics` → exporter variants; Redfish service root `Vendor` / `Product` (HPE, Dell, Lenovo, Supermicro) → the
Redfish template (SNMP template remains the alternative); vSphere SDK `GET /sdk/vimServiceVersions.xml` (no auth)
→ `vmware_vcenter` / `vmware_esxi_host`; DB ports 5432/1433/3306 → DB templates offered as *add-ons* (never
auto-applied). The suggestion is shown with the alternatives (owner rule: offer every option).

Every template ships **unverified** until tested on real equipment (existing `verified` flag).

---

## 5. UX

### 5.1 Server page (not a switch page)

Device page layout by `infra_kind = server` (no faceplate, no Ports tab unless SNMP interfaces exist):

- **Header strip:** OS and version, last boot / uptime, method in use (WinRM · Kerberos / SSH / exporter / SNMP)
  with collection status ("Collected 20 s ago" or the error with the step that failed), pending-reboot badge,
  BMC link (`managed_by`), hypervisor link (`runs_on`).
- **Health strip** (reuses the 2b-2 strip pattern `ports/health.py`): CPU, memory, worst disk, services, hardware,
  event-log errors — each clickable.
- Tabs: **Overview** (charts CPU / memory / disks with forecast line), **Disks** (bars, used/free, days to full),
  **Services** (table: name, display name, state, start mode, monitored toggle, "add sensor"), **Processes**
  (top by memory, monitored process rules), **Network** (NICs), **Logs** (event log / journal errors, last 24 h,
  read-only list), **Hardware** (from the linked BMC), **Applications** (checks with `hosts_app`), **Sensors**
  (existing list), **Timeline** (existing).

### 5.2 Hypervisor / cluster views

*Infrastructure → Virtualization*: cluster cards (hosts up/total, HA/DRS state, CPU/mem headroom, VMs running,
alarms), host table (state, maintenance, CPU/mem, VMs), drill into a host or cluster page with its VMs and
datastores.

### 5.3 VM list

Table from `infra_objects` (virtualised list for 1 000+ rows): name, power, host, cluster, guest OS, IP, CPU/mem
usage, tools/heartbeat, snapshots (count, oldest age), datastores, "device" link or **Promote**. Filters by
cluster/host/folder/tag/state; column chooser and layout stored in the account (`table.<id>` preference family).

### 5.4 Storage capacity view

Per array / datastore / pool: used vs capacity bar, 30/90/365-day trend chart, forecast line with "full in N days"
(§ 6.1) and the confidence (R² / data days), top growers. Sorted by days-to-full by default.

### 5.5 Hardware health

Grid of servers × subsystems (PSU, fans, temperature, drives, RAID, memory, BMC) with coloured icons; click opens
the BMC device's sensor; filter "only problems" and "predicted failures".

### 5.6 Application health pages

AD (DCs list with service dots, replication matrix DC × partner with last success), DNS, DHCP (scopes with usage
bars, sorted by %), databases (instances, replication, sizes), mail flow (queues, probe latency), certificates
(4c page), web sites. Each page is a filtered view over sensors with `hosts_app` / template tags — no separate data.

### 5.7 Dashboards

An "Infrastructure" dashboard card set on the existing dashboard: servers by status, hosts/clusters, VMs
running/off, datastores closest to full, hardware problems, pending reboots, application checks. NOC kiosk can
show it (existing `noc` feature).

### 5.8 Discovery of servers

1. **IP scan** (existing) with new optional probes: WinRM 5986/5985 (unauthenticated `Identify` request — returns
   product vendor/version without credentials), SSH banner (exists), Redfish service root (no auth), vSphere
   `vimServiceVersions.xml` (no auth), exporters `/metrics` HEAD. Credential tests only with the selected profiles
   (as SNMP/SSH profiles in 1.6.0), with the lockout warning.
2. **AD computer import** (read-only LDAP over the existing ldap3 code, bind with the LDAP settings' service account
   or a chosen profile): base DN / OU picker, filter `(&(objectCategory=computer)(operatingSystem=*Server*))`
   editable (RE2-validated on our side; the LDAP filter is escaped), skip disabled accounts and stale
   `lastLogonTimestamp` > 90 days (option), preview → import into a chosen group with a chosen template.
3. **vCenter inventory import**: hosts become devices (`hypervisor`); VMs stay inventory (§ 3.6) unless promoted.
4. **List import**: there is no device CSV import today (only the discovery scan import,
   `api/discovery.py:489`); a paste box "host, name" into a chosen group with a chosen template is added for
   servers that are neither in AD nor answer a scan.

### 5.9 Find, phone layout

- Find searches VM names, services, serial numbers, BMC names, inventory IPs (from vSphere guest info) in addition
  to today's MAC/IP/device search.
- Phone widths: server page tabs collapse into a select; tables become cards (name, state, key metric); health
  strip wraps; charts full width. All new pages RTL-safe (`ms-/me-`, `dir="ltr"` for hosts/IPs/paths, `<bdi>` for
  names).

### 5.10 Account preferences (`useAccountPref`)

New whitelisted keys (data-model § [prefs]): `infra.server.tab`, `infra.vms.filters`, `infra.vms.columns` (via
`table.infra_vms`), `infra.storage.range` (30/90/365), `infra.storage.sort`, `infra.hardware.onlyProblems`,
`infra.dashboard.cards`. No browser storage for these.

### 5.11 Hebrew terms

| English | Hebrew |
|---|---|
| Infrastructure monitoring | ניטור תשתיות |
| Server | שרת |
| Host (hypervisor) | שרת מארח |
| Virtual machine | מכונה וירטואלית |
| Cluster | אשכול |
| Datastore | מאגר נתונים (Datastore) |
| Snapshot / checkpoint | תמונת מצב |
| Storage array / pool / volume (LUN) | מערך אחסון / מאגר / נפח (LUN) |
| Management controller (BMC) | בקר ניהול (BMC) |
| Power supply / fan / temperature | ספק כוח / מאוורר / טמפרטורה |
| Disk / RAID / predicted failure | דיסק / RAID / צפי לתקלה |
| Service / process / scheduled task | שירות / תהליך / משימה מתוזמנת |
| Uptime / last boot | זמן פעילות / אתחול אחרון |
| Pending reboot | ממתין לאתחול |
| Event log / journal | יומן אירועים |
| Days until full | ימים עד מילוי |
| Agentless / agent | ללא סוכן / סוכן |
| Collection method | שיטת איסוף |
| Instance set / auto-add | קבוצת מופעים / הוספה אוטומטית |
| Promote to device | הפוך להתקן |

---

## 6. Alerting specifics

### 6.1 Disk-full forecast

Capacity sensors (filesystems, datastores, pools, volumes) get a channel `days_to_full` (d; `warning_min 30`,
`down_min 7`, user-adjustable). Computed by the plugin from a ring of daily maxima kept in `sensors.state` (30
points; never exposed): least-squares slope over the last 14 days (option 7/14/30); NULL (= ignored, `unknown`)
when fewer than 3 days of data, slope ≤ 0, or R² < 0.5 (too noisy to trust). The capacity view (§ 5.4) uses the
hourly aggregate for charts. The forecast never replaces the percentage thresholds; both exist.

### 6.2 Service down and auto-recovery

- A monitored service that stops → `down` after the debounce (1.7.0 `noise_debounce`, default for service sensors:
  2 polls) — so a service restarted by its Windows recovery actions or systemd `Restart=` within one interval does
  not page.
- A restart detected in between (process id / start time changed, Windows event 7031/7034 "terminated
  unexpectedly", systemd `NRestarts` increased) sets channel `restarts` (+1) → **warning** "restarted
  automatically" (configurable to off), never down.
- NetworkMonitor itself **never** starts, stops or restarts anything (owner rule); the alert text says so.

### 6.3 VM ↔ host dependency suppression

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

### 6.4 Hardware predictive failures

`FailurePredicted = true`, drive media life below threshold, memory correctable error rate above threshold, iLO /
iDRAC condition `degraded` → **warning** with the component and location (bay, DIMM slot); failed → down.
SEL/IML critical entries since the last cursor → an event; repeated identical entries collapse (1.7.0 flapping
collapse pattern).

### 6.5 Integration with 1.8.0 device grouping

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

## 7. Security review

### 7.1 Credentials scope

- One read-only identity per area, scoped by OU/GPO (Windows), per host user (Linux), vCenter Read-only role on
  the chosen scope, BMC ReadOnly users, DB monitoring roles, storage read-only roles. **No domain admin, no local
  admin, no vCenter admin, no BMC Administrator, no sysadmin** — the setup guides say so and the connection test
  **warns** when it detects excessive rights where that can be read safely (e.g. WinRM identity is in
  `BUILTIN\Administrators` via `Win32_GroupUser` — warning "this account is an administrator; use a read-only
  account").
- Separate profiles per tier (e.g. DCs vs member servers) are encouraged; inherit / manual / profile per group and
  device as in 1.6.0.

### 7.2 WinRM hardening

HTTPS 5986 with a certificate from the internal CA is the default; HTTP 5985 only with Kerberos/NTLM message
encryption and an explicit per-profile switch; Basic only over HTTPS; NTLM off by default (switch); TLS
verification on (per-profile off with a warning and the certificate fingerprint pinned on first use, like SSH host
keys); `MaxEnvelopeSize`, operation timeouts and a response size cap (4 MiB) per call; one session per target.

### 7.3 No remote command execution

- Only catalog queries (code-shipped data files, reviewed like code; user catalog files are **not** loaded for
  WinRM, SSH or DB sources). WS-Man operations limited to `Enumerate`/`Pull`/`Release`/`Get` + the allow-listed
  read-only methods (§ 2.2). SSH commands are constants, exec mode, no PTY; with a forced command the key can only
  run the shipped script. SQL statements are constants executed in a read-only transaction
  (`SET TRANSACTION READ ONLY` / `default_transaction_read_only` where supported) with `statement_timeout`.
- No instance name or user text is interpolated into a remote request (§ 2.1); filtering is local; user regexes are
  RE2.
- Redfish / REST: GET only (plus the vendor login POST listed in the profile and the session DELETE for logout).

### 7.4 SSRF

Every admin-supplied host (devices, vCenter, BMC, storage, exporter URL, DB host, mail probe) is checked by
`netguard` at save and by the egress guard at connect (`util/egress.py` `GuardedTransport` for httpx,
`open_checked_connection` for raw sockets; pyVmomi / pytds / asyncssh / pyghmi connect to the **checked IP**
with the original name for TLS/SNI and Kerberos SPN). Redirects are not followed for API sources. Cloud metadata
and link-local are always blocked.

### 7.5 Secrets

AES-GCM sealing per owner (profiles `conn_profile:<id>`, new `node_credential:<id>`); write-only API (`*_set`
flags); never in logs, audit values, WebSocket, assistant context (redaction rules apply); keytabs and Kerberos
caches only in memory or under `/data/run` with 0600 while used; `netmon secrets rekey` covers the new table.
Remote error texts are sanitised (they can echo usernames; never passwords).

### 7.6 Account-lockout protection

Authentication failures per (credential, target) are counted; after 2 consecutive failures the collector backs off
(1 h, doubling to 24 h) for that pair and the collection-status sensor says "authentication failed — paused to
avoid locking the account"; a profile edit or "retry now" resets it. Across targets: if one credential fails on > 5
targets within 10 minutes, it is paused everywhere (a changed password must not lock the domain account through
200 servers). ON by default.

### 7.7 Agent trust model (exporter scraping)

NetworkMonitor only pulls; it holds no secret that grants anything on the server. Recommended exporter config: TLS
with a certificate from the internal CA, Basic auth or client-certificate auth, firewall limited to the
NetworkMonitor address. Metrics are treated as untrusted input: text parser with size (8 MiB), line and series
limits (50 000 series), label length caps; values outside float range rejected.

### 7.8 Protections ON by default (each with an off switch)

| Protection | Default |
|---|---|
| WinRM over HTTPS only | ON |
| NTLM allowed | OFF (switch to allow) |
| TLS verification for WinRM / vSphere / Redfish / REST / exporters | ON (per profile off + pinned fingerprint) |
| IPMI over LAN | OFF (needs an explicit per-device enable and shows the RAKP warning) |
| Account-lockout back-off (§ 7.6) | ON |
| Auto-add limits per set (§ 3.4) | ON |
| Members `unknown` instead of `down` on collection failure without grouping (§ 6.5) | ON |
| Host maintenance mode = maintenance window (§ 6.3) | ON |
| Mail-flow probe | OFF per check (sends mail) |
| Excess-privilege warning in connection tests | ON |
| One session per target per source | ON |

### 7.9 Roles and audit

Admin only: profiles, methods, templates, instance-set rules, promotions, imports, catalog reload. Viewers see
data and profile names only. Audit (when the `audit` feature is ON): every credential / profile / method / rule
change, imports, promotions, connection tests, auto-add / auto-pause actions (actor `system`), feature toggles.

---

## 8. API, migration, toggles and settings (sketch)

### 8.1 Feature toggles (five, OFF by default; runtime switch without restart; OFF keeps data)

| Key | ON | OFF means |
|---|---|---|
| `feature_infra_servers_enabled` | WinRM / SSH / exporter collectors for servers, server page, AD import | collectors stopped; their sensors `unknown` "feature off"; data kept |
| `feature_infra_virtualization_enabled` | vSphere / Hyper-V / cluster collectors, inventory, VM list | stopped; inventory kept (marked stale) |
| `feature_infra_storage_enabled` | storage REST / SMI-S collectors, capacity view | stopped |
| `feature_infra_hardware_enabled` | Redfish / IPMI collectors, hardware view | stopped (SNMP iLO/iDRAC templates are **not** affected: they exist today) |
| `feature_infra_applications_enabled` | `db_query`, `app_probe`, application pages | stopped (existing `http`/`dns`/`tls_cert` sensors unaffected) |

Hyper-V depends on WinRM collection: `infra_virtualization` alone runs only the WinRM queries needed for Hyper-V
hosts (no `422 feature_dependency`, consistent with phase 4).

### 8.2 Settings keys (selection)

`infra_collect_threads_winrm` (8), `infra_collect_threads_vsphere` (4), `infra_auth_backoff_enabled` (true),
`infra_ntlm_allowed` (false), `infra_winrm_https_only` (true), `infra_ipmi_allowed` (false),
`infra_unknown_on_collection_failure` (true), `infra_maintenance_follows_host` (true), `infra_forecast_days` (14),
`infra_capacity_retention_days` (730), `infra_inventory_change_retention_days` (30), `infra_vm_autopromote_cap`
(200).

### 8.3 API (sketch; normative shapes go to api.md when scheduled)

- `GET /api/infra/catalog` — sources, queries, channels, params (admin + viewer read).
- `GET/PUT /api/devices/{id}/infra/methods`, `GET/PUT /api/groups/{id}/infra/methods` — method choice + effective
  (with origin, like `effective_snmp`).
- `GET /api/devices/{id}/infra/collection` — per source: last success, last error step, back-off until.
  `POST …/collection/retry`.
- `GET /api/devices/{id}/infra/sets`, `PUT /api/infra/sets/{id}` (rules, max, missing policy),
  `POST /api/infra/sets/{id}/sync`, `GET /api/infra/sets/{id}/instances`, `POST …/instances/{key}/monitor|ignore`.
- `GET /api/infra/objects?source_device_id=&type=vm&q=&cursor=` (VM list), `POST /api/infra/objects/{id}/promote`,
  auto-promote rules `GET/PUT /api/infra/sources/{device_id}/promote-rules`.
- `GET /api/infra/relations?device_id=`; `PUT /api/devices/{id}/infra/relations` (manual `managed_by` /
  `hosts_app`).
- `GET /api/infra/capacity?scope=&range=` (series + forecast), `GET /api/infra/hardware`,
  `GET /api/infra/apps/{kind}`.
- `POST /api/discovery/ad-import/preview`, `POST /api/discovery/ad-import`; `POST /api/infra/sources/{id}/import`
  (vCenter hosts).
- Connection profiles: kinds added to the existing endpoints; tests per kind (WinRM: `Identify` → auth → one
  Enumerate of `Win32_OperatingSystem`, steps reported; vSphere: login + `CurrentTime`; Redfish: service root →
  auth → `Systems`; DB: connect + `SELECT 1` + privilege check; exporter: GET + parse) — read-only, nothing pinned
  by a profile test (as 1.6.0).
- WebSocket: `infra.collection` (status changes), `infra.inventory` (debounced object changes),
  `config.changed` entities `infra_set`, `infra_relation`, `node_credential`.

### 8.4 Migration sketch (one migration per slice that needs it; numbers assigned when scheduled)

1. Foundations: `sensors_type_check` + the 9 types; `devices.infra_kind`; `device_class` additions;
   `dependency_mode` CHECK + `infra`; tables `infra_instance_sets`, `infra_instances`, `infra_relations`,
   `infra_objects`, `node_credentials`, `infra_collection_state`; events kind CHECK + `infra_sync`,
   `infra_collection`; method override columns on groups/devices (`infra_method_*` text DEFAULT `inherit`).
2. Capacity aggregate (Timescale continuous aggregate or fallback table) — created in `db/timescale.py`
   bootstrap, not in Alembic (as today).
- Plain DDL, idempotent, both DB modes; `downgrade()` drops the new tables/columns and deletes sensors of the new
  types (history rows age out), like `0006`/`0007` did for their passive types. Upgrade changes nothing for
  existing devices (all toggles OFF, all columns default/NULL).

### 8.5 Assistant (later, optional)

Read-only tools `infra_server_summary`, `infra_vm_find`, `infra_capacity_forecast`, gated by the `assistant` toggle
and the area toggle, through the existing redaction and audit.

---

## 9. Slicing (relative order only — no versions, not scheduled)

Value first, risk last: start where the owner already has equipment and where the risk is lowest (HTTPS GETs to
BMCs, SSH/SNMP on Linux), then the methods that need domain coordination (WinRM/Kerberos), then the big inventory
(vSphere), then storage, then applications.

| # | Slice | Contents | Effort | Tests / simulators | Owner test stop |
|---|---|---|---|---|---|
| I-0 | **Foundations** | collector framework + cache, query catalog loader, 9 sensor types (CHECK), `instance_set` template kind + sync engine, `node_credentials` + new profile kinds (registry), `infra_kind`, relations/objects tables, toggles, auth back-off, collection-status sensor, server page skeleton | **L** | unit: catalog validation, sync rules (§ 3.4 table-driven), forecast math, back-off; migration both modes | — |
| I-1 | **Hardware: Redfish + SNMP sync** | Redfish collector and templates (HPE, Dell, generic), BMC ↔ server matching, hardware view, discovery via Redfish service root; convert `hpe_ilo` / `dell_idrac` tables to instance sets | **M** | **Redfish mock**: DMTF Redfish Mockup Server (BSD-3) data or our own static mock (`tests/sim/redfish/`) with HPE/Dell mockups, auth and failure modes | **yes** — real iLO in production (Redfish read-only user) |
| I-2 | **Linux servers** | SSH collector (reusing the config-backup session engine), forced-command script, `linux_server` / `_snmp` / `_exporter` templates, exporter scraper, disk forecast, server page v1 | **M** | `tests/sim/ssh` personality "linux" with fixed command outputs; exporter static server; snmpsim Linux walk | **yes** — a Linux server |
| I-3 | **Windows servers (WinRM)** | WS-Man client (Kerberos/NTLM/cert/Basic), catalog for OS/disks/services/processes/NICs/event log/pending reboot/scheduled tasks, `windows_server(_exporter)`, AD computer import, GPO + WMI-ACL setup guide and script (read ACEs only) | **L** | **WS-Man simulator** (`tests/sim/winrm/`: canned Enumerate/Pull responses, Basic over HTTPS; Kerberos against `tests/sim/kdc` for the auth step); windows_exporter static output | **yes** — a member server + the GPO in the owner's AD |
| I-4 | **VMware** | pyVmomi collector, incremental inventory, VM list, cluster/host pages, datastores + forecast, snapshots age, HA/DRS, `dependency_mode = infra`, maintenance-mode follow, vCenter host import, promote + rules | **L** | **vcsim** (govmomi, Apache-2.0) in CI only (container image; not in the product), pure units for relation updates and dependency | **yes** — vCenter with a Read-only role |
| I-5 | **Hyper-V + failover cluster** | WinRM catalog for virtualization v2 and MSCluster, VM inventory into `infra_objects`, CSV | **M** | WS-Man sim extended | if Hyper-V exists (§ 10 Q2) |
| I-6 | **Storage** | REST profile engine + first vendor profiles (per § 10 Q3), SNMP storage templates (Synology/QNAP/NetApp), capacity view | **M–L** | static REST mock per vendor profile (recorded JSON), snmpsim walks | **yes** — the owner's array |
| I-7 | **Applications A: AD, DNS, DHCP, web, Windows services/tasks** | DC template + replication, SRV/LDAP/Kerberos probes, DHCP scopes, web site template, certificate use (4c `tls_cert` if built; else ship `tls_cert` here, § 2.7) | **M** | WS-Man sim, `tests/sim/ldap`, dnslib (dev dep) | **yes** — DCs, DHCP |
| I-8 | **Applications B: databases** | `db_query` for PostgreSQL (asyncpg), MS SQL (pytds), MySQL (PyMySQL), templates | **M** | PostgreSQL from the existing compose; MySQL container in CI; MS SQL: protocol-level stub in CI + nightly real container (large image — not on the dev box) | optional |
| I-9 | **Applications C: Exchange / mail flow** | perf queues, services, SMTP/IMAP probes, optional end-to-end probe | **M** | `tests/sim/smtp_sink.py` / aiosmtpd, IMAP stub | if Exchange exists |
| I-10 | **IPMI (legacy)** | pyghmi collector, OFF by default | **S** | IPMI simulator (`ipmi_sim` from OpenIPMI in CI, or pyghmi's own server mode) | optional |
| I-11 | **SMI-S** | pywbem collector + profile | **M** | recorded CIM-XML responses | on request |
| I-12 | **WMI over DCOM** | impacket-based collector reusing the WinRM catalog | **M** | recorded DCOM exchanges (limited) | on request |

Each slice: backend + frontend + QA E2E specs in he (RTL) and en, phone width, docs (contract sections + Hebrew
how-to for the account setup), and the owner rule "feature OFF by default" verified by an upgrade test.

**Risks**

| Risk | Mitigation |
|---|---|
| WMI read rights for non-admins differ by Windows version / hardening baseline (CIS) | lab verification per class before declaring a slice done; connection test lists each class as ok / access denied with the exact ACE to add |
| Kerberos from the container (DNS, SPN, clock, realm discovery) | clear test steps (KDC reachable, ticket, SPN), NTLM/cert fallbacks offered, KDC sim in CI |
| pyVmomi synchronous + large inventories | dedicated thread pool, incremental `WaitForUpdatesEx`, property specs limited to the fields we show |
| Alert floods from instance sync or collection failure | § 3.4 rules, § 6.5 collection-status design, 1.7.0 debounce, 1.8.0 grouping |
| Account lockouts | § 7.6 back-off ON by default |
| DB growth on plain PostgreSQL (native Windows) | § 3.9 numbers in the UI's retention hint; rollups instead of per-VM sensors |
| Vendor REST APIs change | profiles are data files, marked unverified until tested; user overrides |
| Overlap with 4c certificates | single owner of `tls_cert` (§ 2.7) |

---

## 10. Options and open questions for the owner (each with a recommendation)

| # | Question | Options | Recommendation |
|---|---|---|---|
| Q1 | Default collection: agentless or agent? | (a) agentless default, exporters optional; (b) exporters default; (c) our own agent | **(a)** — nothing to install, deepest data, appliances need agentless anyway; exporters offered per group/device; no own agent for now |
| Q2 | Which hypervisor(s) and versions? | VMware vCenter (7/8), standalone ESXi, Hyper-V (2019/2022/2025), failover clusters; others (Proxmox, Nutanix, XCP-ng) | build what exists in your environment first; VMware via vCenter if present; tell us versions and whether a vCenter exists |
| Q3 | Storage vendors / models? | NetApp, Pure, Dell (PowerStore/Unity/PowerVault), HPE (Alletra/Primera/MSA), Synology/QNAP, others | first profile = your array; please name model and OS version, and whether SNMP or REST is enabled |
| Q4 | Server hardware vendors? | HPE iLO (4/5/6/7), Dell iDRAC (8/9/10), Lenovo XCC, Supermicro, others | Redfish first for HPE (you have iLO); name the iLO generation; Dell next if present |
| Q5 | Which applications first? | AD/DNS/DHCP, databases, Exchange/mail, web sites, certificates | **AD + DNS + DHCP + web sites** first (most organisations, least extra rights), then databases, then mail |
| Q6 | Windows account model | (a) one non-admin domain account per tier via GPO (Remote Management Users, Performance Monitor Users, Event Log Readers + WMI read ACEs); (b) local accounts per server (Basic/cert over HTTPS); (c) gMSA on the native Windows install; (d) exporters, no account | **(a)**, with separate accounts for DCs and member servers; Kerberos only; **never** domain admin or the workstation-admin account flagged earlier |
| Q7 | How many servers / VMs / hosts / BMCs? | | needed for sizing (§ 3.9) and retention; please give rough counts and whether TimescaleDB stays (it does in the current production) |
| Q8 | Do VMs become devices automatically? | (a) inventory only + manual promote; (b) auto-promote by rules; (c) every VM a device | **(a)** by default, **(b)** available (OFF by default, capped); (c) not recommended at 800 VMs |
| Q9 | Licence-free constraint | only free/open libraries (MIT/Apache/BSD/LGPL unmodified/EPL), no paid SDKs, no vendor agents | **confirm** — every library in § 2 is free (pyVmomi Apache-2.0, pypsrp/pyspnego/pywinrm MIT, asyncssh EPL-2.0 (present), asyncpg Apache-2.0 (present), python-tds MIT, PyMySQL MIT, pyghmi Apache-2.0, pywbem LGPL-2.1, impacket Apache-style; exporters Apache-2.0 / MIT; vcsim and Redfish mockups only in tests) |
| Q10 | End-to-end mail probe (sends a test mail) | allowed / not allowed | allowed as an opt-in per check, to a dedicated mailbox |
| Q11 | Host maintenance mode = maintenance window in NetworkMonitor | ON / OFF by default | **ON** (protection, with an off switch) |
| Q12 | Certificates (overlaps phase 4c) | build once, used by both | whichever is scheduled first owns `tls_cert`; no duplicate |
| Q13 | When scheduled, where in the order? | — | not decided (owner: network part first); this document proposes only the internal order of § 9 |
