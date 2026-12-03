# Network features plan: ten features after path trace and STP — briefs and release order

The owner picked ten more network features for the roadmap and wants the network part of the product finished before
anything else, such as server or infrastructure monitoring.

NetworkMonitor is a product for many different organisations. Every feature here is therefore **vendor-neutral by
design**:
- standards-based collection first (standard MIBs, standard CLI families);
- then drivers for the commonly deployed vendors in each area, selectable per device with auto-detection (§ Vendor
  coverage);
- defaults and limits that suit small and large organisations (§ Sizing).

The owner's own network is only the first real-network verification environment (§ P).

This file has three parts:
- one design brief per feature (§ A–L), checked against the code of `rel-1.9.0` and against the path-trace and STP
  designs on this branch ([path-trace.md](path-trace.md), [stp.md](stp.md));
- the dependencies (§ M);
- **two release orderings for the owner to choose from** (§ N), and the open questions (§ O).

Status: **proposal, revision 2, 2026-11-29** (general audience: vendor coverage, product decisions, sizing). The order of releases after 1.12.0 waits for the owner's choice. Every
feature gets its own detailed design and contract sections before its PRs, like path trace. Hebrew summary:
[network-features-plan-summary.he.md](network-features-plan-summary.he.md).

Not chosen by the owner and **not planned**: capacity forecast, port error ranking.

## Vendor coverage (all features)

The first slice of each driver set is chosen by **market prevalence** and by **what can be tested without the
vendor's hardware**: SNMP simulator data, the existing SSH simulator personalities (Cisco IOS, Comware, Aruba CX,
ArubaOS-Switch, MikroTik, FortiGate, Check Point), API mocks, and free or evaluation virtual images. It is **not**
chosen by any one customer's site.

| Area | First slice | Follow-up slice | Later / on request (data files) |
|---|---|---|---|
| Switches / routers | standard MIBs for all; drivers: Cisco IOS / IOS-XE / NX-OS, HPE Comware, Aruba CX, Juniper Junos, Arista EOS | ArubaOS-Switch, Huawei VRP, MikroTik RouterOS, Fortinet FortiSwitch | Extreme, Dell OS10, Ruckus ICX |
| Firewalls | Check Point Gaia, Fortinet FortiGate, Palo Alto PAN-OS, Cisco ASA / FTD | pfSense / OPNsense, Sophos Firewall | WatchGuard, SonicWall, Juniper SRX |
| Wireless | Cisco WLC / Catalyst 9800 (SNMP), Aruba controller + Instant (SNMP; template exists), Ubiquiti UniFi (Network Application API) | Cisco Meraki (Dashboard API), Aruba Central (API), Ruckus (SmartZone API / SNMP), Fortinet FortiAP (via FortiGate MIB), MikroTik (CAPsMAN / wifi), Extreme (ExtremeCloud IQ API / controller MIB) | others |

Each driver ships `unverified` until it has been checked against real equipment or a vendor image; the UI shows this.

## Sizing (all features)

The defaults suit a medium installation (≈ 500 network devices). The ranges keep both ends workable.

| Feature | Small (≤ 50 devices) | Large (≤ 5 000 devices) | Limits (setting, range) |
|---|---|---|---|
| A link checks | instant | ≈ 50 000 links, computed after each topology refresh in batches | — |
| B MAC/IP history | MBs per year | 50 000 hosts ≈ 5–10 GB/year | `mac_history_days` 30–1 825; VLAN exclusions; uplinks excluded |
| E routing neighbours | few rows | ≈ 50 000 sessions (DC fabrics); state column every 2 min | `routing_interval_s` 60–3 600 |
| F VLAN map | — | 4 094 VLANs × 5 000 switches: matrix paged by VLAN domain | VLAN domains per group |
| G subnet usage | — | ≈ 20 000 subnets; hourly computation in SQL | `subnet_usage_interval_min` 15–1 440 |
| H hardware & software | — | ≈ 200 000 entity rows; daily read staggered | `hw_inventory_interval_h` 6–168 |
| I availability reports | — | report runs per group; monthly runs streamed | existing report limits |
| J line quality | 1–10 targets | ≈ 1 000 targets; probes spread over the interval | count 1–100, interval 30–3 600 s |
| K firewall monitoring | 1–2 firewalls | ≈ 500 firewalls, ≈ 50 000 tunnels | tunnel list cap per device 10 000 |
| L wireless | 1–20 APs | ≈ 20 000 APs; tables, not sensors per AP | radio stats interval 5–60 min |

## Rules that apply to every brief

- Every new separate feature has its **own toggle, OFF by default**, also after an upgrade. An improvement of an
  existing screen is not a new feature and has no toggle (said per brief).
