# Path trace (proposed release 1.12.0) — design

"Path check" / "בדיקת מסלול". The user chooses a computer X and a destination and sees every hop the traffic passes
through, like Cisco Packet Tracer does in simulation, but on the real network. NetworkMonitor is a product for many
different organisations. The feature is therefore **vendor-neutral by design**: it uses standard MIBs and standard CLI
families first, and then a driver mechanism with the commonly deployed vendors as selectable options (§ 4.4). Nothing in
the design depends on one organisation's equipment. The owner approved one screen with **both** views:

1. **Computed path** (חישוב מסלול): built from data NetworkMonitor already collects or will collect. Find X's
   access switch and port (MAC / ARP), walk Layer 2 up to X's gateway, then follow the routing tables hop by hop to the
   destination. Draw it on the topology map with the in/out port, VLAN, link and sensor state of every hop.
2. **Live check** (בדיקה חיה): SSH to X's gateway (and optionally to each hop) and run **read-only** `ping` /
   traceroute, using as the source the gateway's own address in X's VLAN. Compare the answer with the computed path.

Status of this file: **design for review (revision 3, 2026-11-29)**.
- Revision 2: STP visibility became its own separable feature sharing the STP collector ([stp.md](stp.md)), and
  firewall drivers are in the first slice.
- Revision 3 (general audience): vendor-neutral driver scope for switches/routers and firewalls, questions rewritten
  as product decisions, sizing for small to large organisations (§ 2.6). The owner's network appears only as the
  first verification environment (§ 11). It has no contract sections in
`api.md` / `data-model.md` yet; those are written in slice PT-0 after the owner answers § 9. Proposed for release
**1.12.0**, after the cloud part of phase 4 (1.10.0 cloud view, 1.11.0 VPC flow logs; see roadmap.md).

Hebrew summary for the owner: [path-trace-summary.he.md](path-trace-summary.he.md).

Contents: § 1 what exists today · § 2 data collection for what is missing · § 3 the path algorithm · § 4 live check ·
§ 5 UX · § 6 API, data model, toggle and settings · § 7 security and safety · § 8 slices, tests, effort, risks ·
§ 9 options and open questions · § 10 Hebrew and English terms.

## Owner rules applied

