# NetworkMonitor roadmap

Decisions agreed with the owner. Each cycle ends with a stop for the owner to test on the real
office network (Windows + Docker Desktop, HPE / Aruba / Check Point equipment) before the PR.

## Done
- **Phase 1** (PR #1): MVP — ping/SNMP/HTTP/TCP/DNS sensors, alerts (email, webhook), web UI (he/en).
- **Phase 2a** (PR #2): auto-discovery, device templates, `snmp_custom` / `snmp_disk`, Telegram,
  corporate CA support, prebuilt image on ghcr.io, SNMPv3 fixes found on the office network.

## Phase 2b-1 (in progress, branch `phase2b`)
1. Device dependencies (new "unreachable because of parent" status, no alerts for children).
2. Maintenance windows (one-time and weekly, global / group / device scope).
3. Acknowledge (who / when / comment; stops escalation).
4. Escalation, two stages (persisted, survives restarts).
5. Fingerprinting of devices without SNMP (HTTP title / Server header, SSH banner).
6. HPE switch templates (ArubaOS-Switch, Comware): CPU, memory, fans, PSUs, temperature, PoE.
7. Topology: LLDP/CDP link discovery, manual links, interactive map, dependency suggestions.

## Phase 2b-2: switch ports view (first item), then the vendor template library

### Switch ports view (Portnox-style)
Owner decisions: both layouts with a toggle; details only on click, in a modal; part of 2b-2.

- On a switch's device page, **all** ports are shown, not only those with a sensor. A toggle
  switches between:
  - **Faceplate:** port squares laid out like the physical front panel (odd ports on top, even
    below, uplink/SFP ports grouped separately). Colour by state: up, no link, admin-down,
    errors. Small markers for speed (100M / 1G / 10G), PoE in use and uplink (LLDP neighbour
    is a managed device).
  - **List:** one row per port with the same state, searchable (e.g. find a MAC or an IP).
- **Clicking a port opens a modal**, closed with X or by clicking outside it. It holds all the
  details:
  - port name / alias, admin and oper state, speed, duplex, VLAN (PVID);
  - traffic and errors (chart if an interface sensor exists, otherwise "Start monitoring");
  - PoE draw;
  - what is connected:
    - the LLDP/CDP neighbour (linked to its device);
    - learned MACs with vendor (OUI), IP and hostname.
- Data behind it:
  - periodic read of the full ifTable/ifXTable;
  - VLAN from Q-BRIDGE-MIB;
  - the MAC table (BRIDGE-MIB / Q-BRIDGE-MIB dot1qTpFdbTable);
  - ARP from routers/firewalls (ipNetToMediaTable / ipNetToPhysicalTable) for MAC → IP;
  - reverse DNS for names;
  - the 2b-1 topology for neighbours.
  - Uplink ports, which learn many MACs, show a count and the neighbour, not every MAC.
- Not included: the logged-in user per port (Portnox gets it from 802.1X/RADIUS, which this
  product does not have).
- References for typical port views (no official Portnox docs found): Juniper Mist switch front
  panel, Ruckus One switch ports, Meter switch ports.

**Design reference: Juniper Mist switch dashboard (chosen by the owner).** Adopt its look, with
the owner's interaction rule (details on click in a modal, not on hover):
- **Front panel** is the default tab. Square port tiles match the physical panel, uplink/SFP
  ports sit separately, and a health strip above the ports shows CPU, memory, temperature, PoE,
  PSUs and fans. The strip reuses the sensors from the 2b-1 HPE templates (green/yellow/red;
  clicking it opens the sensor).
- **Tile legend:**

  | Tile | Meaning |
  |---|---|
  | white with gray border | empty (no link) |
  | green with an icon | connected; the icon shows what is there: client, AP, switch/uplink (LLDP neighbour), with a trunk variant |
  | orange | connected with an alert |
  | peach | empty with an alert |
  | gray, crossed-out icon | administratively disabled |

  - A port with many learned MACs and no LLDP neighbour stays plain green with a MAC count.
  - Speed, PoE and VLAN are not drawn on the tile; they are in the modal.
- **Port list** tab, one row per port: Port, Status, Connected (neighbour or MAC count), VLAN,
  Mode (access/trunk), Speed, PoE (W), Rx/Tx.
  - The Port column stays fixed while scrolling.
  - Column chooser; one filter field that searches all columns, including MAC and IP.
- **Not included:** port actions (bounce, cable test, configuration). The product stays
  read-only towards devices.
- Later: an optical (DOM) chart for fiber ports (Rx/Tx power, temperature).

### Vendor template library
- Templates move from code to **data files**, so new vendors can be added without a release
  (later: a template editor in the UI).
- Every OID carries a confidence level. A template is marked **verified** only after it was
  tested on real equipment; the others ship as **unverified**.

| Vendor | Kind | Monitored | Owner has it (can verify) |
|---|---|---|---|
| HPE ArubaOS-Switch / Comware | switch | from 2b-1 | yes |
| Aruba CX | switch | CPU, memory, hardware, PoE | yes (Aruba — product line to confirm) |
| Aruba Instant / Mobility Controller | Wi-Fi | APs up, clients per AP, AP state | yes (Aruba — product line to confirm) |
| Check Point (Gaia) | firewall | CPU, memory, connections, ClusterXL/HA state, VPN tunnels, hardware | yes |
| Fortinet FortiGate | firewall | CPU, memory, sessions, HA, VPN tunnels, disk | no |
| Cisco IOS / IOS-XE | switch / router | CPU, memory, temperature, PSUs, fans | no |
| Palo Alto | firewall | CPU, sessions, HA | no |
| MikroTik | router | CPU, memory, temperature, voltage | no |
| APC | UPS | battery %, runtime, load, on-battery | no |
| HPE iLO / Dell iDRAC | server | hardware status, disks, PSUs, temperature | no |

Open questions for 2b-2: which Aruba product lines (CX switches, Instant APs, Mobility
Controller, Central); Check Point on appliance or VM, ClusterXL or not, SNMP v3 enabled on Gaia.

## Release v1.0.0 and production (branch `release-gitops`)
- GitOps production on one Ubuntu server: `deploy/production/` on `main` is the server's desired
  state (pinned image in `release.env`, Caddy HTTPS with the internal CA's certificate, TimescaleDB,
  pre-deploy dumps, automatic container rollback, daily backups). Tag `vX.Y.Z` opens the bump PR.
  See docs/production.md.

## Phase 2b-3 (branch `phase2b3`)
Contract: architecture.md § 12, data-model.md § Phase 2b-3 (migration `0006`), api.md § Phase 2b-3.

**Owner rule:** every new feature is behind a toggle in *Settings → Features* and is **OFF by default**
(also after an upgrade). Turning a feature on or off works without a restart; turning it off keeps its data
(retention still applies). Exception (later owner decision): the Microsoft Teams channel (10) and API tokens
(11) are not toggles — they are always available.

1. **SNMP traps** (v1/v2c/v3, v2c informs) on UDP 162: decoding with a small built-in OID-name table,
   attribution to devices by source IP / agent address, global and per-device views, live view.
   v3: no engine-ID configuration — device/group v3 credentials plus an optional list of trap users.
2. **Syslog** on UDP and TCP 514 (RFC 3164 + RFC 5424, Comware / ArubaOS-Switch conventions, octet-counting and
   newline framing), search and filters (device, severity, facility, program, text, time), live tail,
   retention 30 days (configurable). Unknown senders are listed with "Assign to device" / "Ignore".
3. **Event alerts:** match rules turn traps/syslog into the status of per-device event sensors ("SNMP traps",
   "Syslog"), so all existing alerting applies (channels, delays, escalation, acknowledge, maintenance).
   Built-in rules (offered when the feature is turned on): link down on important ports (cleared by link up),
   SNMP authentication failure, device restarted, syslog error or worse.
4. **Port flapping:** 5 link changes in 10 minutes on one port → one "flapping" warning instead of a flood;
   clears after 15 quiet minutes.
5. **SIEM forwarding:** received syslog and traps forwarded as RFC 5424 (original host and time kept) over
   UDP/TCP/TLS, never slowing the receiver.
6. **Ports view: LAG membership** (design gap found in the 2b-2 review): IEEE8023-LAG-MIB
   `dot3adAggPortAttachedAggID` (`1.2.840.10006.300.43.1.2.1.1.13`), else IF-MIB `ifStackTable`
   (`1.3.6.1.2.1.31.1.2.1.3`); member ports inherit the LAG's VLANs, MACs/`mac_count` and uplink state; the
   faceplate and the list show "member of Trk1".
7. **Login with Active Directory** (LDAPS / StartTLS, service account + user bind, nested groups for the admin
   and viewer roles, disabled/locked accounts refused, users created at first login, local accounts always work
   as break-glass), configured and tested in the UI.
8. **Audit log:** who did what (configuration changes, acknowledges, settings without secrets, logins), admin
   view with filters and CSV export, append-only.
9. **Device timeline:** one chronological view per device (status changes, alerts sent, acknowledges,
   maintenance, traps, syslog, port changes, audit entries).
10. **Microsoft Teams** notification channel via Teams Workflows webhooks (the old Office 365 connectors are
    being retired by Microsoft).
11. **API tokens** for scripts (role-limited, expiring, revocable, shown once).
12. **Deployment:** standard ports 162/514 published by Docker to unprivileged ports in the container (sender
    address preserved for external traffic; Docker Desktop does not preserve it), native installers bind the
    ports directly (Linux with `CAP_NET_BIND_SERVICE`), firewall notes, device configuration examples.

Open questions for 2b-3 (defaults in architecture § 12.16): link-down alerts for important ports only; where
2b-3 is tested (not Docker Desktop); Check Point OS syslog only; AD re-login every 12 h; retention traps 30 d /
audit 365 d; AD server and group names; SIEM target.

## Phase 3 (branch `phase3`, after 2b-3)
Contract: architecture.md § 13, data-model.md § Phase 3 (migration `0007`), api.md § Phase 3.

**Owner rule:** every feature below is behind its own toggle in *Settings → Features*, **OFF by default** (also
after an upgrade), switched at runtime without a restart; OFF keeps the data (retention still runs).

7. **Network device config backup** (Oxidized-like, toggle `config_backup`): SSH only (no Telnet), daily
   (staggered) + on demand + triggered by syslog "configuration changed" messages (built-in rules for Comware,
   ArubaOS-Switch and Cisco, disabled by default; debounced). Data-driven drivers for HPE Comware, ArubaOS-Switch,
   Aruba CX, Check Point Gaia, Cisco IOS, FortiGate, MikroTik. SSH credentials per group/device, encrypted with the
   secret key. Versions stored only on change, diff, secrets masked, 100 versions / 365 days (latest always kept),
   search across configs, download and ZIP export. Host keys pinned on first use; a changed key stops backups and
   raises an alert until accepted. "Config changed" event, optional alert. **Read-only: no restore.** Library
   asyncssh (EPL-2.0/GPL-2.0, free).
8. **NetFlow / IPFIX / sFlow** (toggle `flows`): UDP 2055 / 4739 / 6343, NetFlow v5/v9, IPFIX, sFlow v5,
   templates, sampling correction, exporters mapped to devices and interfaces (ifIndex → port names). 1-minute
   aggregates (top talkers, applications, conversations, per-interface traffic) kept 24–48 h, hourly rollups 30 days
   (TimescaleDB continuous aggregates, plain-PostgreSQL fallback). Hard budget 10 000 records/s (configurable up
   to 50 000), bounded queues, drop counters. ≈ 0.4 GB per busy exporter.
9. **New device on the network** (toggle `new_device_alerts`): a MAC never seen before on an access port (not
   uplink/LAG/trunk) → event + optional alert with vendor, IP, hostname, switch/port. 7-day learning period,
   allow-list (MACs / vendor prefixes), "acknowledge as known", scope by group, randomised MACs ignored, no flood
   when a switch is added.
10. **Single sign-on:** Kerberos/SPNEGO for domain PCs (toggle `sso_kerberos`, **recommended**; handled by the
    app, Caddy unchanged except the short-name redirect; keytab for `HTTP/netmonitor.example.net` uploaded in the
    UI; roles from the 2b-3 AD groups) and "Sign in with Microsoft" (Entra ID OIDC, toggle `sso_oidc`, optional).
    The AD form login and local accounts stay.
11. **Reports** (toggle `reports`): weekly/monthly and on demand — availability (SLA %) per device/group, top
    alerts, flapping ports, port errors, config changes, new devices, top talkers. HTML email + Teams/Telegram
    summary + a printable page ("Save as PDF" in the browser; no server-side PDF engine).
12. **NOC mode** (toggle `noc`): read-only wall-screen dashboard at `/noc#<token>`, no login, limited to allowed
    IPs/CIDRs and a long random token, live updates, dark large-font theme, he/en.
13. **Acknowledge from Telegram/Teams** (toggle `chat_ack`): Telegram inline button (long polling through the
    proxy; Telegram accounts linked to users with one-time codes); Teams button opens the NetworkMonitor ack page
    (Teams Workflows cards cannot call back into an internal server — stated in the UI); optional link in email;
    signed, expiring tokens; audited; admins only.

Open questions for phase 3 (defaults in architecture § 13.13): backup accounts (ArubaOS needs a manager-level
account); masking secrets; schedule/retention; config-change alert vs event; flow exporters and sampling;
new-device learning period and scope; Kerberos vs Entra; reports recipients and timing; NOC screen; dedicated
Telegram bot; proxy details.

## Phase 3b (branch `phase3b`, stacked on phase 3)
Contract: architecture.md § 14, data-model.md § Phase 3b (migration `0010`), api.md § Phase 3b.

**Owner rules:** admins only; every feature behind its own toggle, **OFF by default**; the Bedrock connection and the
Knowledge Base are *configure-first* (settings form always visible, enable switch at the bottom next to *Test
connection*, unlocked only after a successful test in the current session); **the model never changes anything** —
rules and templates come back as drafts that the admin saves in the normal forms; when Bedrock is unavailable the AI
parts are skipped and alerts/reports are never delayed.

14. **"Ask the network" / "שאל את הרשת"** (toggle `assistant`): Amazon Bedrock Converse API with an Anthropic Claude
    model or inference profile chosen in the settings (no hard-coded model), streamed answers with tool steps,
    citations as links into the app, Hebrew/English following the question, conversations per admin (90 days),
    stop button. Closed list of read-only tools (devices, sensors, problems, events, maintenance, topology and paths,
    ports, MAC/IP find, availability; syslog/traps/flows/new devices/timeline only when those features are on; config
    versions/diff/search only with the separate "send config excerpts" option and masked configs). Connection: region,
    optional VPC interface endpoint over Direct Connect, proxy mode (env / direct / custom), corporate CA; auth by
    **IAM Roles Anywhere** with a certificate from the internal PKI (uploaded, stored encrypted), access key, or the
    AWS default chain (future standby in AWS). Implemented with httpx and our own SigV4 (no boto3). Privacy: secret
    redaction always, optional internal-IP placeholders, owner-verifiable Bedrock data-handling note. Cost: per-admin
    daily questions, monthly token/cost caps, background stop at 80 %, usage page with estimates from admin-entered
    prices. Every question, tool call and answer in the audit log (the assistant requires the audit feature).
15. **AI features** (each its own toggle, all need the assistant): *Explain this alert*; **alert correlation** into
    incident cards (deterministic grouping by dependencies/topology, AI summary); **AI note** after Telegram (edit),
    Teams (follow-up card) and email (threaded reply) alerts, per alert rule opt-in, never delaying the alert;
    **config diff explanation** with deterministic risk flags; **daily syslog digest** (unusual vs a 7-day baseline,
    new message types); **alert/event rule drafts** from a description; **template drafts** from a bounded,
    admin-started SNMP walk, validated and saved as a user template; **Bedrock Knowledge Base** search for internal
    documents; **`/ask` in Telegram** for linked admins (Teams cannot send messages to an internal server — not
    supported); **AI summary paragraph in reports** (per report opt-in).

Owner decisions for 3b (architecture § 14.13): `us-east-1` + `us.` inference profile recommended (`il-central-1` +
`global.` supported); token caps + an admin USD cost cap; no question text in the audit log (title only); IP
redaction off in the app, on in Telegram; Roles Anywhere recommended (UI upload or server-side CSR, trust anchor
Example-PKI-SERV-CA); Knowledge Base implemented, OFF.

## Release 1.6.0: connection profiles (branch `conn-profiles`)
Globally defined, named SNMP and SSH credential sets ("Connection profiles" / "פרופילי חיבור"; not "templates") under
Settings. Every group and device chooses per kind: inherit, a profile (a reference that inherits down the tree), or
manual. "Copy from profile into manual"; a profile in use cannot be deleted ("used by"); discovery can try profiles
and links imported devices to the profile that answered; read-only connection test against a device or an address.
Admin only; secrets encrypted as today and write-only; viewers see profile names only; every change audited. No
feature toggle; the upgrade changes nothing (migration `0019`, directly after 1.5.x's `0018`). Contract, work split, edge
cases and open questions: [connection-profiles.md](connection-profiles.md).

## Release plan (as of 2026-11-29)
Released: 1.5.1, 1.6.0 (connection profiles), 1.7.0 (interface-noise controls, account-stored preferences).
The versions **after 1.12.0 are proposed, pending the owner's choice of order** between the ten network features and
the rest of phase 4 (see *Network features after 1.12.0*); the table shows Option 1 (recommended). "Item N" below
refers to the numbered list of the Phase 4 section, which reaches `main` with release 1.9.0 (branch `rel-1.9.0`).

| Version | Content | Status |
|---|---|---|
| 1.8.0 | Per-device alert grouping, pending notifications, "send now for existing problems" (docs/alert-grouping.md, docs/alert-existing-problems.md on `rel-1.8.0`) | built; owner test round next |
| 1.8.1 | Security hardening from the 1.7.0 white-box review (plaintext secret copies, write-only secrets and test targets, API token revocation, setup token / host allow-list, request-body limit, ingest defaults; low findings) | proposed, pending owner decision |
| 1.9.0 | Phase 4, 4-0a: shared AWS connections with one role hop (item 16) | built (`rel-1.9.0`); after 1.8.x; owner acceptance on real AWS |
| 1.10.0 | 4d AWS cloud view: inventory, state sensors, cloud topology (item 17) | proposed |
| 1.11.0 | 4d VPC Flow Logs, flow/AWS-change alert rules, cloud assistant tools (item 17) | proposed |
| **1.12.0** | **Path trace + STP visibility** (below; STP can ship first as its own part) | proposed (design ready) |
| 1.12.x | line quality: jitter / min / max on the ping sensor (network plan J, server side) | proposed, pending order |
| 1.13.0 | link checks (A), VLAN map (F), IP/MAC history (B) | proposed, pending order |
| 1.14.0 | routing neighbours (E), subnet usage (G), availability reports for sites / links / lines (I), device-side line probes (J) | proposed, pending order |
| 1.15.0 | hardware & software inventory (H) + optics DOM + PoE per port (moved from 4c, item 18) | proposed, pending order |
| 1.16.0 | firewall monitoring (K) + wireless (L) | proposed, pending order |
| 1.17.0 | 4c certificates, S3 backups (item 18) | proposed, pending order |
| 1.18.0 | 4a high availability (item 19) | proposed, pending order |
| 1.19.0 | 4c configuration compliance and traffic capture (item 20) | proposed, pending order |

## Release 1.12.0: path trace and STP visibility (proposed; design for review)
"Path check" / "בדיקת מסלול", toggle `path_trace`, OFF by default. Design: [path-trace.md](path-trace.md); owner
summary (Hebrew): [path-trace-summary.he.md](path-trace-summary.he.md). One screen with both:
1. **Computed path** from collected data: locate the source (IP, name, MAC, device, port, Find result) → access
   switch and port (ARP / FDB) → Layer 2 to the gateway by following the gateway's MAC through the FDBs (VLAN, LAG,
   STP) → Layer 3 hop by hop (longest-prefix match, VRF, ECMP branches, default route) → leaving the managed network
   (unmanaged next hop, internet, AWS after 1.10.0). Return path traced separately (asymmetry through a firewall is
   flagged). Per hop: in/out port, VLAN, link and sensor state, confidence and data age, drawn on the topology map.
   Firewalls: routing only in v1 (policy and NAT not evaluated; vendor "packet tracer" functions as a later option).
2. **Live check** (admins by default, second switch `path_trace_live_enabled`): read-only `ping` / traceroute /
   one-prefix route lookup over SSH from the source's gateway (source = its address in the source's VLAN), any hop,
   every hop, or the server; separate per-driver probe allow-list with typed arguments (Comware and Aruba CX first,
   firewall vendors as data files); compared with the computed path (first divergence, where it stops).
- New data (SNMP, scheduled, only while the toggle is ON): interface addresses, routing tables (capped, 20 000
  routes per device/VRF; larger tables and VRFs by on-demand SSH lookups), VRRP, STP port state, ARP from L3 switches
  and ARP per VRF.
- **Vendor-neutral (product for many organisations).** Standard MIBs first; probe drivers selectable per device with
  auto-detection.
  - Switches / routers, first slice: Cisco IOS / IOS-XE / NX-OS, HPE Comware, Aruba CX, Juniper Junos, Arista EOS.
  - Switches / routers, follow-up: ArubaOS-Switch, Huawei VRP, MikroTik, FortiSwitch.
  - Firewalls, first slice: Check Point (+ ClusterXL), FortiGate, Palo Alto, Cisco ASA.
  - Firewalls, follow-up: FTD, pfSense / OPNsense, Sophos.
  - Firewall clusters / HA are one hop with active/standby members.
  - Sized for small (≤ 50 devices) to large (≤ 5 000) installations.
- Slices PT-0 … PT-9; real-network test stops after the computed path (T1), the live check (T2) and through a
  firewall cluster (T3), on the first verification network (path-trace.md § 11). The other drivers are verified with
  simulators and vendor images. Product decisions: path-trace.md § 9.
- **STP visibility — a separate part, can ship first** (toggle `stp`, OFF by default). Design:
  [stp.md](stp.md); owner summary (Hebrew): [stp-summary.he.md](stp-summary.he.md). One STP collector shared with
  path trace. It covers:
  - root bridge per tree with an expected root (and backup);
  - port role and state in the ports table, the port card and a device tab;
  - the tree on the map (forwarding vs blocked, root, cost and root port);
  - topology-change counters and history;
  - protections (edge, BPDU / root / loop guard, err-disabled ports);
  - inconsistencies;
  - five separately switchable alerts: root changed, root not the expected one, TC burst, port to blocking
    (off by default), BPDU guard;
  - flavours: STP, RSTP, MSTP (per instance, region, VLAN map), PVST+ / Rapid-PVST / Comware PVST, with
    auto-detection and a manual choice per group/device;
  - collection by SNMP (BRIDGE-MIB, RSTP-MIB, IEEE 802.1 MSTP MIBs, hh3c / Aruba CX MIBs) with a read-only SSH
    fallback (`display stp …` / `show spanning-tree …`).
  - Vendor coverage, first slice: Cisco, Comware, Aruba CX, Junos, Arista; follow-up: ArubaOS-Switch, Huawei, MikroTik,
    FortiSwitch.
  - Slices STP-0 … STP-5; real-network test stop T-STP (stp.md § 13).

## Network features after 1.12.0 (proposed, pending owner's choice of order)
The owner chose ten more network features and wants the network part finished before anything else (such as server
or infrastructure monitoring). Plan with one brief per feature, dependencies and two orderings:
[network-features-plan.md](network-features-plan.md); owner summary (Hebrew):
[network-features-plan-summary.he.md](network-features-plan-summary.he.md). Each feature has its own toggle, OFF by
default, except the improvements of existing screens (I availability reports in `reports`, J server-side ping
channels).

| | Feature | Toggle | Effort |
|---|---|---|---|
| A | Link mismatch detection (duplex, speed, MTU, native/allowed VLANs, LAG/LACP) | `link_checks` | M |
| B | IP and MAC history (where and when, first seen, moves) | `mac_history` | M |
| E | Routing neighbours (OSPF, BGP) with alerts | `routing_neighbors` | M |
| F | VLAN map (VLAN × switch, one-sided, unused) | `vlan_map` | M |
| G | Subnet usage (from ARP and interface addresses; DHCP only from network devices) | `subnet_usage` | S after path trace |
| H | Hardware & software inventory (serials, models, versions, export; vulnerability matching optional) | `hw_inventory` | M |
| I | Availability reports per device, site, link, ISP line; maintenance counting options | (reports) | M |
| J | Line quality: latency, jitter, loss from the server; device NQA / IP SLA results read by SNMP | `line_quality` (device side) | M |
| K | Firewall monitoring: HA, VPN tunnels, sessions, load — first slice Check Point, FortiGate, Palo Alto, Cisco ASA / FTD; then pfSense / OPNsense, Sophos | `firewall_monitoring` | L |
| L | Wireless: APs, controllers, clients, busy channels — first slice Cisco WLC / 9800, Aruba controller + Instant, UniFi; then Meraki, Aruba Central, Ruckus, FortiAP, MikroTik, Extreme | `wireless` | L |

**Option 1 (recommended): network features before the rest of phase 4:**
- 1.12.x J (server side);
- 1.13.0 A + F + B;
- 1.14.0 E + G + I + J (device side);
- 1.15.0 H + optics DOM + PoE per port;
- 1.16.0 K + L;
- then certificates + S3 backups, HA, compliance + capture.

**Option 2: interleaved:**
- 1.13.0 A + F + B;
- 1.14.0 4c (certificates, optics, PoE, S3) + H;
- 1.15.0 E + G + I + J;
- 1.16.0 HA;
- 1.17.0 K + L;
- 1.18.0 compliance + capture.

All ten are vendor-neutral (standards first, then drivers for the commonly deployed vendors; vendor coverage and sizing
in network-features-plan.md). Not planned (not chosen by the owner): capacity forecast, port error ranking.

## Architecture direction: process roles from one image (owner decision 2026-11-29)
Asked whether to move to microservices and micro-frontends; decided **not to**. Reasons: the product is installed
by the customer (one container + a database, one command), a split into many services moves the operating cost to
every installation including small organisations; microservices and micro-frontends mainly solve an organisational
problem (many teams releasing independently) that does not exist here; the migration would deliver no user-visible
capability while the roadmap above is full.

What is planned instead, designed together with high availability (phase 4a) and released with it:
- **One code base, one image, several process roles.** The same image starts as `all` (today's behaviour and the
  default; a small organisation changes nothing) or as one role: web/API, poller, ingest (syslog / traps), flows,
  background jobs (reports, config backup, discovery, topology). Each role can be scaled separately by running more
  containers of it. No message broker is required for the default single-container install.
- **Clear module boundaries inside the code** (enforced by import rules in CI), so a later split of a module into its
  own service stays possible if a real need appears.
- **Measured first:** the design starts from measurements of the real bottlenecks (poller, ingest, database) at
  small / medium / large sizes, not from the split.
- The frontend stays one application with one design system.

Revisit full microservices only with data: a customer whose size cannot be served by scaled roles, or several
development teams that need independent releases. Remote probes for isolated sites remain a separate deferred item
(phase 4b).

## Infrastructure monitoring and dashboard builder (parallel line, second team; owner decision 2026-12-02)
Scheduled as a **line parallel to the network line**, built by a second team on the long-lived branch `infra`
(merged from `main` after every network release). It supersedes the earlier "after the network part is finished";
the network line's versions and order above are unchanged (1.8.1 and 1.9.0 stay network). **No version numbers are
reserved:** each slice gets the next number from the release owner when it is accepted and ready to merge, and a slice
whose toggle is OFF can ship dark earlier. Design: [infra-monitoring.md](infra-monitoring.md) (revision 2.1); owner
summary (Hebrew): [infra-monitoring-summary.he.md](infra-monitoring-summary.he.md); contracts of the first slices:
`[teams-T]`, `[dash-D1]`, `[infra-F0]` in data-model.md / api.md / architecture.md (§ IT).

| Order | Slice | Content | Toggle (OFF by default) | Real-equipment stop |
|---|---|---|---|---|
| from the start, in parallel | **D1 Dashboard builder** | personal / team / shared dashboards over today's sensors, built-in "Overview" = today's home page, drag to move and resize (desktop and phone), variables, import / export, kiosk rotation, server-side WebSocket subscription | `dashboards` | owner tries it on the network side |
| from the start, in parallel | **T Teams** (membership only) | teams per scoped-permissions § 9.1: local, AD group, Entra group / app role; membership refreshed at login; team dashboards | `user_teams` | — |
| from the start, in parallel | **F0 Foundations** | collector framework, query kinds and safety classes, service templates `schema: 2`, bindings with preview, instance sets, rollups, views, server page skeleton, template import / export, load harness. **If the measured one-server ceiling is below the design target, the owner decides before S1 starts** | five area toggles `infra_*` | — |
| 1 | S1 VMware | vCenter / ESXi, VM list, promote, maintenance follow | `infra_virtualization` | vCenter |
| 2 | S2 NetApp | ONTAP REST, capacity forecast | `infra_storage` | NetApp |
| 3 | S3 Windows servers | WinRM, `windows_server`, generic Windows service template, AD import | `infra_servers` | Windows servers |
| 4 | S4 Failover Cluster | `root\MSCluster` | `infra_servers` | failover cluster |
| 5 | S5 SQL Server | read-only SQL, all supported versions, AG / FCI | `infra_applications` | SQL Server |
| 6 | S6 Exchange (+ S6b management cmdlets, own toggle) | DAG, databases, copies; optional read-only cmdlet list | `infra_applications`, `infra_mgmt_cmdlets` | Exchange SE |
| 7 | S7 SharePoint | plain read paths, no cmdlets | `infra_applications` | SharePoint SE |
| after F0 | S8 Custom script sensor | local files placed by the OS administrator, separate runner identity | `custom_scripts` | owner's engineer |
| later | hardware (Redfish), Linux, AD / DNS / DHCP, Hyper-V, other databases and storage vendors, web sites | | per area | as equipment allows |

Critical path: F0 → S3 → S4 → S6. Scale-out beyond one server is not in these slices (it belongs to the process-roles
work below).

## Designs for later (not scheduled, not part of the release plan)
- **Scoped permissions** (docs/scoped-permissions.md, Hebrew summary docs/scoped-permissions-summary.he.md): teams
  (directory groups or local), default roles (Viewer, Operator, Editor, Scope administrator) plus custom roles from a
  permission catalogue, assigned on the whole system, a group subtree or one device; visibility outside the scope
  selectable (hidden / read-only); system-wide settings stay with system administrators. Design only; 13 owner
  decisions open; position in the release order not decided.
  Its `teams` / `team_members` tables are built now by the infrastructure line's slice T (membership only, exactly
  as its § 9.1), so the later scoped-permissions work adds roles and assignments on top without migrating them.

## Later / ideas
- Per-port PoE status table.
- Template editor in the UI.
- Remote probes for multiple sites; backup/restore of NetworkMonitor itself from the UI.
- Phase 3 follow-ups: config-backup driver editor, Telnet (only if a device needs it), server-side PDF reports,
  Kerberos SSO on native Windows (SSPI), a flow worker process, alerts driven by flow thresholds.
- Phase 3b follow-ups: model summarisation of long conversations, Teams inbound questions (needs a reachable bot
  endpoint), webhook-channel AI notes, AWS SSO/web-identity credentials.