- **Read-only towards devices:** SNMP reads, and SSH `display` / `show` commands through the validated driver
  allow-list (`configbackup/drivers.py:21-55`, plus path trace's probe operations). Vendor APIs: GET-type calls with
  read-only accounts.
- **Secrets:** credentials stored AES-GCM and write-only (connection profiles), never shown. Admin-supplied API hosts
  pass `netguard` when saved and the egress guard when connecting (`util/netguard.py`, `util/egress.py`).
- **Patterns:** every pattern (parsers, filters, allow-lists) is RE2 (`util/saferegex.py`).
- **Alerts:** each alert kind is switchable on its own, globally with group/device overrides (`services/inherited.py`).
  They go through per-device event sensors with conditions (the config-backup pattern, `configbackup/runner.py:836-840`),
  so channels, delays, acknowledge, maintenance, dependencies, grouping (1.8.0) and severity apply unchanged.
- **UI:** preferences in the account (`services/preferences.py`, `useAccountPref`); Hebrew RTL + English; phone
  widths; viewers read, admins configure; every change audited.
- **"Always offer all the options":** every place where organisations differ (vendor, protocol, data source,
  counting rule) is a choice, with a recommended default.

**Effort scale:** S ≈ a few days, M ≈ 1–2 weeks, L ≈ 3+ weeks, for one developer pair (backend + frontend) including
tests.

---

## A. Link mismatch detection

**Goal.** Compare both ends of every known link and report the differences:
- duplex, speed, MTU;
- native VLAN, allowed VLANs on trunks;
- LAG membership and LACP state.

**Exists.**
- Both ends of each link: `topology_links` (`a_device_id`/`a_if_index`, `b_device_id`/`b_if_index`;
  `models/phase2b.py:67-96`).
- Per port in `switch_ports` (`0005_phase2b2.py:41-81`): `speed_bps`, `duplex`, `pvid`, `mode`, `untagged_vlans`,
  `tagged_vlans`; LAG `lag_if_index`, `lag_attached` (`0006:141-142`).
- So speed, duplex, PVID and allowed VLANs can be compared today when **both** ends are managed switches with the port
  inventory on.

**Missing.**
- MTU: `ifMtu` (column 4) is not in `IF_COLUMNS` (`ports/collect.py:45`).
- The **neighbour's own view** when the far end is not managed. LLDP extensions are not walked: LLDP-EXT-DOT1-MIB
  `lldpXdot1RemPortVlanId` (`1.0.8802.1.1.2.1.5.32962.1.3.1.1.1`) for the neighbour's PVID, and LLDP-EXT-DOT3-MIB
  (`1.0.8802.1.1.2.1.5.4623`) for auto-negotiation / MAU type (speed + duplex), link aggregation status and max frame
  size.
- LACP partner state: IEEE8023-LAG-MIB actor/partner oper state and partner system ID (columns to verify).

**Collection.**
- `ifMtu` is added to the port inventory walk.
- The LLDP-EXT remote and local tables are added to the topology refresh (30 min).
- LACP columns go next to the existing LAG walk.
- SSH fallback for LACP: `display link-aggregation verbose` / `show lacp interfaces`.

**Checks** (pure, per link and per LAG):

| Check | Severity |
|---|---|
| duplex differs | problem |
| speed differs | problem |
| MTU differs | warning |
| PVID (native VLAN) differs on a trunk, or access VLANs differ on an access link | problem |
| allowed VLAN sets differ (VLANs only on one side) | warning (lists them) |
| LAG on one side, single port on the other | problem |
| LAG member count differs | warning |
| LACP partner system differs between members | problem |
| member not attached / not in sync / defaulted | problem |

**Storage.**
- `link_findings` holds the current findings (link, check, both values, first seen, last seen).
- History is the findings' open/close events (`events` kind `link_mismatch`), retained like events (365 days).

**UI.**
- A **Link checks** list (filters: check, group, severity).
- The map marks links with a finding.
- A section in the port card ("far end: 1000 full, MTU 9216 — differs").
- The device page lists its mismatches.

**Alerts.** Separately: duplex/speed mismatch, VLAN mismatch, MTU mismatch, LAG/LACP problem. Defaults: on, on, off,
on.

**Toggle.** `link_checks`.

**Options to offer.**
- Which checks run.
- VLAN-set differences: warn, or ignore when one side is "all VLANs".
- Ignore list per link (e.g. intentional MTU difference to a router).
- Compare against the neighbour's LLDP view when the far end is unmanaged (on by default).

**Verify (real devices or vendor images, per driver).**
- LLDP-EXT tables per vendor (support differs: some send DOT1/DOT3 TLVs only when enabled).
- LACP partner columns.
- Which ifMtu value IRF ports / LAG interfaces report.

**Effort.** M. **Risks:** VLAN-set noise on trunks that legitimately differ (mitigated: "allowed vs actually used",
ignore list); unmanaged far ends report only via LLDP-EXT.

**Questions.** A1: alert on VLAN-set differences by default? *Recommendation: no, list them and alert only on PVID /
duplex / speed / LAG.* A2: MTU check default? *Recommendation: check on, alert off (customer setting).*

---

## B. IP and MAC history

**Goal.** Answer three questions:
- where was host X (MAC or IP) connected, and when;
- when was a MAC first seen;
- which moves happened between ports and switches.

**Exists.**
- `port_macs` (`0005:85-100`) holds the **current** location with `first_seen` / `last_seen`. On a move within the
  same switch and VLAN the row is **updated in place** (`ports/runner.py:389-397`), so the old port is lost.
- Rows not present are deleted after `port_mac_retention_days` (30, `services/settings.py:44`;
  `ports/runner.py:533-560`).
- `arp_entries`: IP → MAC with `first_seen` reset on a MAC change.
- `known_macs` (`0007_phase3.py:296-316`, feature `new_device_alerts`): first and last location of each MAC, but
  only while that feature is on.
- Find (`ports/search.py`) answers "where is it now".

**Missing.** An append-only **sightings history**:
- MAC ↔ port intervals;
- IP ↔ MAC intervals;
- first seen per MAC regardless of the new-device feature.

**Collection.** No new reads. The port-inventory run (10 min) already computes the FDB and ARP diff. It writes
**interval rows**:
- `mac_locations` (mac, device_id, if_index, vlan, from, to, open);
- `ip_bindings` (ip, vrf, mac, source_device_id, from, to, open).

An interval is closed when the entry disappears for two consecutive reads, so FDB aging does not fragment intervals.
**Uplink ports are excluded** (same uplink rule as Find, `ports/view.py:100-107`), which keeps the volume to access
ports.

**Storage.**
- Hypertables (plain fallback).
- Size: about one row per host per move per day. 5 000 hosts ≈ 2–5 million rows/year ≈ 0.5–1 GB/year.
- Retention `mac_history_days` (default 365).
- First seen per MAC in `mac_first_seen`, kept until the MAC is forgotten (option).

**UI.**
- Find gets a **History** tab: a timeline of ports and IPs for the searched MAC/IP, with a link to path trace from
  any past location.
- The port card shows "hosts on this port in the last 30 days".
- A **Moves** list with filters (MAC, vendor, switch, time).

**Alerts.** Separately:
- a MAC moved to another switch (off by default: laptops move);
- a MAC seen on two access ports at once (possible loop or spoofing; on);
- an IP's MAC changed (possible ARP spoofing or replacement; off; with an allow-list for VRRP/cluster virtual MACs
  and DHCP churn).

The new-device alert stays in `new_device_alerts` (unchanged).

**Toggle.** `mac_history`.

**Options to offer.**
- Retention.
- Include uplink ports (off).
- Randomised (locally administered) MACs: keep / ignore (default keep, marked).
- Which VLANs to exclude (e.g. guest Wi-Fi).

**Verify.** Nothing new on the devices. Volume measured on a real network after a week, and on a simulated large one.

**Effort.** M. **Risks:** volume on large guest networks (VLAN exclusion, uplink exclusion); privacy, since this is a
log of where devices were. Retention is a setting, and the history follows the viewer/admin rules (option B2).