| Rule | How this design meets it |
|---|---|
| New feature behind its own toggle, OFF by default (also after an upgrade) | toggle `path_trace`; live checks have a second switch, `path_trace_live_enabled`, also OFF (§ 6.4). While the toggle is OFF no new data is collected and the upgrade changes nothing |
| The system never changes device configuration | only `display` / `show` / `ping` / `tracert` / `traceroute` from a **separate probe allow-list** with typed arguments (§ 4.3). No configuration mode, no `save`, no `undo`, no session settings other than paging |
| No user input can inject a command | commands are templates with typed placeholders; every value is parsed (IP literal, VRF from the device's own list, small integers) and the rendered line is checked again (§ 4.3, § 7.1) |
| Never store or display secrets | commands contain no secrets; raw output is masked with the driver's RE2 secret patterns and kept only as a capped excerpt for admins (§ 4.7) |
| "Offer all the options, let the user choose" | sources by IP, hostname, MAC, device, port or a Find result; route data from SNMP, SSH or both per device; live check from the server, the gateway, any hop or every hop; who may run what is a setting (§ 6.4, § 9) |
| Every user preference in the account (`useAccountPref`), never in the browser | the new `pathtrace.*` preference keys (§ 5.8) |
| Hebrew RTL + English, phone widths | § 5.6, § 10 |
| Security baseline: RE2, netguard / egress guard, AES-GCM secrets, roles, audit | § 7 |
| Product for many organisations: vendor-neutral, standards first | standard MIBs for all collection (§ 2.1). Probe drivers for the commonly deployed switch/router and firewall vendors, split into a first slice and follow-ups by market prevalence and simulator testability (§ 4.4). The driver is selectable per device, with auto-detection. Defaults and limits are sized for small to large organisations (§ 2.6) |

---

## 1. Inventory: what exists today (verified in the code of `rel-1.9.0`)

### 1.1 Topology (LLDP / CDP)

| What | Where | Facts |
|---|---|---|
| Collection | `backend/netmon/topology/collect.py:18-26` | SNMP walks of LLDP-MIB (local chassis/ports, remote table, remote management addresses) and CISCO-CDP-MIB `cdpCacheTable`; `ifName` / `ifDescr` map port names to ifIndex |
| Storage | `migrations/versions/0004_phase2b1.py:150-192`, `models/phase2b.py:51-96` | `topology_neighbors` (unmanaged chassis: `chassis_id`, `sys_name`, `mgmt_address`), `topology_links` (`a_device_id`, `a_if_index`, `a_port`, `b_device_id` **or** `b_neighbor_id`, `b_if_index`, `b_port`, `source` lldp/cdp/manual, `stale`, `missed_refreshes`) |
| Refresh | `topology/scheduler.py:26`, `services/settings.py:40` | every `topology_refresh_min` = **30 min** by default, plus on demand (`POST /api/topology/refresh`) |
| Staleness | `topology/refresh.py:35` | a link not seen in `STALE_AFTER = 3` consecutive refreshes becomes `stale` (kept, drawn dashed) |
| Manual links | `api/topology.py:399-485` | admins can add links for devices without LLDP |
| Shortest path today | `assistant/tools_core.py:779-826` | the assistant's `topology_path` tool: a BFS over **device-to-device** links (unmanaged neighbours skipped), up to 16 hops. It knows nothing about VLANs, routing or which way traffic really goes |

### 1.2 Switch ports view and "connected device" data

| What | Where | Facts |
|---|---|---|
| Ports | `migrations/versions/0005_phase2b2.py:41-81` (`switch_ports`) | latest snapshot per port: name/alias, kind (`physical`, `lag`, `vlan`, `mgmt`, `other`), admin/oper, speed, duplex, `pvid`, `mode` access/trunk, `untagged_vlans[]`, `tagged_vlans[]`, PoE, rates, errors, `mac_count`, `collected_at` |
| LAG membership | `0006_phase2b3.py:141-142`, `ports/collect.py:728-760` | `switch_ports.lag_if_index`, `lag_attached` from IEEE8023-LAG-MIB, else `ifStackTable` (feature `lag`); members inherit the LAG's VLANs and MACs |
| IRF | `0009_v131.py:30` | `switch_ports.irf_port` for Comware IRF stacks |
| MAC table (FDB) | `ports/collect.py:33-36`, `0005:85-100` (`port_macs`) | dot1q `dot1qTpFdbTable` (per VLAN) or dot1d `dot1dTpFdbTable`; stored per (device, MAC, VLAN) with `if_index`, `present`, `first_seen`, `last_seen`. Cap `FDB_CAP = 20000` entries per device (`ports/collect.py:64`) |
| ARP | `ports/collect.py:39-42, 341-376, 708-725`, `0005:102-113` (`arp_entries`) | `ipNetToPhysicalTable`, fallback `ipNetToMediaTable`; **IPv4 only** (`parse_arp_phys` drops other address types), dynamic + static entries; key `(source_device_id, ip)` — **no VRF**, so two VRFs with the same IP on one router collide |
| Where ARP is read from | `ports/eligibility.py:36-37` | `arp_collect = auto` reads ARP only from devices whose effective class is **`router`**. An **L3 core switch** (any vendor) is class `switch`, so its ARP is **not** read unless an admin sets the device to `arp_collect = on`. This matters: in most campus designs the gateways are L3 switches |
| Schedule | `ports/scheduler.py:50`, `services/settings.py:42` | ports + FDB + ARP every `port_inventory_min` = **10 min** |
| Reverse DNS | `ports/dns.py`, `dns_cache` | PTR names for ARP IPs (optional) |
| Locate a host | `ports/search.py:57-166`, `api/ports.py:386` (`GET /api/search/mac`) | MAC or IP → ARP rows → FDB rows; the **best** location is a present entry on a **non-uplink** port (`ports/search.py:166`); uplink = an LLDP neighbour of an uplink class, or more than `uplink_mac_threshold` (5) MACs (`ports/view.py:100-107`) |
| Frontend | `frontend/src/pages/FindPage.tsx`, port modal in the device page | Find ("חיפוש") is the MAC/IP spotlight; the port modal shows neighbours and learned MACs with OUI vendor, IP and name |

### 1.3 SSH execution layer (config backup, phase 3)

| What | Where | Facts |
|---|---|---|
| Engine | `configbackup/session.py:291-323` (`run_session`) | asyncssh, shell (PTY) or exec mode, prompt detection, paging commands, total timeout (120 s default), output cap 8 MiB (`MAX_OUTPUT`), legacy algorithms opt-in, never logs credentials or output |
| Host keys | `session.py:368` (`known_hosts=([], [], [])`: every key goes to our callback), `runner.py:475-496, 781-836`, table `ssh_host_keys` (`0007_phase3.py:164-177`) | TOFU pinning checked during key exchange, before authentication; a changed key stops the session (`host_key_changed`) and raises an alert until an admin accepts it |
| Drivers | `configbackup/drivers.py:21-55`, `configbackup/drivers/*.yaml` | YAML per platform: `hpe_comware` (verified, FF 5945 IRF), `aruba_cx` (verified), `hpe_arubaos_switch`, `checkpoint_gaia`, `cisco_ios`, `fortigate`, `mikrotik_routeros`. Validation rejects any command not starting with `display ` / `show ` / `/export` / `clish -c "show `, any forbidden first word (`save`, `configure`, `undo`, `system-view` …) and any of `; | & > < `` ` `` $( \n \r`. Session setup is limited to paging commands |
| Credentials | `configbackup/credentials.py`, `configbackup/service.py:79-120` | SSH user + password or key, AES-GCM with the secret key; resolved device → group → root through **connection profiles** (`conn_profiles.resolve`, release 1.6.0) |
| Concurrency | `configbackup/runner.py:86, 91, 128, 203` | global semaphore `config_backup_concurrency`, one running session per device (`_running`), but the per-device guard is private to the backup runner |
| SSH egress guard | — | none: SSH targets are device hosts entered by admins; `netguard` / `egress` (`util/netguard.py`, `util/egress.py`) guard HTTP(S) targets only |

The allow-list of backup drivers deliberately has **no** `ping` / `tracert` / `traceroute`: today the product cannot
run either on a device. § 4.3 adds a separate allow-list instead of widening the backup one.

### 1.4 Flows (NetFlow / IPFIX / sFlow, phase 3)

| What | Where | Facts |
|---|---|---|
| Exporters | `0007_phase3.py:220-235` (`flow_exporters`) | mapped to a device (`device_id`) |
| Conversations | `0007_phase3.py:278-294` (`flow_conv_1m`) | per minute and exporter: `in_if`, `out_if`, `src_ip`, `dst_ip`, protocol, ports, bytes. **Top-N only** (`flow_top_conversations` = 500 per minute, `flows/settings.py:16`); the rest is one `other` row without addresses |
| Retention | `flows/settings.py:19-21` | raw 24 h, minute tables 48 h, hourly rollups 30 days |

So flows can **confirm** that traffic between X and the destination passed a given exporter and interface in the last
48 hours, but only when the conversation was in the top 500 of its minute. Absence proves nothing.

### 1.5 Topology map, Find, assistant, preferences, roles

| What | Where | Facts |
|---|---|---|
| Map | `frontend/src/components/TopologyChart.tsx` (ECharts graph), `pages/TopologyPage.tsx:726-748` | nodes = devices + optional unmanaged neighbours; options in the account: `topology.group`, `topology.stale`, `topology.traffic`, `topology.neighbors`; no way yet to highlight a path |
| Preferences | `services/preferences.py:101-112`, `frontend/src/hooks/prefs.tsx` (`useAccountPref`) | closed list of keys with validators; new keys must be added there |
| Assistant tools | `assistant/tools.py:181-207` (`ORDER`, the api.md allow-list) | read-only tools; `topology_path` exists (device-to-device BFS, § 1.1) |
| Roles | `0001_initial.py:24` | `admin` and `viewer` only; there is **no operator role** |
| Toggles | `services/features.py:44-77` | `FEATURES` tuple; disabled feature → `409 feature_disabled` |
| Audit | `services/audit.py:266` (`record`) | append-only, feature `audit` |
| WebSocket | api.md § WebSocket | every message goes to every client (no per-user topics) — so live-check progress is polled, not pushed (§ 6.1) |
| Server-side ping | `poller/checks/ping.py` | icmplib unprivileged (ping group range set in compose), then privileged, then the system `ping`; the container runs with `cap_drop: [ALL]` (`deploy/docker-compose.yml:27`) |

### 1.6 What is missing for a path trace

| Needed | Status today | Consequence |
|---|---|---|
| **Routing tables** | not collected (no `ipCidrRouteTable` / `inetCidrRouteTable` walk anywhere) | no L3 walk possible |
| **Interface IP addresses** (who owns which IP, which subnet is on which SVI) | not collected (no `ipAddressTable` / `ipAddrTable`) | cannot tell which router is X's gateway or which device a next hop belongs to |
| **ARP on L3 switches** | collected only from class `router` (§ 1.2) | the gateway's ARP is usually missing |
| **ARP per VRF**, IPv6 neighbours | no VRF column; IPv4 only | VRF overlap and IPv6 hosts unsupported |
| **VRFs** (VRFs, VPN instances, routing instances, virtual routers) | not collected | only the global table could be used |
| **STP port state** | not collected | a blocked trunk could be chosen by a topology-only walk (the FDB walk of § 3.2 avoids most of this). **Revision 2:** collected by the shared STP collector of [stp.md](stp.md) |
| **VRRP / HSRP** | not collected (only the protocol number 112 in `flows/services.py:25`) | the active gateway of a redundant pair is unknown |
| **LAG membership** | collected (feature `lag`) | usable as is |
| **Firewall routing** | firewalls are monitored by SNMP sensors; no route / interface data | a firewall is a black box until § 2 collects from it |
| **Policy / NAT on firewalls** | nothing | not evaluated in v1 (§ 3.6) |

---

## 2. Data collection for what is missing

### 2.1 Sources compared

| Data | SNMP (standard MIB) | SSH (per driver, parsed) | Recommendation |
|---|---|---|---|
| Interface addresses | IP-MIB `ipAddressTable` `1.3.6.1.2.1.4.34` (`ipAddressIfIndex` .3, `ipAddressType` .4, `ipAddressPrefix` .5 → prefix length); fallback RFC 1213 `ipAddrTable` `1.3.6.1.2.1.4.20` (`ipAdEntIfIndex` .2, `ipAdEntNetMask` .3) | `display ip interface brief` / `show ip interface brief` | **SNMP, scheduled** (small, cheap, every L3 device) |
| Routes, global table | IP-FORWARD-MIB `inetCidrRouteTable` `1.3.6.1.2.1.4.24.7` (index: dest type, dest, prefix length, policy, next-hop type, next hop; columns `IfIndex` .7, `Type` .8, `Proto` .9, `Metric1` .12); fallback `ipCidrRouteTable` `1.3.6.1.2.1.4.24.4`; last resort RFC 1213 `ipRouteTable` `1.3.6.1.2.1.4.21` (one next hop per destination, no ECMP) | `display ip routing-table` / `show ip route` | **SNMP, scheduled, capped** (§ 2.3); **SSH on demand** for one prefix (`… <ip>`) when the table is too big or is in a VRF |
| Routes, VRFs | MPLS-L3VPN-STD-MIB `mplsL3VpnVrfRteTable` `1.3.6.1.2.1.10.166.11.1.4.1` (only where MPLS L3VPN MIB is implemented); some platforms expose a VRF through an SNMPv3 context — **both to verify** on Comware and CX | `display ip routing-table vpn-instance <v> <ip>` / `show ip route <ip> vrf <v>` | **SSH on demand** per hop (VRF list collected by SSH once a day or by SNMP where available) |
| VRF list | MPLS-L3VPN-STD-MIB `mplsL3VpnVrfTable` (where present) | `display ip vpn-instance` / `show vrf` | SSH daily, or SNMP where present |
| ARP | already collected (§ 1.2) | `display arp` / `show arp` | **SNMP** as today; when `path_trace` is ON the eligibility also covers devices detected as **L3** (§ 2.2) |
| FDB | already collected | `display mac-address` / `show mac-address-table` | as today |
| VRRP | VRRP-MIB `1.3.6.1.2.1.68` (`vrrpOperState` `…68.1.3.1.3`: 1 initialize, 2 backup, 3 master; `vrrpAssoIpAddrTable` `…68.1.4.1` virtual IPs); VRRPv3-MIB `1.3.6.1.2.1.207`; Cisco HSRP `1.3.6.1.4.1.9.9.106` | `display vrrp verbose` / `show vrrp brief` | **SNMP, scheduled** (tiny) |
| STP port state and role | **shared STP collector** ([stp.md](stp.md) § 4): BRIDGE-MIB, RSTP-MIB, IEEE 802.1 MSTP MIBs, vendor MIBs, SSH fallback; per instance / VLAN | `display stp brief` / `show spanning-tree` | the STP collector, in shared mode when only `path_trace` is ON (stp.md § 4.6) |
| Is the device a router? | `ipForwarding.0` `1.3.6.1.2.1.4.1.0` (1 = forwarding) + at least one address on a `vlan` / routed port | — | SNMP GET during the L3 run |

Why SNMP first: the product already has the SNMP credentials, walk budget and simulator for every device; SNMP reads
never open a CLI session; and the data are tables, not screen text that changes with firmware. Why SSH as well: the
standard MIBs do not reliably expose VRF routing tables, and walking a full Internet routing table (hundreds of
thousands of routes) is wasteful when one longest-prefix lookup on the device answers the question exactly.

### 2.2 Which devices are read

- When `path_trace` is ON, a new **L3 run** is attached to the existing port-inventory run (`ports/runner.py`), same
  schedule (`port_inventory_min`, 10 min), same SNMP semaphore, as extra walks after ports/ARP. It reads devices
  whose new flag `l3_collect` is effective:
  - `auto` (default): devices with SNMP whose `ipForwarding.0 = 1` **and** that have at least one IP address — that is
    routers, firewalls and L3 switches, whatever their class;
  - `on` / `off`: per device or group override, inherit like the other inventory flags.
- When `path_trace` is ON, `arp_collect = auto` is also effective for devices the L3 run marks as routing (fixes the
  L3-switch gap in § 1.2). Turning the feature OFF stops both and keeps the data (retention applies).
- Routing-table walks run at most every `path_trace_route_interval_min` (default **30**, range 10–1440, 0 = never,
  only on-demand lookups) because they are the biggest walk; addresses and VRRP follow the 10-minute run; STP comes from the shared STP collector (stp.md § 4.3).

### 2.3 Storage and size

All tables hold the **current state** (latest snapshot), so they are plain PostgreSQL tables, not hypertables; the
TimescaleDB fallback question does not arise. History of routes is not kept in v1 (option Q8).

| Table | Content | Rows (typical) | Size |
|---|---|---|---|
| `l3_addresses` | `device_id`, `vrf` ('' = global), `if_index`, `ip inet`, `prefix_len`, `kind` (primary / secondary / virtual / anycast), `collected_at`; GiST index on `inet_ops` for "which subnet contains this IP" | 10–500 per L3 device | < 1 MB |
| `l3_routes` | `device_id`, `vrf`, `prefix cidr`, `next_hop inet NULL`, `if_index NULL`, `type` (local / remote / reject / blackhole), `protocol` (local, static, ospf, bgp, rip, other), `metric`, `collected_at`; GiST index on `prefix` per device for the longest-prefix match `prefix >>= :ip ORDER BY masklen(prefix) DESC` | 50–5 000 per device | ≈ 200 B/row with indexes: 30 L3 devices × 2 000 routes ≈ **12 MB** |
| `l3_collect_status` | per device and VRF: source (snmp / ssh), MIB used, `route_count`, `truncated`, `last_ok_at`, `error` | 1 per device and VRF | tiny |
| `vrrp_groups` | `device_id`, `if_index`, `vrid`, `version`, `virtual_ips inet[]`, `state`, `priority`, `collected_at` | few | tiny |
| `stp_ports` (from [stp.md](stp.md) § 5.1; replaces the `switch_ports.stp_state` column of revision 1) | role and state per device, tree (CIST / MSTI / VLAN) and port; path trace maps the VLAN to its tree through `stp_vlan_map` | — | — |
| `arp_entries.vrf` (new column, default '') | VRF of the entry; primary key becomes `(source_device_id, vrf, ip)` | — | — |
| `path_traces` | saved traces (§ 5.7): request, result JSON, owner, shared flag | ≤ 200 per user | 5–50 KB each; cap 200 per user, 30 days → at most a few tens of MB |
| `path_trace_live_runs` | live checks: request, state, steps with parsed results and capped raw excerpts | — | ≤ 64 KB each, 30 days |

**Route cap.** At most `path_trace_route_cap` routes (default **20 000**, range 1 000–200 000) per device and VRF.
A table that exceeds the cap is **not stored**; the device is marked `truncated` and the L3 walk uses an on-demand
SSH lookup for it (§ 2.4), or marks the hop "routing table too large — run a live route lookup" for users who may not
run SSH lookups. A walk that fails keeps the previous snapshot (same rule as the port inventory).

### 2.4 Scheduled vs on demand

| Mode | What | Cost | When used |
|---|---|---|---|
| Scheduled SNMP | addresses, ARP, FDB, VRRP, STP (10 min); global routes (30 min) | one bulk walk per column, already budgeted | the computed path, instantly, for everybody allowed |
| On-demand SSH route lookup | `display ip routing-table [vpn-instance V] <ip>` on one hop | one SSH login (2–5 s) per hop, one line of CLI work for the device | VRFs, truncated tables, devices without route MIBs, and the "verify routes now" button (§ 4) |
| Scheduled SSH collection of full tables | the full table per VRF, parsed | parsing the screen text of each firmware; heavy for big tables | **option**, off by default (per device `l3_route_source = ssh`) for platforms whose SNMP has no route MIB |

Per device `l3_route_source` = `auto` (SNMP, and SSH lookups when SNMP has nothing or the table is truncated) |
`snmp` | `ssh` | `off`; group inheritance as for the other flags.

### 2.5 VRFs, several tables, ECMP, the return path

- **VRF of the source:** the VRF of the gateway interface that holds X's subnet (`l3_addresses.vrf`); the user can
  override it.
- **VRF leaks** (a route in VRF A whose next hop is in VRF B, or an import of routes): v1 follows a route only inside
  its VRF; a route whose next hop is not reachable in the same VRF ends the branch with `vrf_leak_unknown` and the hop
  says so. Later: read the VRF import/export policy.
- **Policy-based routing** (PBR): not evaluated; a device with PBR configured is not detectable by SNMP — open
  question Q6, hop note "routing policy not evaluated".
- **ECMP:** several best routes with equal prefix length and metric → the path **branches**. Up to 8 next hops per hop
  and 32 branches in total; beyond that the result is `truncated`. The map draws each branch; the hop list groups them.
- **Return path:** the trace runs a second, independent walk from the destination back to the source when
  `direction = both` (default from the preference `pathtrace.direction`). Hops that differ are marked
  **asymmetric**; when the two directions cross **different firewalls**, the result carries the warning
  `asymmetric_through_firewall` (stateful firewalls drop such traffic — a common real cause of "ping works one way").

### 2.6 Sizing for small and large organisations

The defaults suit a medium installation. Every limit is a setting with the range given.

| | Small | Medium | Large |
|---|---|---|---|
| Network devices / L3 devices | ≤ 50 / ≤ 5 | ≤ 500 / ≤ 50 | ≤ 5 000 / ≤ 500 (incl. data-centre and WAN routers) |
| `l3_routes` rows (cap 20 000 per device and VRF, range 1 000–200 000) | < 10 000 (≈ 2 MB) | ≈ 100 000 (≈ 20 MB) | ≈ 1–2 M (≈ 200–400 MB); devices above the cap use on-demand lookups |
| Route walks | every 30 min | every 30 min, staggered over the interval | 60–240 min recommended (range 10–1440), staggered; the shared SNMP semaphore keeps the poller's slots |
| Path computation | whole snapshot in memory | per-device data loaded on demand, cached per trace (index queries: LPM on `l3_routes`, FDB by MAC) | same; target < 2 s for 32 hops whatever the installation size |
| Live checks | concurrency 2 (range 1–8), 30 per user per hour (1–600) | same | concurrency up to 8; per-user limits per role |
| History | 200 traces per user, 30 days (10–2 000; 1–365) | same | same; the global cap `path_trace_history_max_total` (default 50 000) protects the database |

The engine reads through a data-provider interface. Small installations load everything at once; large ones query per
hop. The algorithm is the same in both cases.

---

## 3. The path algorithm

The engine is a **pure** module (`netmon/pathtrace/engine.py`) over a read-only snapshot loaded in a few queries
(devices, links, ports, FDB, ARP, addresses, routes, VRRP, STP, sensor status), so it is unit-tested without a
database and gives the same answer for the same data. A trace of a typical campus finishes in well under a second.

### 3.1 Source and destination resolution

An endpoint is given as one of:

| Input | Resolution |
|---|---|
| IP address | ARP rows for the IP (`arp_entries`, every VRF; newest present row first) → MAC; then FDB (`port_macs`) → best access port (same rule as Find: present, not uplink). An IP that is a **device interface address** (`l3_addresses`) resolves to that device directly |
| Hostname | forward DNS through the server's resolver (A records only; several answers → the user picks), then as an IP. Also matches device names and `dns_cache` PTR names |
| MAC | FDB → best access port; ARP → IP(s) |
| Device | the device itself (the path starts at its management address, or at an interface address the user picks) |
| Port | `device_id` + `if_index`: the host(s) learned on it (one MAC → that host; several → the user picks; none → the port itself) |
| Find result / "user's computer" | the location chosen from the Find results (MAC + switch + port); when the parked *user → location* feature lands, a user name resolves through it |
| Outside address (destination only) | an IP that matches no ARP row and no device: the L3 walk decides where it leaves the network (§ 3.5) |

Each resolution carries **evidence** and **age**, e.g. "ARP on core-1, seen 4 min ago; MAC on access-3 port 1/0/17
VLAN 20, seen 6 min ago". Ambiguity is never hidden: two candidate ports (a host moved, or an unmanaged switch below
two ports) → both listed, the newest preselected, the user can switch.

### 3.2 Layer 2: from the access port to the gateway (FDB walk)

The key idea: **follow the gateway's MAC address through the MAC tables**. Each switch learned the gateway MAC (the
SVI MAC or the VRRP virtual MAC `00:00:5e:00:01:<vrid>`) on the port it actually forwards to, so the FDB already
reflects the real forwarding decision, including STP blocking and LAG choice.

1. Start at the access switch S0, port P0, VLAN V (from the FDB row, else the port's PVID).
2. Determine the gateway (§ 3.3) and its MAC G in VLAN V.
3. At switch S: look up (S, G, V) in `port_macs`. Found on port P → if P is a LAG member, report the LAG and the
   member list; follow the topology link from (S, P or its LAG) to the next device. If that device is the gateway,
   stop. Otherwise repeat.
4. **Fallback** when G is not in S's FDB (aged out, FDB read failed): a topology walk restricted to links whose both
   ends carry VLAN V (`untagged_vlans` / `tagged_vlans`, LAG members inherit), skipping ports whose STP state in the
   VLAN's tree (`stp_ports`, via `stp_vlan_map`) is not `forwarding`; shortest walk toward the gateway. Hops found this way are marked `likely`, not `confirmed`.
5. **Gaps:** a link to an unmanaged neighbour (`topology_neighbors`) or a port with many MACs and no LLDP
   neighbour → a `gap` hop ("unmanaged device — e.g. a desk switch"), and the walk continues where G's MAC appears
   again on a managed switch, if anywhere; otherwise the L2 part ends `unknown`.
6. **Loops:** a switch visited twice in one L2 segment → stop with `loop_suspected` (usually inconsistent data from
   two snapshots of different ages; the hop list shows both ages).

The same walk, in reverse, finds the **destination's** access port: from the last router, the destination's MAC from
that router's ARP is followed down through the FDB to its access port. Between two routers on a shared VLAN (or a
transit VLAN through L2 switches), the next-hop's MAC is followed the same way, so L2 switches between routers appear
on the path too.

### 3.3 Gateway determination

In order, first match wins (each choice is recorded as evidence):

1. The source is a **device** with routes: it is its own first L3 hop.
2. **VRRP:** a VRRP group whose virtual IP is in X's subnet → the **master** (`vrrp_groups.state = master`) is the
   gateway; the backup is listed as "standby gateway". Two masters (split brain) → both, warning `vrrp_two_masters`.
3. **Subnet owner:** an L3 device with an address in VLAN V whose prefix contains X's IP (`l3_addresses`, GiST
   containment). One → that device. Several (no VRRP data, e.g. HSRP on a platform without the MIB) → all are
   candidates; the one whose ARP has X most recently is preselected (`likely`).
4. **ARP only:** the device whose ARP table holds X's IP on a `vlan` interface → that device (`likely`).
5. None of these: the user can pick the gateway; otherwise the path ends at the top of the L2 walk with
   `gateway_unknown`.

X's **configured** default gateway is not visible to the network (it lives on X); the hop list states that the
gateway is the one serving X's subnet.

### 3.4 Layer 3: hop by hop

At router R in VRF F, for destination D:

1. **Connected?** D is inside a prefix of R's own addresses in F → final L2 walk to D (§ 3.2) and stop.
2. **Longest-prefix match** in `l3_routes` (device R, VRF F, `prefix >>= D`, longest prefix first; among equal
   prefixes the lowest metric). Truncated table or VRF without stored routes → on-demand SSH lookup if the user is
   allowed (§ 4), else the hop is `unknown` with the reason.
3. **Route types:** `reject` / `blackhole` → the path ends `dropped_by_route`; `local` → D is R itself.
4. **Next hop → next device:** the next-hop IP is looked up in `l3_addresses` (any managed device, same VRF first).
   Found → that device is the next L3 hop; the L2 segment between R and it is filled by the FDB walk of the next-hop
   MAC (R's ARP). Not found → § 3.5.
5. **Egress port:** the route's `if_index` (an SVI or a routed port) and, for an SVI, the physical port found by the
   FDB walk of the next-hop MAC.
6. **ECMP:** several best next hops → branches (§ 2.5).
7. **Default route:** used like any other prefix (`0.0.0.0/0`); the hop notes "via the default route".
8. **Limits:** hop limit `path_trace_max_hops` (default 32); a (device, VRF) seen twice on one branch → `routing_loop`
   (a real loop, or two snapshots of different ages; both ages are shown).

### 3.5 Leaving the managed network

| Situation | Result |
|---|---|
| Next hop is an IP in a connected subnet but no managed device owns it | an `unmanaged` hop with the IP, the MAC from ARP, the OUI vendor, the PTR name and **where it is connected** (FDB walk of its MAC: "behind core-1 port 1/0/48") — e.g. an ISP router or an unmonitored firewall |
| Destination is a public address and the route is the default route toward such a hop | an `internet` end node "Internet via <hop>" |
| Next hop or destination belongs to **AWS** (needs the 1.10.0 inventory, feature `aws_inventory`) | a `cloud` node; with the optional slice PT-8 the path continues in AWS: the DX virtual interface / VPN tunnel whose peer address is the next hop (`aws_resources`), the Transit Gateway route table of that attachment (`SearchTransitGatewayRoutes`, stored by 1.10.0), the VPC attachment, the subnet route table and, through `aws_ip_index`, the ENI / instance that owns D. Security groups and NACLs are not evaluated (same rule as firewalls) |
| Route points into a tunnel interface (GRE / IPsec on a router) | a `tunnel` hop with the interface name; the far end is shown when its address belongs to a managed device |
| Nothing matches (no route at all) | end `no_route` at that hop |

The engine treats each "world" as a **segment provider** (`campus`, later `aws`), so a cloud or a second site is an
added provider, not a change of the walk.

### 3.6 Firewalls

A firewall is treated as a **router**: its interface addresses, ARP and routes are collected like any L3 device (by
SNMP when its vendor supports the standard MIBs, by SSH lookups through its probe driver otherwise).

**Not evaluated in v1, stated in the UI on every firewall hop:** access policy (rules), NAT, VPN encryption domains,
application control, IPS. The hop is drawn with a shield icon and the note "Routing only — firewall policy and NAT
are not checked. The live check shows whether traffic really passes." Destination NAT matters most: when D is an
address the firewall translates, the computed path after the firewall may be wrong; the hop says so.

**Option for later (Q3):** evaluate policy and NAT with each vendor's own read-only "what would happen to this
packet" function, which needs no configuration change:

| Vendor | Read-only function (to verify per version) |
|---|---|
| Cisco ASA / FTD | `packet-tracer input <if> <proto> <src> <sport> <dst> <dport>` |
| Palo Alto | `test security-policy-match …`, `test nat-policy-match …` |
| Fortinet | `diagnose firewall iprope lookup <src> <sport> <dst> <dport> <proto> <dev>` |
| Check Point | Management API on the management server (SMS / MDS / Smart-1 Cloud), not the gateway: `show-access-rulebase` with `filter` and the packet search (`filter-settings` search mode `packet`: source, destination, service), `show-nat-rulebase` for NAT; read-only API administrator; R80.10+ (version to confirm, Q4) |
| Juniper SRX | `show security match-policies from-zone … to-zone … source-ip … destination-ip …` |

### 3.7 Confidence, age and state per hop

Every hop carries:

| Field | Meaning |
|---|---|
| `confidence` | `confirmed` — derived from a direct fact no older than 2 × its collection interval (FDB entry present, route present, LLDP link not stale); `likely` — older data, a topology fallback, or one of several candidates; `guess` — from a weak hint (OUI vendor of an unmanaged neighbour); `unknown` — a gap |
| `data_age_s` | age of the **oldest** fact the hop depends on, with the facts listed (FDB 6 min, LLDP 22 min, routes 18 min) |
| `evidence[]` | what was used, in words and links: "MAC 00:00:5e:00:01:0a learned on port 1/0/49 VLAN 20 (6 min ago)" |
| state | the device rollup status, the in/out port oper status, errors on those ports, the link (`stale`?), and the sensor count / worst status — straight from the existing status services |
| `flow_seen` | when flows are ON and the exporter is this device: bytes of (X → D) on this in/out interface in the last hour from `flow_conv_1m`, or "not seen (only the top 500 conversations per minute are kept)" |

The whole trace has a `status`: `complete`, `partial` (at least one `unknown` hop but an end was reached), `stopped`
(no end: no route, gateway unknown, source not found), `dropped_by_route`, `routing_loop`, `truncated`.

---

## 4. Live check

### 4.1 Where it runs from

| Run from | What it shows | Notes |
|---|---|---|
| **X's gateway** (default) | `ping` and traceroute from the gateway with **source = the gateway's own address in X's VLAN** (on VRRP: the master's real address) and X's VRF | the closest to "from X" without touching X: traffic leaves from X's subnet, so routing and most firewall rules written per subnet apply. It does not exercise rules written for X's single IP, and replies return to the gateway, not to X |
| **Any hop** the user picks | the same from that device, with a source address the user picks from the device's own addresses | to test a segment, e.g. "from the firewall's inside interface" |
| **Every L3 hop** ("check each hop") | a ping to the destination and a route lookup on each L3 hop, sequentially | bounded to `path_trace_live_max_devices` (default 8) |
| **NetworkMonitor server** | ping and traceroute from the server (icmplib), to the destination and to X | shows the server's path, not X's; cheap, needs no SSH; useful when X's gateway has no SSH credentials |
| **Route lookup only** | `display ip routing-table [vpn-instance V] <D>` on each L3 hop | "verify routes now": refreshes the computed path with current routes, no traffic sent |

### 4.2 From computer X itself (agentless options — out of scope for v1)

| Option | How | Cost / risk | Recommendation |
|---|---|---|---|
| Paste the output | the user runs `tracert -d <D>` on X and pastes the text; the server parses Windows `tracert` / Linux `traceroute` / macOS output and compares it with the computed path | none (no access to X) | **offer as an optional small slice (PT-9)** |
| WMI `Win32_PingStatus` on X | a WMI query executed on X runs the ping **from X** (ping only, no traceroute) | needs DCOM/WMI rights on every workstation and firewall openings; a broad workstation account was already flagged as a security risk (roadmap, parked *user → location*) | later, only with a least-privilege account via GPO |
| WinRM / PowerShell `Test-NetConnection -TraceRoute` | remote command on X | WinRM enabled on clients, an account allowed to run commands on every PC — high risk | not recommended |
| SSH to Linux / macOS hosts | `traceroute -n` on X | SSH credentials for clients | later, on request |
| An agent on X | — | breaks "zero client configuration" | no |
| Intune / SCCM run script | through the management system | slow (minutes), an integration per product | no |

### 4.3 Probe drivers: allow-list and argument validation

Probe drivers are **separate** from backup drivers (`netmon/pathtrace/drivers/<id>.yaml`), so the backup allow-list
(§ 1.3) stays exactly as it is. A probe driver reuses the SSH engine (`configbackup/session.py`: host-key pinning,
prompt detection, paging, legacy algorithms, output cap) and the device's SSH credentials (connection profiles), and
adds a **closed set of operations**, each a template with typed placeholders:

```yaml
id: hpe_comware
name: 'HPE Comware 7'
confidence: unverified          # verified only after a real-device or vendor-VM run
match: {backup_driver: hpe_comware}   # or sys_object_id prefixes, like the backup drivers
mode: shell
prompt: '^(<[^<>\r\n]{1,64}>)\s*$'    # user view only: a system-view prompt [..] is an error
session_setup: ['screen-length disable']
operations:
  ping:          'ping -a {src} -c {count} -t {timeout_ms} {vrf_opt} {dst}'
  traceroute:    'tracert -a {src} -m {max_ttl} -q {probes} -w {timeout_ms} {vrf_opt} {dst}'
  route_lookup:  'display ip routing-table {vrf_opt_rt} {dst}'
  arp_lookup:    'display arp {dst}'
  vrf_list:      'display ip vpn-instance'
  mac_lookup:    'display mac-address {mac_comware}'
options:
  vrf_opt:    '-vpn-instance {vrf}'      # rendered only when a VRF other than the global table is used
  vrf_opt_rt: 'vpn-instance {vrf}'
parsers: {ping: comware_ping, traceroute: comware_tracert, route_lookup: comware_route}
error_patterns: ['^\s*% (Unrecognized|Incomplete|Too many|Wrong parameter)', 'Permission denied']
timeouts: {ping_s: 30, traceroute_s: 120, lookup_s: 20}
```

**Placeholders (closed list; nothing else may appear in a template):**

| Placeholder | Accepted value | Check |
|---|---|---|
| `{dst}` | an IPv4 literal | `ipaddress.IPv4Address`, re-serialised canonically (no leading zeros, no hostnames — names are resolved by the server first); must pass the target policy (§ 7.2) |
| `{src}` | an IPv4 literal | must be one of **this device's own addresses** in `l3_addresses` (in the chosen VRF) — the device cannot be used to spoof another address |
| `{vrf}` | a VRF name | must be in this device's collected VRF list **and** match `^[A-Za-z0-9_.:-]{1,31}$` |
| `{count}` | integer | 1–10 (default 5) |
| `{timeout_ms}` / `{timeout_s}` | integer | 500–5000 ms (default 2000) |
| `{max_ttl}` | integer | 1–30 (default 20) |
| `{probes}` | integer | 1–3 (default 2) |
| `{mac_*}` | a MAC | parsed from any common form, re-serialised in the vendor's form (`aaaa-bbbb-cccc` for Comware, `aa:bb:cc:dd:ee:ff` for CX) |

**Driver validation (at load time, like the backup drivers; a bad driver is rejected as a whole):**

- operation names from the closed list `ping`, `traceroute`, `route_lookup`, `arp_lookup`, `vrf_list`, `mac_lookup`,
  `interface_addresses`;
- the first word of each template is one of `ping`, `tracert`, `traceroute`, `display`, `show`, `get`, `execute
  ping`, `execute traceroute`, `test routing fib-lookup`, `clish -c "show` — and the **operation decides which**:
  `ping` only for `ping` / `execute ping`, lookups only `display` / `show` / `get` / `test routing fib-lookup`;
- the backup driver's forbidden first words and characters (`drivers.py:21-55`) apply, plus `"` outside the one
  allowed `clish -c "…"` form;
- `session_setup` only from the existing paging list; prompts and error patterns are RE2 (`util/saferegex.py`).

**At run time** the rendered line is validated **again** with the same rules (defence in depth), is at most 200
characters, and is shown to the admin before running (§ 5.4: "Commands that will run"). Shell mode waits for the
user-view prompt only: if the prompt looks like a configuration mode (`[...]` on Comware, `(config)#` on CX), the
session is closed without sending anything (`unexpected_mode`).

### 4.4 Vendor coverage and exact commands

**Coverage.** Collection uses standard MIBs for every vendor. Probe drivers are split by **market prevalence** in
enterprise campus, data-centre and branch networks, and by **what can be tested without real hardware**:
- SSH simulator personalities already exist for Cisco IOS, HPE Comware, Aruba CX, ArubaOS-Switch, MikroTik,
  FortiGate and Check Point (clish and bash) in `tests/sim/ssh/personalities`.
- Free or evaluation virtual images exist for Arista (cEOS-lab), Juniper (vJunos-switch / vJunos-router), MikroTik
  (CHR), FortiGate (VM evaluation), Check Point (evaluation), Palo Alto (VM with a lab licence) and Cisco (IOSv /
  CML, paid).

| Area | First slice | Follow-up slice | Later / on request |
|---|---|---|---|
| Switches / routers (PT-5a / PT-5b) | Cisco IOS / IOS-XE, Cisco NX-OS, HPE Comware, Aruba CX, Juniper Junos, Arista EOS | ArubaOS-Switch, Huawei VRP, MikroTik RouterOS, Fortinet FortiSwitch | Extreme, Dell OS10, Ruckus ICX (data files) |
| Firewalls (PT-7a / PT-7b) | Check Point Gaia (+ ClusterXL), Fortinet FortiGate (+ HA), Palo Alto PAN-OS (+ HA), Cisco ASA | Cisco FTD, pfSense / OPNsense, Sophos Firewall | others as data files |

Every driver ships `unverified` until it has been run against real equipment or a vendor virtual image. The device page
says which is the case. Drivers are data files plus pure parsers, so a vendor added later needs no change to the
engine.

**HPE Comware 7** (also the template for **Huawei VRP**, which uses the same command family: `ping -a`, `tracert -a`,
`display ip routing-table [vpn-instance V] <dst>`):

| Operation | Command | Notes |
|---|---|---|
| ping | `ping -a <src> -c 5 -t 2000 [-vpn-instance <vrf>] <dst>` | `-t` in ms; `-a` = source address |
| traceroute | `tracert -a <src> -m 20 -q 2 -w 2000 [-vpn-instance <vrf>] <dst>` | no name resolution by default (`-resolve` not used) |
| route lookup | `display ip routing-table [vpn-instance <vrf>] <dst>` | longest-prefix match; ECMP routes listed one per line |
| ARP lookup | `display arp <dst>` | (to verify: some releases need `display arp ip-address <dst>`; the driver keeps a fallback) |
| VRF list | `display ip vpn-instance` | |
| MAC lookup | `display mac-address <aaaa-bbbb-cccc>` | |

**Aruba AOS-CX**:

| Operation | Command | Notes |
|---|---|---|
| ping | `ping <dst> source <src> repetitions 5 timeout 2 [vrf <vrf>]` | CX's default VRF is `default`; management traffic often lives in `mgmt` — the VRF of the gateway SVI is used, never `mgmt` unless chosen |
| traceroute | `traceroute <dst> source <src> maxttl 20 probes 2 timeout 2 [vrf <vrf>]` | |
| route lookup | `show ip route <dst> [vrf <vrf>]` | (to verify per release that a host address returns the longest match) |
| ARP lookup | `show arp ip <dst> [vrf <vrf>]` | |
| VRF list | `show vrf` | |
| MAC lookup | `show mac-address-table address <aa:bb:cc:dd:ee:ff>` | |

**ArubaOS-Switch** (driver exists for backup; probe driver shipped `unverified`): `ping <dst> source <src|vlan>
repetitions 5 timeout 2`, `traceroute <dst> source <src> maxttl 20 timeout 2`, `show ip route` (no single-prefix form
on many releases: the full table is read and matched locally, capped).

The **Cisco IOS / IOS-XE, NX-OS, Junos, Arista EOS** first-slice commands and the follow-up vendors are in the table of
§ 4.5. Arista EOS: `ping vrf <vrf> <dst> source <src> repeat 5`, `traceroute vrf <vrf> <dst> source <src>` (EOS passes
some options to the Linux tools; exact form to verify on cEOS-lab), `show ip route vrf <vrf> <dst>`.

**Accounts:** the backup account may not be allowed to run `ping` / `tracert` (on Comware the `network-operator`
role is mostly `display`; on CX and ArubaOS-Switch the operator level usually allows ping; Cisco privilege 1 allows `ping` / `traceroute` but
not every `show`; Junos and EOS depend on the login class / role). Each driver documents the minimum privilege. The
connection *Test* checks it;
when not allowed the admin can choose, per group or device, a **separate SSH connection profile for path checks**
(`ssh_probe_profile`, same connection-profile machinery as 1.6.0).

**Driver selection ("always offer the options").** Per device `probe_driver` = `auto` (default) or an explicit driver id
from the shipped list, like `config_backup_driver` today. `auto` matches, in order: the device's backup driver
(`config_backup_driver` or its match), the device template, the sysObjectID prefix (Check Point `1.3.6.1.4.1.2620.`,
Fortinet `1.3.6.1.4.1.12356.`, Palo Alto `1.3.6.1.4.1.25461.`, Cisco `1.3.6.1.4.1.9.`). The device page shows
"Path-check driver: Check Point Gaia (auto, from sysObjectID)" with a dropdown to override. The product never creates roles or users on a
device; the README gives an example of a custom read-only role allowing only `display`, `ping` and `tracert`.

### 4.5 Driver interface for further vendors

Each vendor is one YAML file plus, where needed, a parser registered in code (`netmon/pathtrace/parsers.py`; parsers
are pure functions `text → result` and are unit-tested with captured outputs). Proposed files, all shipped
`unverified` until tested on real equipment or a vendor virtual image (§ 4.4 says which slice each belongs to):

| Platform | ping | traceroute | route lookup | Notes |
|---|---|---|---|---|
| Check Point Gaia | see § 4.5.1 | | | |
| Cisco ASA | `ping <dst> source <ifname>` (ASA sources by interface name, from the device's own list) | `traceroute <dst> source <ifname> numeric timeout 2 probe 2 ttl 1 20` | `show route <dst>` | multiple-context mode: `changeto context <name>` is a context step (Q4) |
| Huawei VRP | `ping -a <src> -c 5 -t 2000 [-vpn-instance <vrf>] <dst>` | `tracert -a <src> -m 20 -q 2 -w 2000 [-vpn-instance <vrf>] <dst>` | `display ip routing-table [vpn-instance <vrf>] <dst>` | Comware command family |
| pfSense / OPNsense | FreeBSD `ping -S <src> -c 5 -W 2000 <dst>` (account with a shell, not the console menu) | `traceroute -n -s <src> -m 20 -q 2 -w 2 <dst>` | `route -n get <dst>` | OPNsense: the read-only REST API (diagnostics) as an alternative transport |
| Sophos Firewall | device console `ping` / `traceroute` (menu-driven SSH; to verify) | — | `show route` (to verify) | follow-up; may need its API |
| Fortinet FortiSwitch | `execute ping-options source <src>` + `execute ping <dst>` | `execute traceroute <dst>` | `get router info routing-table details <dst>` | FortiSwitchOS command family as FortiOS |
| Fortinet FortiOS | `execute ping-options source <src>` + `execute ping-options repeat-count 5` + `execute ping <dst>` | `execute traceroute-options source <src>` + `execute traceroute <dst>` | `get router info routing-table details <dst>` | `ping-options` are session-only settings (not configuration); VDOMs: `config vdom` / `edit <vdom>` would enter config syntax → **not allowed**; VDOM is open question |
| Cisco IOS / IOS-XE | `ping [vrf <vrf>] <dst> source <src> repeat 5 timeout 2` | `traceroute [vrf <vrf>] <dst> source <src> numeric timeout 2 probe 2 ttl 1 20` | `show ip route [vrf <vrf>] <dst>` | |
| Cisco NX-OS | `ping <dst> source <src> count 5 vrf <vrf>` | `traceroute <dst> source <src> vrf <vrf>` | `show ip route <dst> vrf <vrf>` | |
| Palo Alto PAN-OS | `ping source <src> count 5 host <dst>` | `traceroute source <src> host <dst>` | `test routing fib-lookup virtual-router <vr> ip <dst>` | |
| Juniper Junos | `ping <dst> source <src> count 5 routing-instance <vrf>` | `traceroute <dst> source <src> routing-instance <vrf>` | `show route <dst> table <vrf>.inet.0` | |
| MikroTik RouterOS | `/ping <dst> src-address=<src> count=5` | `/tool traceroute <dst> src-address=<src> count=1` | `/ip route print where dst-address in <dst>` (to verify) | first word `/ping`, `/tool`, `/ip … print` allowed only for this driver's operations |

The allow-list of first words grows **per operation and per driver file**, never globally.

#### 4.5.1 Firewall drivers in the first slice: Check Point Gaia / ClusterXL as the worked example (slice PT-7a)

The first firewall slice ships Check Point, FortiGate, Palo Alto and Cisco ASA. Check Point is described in detail
here because it has the most variants: two login shells, ClusterXL and VSX. The same structure applies to the others:
- FortiGate HA via `get system ha status`;
- FortiGate VDOMs as contexts;
- Palo Alto HA via `show high-availability state`;
- Palo Alto virtual / logical routers as VRFs;
- Cisco ASA failover via `show failover`, and its contexts.

The probe driver `checkpoint_gaia` matches like the existing
backup driver (`configbackup/drivers/checkpoint_gaia.yaml`: sysObjectID `1.3.6.1.4.1.2620.`, template
`checkpoint_gaia`, **exec** mode). It ships `unverified` until tested on a real gateway or an evaluation VM.

- **Login shell.** Gaia users have either the **clish** or the **bash (expert)** login shell. The backup driver
  already handles both (`show configuration`, fallback `clish -c "show configuration"`). The probe driver does the
  same per operation: a clish form, then a bash fallback. The *Test* records which shell answered.
- **Commands** (verify per Gaia version: R80.40, R81.x, R82):

  | Operation | clish shell | bash shell (fallback) |
  |---|---|---|
  | ping | `ping -c 5 -W 2 -I <src> <dst>` (Gaia clish passes ping options through; to verify) | `ping -c 5 -W 2 -I <src> <dst>` |
  | traceroute | `traceroute -n -s <src> -m 20 -q 2 -w 2 <dst>` (to verify in clish) | same |
  | route lookup | `show route destination <dst>` (to verify; else `show route` filtered locally, capped) | `ip route get <dst>` |
  | interface addresses | `show interfaces all` | `ip -4 -o addr show` |
  | ARP lookup | `show arp dynamic all` (filtered locally) | `ip neigh show <dst>` |
  | cluster state | `show cluster state` (Gaia R81+; to verify) | `cphaprob state`, `cphaprob -a if` |

  Allowed first words for this driver only, each bound to its operation: `ping`, `traceroute`, `show route `,
  `show interfaces `, `show arp `, `show cluster `, `ip route get `, `ip -4 -o addr show`, `ip neigh show `,
  `cphaprob state`, `cphaprob -a if`. The `ip` and `cphaprob` forms are exact prefixes, so `ip route add` or
  `cphaprob -d … register` can never match. `expert`, `vsenv`, `fw ctl`, `cpstop`, `clusterXL_admin` and
  `set …` are forbidden.
- **SNMP first.** Gaia runs a Net-SNMP-based agent, so the standard IP-MIB / IP-FORWARD-MIB tables of § 2.1 are
  expected to work (**verify** `inetCidrRouteTable` or `ipCidrRouteTable` per version). SSH is used for
  lookups and for what SNMP lacks. The routing table of a perimeter firewall can be large: the cap and the
  `inetCidrRouteNumber` pre-check of § 7.3 apply.
- **ClusterXL.** A cluster has member addresses and **virtual IPs**:
  - VIPs are stored in `l3_addresses` with `kind = virtual` on both members (from `cphaprob -a if`, or from the
    CHECKPOINT-MIB cluster objects; `haState` `1.3.6.1.4.1.2620.1.5.6.0`, VIP columns to verify).
  - The **active** member (`haState` "active" / `cphaprob state`) owns the VIPs.
  - In the computed path a cluster is **one hop** with "active: fw-a, standby: fw-b", the same treatment as VRRP
    (§ 3.3). A cluster that is X's gateway is found through its VIP.
  - Live checks run on the **active** member, with its real interface address as source (the VIP is not used as a
    ping source).
  - Load-sharing modes (both members active) are shown as two parallel members; which one carries a given
    connection is not computed.
- **Firewall policy on the live path.** A ping from the gateway through the firewall may be dropped by the policy
  even when routing is right. The comparison says "stops at fw-cluster: the firewall may drop ICMP from
  10.1.20.1 — routing up to here matches".
- **VSX** (product decision Q4; the same question applies to FortiGate VDOMs and ASA contexts). Each Virtual System has its own routing table.
  - SNMP has a VS mode with per-VS contexts (to verify).
  - In SSH, `vsenv <id>` changes the shell context. It does not change configuration, but it is not a plain
    read-only command, so it is **not allowed** in v1.
  - Options: allow exactly `vsenv <id>` (an integer from the device's VS list) as a session-only step for this driver,
    per device and OFF by default, or read VS routes by SNMP only. Recommendation: SNMP per context in v1, and the
    context step as an explicit per-device option.
- **Management API** (for the later policy evaluation, § 3.6): it needs the management server's address,
  reachability over HTTPS from NetworkMonitor, and a read-only API administrator with an API key. The key is
  stored with AES-GCM. The address passes `netguard` at save time and the egress guard at connect time.

### 4.6 Timeouts, concurrency, rate limits, cancellation

| Limit | Default | Setting |
|---|---|---|
| Live checks running at once (whole server) | 2 | `path_trace_live_concurrency` (1–8) |
| SSH sessions per device | 1, **shared with config backup** (the backup runner's private per-device guard becomes a shared `ssh_device_lock` in `configbackup/`) | — |
| Live checks per user | 6 per minute, 30 per hour | `path_trace_live_per_user_per_hour` |
| Devices per live check | 8 | `path_trace_live_max_devices` |
| Time per check | ping 30 s, traceroute 120 s, lookup 20 s, the whole check 300 s | driver `timeouts`, capped by the server |
| Server-side traceroute | 20 hops, 2 probes, 2 s wait | same caps |

**Cancellation:** `POST …/cancel` cancels the task; the SSH channel is closed, which ends the running `ping` /
`tracert` on the device (the VTY goes away); the step is recorded `cancelled`. A server restart marks running checks
`failed` (`server_restarted`).

### 4.7 Who may run it, audit, storage

- **Admins** may run live checks when `path_trace_live_enabled` is ON. Setting `path_trace_live_roles` = `admin`
  (default) | `admin_viewer`. There is no operator role in the product (§ 1.5); adding one is a product-wide decision
  outside this feature (Q2).
- **Audit** (feature `audit`): `path_trace.live` with the user, devices, the exact rendered commands, result summary
  (reached / stopped at hop N / failed with code) and duration; `path_trace.compute` is **not** audited by default
  (read-only, frequent) — option `path_trace_audit_compute`. Settings changes through the normal settings audit.
- **Device timeline:** one line per live check on each device it ran on ("Path check by alice: ping 10.20.0.5 from
  10.1.20.1").
- **Raw output:** at most 16 KB per step, masked with the driver's secret patterns, visible to admins only, kept with
  the run (30 days).

### 4.8 Result parsing and comparison with the computed path

- **ping** → sent, received, loss %, RTT min/avg/max.
- **traceroute** → list of (TTL, responding address(es), RTTs, timeout `*`), reached yes/no.
- **route lookup** → prefix, next hop(s), interface, protocol, metric — the same shape as an `l3_routes` row, so the
  engine can re-run the L3 walk with live routes ("verified now").
- **Comparison:** each traceroute responder is mapped to a device through `l3_addresses` (any interface address of
  the device). The computed **L3 hop sequence** is aligned with the live one: `*` matches one expected hop, an address
  of an unmanaged device matches an `unmanaged` hop with that IP. The result highlights:
  - the **first divergence** ("expected core-2, the live path went through 10.9.9.1 = fw-dc"), and
  - the **last answering hop** when the trace stops ("stops after fw-1: no answer from TTL 4 on").
- **Stated in the UI:** traceroute shows only **routers** (L2 switches never appear); firewalls and some routers do
  not answer or do not decrement TTL; a non-answering hop is not a proof of a drop; ICMP may be treated differently
  from the user's TCP application.

---

## 5. UX

### 5.1 Screen

New screen **Path check / בדיקת מסלול** at `/path-trace` (menu section *Operations*, after *Find*; short label
"Path" / "מסלול"). Shown only while `path_trace` is ON.

- **From** and **To**: one smart field each (like Find): IP, name, MAC, device or port; a dropdown shows the matches
  with their kind ("10.1.20.37 — DESKTOP-17, access-3 port 1/0/17"); a picker button opens device → port selection.
  *To* also accepts any outside address.
- **More options** (collapsed): protocol (any / ICMP / TCP / UDP) and port — stored with the trace, shown on firewall
  hops, used for flow confirmation, and kept for the later policy evaluation (the v1 path does not depend on them);
  VRF (automatic, or chosen); direction (one way / both ways).
- Buttons: **Compute path** (always), **Live check** (when allowed; opens the live panel, § 5.4).
- Results: **tabs "Computed" and "Live"**, plus an overlay switch "Show live results on the computed path".

### 5.2 Map

The existing `TopologyChart` gets a path mode (`highlightPath` prop): path nodes and links emphasised, the rest
dimmed (or hidden: preference `pathtrace.map_mode` = `path_only` | `whole_map`). Arrows along the direction of
traffic; link labels "out 1/0/49 → in 1/0/1 · VLAN 20"; ECMP branches as parallel dashed links with a branch
number; `unknown` segments dashed grey through a "?" node; unmanaged / internet / cloud end nodes with their own
icons; the return path in a second colour behind a switch "Return path". Host X and the destination appear as small
end nodes (they are not devices). Firewalls carry a shield badge with the "routing only" note in their tooltip.

### 5.3 Hop list

One card per hop, in order, synchronised with the map (clicking a card centres the node, clicking a node scrolls the
list):

- device name (link), kind icon, status dot; **in port → out port**, VLAN, LAG ("Trk1: 1/0/49, 2/0/49"), link speed
  and oper state, errors on those ports;
- L3 hops: VRF, the route used (prefix, next hop, protocol), "via the default route", ECMP "1 of 2";
- gateway: "gateway of 10.1.20.0/24 (VRRP master; standby: core-2)";
- confidence chip (*confirmed*, *likely*, *guess*, *unknown*) and the data age ("data 6–22 min old");
- "Why?" expands the evidence list;
- sensors on the device ("2 sensors in a problem") with a link;
- flows line when available;
- firewall hops: the "routing only" note.

### 5.4 Live panel

- Mode: *from the gateway* (default), *from a device*, *each hop*, *from this server*, *route lookup only*; tests
  (ping, traceroute, route lookup); count, max hops (defaults from the preference `pathtrace.live_defaults`).
- **"Commands that will run"**: the exact rendered lines per device, read-only, before *Run* — the admin sees
  precisely what is sent.
- Progress per device and step (queued / connecting / running / done / failed / cancelled), **Cancel** button.
- Results: ping summary; traceroute table (TTL, address → device name, RTT); the comparison banner ("Matches the
  computed path up to fw-1; stops after fw-1"); on the map, each L3 hop gets a ✓ (answered, matches), ✗ (diverged)
  or ⏹ (last answer) badge in overlay mode.
- Errors in words with the fix: no SSH credentials ("set SSH credentials or a path-check profile on the group"), host
  key changed (link to accept), command not permitted by the device account (hint: custom read-only role), device
  busy (a backup is running — retry in a minute), rate limit.

### 5.5 Empty and partial states

| State | Text (en) |
|---|---|
| Feature just turned on, no L3 data yet | "Route and address data are collected every 10 minutes. First collection: in about N min. **Collect now**" (admin) |
| Source not found | "10.1.20.37 is not in the ARP table of any monitored router or switch (last seen: never / 3 days ago). Choose the switch port yourself, or run a live check from a gateway." |
| Gateway unknown | "No monitored device serves 10.1.20.0/24. Pick the gateway, or check that the core switch is monitored with SNMP." |
| Truncated table, viewer | "core-fw has a very large routing table that is not stored. An administrator can run a live route lookup." |
| Partial path | the path is drawn up to the gap; the gap card says what is missing and how to fix it (SNMP on that device, LLDP on that link, a manual link) |
| No route | "core-1 has no route to 192.0.2.10 in VRF users" |

### 5.6 Phone layout

Inputs stacked full width; results open on the **hop list** (a vertical timeline), with a "Map" tab; the map uses the
path-only mode and fits the path; hop cards collapse details behind "Why?". RTL mirrors the order of in/out ports in
labels using `<bdi dir="ltr">` for interface names, IPs and MACs (existing practice in `FindPage.tsx`). No horizontal
page scroll; the traceroute table scrolls inside its card.

### 5.7 History and sharing

- Every computed trace and live run is saved when the setting `path_trace_history` is ON (default ON) **and** the
  user's preference `pathtrace.save_history` is ON (default ON). "My recent checks" lists the last 20; each can be
  re-run ("Run again with current data") or deleted.
- **Share:** a trace has a link `/path-trace/<id>`. The owner and admins can always open it; with **Share** ticked
  any signed-in user can (viewers see the computed part and live results, never raw output). Retention
  `path_trace_history_days` (30) and `path_trace_history_max_per_user` (200).

### 5.8 Account preferences (`services/preferences.py`, `useAccountPref`)

| Key | Values (default) |
|---|---|
| `pathtrace.direction` | `one_way` \| `both` (`both`) |
| `pathtrace.map_mode` | `path_only` \| `whole_map` (`path_only`) |
| `pathtrace.layout` | `split` \| `map` \| `list` (`split`; phones always tabbed) |
| `pathtrace.save_history` | bool (true) |
| `pathtrace.show_return` | bool (true) |
| `pathtrace.live_defaults` | `{count 1–10, max_ttl 1–30, tests: [...]}` (`{5, 20, ["ping","traceroute"]}`) |

### 5.9 Entry points

| Where | Action |
|---|---|
| Device page | "Path check from / to this device" |
| Port modal | "Path check from the connected device" (MAC/IP of the port's host; picker when several) |
| Sensor page (ping, TCP, HTTP sensors) | "Path check to this target" (from the server, or from a chosen source) |
| Find result | "Path check from here" |
| Topology map | select two nodes → "Path check between" |
| Assistant | read-only tool `trace_path` (computed only, never live; § 6.3) |

---

## 6. API, data model, toggle, settings (sketch; the contract is written in PT-0)

### 6.1 Endpoints (feature `path_trace`; `409 feature_disabled` while OFF)

| Method and path | Who | Request | Response |
|---|---|---|---|
| `GET /api/path-trace/resolve?q=` | viewer+ (per `path_trace_viewers`) | text | `{"items": [Endpoint candidate]}` (IP / hostname / MAC / device / port matches with evidence) |
| `POST /api/path-trace/compute` | viewer+ | `TraceRequest` | `200 PathTrace` (saved if history is on: `id` set) |
| `GET /api/path-trace?scope=mine\|shared&limit=20&before=` | viewer+ | — | `{"items": [PathTraceSummary], "next": …}` |
| `GET /api/path-trace/{id}` | owner, admins, or anyone when shared | — | `PathTrace` |
| `PATCH /api/path-trace/{id}` | owner, admins | `{"shared": true, "title": "…"}` | `PathTrace` |
| `DELETE /api/path-trace/{id}` | owner, admins | — | 204 |
| `GET /api/path-trace/live/options?device_id=&trace_id=` | live roles | — | `{"device_id", "driver", "vrfs": [...], "source_ips": [...], "operations": [...], "preview": [{"operation", "command"}], "blocked_reason": null}` |
| `POST /api/path-trace/live` | live roles | `LiveRequest` | `202 {"run_id": 17}` |
| `GET /api/path-trace/live/{run_id}` | starter, admins | — | `LiveRun` (polled every 1 s while running; WebSocket is broadcast-only, § 1.5) |
| `POST /api/path-trace/live/{run_id}/cancel` | starter, admins | — | 202 |
| `POST /api/path-trace/collect` | admin | `{"device_ids": [..] \| null}` | 202 (L3 collection now) |
| `GET /api/path-trace/status` | admin | — | per-device L3 collection status (`l3_collect_status`) |

`TraceRequest`:
```json
{"source": {"kind": "ip", "value": "10.1.20.37", "vrf": null, "device_id": null, "if_index": null},
 "destination": {"kind": "ip", "value": "10.50.3.8"},
 "protocol": "tcp", "port": 443, "direction": "both", "save": true}
```
`kind` ∈ `ip`, `hostname`, `mac`, `device`, `port`, `location` (a Find item: `mac` + `device_id` + `if_index`).

`PathTrace`:
```json
{"id": 41, "created_at": "…", "created_by": "alice", "shared": false,
 "request": TraceRequest,
 "source": ResolvedEndpoint, "destination": ResolvedEndpoint,
 "status": "partial", "warnings": ["asymmetric_through_firewall"],
 "forward": {"branches": [{"hops": [Hop], "end": {"kind": "host", "reason": null}}], "truncated": false},
 "reverse": {"branches": [...]} ,
 "asymmetric": true, "data_age_s": {"min": 120, "max": 1320}}
```
`Hop`:
```json
{"seq": 3, "kind": "switch|router|firewall|host|unmanaged|internet|cloud|tunnel|gap",
 "device_id": 12, "name": "core-1", "status": "up",
 "in":  {"if_index": 49, "port": "1/0/49", "vlan": 20, "lag": "BAGG1", "stp_state": "forwarding", "oper": "up"},
 "out": {"if_index": 120, "port": "Vlan-interface50", "vlan": 50, "oper": "up"},
 "link": {"id": 88, "source": "lldp", "stale": false},
 "l3": {"vrf": "", "route": {"prefix": "10.50.0.0/16", "next_hop": "10.0.0.2", "protocol": "ospf",
         "ecmp": 2, "source": "snmp|ssh_live"},
        "gateway": {"ip": "10.1.20.1", "vrrp": "master", "standby_device_id": 13}},
 "confidence": "confirmed", "data_age_s": 360,
 "evidence": [{"kind": "fdb|arp|lldp|route|address|vrrp|stp|flow|manual", "text_key": "…", "params": {}, "age_s": 360}],
 "sensors": {"problems": 0, "worst": "up"}, "flow_seen": null, "notes": ["firewall_policy_not_evaluated"]}
```
Evidence and notes are **keys + parameters**, translated in the UI (he/en), never server-side text.

`LiveRequest`: `{"trace_id": 41 | null, "mode": "gateway|device|each_hop|server|route_lookup", "device_id": null,
"source_ip": null, "vrf": null, "destination": "10.50.3.8", "tests": ["ping","traceroute"], "count": 5,
"max_ttl": 20}`. `LiveRun`: `{"id", "state": "queued|running|done|failed|cancelled", "steps": [{"device_id",
"operation", "command", "state", "started_at", "finished_at", "result": {...}, "error": {"code", "message"},
"raw_excerpt": "…" (admins only)}], "comparison": {"matched_until_seq", "first_divergence": {...} | null,
"stopped_after": {...} | null}}`.

### 6.2 Error codes (additions)

| HTTP | Code | When |
|---|---|---|
| 409 | `feature_disabled` | `path_trace` OFF (`details: [{"feature": "path_trace"}]`) |
| 409 | `live_disabled` | `path_trace_live_enabled` OFF |
| 403 | `live_not_allowed` | role not in `path_trace_live_roles` |
| 403 | `trace_not_visible` | not the owner, not admin, not shared |
| 422 | `endpoint_invalid` | unparsable source / destination |
| 422 | `endpoint_ambiguous` | several candidates; `details` lists them for the picker |
| 422 | `target_not_allowed` | destination outside the live target policy (§ 7.2) |
| 422 | `source_ip_not_on_device` | `source_ip` is not an address of the device |
| 422 | `vrf_unknown` | VRF not in the device's list |
| 422 | `no_probe_driver` | no probe driver matches the device |
| 422 | `no_ssh_credentials` | nothing resolves for SSH (or for the path-check profile) |
| 409 | `host_key_changed` | pinned key differs (same as backup) |
| 409 | `device_busy` | another SSH session (backup or check) holds the device lock; retry |
| 429 | `live_rate_limited` | per-user limit; `details: [{"retry_after_s": 40}]` |
| 429 | `live_busy` | global concurrency reached |

Live-step error codes (inside `LiveRun`): `connect_timeout`, `auth_failed`, `host_key_changed`, `command_rejected`
(device answered with an error pattern / permission denied), `unexpected_mode`, `timeout`, `parse_failed`,
`cancelled`, `server_restarted`.

### 6.3 Assistant

New read-only tool `trace_path` (added to `assistant/tools.py` `ORDER` and the api.md allow-list), offered only while
`assistant` **and** `path_trace` are ON: input `{source, destination, direction}`, output the computed `PathTrace`
trimmed to 40 hops with `nm:` refs to devices and ports. It **never** starts a live check. The existing
`topology_path` stays for device-to-device questions.

### 6.4 Toggle and settings

Toggle **`path_trace`** (Settings → Features, OFF by default, also after an upgrade).

| Setting | Default | Range / values |
|---|---|---|
| `path_trace_viewers` | `computed` | `none` \| `computed` (who besides admins may compute) |
| `path_trace_live_enabled` | false | bool (configure-first: unlocked after a successful *Test* against one device in the session) |
| `path_trace_live_roles` | `admin` | `admin` \| `admin_viewer` |
| `path_trace_live_targets` | `internal` | `internal` (RFC 1918, CGNAT 100.64/10, the subnets present in `l3_addresses` / `l3_routes` except default routes, plus `path_trace_live_extra_cidrs`) \| `any_unicast` |
| `path_trace_live_extra_cidrs` | [] | up to 100 CIDRs |
| `path_trace_live_concurrency` | 2 | 1–8 |
| `path_trace_live_per_user_per_hour` | 30 | 1–600 |
| `path_trace_live_max_devices` | 8 | 1–32 |
| `path_trace_route_interval_min` | 30 | 0, 10–1440 |
| `path_trace_route_cap` | 20 000 | 1 000–200 000 |
| `path_trace_max_hops` | 32 | 8–64 |
| `path_trace_history` | true | bool |
| `path_trace_history_days` | 30 | 1–365 |
| `path_trace_history_max_per_user` | 200 | 10–2 000 |
| `path_trace_history_max_total` | 50 000 | 1 000–1 000 000 |
| `path_trace_audit_compute` | false | bool |

Per device / group (inherit): `l3_collect` (`auto` | `on` | `off`), `l3_route_source` (`auto` | `snmp` | `ssh` |
`off`), `ssh_probe_profile` (inherit | an SSH connection profile | the backup credentials), `probe_driver` (`auto` |
a shipped driver id; device only, like `config_backup_driver`).

### 6.5 Data model and migrations (placeholders)

Migration **`PT-1`** (number assigned at merge time; after the 1.10.0 / 1.11.0 phase-4 migrations): `l3_addresses`,
`l3_routes`, `l3_collect_status`, `vrrp_groups`; column `arp_entries.vrf` (+ primary key
change, existing rows get `''`), `devices.l3_collect`, `devices.l3_route_source`, `devices.probe_driver`, `groups.l3_collect`,
`groups.l3_route_source`; the SSH probe profile as a new connection-profile **assignment kind** `ssh_probe`
(no new table: `conn_profiles.KINDS` registry); settings keys; feature list. Migration **`PT-2`**: `path_traces`,
`path_trace_live_runs` (+ steps as JSONB inside the run), retention jobs. Both are additive; the down-migrations drop
the new objects and restore the `arp_entries` primary key (rows with a non-empty `vrf` are deleted first; stated in
the rollback notes).

---

## 7. Security and safety review

### 7.1 Command injection

- No free text reaches a device: only templates from validated probe drivers with typed placeholders (§ 4.3).
- Every placeholder value is parsed into a type and re-serialised (IP, integer, MAC); a VRF name must be in the
  device's collected list **and** match a strict pattern; hostnames are resolved by the server and never sent.
- The rendered line is validated again: allowed first word for the operation, forbidden words and characters,
  length ≤ 200.
- Shell mode refuses to send anything unless the prompt is the user-view prompt of the driver (no configuration
  mode); exec mode (where a driver uses it) runs exactly one command per channel.
- Unit tests: a table of hostile inputs (`10.0.0.1; reload`, `10.0.0.1\nsave`, `$(...)`, Unicode look-alikes,
  overlong VRF names, IPv4 with leading zeros, `0x0a000001`) — each must be rejected **before** any connection.

### 7.2 SSRF and abuse as a scanner

- **Targets of live checks** (`dst`): IPv4 unicast only; always blocked: `0.0.0.0/8`, `127.0.0.0/8`,
  `169.254.0.0/16` (incl. metadata `169.254.169.254`), `224.0.0.0/4`, `240.0.0.0/4`, `255.255.255.255`, the network
  and broadcast address of a connected subnet. The `netguard` rules (`util/netguard.py`) are reused for the server-side
  ping/traceroute (loopback relaxable only in test mode). With `path_trace_live_targets = internal` (default) only
  internal / known subnets are allowed; `any_unicast` is an explicit admin choice (for "is the internet reachable").
- **Sources** (`src`): only the device's own addresses.
- **Devices used:** only managed devices with a probe driver; a user cannot type an SSH target.
- **Scanner abuse:** one destination per check, ≤ 10 pings, ≤ 30 TTL, ≤ 8 devices, per-user and global limits,
  every check audited with the exact commands. Ranges, lists and port scans are impossible by construction (no CIDR or
  port placeholder exists).
- **Computed traces** only read the database; the `resolve` endpoint does a forward DNS lookup (server resolver,
  rate-limited with the compute calls, A records only, 2 s timeout).

### 7.3 Load on devices

| Approach | Cost on a router with a full BGP table (≈ 1 M routes) | Cost on a campus L3 switch (≈ 500 routes) |
|---|---|---|
| SNMP walk of the full route table | ≈ 1 M × 6 columns ÷ 25 per PDU ≈ 240 000 PDUs, minutes of agent CPU, every interval — **not acceptable** | ≈ 120 PDUs, < 2 s — fine |
| SSH full table (`display ip routing-table`) | tens of MB of text, CPU on the device's CLI process | small |
| **SSH one-prefix lookup** (`display ip routing-table <ip>`) | one FIB/RIB lookup, a few lines — negligible | negligible |

Hence: SNMP walk with a hard cap (20 000) **and** a pre-check — the walk first reads `inetCidrRouteNumber`
(`1.3.6.1.2.1.4.24.6.0`) and skips the walk when it exceeds the cap — and on-demand one-prefix SSH lookups for the
rest. Live checks are one session per device, serialised with backups.

### 7.4 Secrets

- SSH and SNMP credentials as today (AES-GCM, write-only, connection profiles); never in a trace, a run, a log or an
  audit entry.
- Commands contain no secrets; raw output is masked with the driver's RE2 secret patterns and capped; admins only.
- The assistant tool returns computed data only and goes through the 3b redaction.

### 7.5 Permissions

| Action | Admin | Viewer |
|---|---|---|
| Compute a trace | yes | if `path_trace_viewers = computed` (default) |
| See own history / shared traces | yes / yes (all) | own / shared |
| Live check, live options | if `path_trace_live_enabled` | only if `path_trace_live_roles = admin_viewer` |
| Raw output of live steps | yes | never |
| Settings, collect now, status, per-device flags | yes | no |
| API tokens | follow the token's role | follow the token's role |

A viewer learns nothing new from a computed trace: every fact in it (ports, MACs, IPs, topology) is already visible to
viewers in the ports view, Find and the map. Routes and VRF names are new for viewers — option Q2 lets the owner
restrict computing to admins.

### 7.6 Failure modes

- SNMP route MIB missing → `l3_collect_status.error = no_route_mib`, SSH lookups used when allowed.
- Data of very different ages → age shown per hop, `loop_suspected` rather than a wrong confident path.
- A live check never changes the computed snapshot except when the user presses "Use live routes" (the run's lookups
  are applied to that trace only, not stored in `l3_routes`).

---

## 8. Slices, tests, effort, risks

| Slice | Delivers | Tests | Effort |
|---|---|---|---|
| **PT-0** contract | api.md § [path-trace], data-model.md § [path-trace], architecture § (short), migrations named, E2E numbers reserved | review | S |
| **PT-1** L3 collection | toggle `path_trace`; `l3_collect` eligibility (ipForwarding + addresses); walks: `ipAddressTable`/`ipAddrTable`, `inetCidrRouteNumber` pre-check, `inetCidrRouteTable` → `ipCidrRouteTable` → `ipRouteTable`, VRRP-MIB / VRRPv3; the shared STP collector in path-trace mode if STP-1 ([stp.md](stp.md) § 10) has not shipped yet; ARP for routing devices; `arp_entries.vrf`; status per device; migration PT-1 | pure parser tests per MIB (index decoding of `inetCidrRouteTable` is the tricky part), cap and truncation, fallback chain, migration up/down; **SNMP simulator**: route/address/VRRP data added to `tests/sim/ports/comware`, `arubacx` and a new `l3_router` with 25 000 routes (cap) | M–L |
| **PT-2** path engine | pure engine: resolution, FDB walk, topology fallback, gateway (VRRP / subnet / ARP), LPM, ECMP branches, loops, gaps, leaving the network, reverse path, asymmetry, confidence and age | ≥ 60 unit cases on synthetic campuses built by a small fixture builder: access–distribution–core with VRRP; LAG uplinks; STP-blocked redundant link; unmanaged desk switch; ECMP to two cores; firewall between VLANs; default route to an ISP router; routing loop; stale FDB; host moved | L |
| **PT-3** API, history, assistant | endpoints § 6.1 (compute, resolve, history, share), settings, permissions, retention, `trace_path` tool, audit of compute (option); migration PT-2 | API tests (roles, sharing, errors), retention, assistant tool schema / refs | M |
| **PT-4** UI | screen, smart fields, map path mode, hop list, phone layout, history, entry points, he/en | vitest for components and the path-mode graph builder; E2E: compute on the simulator lab (desktop + phone viewport), viewer vs admin, partial state | L |
| **Real-network test stop T1** | computed paths on the first verification network (§ 11): from a desk PC to a server, to the internet, across a firewall; gateways, gateway redundancy, data ages | owner | — |
| **PT-5** live runner | probe-driver loader and validation, placeholders, shared `ssh_device_lock`; **PT-5a** drivers and parsers for Cisco IOS / IOS-XE, NX-OS, Comware, Aruba CX, Junos, Arista EOS (**PT-5b**, M: ArubaOS-Switch, Huawei VRP, MikroTik, FortiSwitch); server-side ping/traceroute, rate limits, cancellation, audit, timeline, configure-first *Test* | hostile-input table, driver validation, parsers on captured outputs (owner provides real outputs at T1), lock with the backup runner; **SSH simulator**: new replies in `tests/sim/ssh/personalities` for `ping`/`tracert`/`display ip routing-table <ip>`/`show ip route <ip>` (success, timeout, `% Permission denied`, partial trace) and a slow reply for cancellation | L |
| **PT-6** live UI and comparison | live panel, command preview, progress, cancel, comparison and overlay | vitest; E2E: live check against the SSH simulator, cancel, rate limit, viewer refused | M |
| **Real-network test stop T2** | live checks on the switch families of the verification network (§ 11) with the backup account (or a path-check profile); outputs captured for the parsers. The other first-slice drivers are checked on vendor virtual images where available (§ 4.4) | owner / QA | — |
| **PT-7a** firewall drivers, first slice | Check Point Gaia (clish + bash forms, ClusterXL: VIPs as `virtual` addresses, active member, cluster as one hop), FortiGate (HA, VDOM via SNMP), Palo Alto (HA, virtual routers), Cisco ASA (failover); `probe_driver` selection per device with auto-detection | parsers on vendor sample outputs and virtual-image captures; hostile-input tables per driver; **SSH simulator**: the existing Check Point (clish / bash) and FortiGate personalities extended, new Palo Alto and ASA personalities, a ClusterXL and a FortiGate HA pair; **SNMP simulator**: firewall devices get IP-FORWARD-MIB routes and HA objects | M–L |
| **PT-7b** firewall drivers, follow-up | Cisco FTD, pfSense / OPNsense (SSH shell or OPNsense API), Sophos Firewall | parsers, simulator personalities | M |
| **Real-network test stop T3** | live and computed paths through a firewall cluster on the verification network (§ 11): active/standby shown, VIP gateway, route lookups, failover reflected after the next read | owner | — |
| **PT-8** (optional) cloud continuation | AWS segment provider over the 1.10.0 inventory (TGW / VPC route tables, DX / VPN, ENIs) | unit cases on the AWS mocks of § 15.13.2 | M |
| **PT-9** (optional) paste traceroute | parser for Windows / Linux / macOS traceroute text, comparison | parser tests | S |

Order and parallelism: PT-1 and PT-2 in parallel (PT-2 uses fixtures, not collected data); PT-3 after PT-2; PT-4 after
PT-3's shapes; PT-5 can start after PT-0 in parallel with PT-4. The release can ship after T1 with live checks hidden
(`path_trace_live_enabled` stays unavailable) if T2 slips (decision Q9).

**Risks**

| Risk | Mitigation |
|---|---|
| Vendors differ in which standard MIBs they implement (VRF routes, VRRP, HSRP) | SSH lookups per hop; a support matrix per driver kept in the driver files; `snmpwalk` captures from the verification network and from virtual images feed the simulators |
| The backup account may not run `ping`/`tracert` | separate path-check SSH profile; README example of a read-only custom role |
| Output formats differ by vendor and firmware | parsers tolerant, tested on captured outputs per release; `parse_failed` shows the raw excerpt to admins; drivers marked `unverified` until checked |
| FDB entries of hosts age out (300 s) between 10-min reads | host location falls back to the newest `last_seen` with its age; the gateway MAC is almost always present |
| Data of different ages produce inconsistent paths | per-hop age, `likely` / `loop_suspected` instead of false confidence; "Collect now" for the devices on the path (admin) |
| A customer's vendor has no driver yet | standards-based computed path still works; firewall hop marked "routing only"; a driver is a data file + parser |
| Users read "computed" as "proven" | the live tab, confidence chips, and the permanent note that policy/NAT are not evaluated |

---

## 9. Product decisions and open questions (with recommendations)

| # | Question | Options | Recommendation |
|---|---|---|---|
| Q1 | How are routing tables collected? | (a) scheduled SNMP only; (b) on-demand SSH lookups only; (c) **both**: scheduled SNMP for addresses/ARP/VRRP/STP and routes up to a cap, SSH one-prefix lookups for VRFs, big tables and "verify now" | **(c)**: instant computed paths for everybody, no full-table walks of big routers |
| Q2 | Who may compute, who may run live checks? | compute: admins only / admins + viewers; live: admins only / admins + viewers; (an operator role would be a product-wide change) | compute **admins + viewers**, live **admins only** (both as settings) |
| Q3 | Firewall policy and NAT evaluation later? | no / yes with each vendor's read-only "packet tracer" function (§ 3.6) | **yes, as a later release**, starting with vendors that have a read-only packet-simulation function (ASA/FTD, PAN-OS, FortiOS, Check Point management API, Junos); v1 says clearly "routing only" |
| Q4 | Which firewall drivers ship in the first firewall slice, and how are virtual contexts (Check Point VSX, FortiGate VDOMs, ASA contexts, PAN-OS vsys) handled? | first slice: any set; contexts: SNMP per context only / plus an opt-in, typed CLI context step per device | **first slice Check Point (+ ClusterXL), FortiGate, Palo Alto, Cisco ASA** (the four most deployed enterprise firewalls; two already have SSH simulator personalities); follow-up FTD, pfSense / OPNsense, Sophos; **contexts by SNMP in v1**, CLI context step as a per-device option, OFF by default |
| Q5 | VRF support in v1? | global table only / VRFs too | **VRFs in v1**: VRF list per device, per-VRF SSH lookups, MPLS-L3VPN-STD-MIB where implemented |
| Q6 | Which gateway-redundancy and fabric designs does v1 understand? | VRRP only / + HSRP / + firewall clusters / + EVPN anycast gateway | **VRRP (v2 and v3), HSRP (CISCO-HSRP-MIB) and firewall HA clusters in v1**; an EVPN anycast gateway (same gateway IP/MAC on many leaves) is resolved to the leaf where the host is attached; policy-based routing is noted on the hop as not evaluated |
| Q7 | Keep trace history? | off / per user (private, 30 days) / per user + shareable links | **per user + shareable**, 30 days, 200 per user |
| Q8 | Keep a history of routing tables ("what was the path yesterday at 14:00")? | no / yes (route changes log, ~MBs) | **no in v1**; possible later from a change log |
| Q9 | May 1.12.0 ship with the computed path only if the live check is not ready by T2? | yes / no | **yes**: computed first, live in 1.12.1 |
| Q10 | Live check from the NetworkMonitor server as well? | yes / no | **yes** (cheap, no SSH), clearly labelled "from this server" |
| Q11 | Live targets: internal only, or any address? | `internal` / `any_unicast` | **internal** by default, the admin can switch |
| Q12 | "From computer X itself": add the paste-output option (PT-9)? WMI later? | PT-9 yes/no; WMI later yes/no | **PT-9 yes** (no risk); WMI only with a GPO least-privilege account, later |
| Q13 | Separate SSH account for path checks? | backup account / separate profile | allow both: default the backup credentials, a separate profile per group/device where the vendor's privilege model requires it |
| Q15 | STP visibility: release before path trace, or with it? (separate design: [stp.md](stp.md) § 11) | before / with | **before**, as its own part of 1.12.0 |
| Q14 | Name in the UI | "בדיקת מסלול" / "מעקב מסלול" / "בדיקת תעבורה" | **"בדיקת מסלול"** (Path check) — it says what it does and does not promise to inspect traffic content |

---

## 10. Terms (en / he)

| Key | English | Hebrew |
|---|---|---|
| screen | Path check | בדיקת מסלול |
| menu short | Path | מסלול |
| from / to | From / To | מקור / יעד |
| compute | Compute path | חשב מסלול |
| computed tab | Computed path | מסלול מחושב |
| live tab | Live check | בדיקה חיה |
| run live | Run live check | הרץ בדיקה חיה |
| overlay | Show live results on the path | הצג תוצאות חיות על המסלול |
| direction | One way / Both ways | כיוון אחד / שני הכיוונים |
| return path | Return path | מסלול חזרה |
| asymmetric | Asymmetric — the return path differs | א-סימטרי — מסלול החזרה שונה |
| hop | Hop | קפיצה |
| in / out port | In port / Out port | פורט כניסה / פורט יציאה |
| gateway | Gateway | שער (Gateway) |
| standby gateway | Standby gateway | שער גיבוי |
| route used | Route used | נתיב בטבלת הניתוב |
| default route | via the default route | דרך נתיב ברירת המחדל |
| confidence | Confirmed / Likely / Guess / Unknown | מאומת / סביר / השערה / לא ידוע |
| data age | Data age | גיל הנתונים |
| why | Why? | למה? |
| unmanaged | Unmanaged device | התקן לא מנוטר |
| gap | Gap — unknown segment | פער — קטע לא ידוע |
| firewall note | Routing only — firewall policy and NAT are not checked | ניתוב בלבד — חוקי חומת האש ו-NAT לא נבדקים |
| first divergence | The live path differs from here | מכאן המסלול בפועל שונה |
| stops here | No answer after this hop | אין תשובה אחרי הקפיצה הזו |
| commands preview | Commands that will run | הפקודות שירוצו |
| cancel | Cancel | ביטול |
| history | My recent checks | הבדיקות האחרונות שלי |
| share | Share with all users | שיתוף עם כל המשתמשים |
| run again | Run again with current data | הרץ שוב עם נתונים עדכניים |
| collect now | Collect now | אסוף עכשיו |
| from this server | From this server | מהשרת הזה |
| from the gateway | From the gateway | מה-Gateway |
| each hop | Check each hop | בדיקה בכל קפיצה |
| route lookup | Verify routes now | אמת ניתוב עכשיו |

Hebrew texts: flowing Hebrew; interface names, IPs, MACs and commands in `<bdi dir="ltr">` (conventions.md).

---

## 11. First real-network verification environment

The owner's office network is the **first real network** the feature is tested on. Its equipment does not shape the
design.
- Its equipment: HPE Comware (IRF) and Aruba CX switches, Check Point firewalls (Gaia, cluster), probably RSTP.
- **Verified there (test stops T1–T3):**
  - computed paths through Comware / Aruba CX L3 switches and a Check Point cluster;
  - VRRP or ClusterXL gateways;
  - the standard MIBs on those platforms;
  - live checks and their parsers on Comware, Aruba CX and Gaia;
  - the account privileges for ping / traceroute on them.
- **Verified only by simulators, vendor documentation and, where available, vendor virtual images:**
  - Cisco IOS / IOS-XE / NX-OS, Juniper Junos, Arista EOS, Huawei VRP, MikroTik, ArubaOS-Switch, FortiSwitch;
  - FortiGate, Palo Alto, Cisco ASA / FTD, pfSense / OPNsense, Sophos;
  - HSRP, EVPN anycast gateway, VRF lookups if the office has no VRFs;
  - very large routing tables.

  These drivers stay `unverified` in the UI until a customer or a lab run confirms them. A confirmation is recorded
  in the driver file (`confidence: verified`, with the release and firmware).