**Questions.** B1: retention 365 days? *Recommendation: 365.* B2: may viewers see history, or admins only?
*Recommendation: admins and viewers (it is the same data as Find, over time); option to restrict.*

---

## E. Routing neighbours (OSPF and BGP)

**Goal.** Show the state of every OSPF and BGP neighbour, with alerts when a neighbour leaves Full / Established.

**Exists.** Nothing for routing protocols. Path trace adds:
- the L3 run with its `l3_collect` eligibility (devices that route; path-trace.md § 2.2);
- `l3_addresses`, which maps a neighbour address to a managed device.

The traps receiver (2b-3) can receive the standard notifications.

**Missing.** The neighbour tables.

**Collection.**

| Protocol | SNMP | SSH fallback (read-only) |
|---|---|---|
| OSPFv2 | OSPF-MIB `ospfNbrTable` `1.3.6.1.2.1.14.10.1` (`IpAddr` .1, `RtrId` .3, `State` .6: 1 down … 8 full, `Events` .7); `ospfIfTable` for the interface/area | Comware `display ospf peer`, CX `show ip ospf neighbors`, Gaia `show ospf neighbors` |
| OSPFv3 | OSPFV3-MIB `1.3.6.1.2.1.191` neighbour table | `display ospfv3 peer`, `show ipv6 ospfv3 neighbors` |
| BGP | BGP4-MIB `bgpPeerTable` `1.3.6.1.2.1.15.3.1` (`State` .2: 6 established, `AdminStatus` .3, `RemoteAddr` .7, `RemoteAs` .9, `FsmEstablishedTime` .16); IPv4 / default VRF only — vendor MIBs for VRFs, IPv6 and prefix counts (Cisco `CISCO-BGP4-MIB` accepted prefixes; Comware / CX to verify) | Comware `display bgp peer ipv4 [vpn-instance V]`, CX `show bgp all summary`, Gaia `show bgp peers` |
| Traps | OSPF-TRAP-MIB `ospfNbrStateChange`; BGP4-MIB `bgpEstablishedNotification` `1.3.6.1.2.1.15.0.1`, `bgpBackwardTransNotification` `.0.2` | — |

Interval: every **2 min** for the neighbour state column (small), plus a refresh within seconds after a trap. Full
tables every 10 min with the L3 run.

**Storage.**
- `routing_neighbors`: current state per device, protocol, VRF and neighbour (state, since, remote AS / router ID,
  prefixes when readable).
- `routing_neighbor_changes`: history (hypertable; retention 365 days).
- Device timeline lines.

**UI.**
- A **Routing** tab on the device page.
- A **Routing neighbours** screen: all sessions, filter by state/protocol.
- On the map, an optional overlay draws OSPF/BGP adjacencies between managed devices (via `l3_addresses`).
- Path trace shows the protocol of the route used.

**Alerts.** Separately:
- OSPF neighbour left Full (on);
- BGP session left Established (on);
- BGP session flapping (N changes in a window, on);
- prefixes received dropped by more than X % (off; only where readable).

The alert goes to the device that reports it. A session seen from both ends is grouped as **one** finding.

**Toggle.** `routing_neighbors`.

**Options to offer.**
- Which protocols.
- SNMP / SSH / both per device.
- **Expected neighbours** (learned baseline after 24 h: "a neighbour that existed is missing" also when the device
  forgets it entirely).
- Ignore list.
- Per-VRF on/off.

**Verify (per driver).**
- OSPF-MIB / BGP4-MIB support per vendor (Cisco, Juniper, Arista, Huawei and Comware implement them; CX, Gaia,
  FortiGate and PAN-OS to verify).
- VRF neighbours by SNMP.
- Whether the devices send these traps.

**Effort.** M. **Risks:** a neighbour that disappears from the table entirely (down long enough) is not "down" in the
MIB (mitigated by the learned expected-neighbour list); VRF/IPv6 coverage depends on vendor MIBs.

**Questions.** E1: protocol scope of the first slice? *Recommendation: OSPFv2 and BGP4 (IPv4, default VRF) from the
standard MIBs for all vendors; OSPFv3, BGP for IPv6 / VRFs and prefix counts through vendor MIBs or SSH in the follow-up;
IS-IS and EIGRP later.* E2: alert also on "expected neighbour missing"? *Recommendation: yes, after a 24 h learning period.*

---

## F. VLAN map

**Goal.** Show which VLAN exists on which switch and on which ports, and report:
- VLANs defined on one side of a trunk only;
- VLANs that exist but are unused;
- VLANs used on access ports but not carried to the gateway.

**Exists.**
- Per port: `untagged_vlans`, `tagged_vlans`, `pvid`, `mode` (`switch_ports`), from Q-BRIDGE static and current
  egress/untagged (`ports/collect.py:22-33, 210-227`).
- The trunk ends are known from `topology_links`.

**Missing.**
- **VLAN names** and **defined-but-unused VLANs**: `dot1qVlanStaticName` `1.3.6.1.2.1.17.7.1.4.3.1.1` is not walked.
  The VLAN list is only implied by the port bitmaps.
- Which device has an SVI (L3 interface) for the VLAN: from path trace's `l3_addresses` + `switch_ports.kind = vlan`.
- With MSTP, the VLAN → instance map comes from the STP collector (`stp_vlan_map`).

**Collection.**
- `dot1qVlanStaticName` (+ row status) is added to the port inventory walk.
- SSH fallback: `display vlan brief` / `show vlan`.
- The rest is computed from data already stored.

**Storage.**
- `switch_vlans` (device_id, vlan, name, has_svi, ports_untagged, ports_tagged, collected_at): current state.
- Changes as device timeline lines ("VLAN 30 created/removed").

**UI.** A **VLAN map** screen:
- a matrix VLAN × switch (cell: access ports count / trunk / SVI / defined only), filter by group/site;
- a per-VLAN view: the switches and trunks carrying it on the map, the gateway SVI, the access ports;
- findings list.

Also: a device page VLAN tab; the port card shows the VLAN name; Find accepts "vlan 30".

**Checks:**
- VLAN allowed on a trunk on one side only (also in A);
- VLAN with access ports but no path of trunks to any SVI;
- VLAN defined with no ports anywhere ("unused", info);
- same VLAN ID with different names on different switches (warning);
- VLAN carried on a trunk toward a switch that has no port in it (pruning candidate, info).

**Alerts.** Off by default: this is mostly hygiene. Optional: "VLAN not reachable from its gateway" (on when enabled)
and "VLAN created/removed" (off).

**Toggle.** `vlan_map`.

**Options to offer.**
- Treat VLAN 1 / default VLAN as normal or ignored.
- Name mismatches: warn or ignore.
- Scope per group/site, since VLAN IDs are reused across sites (a VLAN map per group/site with "VLAN domains" =
  groups, chosen by the admin).

**Verify (per driver).** `dot1qVlanStaticName` per vendor (some use vendor VLAN MIBs, e.g. Cisco VTP-MIB `vtpVlanName`); VLANs defined without ports appear in
the static table.

**Effort.** M. **Risks:** VLAN IDs reused across sites (handled by VLAN domains); large VLAN counts on the matrix (the
phone layout uses per-VLAN cards).

**Questions.** F1: default scope of a VLAN map, given that many organisations reuse VLAN IDs across sites?
*Recommendation: VLAN domains per top-level group by default; the customer can merge or split them.*

---

## G. Subnet usage

**Goal.** Used addresses per subnet, and subnets about to fill up.

**Exists.**
- `arp_entries` (IPv4, present, `first_seen`/`last_seen`).
- With path trace: `l3_addresses` (interface address + prefix per device and VRF) and `arp_entries.vrf`
  (path-trace.md § 2.3).
- With B: `ip_bindings`, which gives "seen in the last N days".

**Missing.**
- The subnet list itself, which comes from path trace's `l3_addresses` (SVIs / routed interfaces; /31 and /32
  excluded).
- **DHCP scopes:** not visible to SNMP in general. They are readable only where the network device itself is the
  DHCP server or relay. As options:
  - Cisco IOS `show ip dhcp pool`;
  - Comware `display dhcp server pool` / `display dhcp server ip-in-use`;
  - Huawei `display ip pool`;
  - MikroTik `/ip dhcp-server lease print count-only`;
  - FortiGate `execute dhcp lease-list`;
  - pfSense / OPNsense (API or shell);
  - Check Point Gaia `show dhcp server …` (to verify);
  - all read-only.
- Windows / Infoblox / other DHCP servers are **out of scope** (an API option later, on request).

**Collection.**
- Computed hourly from stored data: per subnet, the addresses **active now** (present in ARP), **seen in 1 / 7 / 30
  days** (from B, or ARP `last_seen` without B), and the size.
- Optional DHCP pool numbers by SSH, daily.

**Storage.**
- `subnet_usage` holds the current values.
- `subnet_usage_daily` is the trend (hypertable, 400 days), about 1 row per subnet per day.

**UI.**
- A **Subnets** screen: subnet, VLAN / SVI, gateway device, VRF, size, active, seen 30 d, % (bar), trend sparkline,
  DHCP pool if read.
- A per-subnet page: the address list (IP, MAC, vendor, name, last seen, where connected), free ranges, addresses not
  seen for 30 / 90 days ("reclaim candidates").
- Links to Find and path trace.

**Alerts.** Separately: subnet above warning % (80) / critical % (90) by the chosen measure; DHCP pool above % (where
read). Both on when the feature is on.

**Toggle.** `subnet_usage`.

**Options to offer.**
- Measure for "used": active now / seen in 7 days / seen in 30 days (default 7).
- Thresholds per subnet or group.
- Exclude subnets (point-to-point, management).
- Count gateway/VRRP addresses or not.

**Verify.**
- DHCP pool commands per driver.
- Default ARP timeouts per vendor (Cisco 4 h, Comware 20 min, others vary) compared with the 10-minute read: a long
  ARP timeout overstates "active now", hence the choice of measure.

**Effort.** S once path trace's PT-1 is merged (M without it). **Risks:** ARP only shows hosts that talked recently
(hence the choice of measure); static hosts that are silent are invisible.

**Questions.** G1: DHCP sources in scope? *Recommendation: pools from network devices in the drivers above;
Windows DHCP / Infoblox / ISC Kea through their APIs as a later option.* G2: "used" measure? *Recommendation: seen in 7 days.*

---

## H. Inventory and versions

Name: **"Hardware & software" / "חומרה ותוכנה"**. "Inventory" / "מלאי" is already the name of the device-tree panel
(`nav.inventory` in the locales).

**Goal.**
- Serial numbers, model, software version per device and per module / stack member / PSU / transceiver.
- Odd or old versions.
- Export.
- Optionally, matching versions to known vulnerabilities.

**Exists.**
- `devices.identity` JSONB from discovery: `vendor`, `model`, `sys_object_id`, `sys_descr`, `device_class`
  (`discovery/identify.py:30-41`). The version is only inside free-text `sys_descr`.
- Config backups contain version lines for some platforms.
- No ENTITY-MIB walk anywhere.

**Missing.** Structured hardware and software inventory, and its history.

**Collection.**
- ENTITY-MIB `entPhysicalTable` `1.3.6.1.2.1.47.1.1.1.1`: `Descr` .2, `ContainedIn` .4, `Class` .5, `Name` .7,
  `HardwareRev` .8, `FirmwareRev` .9, `SoftwareRev` .10, `SerialNum` .11, `MfgName` .12, `ModelName` .13.
- Vendor objects where ENTITY-MIB is thin: Check Point `svnVersion` / OS objects under `1.3.6.1.4.1.2620.1.6`;
  Aruba / Comware entity extensions (to verify).
- A pure `sys_descr` parser per vendor for the OS version as fallback.
- SSH fallback per driver:
  - Cisco `show inventory` / `show version`;
  - Junos `show chassis hardware`;
  - EOS `show inventory`;
  - Comware `display device manuinfo`;
  - Huawei `display device` / `display elabel`;
  - CX `show system` / `show inventory`;
  - Gaia `show version all`;
  - FortiOS `get system status`;
  - PAN-OS `show system info`.
- Daily and on demand. Transceivers are shared with phase 4's optics DOM (§ 15.5.1, same ENTITY-MIB rows).

**Storage.**
- `device_hardware`: current entity rows per device.
- `device_hardware_changes`: history. A serial changed = part replaced; a version changed = upgrade. Each becomes a
  timeline line and an event.
- Retention 5 years (small).

**UI.**
- A **Hardware & software** screen: one row per device (vendor, model, serial, version, uptime, last change) with a
  column chooser.
- A **version distribution** per model.
- Expandable component rows (stack members, modules, PSUs, transceivers).
- **Export CSV** (and XLSX later); the device page section; Find by serial.

**"Odd / old" (options):**
- "odd" = differs from the most common version of the same model (or from an admin-chosen **baseline version** per
  model / family);
- "old" = below the admin's **minimum version** per family.

The product has no release-date database, so "old" is defined by the admin.

**Vulnerability matching (options to decide, H2):**
1. none;
2. **admin-maintained list** of known-bad versions per family with a note and link (v1 recommendation: no
   network access, no false matches);
3. upload of vendor **CSAF advisory files** (HPE/Aruba, Check Point, Cisco publish CSAF/CVRF), matched offline by
   product and version range;
4. online feeds (NVD / vendor CSAF) through the proxy, checked daily (egress guard; matching by CPE gives false
   positives on network gear).

**Alerts.** Separately: version changed (on, info), serial/part replaced (on, info), device below minimum version
(off), matched advisory (off; with options 2–4).

**Toggle.** `hw_inventory`.

**Options to offer.** Baseline / minimum per family; which component classes to show; vulnerability source (above);
export columns.

**Verify (per driver).**
- `entPhysicalTable` quality per vendor: stacks (IRF, VSF, StackWise, Virtual Chassis), modules, transceivers.
- Firewalls on open servers / VMs have no hardware serial.

**Effort.** M (plus S for options 3/4). **Risks:** ENTITY-MIB quality varies (fallbacks); vulnerability matching
creates false confidence (hence the admin list first).

**Questions.** H1: default baseline? *Recommendation: most common by
default, override per model.* H2: vulnerability matching? *Recommendation: option 2 now, option 3 later; no online
feeds unless asked.*

---

## I. Availability reports (improvement of the existing reports)

**Goal.** Monthly uptime per device, site and link (including ISP lines), and a clear rule for how maintenance
windows count.

**Exists.**
- Reports (toggle `reports`, phase 3): availability (SLA %) per device and group, with `measured = period − paused −
  unknown − unreachable − maintenance` and `downtime = down outside maintenance` (`reports/compute.py:87-128`,
  architecture § 13.6.2).
- Maintenance intervals from events (`reports/compute.py:140`, `reports/data.py:203`).
- Monthly / weekly schedules, email, printable page.
- Port flapping episodes (`port_flap_episodes`).

**Missing.**
- **Links:** availability of a topology link. It needs the status history of an interface sensor on one end, because
  `switch_ports` is a snapshot without history.
- **Lines** (ISP and WAN): a named object = an interface sensor and/or a ping sensor to the provider's next hop, with
  a contractual SLA target and the provider's name.
- **Sites:** today groups do this; "site" = a group marked as a site.
- A choice of how maintenance counts.
- Business hours.

**Collection.** None new. Links and lines use existing sensors; the UI offers "Monitor this link" (creates the
interface sensor on one or both ends) and "Define as line". Line quality figures come from J when present.

**Storage.**
- `report_lines` (name, provider, circuit ID, sensors, SLA target %, business-hours calendar).
- A `site` flag on groups.
- Report runs are stored as today.

**UI.**
- New report sections: **Sites**, **Links**, **Lines** (availability %, outages count and longest, SLA met/missed,
  average latency/loss from J).
- A per-line monthly page for discussions with the provider.
- The settings page lists lines.

**Maintenance counting (options; per report):**
- excluded from the measured time (today's rule, default);
- counted as downtime;
- counted as uptime;
- shown both ways (operational vs contractual).

**Business hours (option):** measure only inside a weekly calendar (per report or per line).

**Alerts.** Optional "SLA at risk": the month's availability is already below target. Off by default.

**Toggle.** None. It is an improvement of `reports` and follows that toggle. Lines and sites are always available
while reports are on.

**Options to offer.** Above; plus "unknown / not monitored" counted as available, unavailable or excluded (today:
excluded).

**Verify.** Nothing on devices. Lines and their SLA targets are **customer configuration** (per line, defaults: 99.9 %, no
business hours).

**Effort.** M. **Risks:** an outage of the server itself appears as "unknown" (stated in the report; HA later).

**Questions.** I1: how should maintenance count by default? *Recommendation: excluded (as today), with "show both"
for lines with a contract.* I2: default SLA target for a new line? *Recommendation: 99.9 %, editable per line.* I3:
business-hours calendars? *Recommendation: yes, optional per report and per line.*

---

## J. Line quality probes

**Goal.** Latency, jitter and packet loss to chosen targets:
- from the NetworkMonitor server;
- optionally from devices, by reading the results of read-only **IP SLA / NQA** operations by SNMP.

**Exists.**
- The ping sensor (`poller/checks/ping.py`) returns `latency_ms` (average) and `packet_loss_pct` only (line 38). No
  jitter, min/max or per-probe values.
- Interval and thresholds per sensor; history charts.

**Missing.**
- Jitter (mean absolute difference of consecutive RTTs, RFC 3550-style) and min/max.
- A "quality" view across targets.
- Device-side results.

**Collection.**
1. **Server side** (an improvement of the ping sensor, no toggle): new channels `jitter_ms`, `rtt_min_ms`,
   `rtt_max_ms` from the same probes. An option for more probes per check (count 10–100, spacing 20–1000 ms).
2. **Device side** (new, toggle): **read** existing operations only; the product never creates or changes them:
   - DISMAN-PING-MIB `pingResultsTable` `1.3.6.1.2.1.80.1.3` (Comware NQA exposes it; to verify);
   - Comware HH3C-NQA MIB (jitter results; to verify);
   - Cisco CISCO-RTTMON-MIB `1.3.6.1.4.1.9.9.42` (`rttMonLatestRtt…`, jitter stats);
   - Aruba CX IP SLA (vendor MIB or `show ip-sla <name> results` by SSH; to verify);
   - Juniper RPM (DISMAN-PING-MIB plus JUNIPER-RPM-MIB);
   - Huawei NQA (DISMAN-PING-MIB / NQA-MIB);
   - Arista (connectivity monitor, via SSH; to verify).
   - The admin chooses which operations to import. Each becomes a sensor on that device.
   - The customer configures the operations on the device (README examples per vendor).

**Storage.** Existing sensor measurements (TimescaleDB / plain), existing retention.

**UI.**
- A **Line quality** screen: targets as rows, columns latency / jitter / loss (now, 24 h, 30 d), coloured by
  thresholds; per-target chart with all three.
- "Add target" (server side: host or IP, passing the existing target validation).
- "Import device probes" (device side: lists the operations found on a device).
- Lines (I) show their quality.

**Alerts.** Thresholds per channel, as for any sensor (latency, jitter, loss: each its own threshold and switch).

**Toggle.** Server-side channels: none (sensor improvement). Device-side import and the screen: `line_quality`.

**Options to offer.** Probe count and spacing; packet size; DSCP marking of probes (server side, where the OS allows;
optional); which device operations to import; thresholds per target.

**Verify (per driver).**
- Which MIB exposes the results of the vendor's probe operations.
- The unprivileged ICMP socket gives per-probe RTTs in the container (it does today for icmplib).

**Effort.** M (S for the server-side channels alone). **Risks:** jitter from the server includes server-side
scheduling noise (documented; more probes help); device-side depends on what the customer has configured.

**Questions.** Targets are customer configuration. J1: offer target presets? *Recommendation: yes: "my default
gateway", "public DNS resolvers", "each site's gateway", "cloud region endpoints" as suggestions, none created
automatically.* J2: device-side MIBs in the first slice? *Recommendation: DISMAN-PING-MIB (multi-vendor), Cisco
RTTMON, Juniper RPM; others in the follow-up.*

---

## K. Firewall monitoring (vendor selectable)

**Goal.**
- HA state;
- VPN tunnels;
- sessions;
- load;
- for the four most deployed enterprise firewalls in the first slice (Check Point, FortiGate, Palo Alto, Cisco ASA / FTD),
  then pfSense / OPNsense and Sophos;
- the vendor is selectable per device, with auto-detection.

**Exists.**
- The `checkpoint_gaia` device template (`templates/library/checkpoint/checkpoint_gaia.yaml`):
  - CPU, memory;
  - concurrent connections and connection-table usage (`fwNumConn` / `fwConnTableLimit`);
  - ClusterXL state (`haState` `1.3.6.1.4.1.2620.1.5.6.0`) and status code (`haStatCode` `.1.5.101.0`);
  - a **count** of VPN tunnels up (walk of `…2620.500.9002.1.3`);
  - temperatures, fans.
- A FortiGate template (`templates/library/fortinet/fortinet_fortigate.yaml`).
- The Check Point backup driver.
- Path trace adds the Check Point probe driver (path-trace.md § 4.5.1).

**Missing.**
- A **per-tunnel** list (peer, name, state, since).
- Per-member cluster view.
- Policy name and install time.
- Blade / update status.
- Throughput and accelerated share.
- A firewall-oriented screen.

**Collection (driver per vendor, selectable; auto-detection by sysObjectID).**

| Vendor | SNMP (read) | SSH (read-only, fallback) | API (option) |
|---|---|---|---|
| **Check Point** | CHECKPOINT-MIB: tunnel table `1.3.6.1.4.1.2620.500.9002.1` (peer IP, peer object name, state, community, interface — columns to verify), cluster `haState`, `haStatCode`, cluster member/interface tables, `fwPolicyName` `1.3.6.1.4.1.2620.1.1.2.0` / `fwInstallTime` `.1.1.3.0`, connections, `fwKernelBuild`, SecureXL / throughput objects (to verify per version) | `cphaprob state`, `cphaprob -a if`, `fw stat`, `vpn tu tlist` (read-only listing; to verify), `fwaccel stat` | Management API (`show-gateways-and-servers`, policy install status) — read-only API admin; optional |
| FortiGate | FORTINET-FORTIGATE-MIB `fgVpnTunTable`, `fgHaStatsTable`, sessions, CPU/mem | `get vpn ipsec tunnel summary`, `get system ha status` | FortiOS REST (read-only token), option |
| Palo Alto | PAN-COMMON-MIB HA state, sessions; tunnels via `panGPGW…` / IKE objects (to verify) | `show vpn ipsec-sa`, `show high-availability state` | XML API (read-only), option |
| Cisco ASA / FTD | CISCO-IPSEC-FLOW-MONITOR-MIB, CISCO-FIREWALL-MIB, CISCO-UNIFIED-FIREWALL-MIB | `show vpn-sessiondb summary`, `show failover` | FMC REST (read-only), option |
| pfSense / OPNsense (follow-up) | BEGEMOT-PF-MIB (states), CARP via HOST/IF objects; HOST-RESOURCES | shell `pfctl -si`, `ifconfig` CARP status, `ipsec statusall` / `swanctl --list-sas` | OPNsense REST API (read-only key) |
| Sophos Firewall (follow-up) | SFOS-FIREWALL-MIB (HA, VPN, services; to verify) | — (menu console) | XML API (read-only), option |

Interval: 1 min for HA and tunnel state, 5 min for the rest.

**Storage.**
- `fw_tunnels` (current), `fw_tunnel_changes` (history, 365 days).
- Cluster members as linked devices.
- Numeric values (sessions, throughput, load) as sensor channels.

**UI.**
- A **Firewalls** screen: per firewall / cluster, the HA state with members (active / standby / down), policy name
  and install time, sessions vs limit, CPU / memory, throughput, tunnels up / total.
- A **VPN tunnels** list (peer, name, state, since, last change), filter by state.
- A device page firewall tab.
- Path trace firewall hops link here.

**Alerts.** Separately:
- cluster failover (active member changed; on);
- cluster degraded (a member down / not ready; on);
- tunnel down (per tunnel or "any permanent tunnel"; on), with a selectable list of important tunnels;
- connection table above % (on, 80);
- policy installed (info, off);
- blade update failed (off; where readable).

**Toggle.** `firewall_monitoring`.

**Options to offer.**
- Vendor driver per device (auto or explicit).
- SNMP / SSH / API per device.
- Which tunnels are important.
- Count all tunnels or only permanent tunnels (Check Point non-permanent tunnels are down when idle — a classic false
  alarm, so the default is permanent tunnels only).

**Verify (per driver and version).**
- Tunnel tables and states per vendor and version (e.g. CHECKPOINT-MIB tunnel columns per Gaia release).
- Cluster / HA member tables.
- The minimum read-only account privilege for each SSH command.
- Virtual contexts (Check Point VSX, FortiGate VDOMs, ASA contexts, PAN-OS vsys) by SNMP.

**Effort.** L for the first slice (framework + Check Point M, each further vendor S–M); follow-up slice M. **Risks:**
permanent vs on-demand tunnels; virtual contexts; MIB differences across versions.

**Questions.** K1: first-slice vendors? *Recommendation: Check Point, FortiGate, Palo Alto, Cisco ASA / FTD.* K2:
default tunnel alert scope? *Recommendation: permanent / always-on tunnels only; "important tunnels" is customer
configuration.* K3: management APIs (Check Point Management API, FortiManager, Panorama, FMC) in v1? *Recommendation:
optional transport in the follow-up; SNMP first, SSH for what SNMP lacks.* K4: virtual contexts? *Recommendation: by
SNMP per context in v1.*

---

## L. Wireless

**Goal.** APs, controllers, client counts, busy channels, for the common wireless systems. Each one is a selectable
driver (§ Vendor coverage).

**Exists.**
- The `aruba_wifi` template (`templates/library/aruba/aruba_wifi.yaml`): for Instant (`AI-AP-MIB`,
  `1.3.6.1.4.1.14823.2.3.3.1`) and Mobility Controller (`WLSX-WLAN-MIB`, `1.3.6.1.4.1.14823.2.2.1.5`) it gives APs-up
  counts, per-AP status sensors and a client count.
- APs on switch ports are recognised by LLDP and the port kind (`ports/kind.py`).

**Missing.**
- An **AP table** (name, model, serial, IP, group, controller, switch port, uptime, clients).
- **Radio data** (band, channel, width, transmit power, channel utilisation, noise, clients per radio).
- Client counts per SSID.
- A wireless screen.
- AOS 10 / Aruba Central: APs are managed from the cloud and have no controller SNMP for them.

**Collection (driver per vendor / mode, selectable).**

| Source | Data |
|---|---|
| Aruba Mobility Controller / Conductor (AOS 8) | WLSX-WLAN-MIB AP table, radio table (channel, utilisation, noise, clients), SSID/ESSID stats; SSH `show ap database`, `show ap active`, `show ap radio-summary` (fallback) |
| Aruba Instant (AOS 8 IAP) | AI-AP-MIB AP and radio tables via the virtual controller |
| Aruba Central (AOS 10 / cloud) | Central REST API (OAuth app credentials stored AES-GCM; host fixed per Central cluster; egress guard): APs, radios, clients per SSID — read-only scopes |
| Cisco WLC (AireOS) / Catalyst 9800 (first slice) | AIRESPACE-WIRELESS-MIB (AP and radio tables, clients per SSID), CISCO-LWAPP-AP-MIB; C9800 implements both (to verify per release) |
| Ubiquiti UniFi (first slice) | UniFi Network Application API (local read-only account; self-hosted or UniFi OS; egress guard): devices, radio stats, clients per SSID |
| Cisco Meraki (follow-up) | Dashboard API (read-only API key): devices, status, clients, channel utilisation |
| Ruckus (follow-up) | SmartZone / RUCKUS One API; ZoneDirector MIB |
| Fortinet FortiAP (follow-up) | FORTINET-FORTIGATE-MIB wireless controller tables (`fgWc…`) on the FortiGate |
| MikroTik (follow-up) | CAPsMAN / wifi package: SSH `/caps-man registration-table print count-only`, `/interface wifi …` |
| Extreme (follow-up) | ExtremeCloud IQ API; Extreme Campus Controller MIB |

Interval 5 min (radio stats); AP table 15 min.

**Storage.**
- `wifi_aps`, `wifi_radios` (current).
- Client and utilisation series as sensor channels (existing measurements).
- `wifi_ap_changes` history (AP up/down, reboots, channel changes; 90 days).

**UI.**
- A **Wireless** screen: controllers, AP list (status, clients, switch port link → ports view), radio table with
  utilisation bars, "busiest channels" (by utilisation / clients), clients per SSID chart.
- AP pages as devices or sub-entities (decision in the detailed design).
- The map can show APs under their switch port.

**Alerts.** Separately: AP down (on), controller / VC down (existing ping/status), channel utilisation above % for N
minutes (off, 80 % / 15 min), clients per AP above N (off), AP rebooted (off).

**Toggle.** `wireless`.

**Options to offer.** Vendor / mode driver per controller; SNMP / SSH / API; which APs are important (alert only for
those, or for all); thresholds per AP group.

**Verify (per driver).**
- MIB tables per controller family and version.
- API mocks built from vendor documentation for UniFi, Meraki and Central, checked later against a real account.

**Effort.** L for the first slice (framework + Cisco, Aruba, UniFi); follow-up slice L (APIs). **Risks:** large AP counts (tables, not sensors per AP);
AOS 10 needs the cloud API; client data must not expose user identities (counts only in v1).

**Questions.** L1: first-slice vendors? *Recommendation: Cisco WLC / 9800 and Aruba controller + Instant (SNMP, most
deployed on-premises), Ubiquiti UniFi (very common in small organisations); cloud-managed systems (Meraki, Central,
ExtremeCloud IQ) in the follow-up.*
L2: AP pages as full devices or entries under the controller? *Recommendation: entries under the controller (no
sensor explosion), with an option to promote important APs to devices.*

---

## M. Dependencies

| Feature | Needs | Shares collection with |
|---|---|---|
| Path trace (PT, 1.12.0) | — | STP collector; L3 run (addresses, routes, VRRP, ARP from L3 devices) |
| STP (1.12.0, can ship first) | — | path trace |
| A link checks | port inventory + topology (exists); adds `ifMtu`, LLDP-EXT, LACP columns | F (VLAN data), STP (link pairing) |
| B MAC/IP history | port inventory (exists) | G (seen-in-N-days), path trace (trace from a past location) |
| E routing neighbours | PT-1's L3 run and `l3_addresses` (to name neighbours) | path trace (route protocol) |
| F VLAN map | port inventory; better with PT-1 (`l3_addresses`, SVIs) and STP (`stp_vlan_map`) | A |
| G subnet usage | **PT-1** (`l3_addresses`, `arp_entries.vrf`); better with B | B |
| H hardware & software | — | phase-4 optics DOM (same ENTITY-MIB rows), config compliance (versions) |
| I availability reports | reports (exists); better with J (line quality) | J |
| J line quality | ping sensor (exists) | I |
| K firewall monitoring | Check Point template (exists); PT-7 probe driver for SSH parts | path trace firewall hops |
| L wireless | wireless driver framework; API mocks for cloud-managed systems | — |
| Phase 4 cloud view 1.10.0, flow logs 1.11.0 | — | path trace's AWS continuation (PT-8) |
| Phase 4 certs / optics / PoE / S3 | — | optics + PoE are **network** features and share ENTITY-MIB with H |
| Phase 4 HA | — | every new collector is `runs_on: active` (architecture § 15.0.2) |
| Phase 4 compliance / capture | — | compliance uses H's versions and the driver library |

## N. Release orderings (the owner chooses the order)

Common principles:
- shared collection first (path trace's L3 run and the STP collector are already in 1.12.0);
- quick wins early;
- features with the widest vendor matrix and API integrations (firewalls, wireless) later, so simulators, API mocks
  and vendor-image captures can be prepared meanwhile.

The J server-side channels and B's history writer are small enough to come early in any ordering.

### Option 1 — network features before the rest of phase 4 (recommended)

Optics DOM and PoE per port move from phase 4's 4c into the network block: they are network features and share the
ENTITY-MIB walk with H. Certificates and S3 backups stay with the infrastructure part.

| Version | Content | Why here |
|---|---|---|
| 1.10.0 / 1.11.0 | cloud view, VPC flow logs (unchanged) | already planned |
| 1.12.0 | path trace + STP (STP can ship first as 1.12.0-a or its own minor) | shared collection |
| 1.12.x (small) | **J server-side jitter/min/max** on the ping sensor | a quick win, no toggle, no dependency |
| **1.13.0** | **A link checks + F VLAN map + B MAC/IP history** | all extend the port-inventory / LLDP collection; quick wins on data already collected |
| **1.14.0** | **E routing neighbours + G subnet usage + I availability reports (sites, links, lines) + J device-side probes** | E and G build on 1.12.0's L3 run; I and J belong together (lines and their quality) |
| **1.15.0** | **H hardware & software + optics DOM + PoE per port** | one ENTITY-MIB / transceiver collection |
| **1.16.0** | **K firewall monitoring + L wireless** | widest vendor matrices and API integrations; simulators and mocks prepared in the releases before |
| 1.17.0 | certificates + S3 backups | infrastructure |
| 1.18.0 | high availability | infrastructure |
| 1.19.0 | configuration compliance + traffic capture | compliance benefits from H's versions |

### Option 2 — interleaved with phase 4

Phase 4 keeps its grouping. Network releases alternate with it, so HA and backups arrive earlier.

| Version | Content |
|---|---|
| 1.12.0 | path trace + STP |
| 1.12.x | J server-side channels |
| 1.13.0 | A + F + B |
| 1.14.0 | certificates, optics DOM, PoE per port, S3 backups (4c) **+ H** (shares ENTITY-MIB with optics) |
| 1.15.0 | E + G + I + J device-side |
| 1.16.0 | high availability |
| 1.17.0 | K + L |
| 1.18.0 | compliance + capture |

**Recommendation: Option 1.**
- It follows the owner's wish to finish the network part first.
- It keeps one collection effort per release.
- It leaves time to build the firewall and wireless simulators and API mocks before 1.16.0.

Option 2 is better only if HA or S3 backups become urgent (e.g. after a server outage).

**Can be pulled earlier as small releases between the phase-4 releases** (either option):
- J server-side channels (S);
- B history writer without its UI, so history starts accumulating early (S);
- the `ifMtu` / VLAN-name additions to the port walk that A and F use (S).

## O. Open questions (summary, with recommendations)

| # | Question | Recommendation |
|---|---|---|
| O1 | Ordering: Option 1 or Option 2? | **Option 1** |
| O2 | Move optics DOM + PoE per port into the network block? | **yes** |
| A1 / A2 | VLAN-set differences alert; MTU check default? | list, no alert; MTU check on, alert off |
| B1 / B2 | history retention; viewers see history? | 365 days; yes, restrictable |
| E1 / E2 | protocol scope of the first slice; alert on a missing expected neighbour? | OSPFv2 + BGP4 from standard MIBs, the rest in the follow-up; yes after 24 h learning |
| F1 | default VLAN-map scope | VLAN domains per top-level group, customer can merge / split |
| G1 / G2 | DHCP sources; "used" measure? | network-device pools in v1, server APIs later; seen in 7 days |
| H1 / H2 | baseline versions; vulnerability matching? | most common + override; admin list now, CSAF upload later |
| I1 / I2 / I3 | maintenance counting; default SLA target; business hours? | excluded + "show both" for lines; 99.9 % editable; optional calendars |
| J1 / J2 | target presets; device-side MIBs in the first slice? | presets as suggestions only; DISMAN-PING, Cisco RTTMON, Juniper RPM |
| K1–K4 | first-slice firewall vendors; tunnel alert scope; management APIs; virtual contexts | Check Point, FortiGate, Palo Alto, ASA / FTD; permanent tunnels; APIs in the follow-up; contexts by SNMP |
| L1 / L2 | first-slice wireless vendors; AP pages? | Cisco WLC / 9800, Aruba controller + Instant, UniFi; entries under the controller |

## P. First real-network verification environment

The owner's office network is the first real network these features are tested on. Its equipment does not shape the
design.
- Its equipment: HPE Comware (IRF) and Aruba CX switches, Check Point firewalls (Gaia, cluster), probably RSTP, Aruba
  wireless (product line not yet confirmed).
- **Verifiable there:**
  - A, B, F and G on Comware / Aruba CX;
  - E only if OSPF/BGP run there;
  - H on Comware / CX / Gaia;
  - I and J (server side) anywhere;
  - J device side only if NQA / IP SLA operations exist;
  - K on Check Point (incl. ClusterXL);
  - L on the Aruba system in use.
- **Verified only by simulators, vendor documentation, API mocks and vendor virtual images:**
  - every other driver in § Vendor coverage (Cisco, Juniper, Arista, Huawei, MikroTik, FortiGate, Palo Alto, ASA / FTD,
    pfSense / OPNsense, Sophos, Cisco / UniFi / Meraki / Ruckus / Extreme wireless);
  - large-scale sizing.

  These stay `unverified` in the UI until confirmed on real equipment.
