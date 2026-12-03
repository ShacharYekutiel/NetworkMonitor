# Spanning tree visibility (proposed with release 1.12.0, can ship first) — design

"Spanning tree" / "Spanning Tree (עץ פורש)". NetworkMonitor is a product for many different organisations, so this
feature is vendor-neutral and supports every common STP flavour. It collects through standard MIBs first and then
through vendor MIBs and read-only CLI drivers for the commonly deployed switch vendors (§ 4.2). Full visibility of
the spanning tree means:
- which bridge is root, and whether it is the expected one;
- every port's role and state;
- the tree drawn on the map;
- topology changes over time;
- protections, inconsistencies and alerts.

Path trace ([path-trace.md](path-trace.md)) needs the per-port forwarding state. Both features use **one STP
collector**, but STP visibility is a separate part with its own toggle, and it can be released before path trace or
together with it.

Status: **design for review (revision 2, 2026-11-29**: general audience — vendor coverage, product decisions, sizing; the
first verification network is in § 13). The contract sections in `api.md` / `data-model.md` are
written in slice STP-0 after the owner answers § 11. Hebrew summary: [stp-summary.he.md](stp-summary.he.md).

Contents: § 1 what exists · § 2 scope and owner rules · § 3 protocol flavours and detection · § 4 collection ·
§ 5 storage and scale · § 6 analysis (trees, expected root, inconsistencies) · § 7 alerts · § 8 UX · § 9 API and
data model · § 10 slices, tests, test stop, risks · § 11 product decisions · § 12 terms · § 13 first verification network.

## 1. What exists today (rel-1.9.0)

- **No STP data is collected anywhere.** No module reads `1.3.6.1.2.1.17.2` (dot1dStp), RSTP-MIB, the IEEE 802.1
  MIBs or vendor STP MIBs. `grep` for `dot1dStp`, `17.2.15` and `mstp` finds nothing in `backend/netmon`.
- **What can be reused:**
  - The bridge-port → ifIndex map is already walked by the port inventory: `DOT1D_BASE_PORT_IFINDEX`
    `1.3.6.1.2.1.17.1.4.1.2` in `ports/collect.py:26`, stored as `switch_ports.bridge_port`
    (`0005_phase2b2.py:57`). Every dot1dStp port table is indexed by the bridge port, so the mapping is already there.
  - Topology links (`topology_links`), used to pair the two ends of a link.
  - LAG membership: an STP port on a LAG is the aggregate interface.
  - The SNMP walk machinery and semaphore (`ports/collect.py`, `poller/snmp_client.py`).
  - The SSH engine with its driver allow-list (`configbackup/session.py`, `configbackup/drivers.py:21-55`).
    `display ` / `show ` commands are already allowed by the validator.
  - Event sensors with conditions, the same mechanism config backup uses for `host_key` / `backup_failed`
    (`configbackup/runner.py:174, 836-840`), so STP alerts get every existing alerting rule for free.
  - Traps (feature `traps`, 2b-3) for the standard `newRoot` / `topologyChange` notifications.
  - The inherit resolver `services/inherited.py` for per-group / per-device overrides.
- **The map** (`components/TopologyChart.tsx`) can draw link styles but has no STP mode.

## 2. Scope and owner rules

| Rule | Applied |
|---|---|
| Own toggle, OFF by default (also after an upgrade) | toggle **`stp`**. While both `stp` and `path_trace` are OFF nothing is collected |
| Separable, releasable alone, shares the collector with path trace | one collector (`netmon/stp/`), started when `stp` **or** `path_trace` is ON. With only `path_trace` ON it collects port states and roles only (no history, no alerts, no screen); § 4.6 |
| Never change device configuration | SNMP reads and read-only `display stp …` / `show spanning-tree …` only |
| "Offer all the options" | STP, RSTP, MSTP and per-VLAN flavours; auto-detection **and** a manual choice per group/device; every alert switchable separately; SNMP or SSH per device |
| Preferences in the account | `stp.*` keys (§ 8.7) |
| Hebrew RTL + English, phone widths | § 8, § 12 |
| Security baseline | RE2 for parser/prompt patterns, credentials as today, admin vs viewer (§ 9.4), audit of settings and expected-root changes |

**Included:**
- root bridge per tree, with an expected root and alerts;
- port role and state in the ports table and the port card;
- the tree on the map;
- topology-change counters and history;
- protections (edge, BPDU guard, root guard, loop guard) and ports they disabled;
- inconsistencies;
- five alert kinds;
- every common flavour.

**Not included:**
- any action on a device (no `shutdown` / `undo shutdown` of an err-disabled port, no priority changes);
- recommending a configuration (the UI shows facts and explains them, it never writes to a switch);
- BPDU capture.

## 3. Protocol flavours and detection

| Flavour | Trees | Port roles | Port states shown |
|---|---|---|---|
| STP (IEEE 802.1D) | one (CST) | derived: root, designated, *non-designated* (shown as "alternate (derived)") | disabled, blocking, listening, learning, forwarding |
| RSTP (802.1w / 802.1D-2004) | one | root, designated, alternate, backup, disabled | discarding, learning, forwarding |
| MSTP (802.1s / 802.1Q) | CIST + MSTIs 1–4094 (in practice ≤ 64) | as RSTP + master; per instance | as RSTP, per instance |
| PVST+ / Rapid-PVST+ (Cisco) | one per VLAN | per VLAN | per VLAN |
| Comware PVST, Huawei VBST | one per VLAN | per VLAN | per VLAN |

**Auto-detection, first match wins.** The evidence is shown on the device ("detected: MSTP, from
IEEE8021-MSTP-MIB, region `CAMPUS` rev 1").

1. **Vendor mode object:**
   - Comware: the hh3c MSTP MIB's forced-version / mode object (stp / rstp / mstp / pvst; object name and OID to verify);
   - Huawei: HUAWEI-MSTP-MIB mode object (stp / rstp / mstp; VBST for per-VLAN; to verify);
   - Cisco: `stpxSpanningTreeType` (CISCO-STP-EXTENSIONS-MIB `1.3.6.1.4.1.9.9.82.1.6.1.0`: pvstPlus, mistp,
     mistpPvstPlus, mst, rapidPvstPlus);
   - Aruba CX: vendor object if present (to verify).
2. **MSTP MIB present** with a configured region (`ieee8021MstpConfigIdTable`: region name, revision) → MSTP.
3. **RSTP-MIB `dot1dStpVersion`** `1.3.6.1.2.1.17.2.16.0`: 0 = stpCompatible, 2 = rstp (some vendors report 3 for MSTP).
4. **BRIDGE-MIB `dot1dStpProtocolSpecification`** `1.3.6.1.2.1.17.2.1.0` = 3 (ieee8021d) with nothing else → STP.
5. **SSH** (when SNMP gives nothing):
   - Comware `display stp` — first lines "Protocol status / Protocol std. / Version" or "Mode";
   - Aruba CX `show spanning-tree` — "Spanning tree status: Enabled Protocol: …".
6. Nothing found → `unknown`. STP disabled (`display stp` "Protocol status: Disabled", or no BRIDGE-MIB STP group)
   → `disabled`.

**Manual choice.** Per group / device `stp_protocol` = `inherit` (default; the root group means `auto`) | `auto` |
`stp` | `rstp` | `mstp` | `pvst` | `rapid_pvst` | `comware_pvst` | `vbst` | `none` (do not collect). An explicit choice
decides **how** the collector reads (e.g. per-VLAN instances). If the device then reports something else, the device
shows a warning "configured as RSTP, the switch reports MSTP" and the explicit choice is kept. Mixed networks (e.g.
RSTP access switches attached to an MSTP core, or PVST+ interoperating with MSTP at a boundary) are common and are shown
as such (§ 6.3).

## 4. Collection

### 4.1 SNMP objects

All OIDs below are from the RFCs, the IEEE and the vendor MIB modules. Rows marked **verify** are checked against
captured walks from real devices or vendor virtual images (§ 10.3, § 13) before the driver is marked verified.

| MIB | Objects | Use |
|---|---|---|
| BRIDGE-MIB (RFC 4188) `1.3.6.1.2.1.17.2` | `dot1dStpProtocolSpecification` .1, `Priority` .2, `TimeSinceTopologyChange` .3 (TimeTicks), `TopChanges` .4, `DesignatedRoot` .5, `RootCost` .6, `RootPort` .7, `MaxAge` .8, `HelloTime` .9, `ForwardDelay` .11; port table `.15.1`: `Priority` .2, `State` .3 (1 disabled, 2 blocking, 3 listening, 4 learning, 5 forwarding, 6 broken), `Enable` .4, `PathCost` .5, `DesignatedRoot` .6, `DesignatedCost` .7, `DesignatedBridge` .8, `DesignatedPort` .9, `ForwardTransitions` .10 | CST/CIST bridge and port data on every switch; the minimum that is always tried |
| RSTP-MIB (RFC 4318) | `dot1dStpVersion` `…17.2.16`, `dot1dStpTxHoldCount` .17; `dot1dStpExtPortTable` `…17.2.19.1`: `AdminEdgePort` .2, `OperEdgePort` .3, `AdminPointToPoint` .4, `OperPointToPoint` .5, `AdminPathCost` .6 | version, edge ports (admin vs oper: an edge port that receives BPDUs loses oper edge), point-to-point |
| IEEE8021-SPANNING-TREE-MIB `1.3.111.2.802.1.1.3` | per-component bridge and port tables | same as BRIDGE-MIB on devices that implement only the IEEE module (**verify** per vendor) |
| IEEE8021-MSTP-MIB `1.3.111.2.802.1.1.6` | `ieee8021MstpCistTable` (CIST bridge, regional root, external/internal root cost), `ieee8021MstpTable` (per MSTI: bridge priority, regional root, root port, topology changes, time since TC), `ieee8021MstpCistPortTable` / `ieee8021MstpPortTable` (**port role** and state per instance, path costs, edge, designated bridge), `ieee8021MstpConfigIdTable` (region name, revision, format selector), VLAN → MSTI tables (`ieee8021MstpVlanV2Table` / FID→MSTI) | MSTP per instance, port roles also for the CIST, region config (**verify** support and exact column numbers on Comware and CX) |
| Comware: HH3C-LswMSTP-MIB (`hh3cdot1sMstp`, under `1.3.6.1.4.1.25506.8.35.14`; HP-branded firmware may use the `1.3.6.1.4.1.11.2.14.11.15.8.35.14` copy) | per-instance port role and state, root guard, loop guard, BPDU protection, port "down by BPDU protection", forced version, region config | port roles and protections on Comware (**verify** OIDs and columns on the FF 5945 and the access models) |
| Aruba CX: vendor STP MIB if present (under `1.3.6.1.4.1.47196.4.1.1.3`; name to confirm) | roles, protections, inconsistent ports | **verify**; if CX exposes roles only through the IEEE MSTP MIB, that is used |
| Cisco: CISCO-STP-EXTENSIONS-MIB `1.3.6.1.4.1.9.9.82` | `stpxSpanningTreeType`, root guard / loop guard per port, inconsistency tables | Cisco only (for organisations that have it) |
| Juniper: Junos implements BRIDGE-MIB / IEEE MSTP partly; JUNIPER-MIB STP objects for roles and protections (to verify) | roles, BPDU protection, loop protection | SSH fallback is the reliable source on Junos |
| Arista EOS: BRIDGE-MIB, RSTP-MIB, IEEE8021-MSTP-MIB (to verify which per release) | standard data incl. roles | — |
| Huawei VRP: HUAWEI-MSTP-MIB (`1.3.6.1.4.1.2011.5.25.42.4`, to verify) | roles, states, protections per instance | — |
| MikroTik RouterOS: BRIDGE-MIB (partial) | bridge and port basics | roles and edge via SSH (`/interface bridge port monitor`) |
| Per-VLAN instances | BRIDGE-MIB **per VLAN**: SNMPv2c community indexing `community@<vlan>` (Cisco) or an SNMPv3 context `vlan-<vlan>`; Comware PVST through the hh3c MIB (**verify**) | PVST flavours; read only for the VLANs chosen (§ 5.2) |
| Traps | BRIDGE-MIB `newRoot` `1.3.6.1.2.1.17.0.1`, `topologyChange` `1.3.6.1.2.1.17.0.2`; vendor equivalents | with feature `traps` ON, a received trap triggers a refresh of that device within 30 s (debounced) and gives the exact time of the change |

**Port roles when the MIB has none** (plain STP with BRIDGE-MIB only):
- root port = `dot1dStpRootPort`;
- designated = `DesignatedBridge` equals the bridge's own ID;
- otherwise a blocking port is shown as **alternate (derived)**.

Derived roles are marked as such in the UI.

**Bridge ID** is shown as priority + MAC (`32768.0050-56aa-0001`), as on the switches. The **system-ID extension**
(instance or VLAN in the low 12 bits of the priority) is decoded, so "priority 4096 + instance 1" reads as 4097
explained.

### 4.2 SSH fallback (read-only, through the driver allow-list)

The commands below are `display` / `show` commands and pass the existing validator (`drivers.py`). They are added as
**STP operations** of the probe drivers introduced by path trace (path-trace.md § 4.3). Their only placeholder is
`{instance}` (integer 0–4094) or `{vlan}` (1–4094). Parsers are pure, RE2-safe and tested on captured output.

| Platform | Commands (verify per firmware release) |
|---|---|
| HPE Comware 7 | `display stp` (global: mode, bridge ID, root, protections), `display stp brief` (per instance and port: role, state, protection), `display stp root` (root per instance), `display stp region-configuration` (name, revision, VLAN → instance), `display stp abnormal-port` (root/loop/BPDU guard blocks), `display stp down-port` (ports shut by BPDU protection), `display stp tc` (TC/TCN counters per port), `display stp history` (recent role/state changes per port) |
| Aruba AOS-CX | `show spanning-tree`, `show spanning-tree detail`, `show spanning-tree mst`, `show spanning-tree mst-config`, `show spanning-tree inconsistent-ports`, `show spanning-tree summary port` (exact set by release) |
| ArubaOS-Switch | `show spanning-tree`, `show spanning-tree detail`, `show spanning-tree instance <n>`, `show spanning-tree mst-config`, `show spanning-tree root-history` |
| Juniper Junos | `show spanning-tree bridge`, `show spanning-tree interface`, `show spanning-tree statistics interface` (TC per port), `show spanning-tree mstp configuration` |
| Arista EOS | `show spanning-tree`, `show spanning-tree root`, `show spanning-tree detail`, `show spanning-tree mst configuration` |
| Huawei VRP | `display stp brief`, `display stp`, `display stp region-configuration`, `display stp abnormal-port`, `display stp tc-bpdu statistics` |
| MikroTik RouterOS | `/interface bridge monitor [find] once`, `/interface bridge port monitor [find] once`, `/interface bridge msti print` |
| Fortinet FortiSwitch | `get switch stp instance`, `diagnose stp instance list` (read-only listing; to verify) |
| Cisco IOS / IOS-XE, NX-OS | `show spanning-tree`, `show spanning-tree summary`, `show spanning-tree root`, `show spanning-tree inconsistentports`, `show spanning-tree mst configuration` |

Per device `stp_source` = `auto` (SNMP; SSH for what SNMP lacks, e.g. roles or protections, when SSH credentials
exist) | `snmp` | `ssh` | `off`. SSH reads share the one-session-per-device lock with config backup
(path-trace.md § 4.6). They run at most every `stp_ssh_interval_min` (default 30) because a CLI login is heavier than
a walk.

### 4.3 Intervals

| Read | Default | Setting |
|---|---|---|
| Bridge + port tables (SNMP) | every **5 min** | `stp_interval_min` (1–60) |
| Region config, VLAN → instance map | with the port inventory (10 min) and when the digest changes | — |
| SSH supplements | 30 min | `stp_ssh_interval_min` (0 = never, 10–1440) |
| Trap-triggered refresh | ≤ 30 s after `newRoot` / `topologyChange` (debounced per device) | needs `traps` |

5 minutes is a compromise. A root change or a TC burst is caught within one interval (or seconds with traps), and
the tables are small: for a 52-port switch running RSTP, about 15 columns of ≤ 52 rows ≈ 40 PDUs.

**Coverage by slice** (by market prevalence and simulator testability):
- **First slice:** the standard MIBs for every vendor; vendor MIB and SSH drivers for Cisco IOS / IOS-XE / NX-OS,
  HPE Comware, Aruba CX, Juniper Junos and Arista EOS.
- **Follow-up slice:** ArubaOS-Switch, Huawei VRP, MikroTik, FortiSwitch.
- **Later, as data files:** Extreme, Dell OS10, Ruckus ICX.

SSH simulator personalities already exist for Cisco IOS, Comware, Aruba CX, ArubaOS-Switch and MikroTik. Junos and
EOS are covered with vJunos-switch and cEOS-lab captures.

### 4.4 Topology-change counting

- Per device and tree, the TC counter (`TopChanges` or MSTP per instance) is sampled at each read.
- The delta and `TimeSinceTopologyChange` give "N changes since the last read, last one at T".
- A counter that goes down (reboot) restarts the delta. Samples are stored (§ 5.1), so the history chart and the
  burst alert (§ 7) need no extra reads.
- Where `display stp tc` is available, the per-port TC counters show **which port** the changes come from. That is
  the usual question ("which flapping access port causes the TC storm").

### 4.5 Protections

| Protection | SNMP | SSH |
|---|---|---|
| Edge / PortFast | RSTP-MIB admin/oper edge; MSTP port tables | yes |
| BPDU guard (Comware "BPDU protection") | hh3c MIB; Cisco extensions | `display stp` / `display stp down-port`; CX `show spanning-tree detail` |
| Root guard | hh3c MIB; Cisco extensions | yes |
| Loop guard | hh3c MIB; Cisco extensions | yes |
| Ports err-disabled / blocked by a protection | hh3c "down by BPDU protection", Cisco inconsistency tables; otherwise the port is `admin up / oper down` and the SSH list names the reason | `display stp abnormal-port`, `display stp down-port`, `show spanning-tree inconsistent-ports` |

What is not readable on a platform is shown as "not available on this device", never as "off".

### 4.6 Sharing with path trace

- One collector and the same tables. Path trace reads `stp_ports.state` for the VLAN's instance (via the VLAN →
  instance map; per-VLAN flavours directly).
- This replaces the `switch_ports.stp_state` column proposed in path-trace.md § 2.3.
- With only `path_trace` ON, the collector reads the bridge and port tables (roles, states, root) at the path-trace
  10-minute pace. It keeps no change history or TC samples, raises no alerts, and does not show the STP screen.

## 5. Storage and scale

### 5.1 Tables

Current state lives in plain tables; history in hypertables when TimescaleDB is present, with a plain-PostgreSQL
fallback and the retention job (existing `db/timescale.py` pattern).

| Table | Content | Key |
|---|---|---|
| `stp_bridges` | per device and tree: `tree_key` (`cist`, `msti:<n>`, `vlan:<n>`, `cst`), `protocol`, `bridge_id` (priority, MAC), `root_id`, `regional_root_id` (MSTP), `root_cost`, `root_if_index`, `max_age`, `hello`, `fwd_delay`, `tc_count`, `last_tc_at`, `source` (snmp/ssh), `collected_at` | (`device_id`, `tree_key`) |
| `stp_ports` | per device, tree and port: `if_index`, `role`, `role_derived` bool, `state`, `path_cost`, `designated_bridge`, `designated_port`, `edge_admin`, `edge_oper`, `p2p_oper`, `bpdu_guard`, `root_guard`, `loop_guard` (true / false / NULL = not readable), `blocked_by` (`root_guard`, `loop_guard`, `bpdu_guard`, `dispute`, `pvid_inconsistent`, `type_inconsistent`, NULL), `fwd_transitions`, `tc_count`, `collected_at` | (`device_id`, `tree_key`, `if_index`) |
| `stp_device_status` | detected flavour + evidence, configured flavour, region name / revision / digest, `last_ok_at`, `error`, `trees_truncated` | `device_id` |
| `stp_vlan_map` | MSTP: `instance` → `vlans int[]` per device | (`device_id`, `instance`) |
| `stp_expected_roots` | expected root rules (§ 6.2) | id |
| `stp_changes` (history) | `time`, `device_id`, `tree_key`, `kind` (`root_changed`, `regional_root_changed`, `role_changed`, `state_changed`, `protection_triggered`, `protection_cleared`, `protocol_changed`, `region_changed`), `if_index`, `old`, `new` | hypertable; retention `stp_change_retention_days` (90) |
| `stp_tc_samples` (history) | `time`, `device_id`, `tree_key`, `tc_count`, `delta` | hypertable; retention `stp_tc_retention_days` (30) |

Each change is also a **device timeline** line, and a root change in a tree is one `events` row of kind
`stp_root_changed` (plus the alert of § 7).

### 5.2 Scale

| Case | Rows (current) | Notes |
|---|---|---|
| 100 switches, RSTP, 52 ports | ≈ 5 200 port rows | ≈ 2 MB |
| 100 switches, MSTP with 4 instances | ≈ 21 000 | ≈ 8 MB |
| 2 000 switches, MSTP with 4 instances, 48 ports | ≈ 400 000 (≈ 150 MB) | large installation: `stp_interval_min` 10–15 recommended (5 000 switches × 40 PDUs every 5 min ≈ 670 PDUs/s); reads staggered over the interval; history unchanged |
| 10 switches, RSTP | < 1 000 | small installation: defaults unchanged, negligible load |
| PVST with 200 VLANs × 52 ports × 100 switches | 1 M — **too many** | per-VLAN flavours read only the VLANs in `stp_pvst_vlans` (per group/device, default: the VLANs that are tagged on at least one trunk with an LLDP neighbour, capped by `stp_max_trees_per_device` = 64) |
| History | a few changes per day on a healthy network; a TC storm writes `tc_samples` only (one row per tree and read) | `stp_changes` per port changes are capped at 1 000 per device per hour (counter `changes_dropped`) |

## 6. Analysis

### 6.1 Trees

A **tree** in the UI is a (domain, instance) pair:
- **domain**: switches connected by STP links (topology links whose both ends are STP ports) that report the same
  CIST root. Domains are computed at each read and named after their root ("Domain of core-1"); the admin can rename
  a domain by giving its root bridge a label.
- **instance**: CST/CIST, an MSTI or a VLAN.

Per tree the screen shows:
- the root bridge: bridge ID, priority, MAC, the managed device it belongs to, or "unmanaged device" with the port it
  is seen behind;
- the expected-root status;
- the number of switches and of blocked ports;
- the last topology change and the TC rate in the last hour.

### 6.2 Expected root

Rules: `{scope: all | group_id, tree: "cist" | "msti:<n>" | "vlan:<n>" | "any", expected: device_id or bridge MAC,
backup: device_id or bridge MAC (optional), enabled}`. The most specific rule wins (group over all, explicit tree over
`any`).

For every switch in scope its reported root for that tree is compared:
- the expected root → OK;
- the backup → "running on the backup root" (warning);
- anything else → "unexpected root" (alert, § 7).

When no rule exists, the screen offers "Set current root as expected" (admin, audited).

### 6.3 Inconsistencies (pure checks over the two ends of each topology link)

| Check | Meaning shown |
|---|---|
| Neighbours disagree on the CIST root | two roots in what is physically one domain: a BPDU filter, a unidirectional link, or two domains joined by an unmanaged device |
| Both ends **designated + forwarding** on a link that is part of a loop (the domain has a cycle through it) | possible loop or unidirectional link (BPDUs lost in one direction) |
| Both ends **discarding** | dispute or misconfiguration; the link carries nothing |
| A port blocked on one side, the other side **not designated** | data from different moments, or a dispute; re-read the pair |
| **Unexpected root port**: the root port does not point to the neighbour with the lowest root cost, or points to an unmanaged neighbour / an access port | a superior BPDU from an access port, a rogue switch, or wrong path costs |
| **Root is an unmanaged bridge** | someone plugged in a switch with a better priority |
| Protocol mismatch between neighbours (RSTP ↔ STP, MSTP region name/revision/digest differ) | a boundary port; legitimate at a region edge, suspicious inside one site |
| Admin edge but oper not edge | an edge port receiving BPDUs (a switch behind a desk port) |
| Port blocked by root / loop / BPDU guard | the protection acted; shows the port and since when |

Each finding has a severity (info / warning / problem), the evidence from both ends with ages, and a plain-language
explanation (en/he). Findings whose two ends were read more than 2 × interval apart are shown as "unconfirmed".

## 7. Alerts

Alerts go through a per-device **event sensor "Spanning tree"** with conditions, like config backup's conditions, so
channels, delays, escalation, acknowledge, maintenance, dependency hold, grouping (1.8.0) and severity all apply
unchanged.

Every kind is a separate setting, global with group/device overrides (inherit / on / off, `services/inherited.py`):

| Kind | Condition | Default when `stp` is turned on | Clears |
|---|---|---|---|
| Root changed | the root of a tree differs from the previous read (or a `newRoot` trap) | **on** | automatically after `stp_root_changed_hold_min` (15) without a further change |
| Root differs from expected | § 6.2 | **on** (only where a rule exists) | when the expected root is root again |
| Topology-change burst | ≥ `stp_tc_burst_count` (10) changes within `stp_tc_burst_window_min` (10) in one tree on one device | **on** | after one quiet window |
| Port moved to blocking / discarding | a port that was forwarding for at least `stp_block_min_forwarding_min` (60) becomes discarding/blocking (ignores normal convergence) | **off** (noisy on redundant designs; the owner can turn it on) | when it forwards again, or acknowledged |
| Port disabled by BPDU guard | a port err-disabled / down by BPDU protection | **on** | when the port is up again |

Root-changed and expected-root alerts are raised **once per tree**, on the new root's device (or, for an unmanaged
root, on the switch that reports it first), not on every switch. This avoids a flood of identical alerts.

## 8. UX

### 8.1 Screen *Spanning tree* (`/stp`, menu *Monitoring*)
- **Trees list:** root (device / bridge ID), expected status chip, flavour, switches, blocked ports, last change,
  TC/hour sparkline, findings count. Filter by group; a domain selector when there are several.
- **Tree detail:** the map in STP mode (§ 8.2), the table of switches (bridge ID, priority, root cost, root port,
  TC count, last TC), findings, changes timeline, and *Set expected root* (admin).

### 8.2 Map in STP mode
- The existing map gets a **mode switch** "Topology / Spanning tree" and a tree selector (CIST / MSTI n / VLAN n).
- Forwarding links are solid. Blocked links are dashed red with a block icon **at the blocking end**.
- The root has a crown badge. Each switch shows its root cost and an arrow on its root port toward the root.
- Links that are not part of STP (routed, unmanaged) are grey.
- Findings mark the affected links and nodes.
- The path-trace highlight (path-trace.md § 5.2) can be combined with it, to show where the traced VLAN is blocked.

### 8.3 Device page
A new tab **Spanning tree** with:
- flavour (detected / configured) and region;
- per tree: bridge ID, root, root port, cost, TC count and chart;
- the port table with role, state, cost, edge and protections;
- the findings and changes of the device.

### 8.4 Ports table and port card
- The ports list gets optional columns **STP role** and **STP state** (through the existing column chooser, pref
  `ports.columns`).
- On the faceplate, a small corner mark shows a discarding port. A blocked-by-guard port is shown with an alert, like
  other alert reasons.
- The port card gets a **Spanning tree** section: role and state per tree (MSTP: per instance with its VLANs), path
  cost, designated bridge/port, edge (admin/oper), guards, and the last changes.

### 8.5 Find and assistant
- **Find:** a MAC that is a **bridge ID** of a switch says so ("bridge ID of core-1, root of CIST").
- **Assistant:** a new read-only tool `stp_status` (trees, roots, expected status, blocked ports, findings, recent
  changes; inputs `device_id?`, `tree?`), offered while `assistant` and `stp` are ON, added to the `ORDER` allow-list.

### 8.6 Phone layout
- Trees list as cards; tree detail opens on the switch list with a *Map* tab.
- The port table collapses to role/state chips per port.
- Interface names, bridge IDs and MACs are in `<bdi dir="ltr">`.

### 8.7 Account preferences
`stp.tree` (last selected tree per domain), `stp.map_mode` (`topology` | `stp`), `stp.show_findings` (bool, true),
`stp.port_columns_added` (handled by `ports.columns`; no new key).

### 8.8 Entry points
- menu *Spanning tree*;
- device page tab;
- port card section;
- map mode switch;
- an alert / event links to the tree;
- Find;
- assistant.

## 9. API and data model (sketch)

### 9.1 Endpoints (feature `stp`; `409 feature_disabled` while OFF)

| Method and path | Who | Response |
|---|---|---|
| `GET /api/stp/trees?group_id=` | viewer+ | `{"items": [StpTree]}` |
| `GET /api/stp/trees/{domain}/{tree_key}` | viewer+ | `StpTreeDetail` (bridges, links with both ends' role/state, findings, root history) |
| `GET /api/devices/{id}/stp` | viewer+ | `DeviceStp` (status, trees, ports) |
| `GET /api/stp/changes?device_id=&tree=&kind=&from=&to=&limit=` | viewer+ | paged changes |
| `GET /api/stp/tc-series?device_id=&tree=&from=&to=` | viewer+ | TC samples |
| `GET /api/stp/findings?group_id=&severity=` | viewer+ | findings |
| `GET/POST/PATCH/DELETE /api/stp/expected-roots[/{id}]` | admin (GET viewer+) | rules; audited |
| `POST /api/stp/refresh` `{"device_ids": [...] | null}` | admin | 202 |
| `GET /api/devices/{id}/ports` (existing) | — | each `Port` gains `stp: {"role", "state", "tree": "cist"} | null` (the VLAN's tree for access ports, the CIST for trunks) |

`StpTree`: `{"domain": "d1", "tree_key": "msti:1", "protocol": "mstp", "vlans": [10,20], "root": {"bridge_id":
"4096.0050-56aa-0001", "priority": 4096, "mac": "00:50:56:aa:00:01", "device_id": 3, "name": "core-1"},
"expected": {"state": "ok|backup|unexpected|none", "rule_id": 2}, "switches": 14, "blocked_ports": 6,
"last_tc_at": "…", "tc_last_hour": 2, "findings": {"problem": 0, "warning": 1}}`.

Errors: `409 feature_disabled`, `404`, `422 invalid_tree`, `422 rule_conflict` (two rules with the same scope and
tree).

### 9.2 Data model
- **Migration `STP-1`** (number assigned at merge time; before path trace's `PT-1` if STP ships first; path trace's
  migration then drops its `switch_ports.stp_state` item):
  - the tables of § 5.1;
  - `devices` / `groups`: `stp_protocol`, `stp_source`, `stp_pvst_vlans int[]` NULL;
  - alert-kind overrides `stp_alert_*` (inherit / on / off);
  - events kind `stp_root_changed`;
  - sensor type `stp_events`;
  - feature `stp`;
  - settings.
- It is additive; the down-migration drops these objects.

### 9.3 Settings

| Setting | Default |
|---|---|
| `stp_interval_min` | 5 |
| `stp_ssh_interval_min` | 30 |
| `stp_max_trees_per_device` | 64 |
| `stp_change_retention_days` / `stp_tc_retention_days` | 90 / 30 |
| `stp_alert_root_changed`, `stp_alert_root_unexpected`, `stp_alert_tc_burst`, `stp_alert_port_blocking`, `stp_alert_bpdu_guard` | on, on, on, off, on |
| `stp_tc_burst_count` / `stp_tc_burst_window_min` | 10 / 10 |
| `stp_block_min_forwarding_min` | 60 |
| `stp_root_changed_hold_min` | 15 |

### 9.4 Permissions
- Viewers see everything read-only.
- Admins set expected roots, overrides, alert settings and refresh.
- Every change is audited.

## 10. Slices, tests, test stop, risks

| Slice | Delivers | Tests | Effort |
|---|---|---|---|
| **STP-0** contract | api.md / data-model.md sections | review | S |
| **STP-1** collector (standard MIBs) | BRIDGE-MIB, RSTP-MIB, IEEE8021-SPANNING-TREE / MSTP MIBs, flavour detection, per-VLAN instances, tables, migration, toggle; shared mode for path trace | pure parsers (bridge-ID decoding with system-ID extension, derived roles, MSTP index decoding), detection matrix, TC deltas and counter resets; **SNMP simulator**: `tests/sim/ports/comware` gets MSTP with 2 instances, a discarding port, edge ports and a BPDU-guard-down port; `arubacx` RSTP; `arubaos` RSTP; an Arista-style MSTP device with IEEE MSTP MIB; a Cisco Rapid-PVST device with `community@vlan` contexts; a second snmprec version per device where the root moved and the TC counter grew (swapped by the lab controller) | L |
| **STP-2** vendor MIBs and SSH | first slice: Cisco extensions, hh3c MSTP MIB, CX vendor MIB (if any), Junos objects; SSH operations and parsers for Cisco IOS / NX-OS, Comware, Aruba CX, Junos, EOS (follow-up **STP-2b**, M: ArubaOS-Switch, Huawei VRP, MikroTik, FortiSwitch) | parsers on captured outputs (real devices, vendor virtual images); **SSH simulator**: replies for `display stp brief`, `display stp down-port`, `show spanning-tree` … | M |
| **STP-3** analysis and alerts | domains/trees, expected roots, findings, change history, TC samples, event sensor and the five alert kinds, trap-triggered refresh | ≥ 40 unit cases on fixture topologies: square with one blocked link, rogue root behind an access port, unidirectional link, MSTP region mismatch, TC storm from one access port, guard triggered; alert engine integration; **trap sender** for `newRoot` / `topologyChange` in `tests/sim/ingest` | M–L |
| **STP-4** UI | screen, map STP mode, device tab, port columns and card, phone, he/en, Find hint | vitest; E2E on the simulator lab: tree list, map shows the blocked link, root change raises an alert, expected-root rule, viewer read-only | L |
| **STP-5** assistant tool | `stp_status` | schema, refs, redaction | S |
| **Real-network test stop T-STP** | on the first verification network (§ 13) | owner | — |

STP-1 → STP-3 → STP-4 in sequence; STP-2 in parallel with STP-3. STP needs no path-trace slice. Path trace's PT-2
uses `stp_ports` once STP-1 is merged; if path trace goes first, PT-1 includes STP-1's collector in shared mode.

### 10.1 Effort in short
- STP alone: about the same size as path trace's computed part.
- The collector and the UI are the large pieces.

### 10.2 Risks

| Risk | Mitigation |
|---|---|
| Port roles and protections only in vendor MIBs, or not at all by SNMP | SSH supplements; derived roles marked as such; "not available" instead of "off" |
| Per-VLAN flavours multiply walks | VLAN selection + cap; flavour chosen per group |
| Port-blocking alerts noisy | off by default, minimum forwarding time |
| Tree data from switches read minutes apart look inconsistent | ages on both ends, "unconfirmed" findings, refresh of the pair; traps for exact times |

### 10.3 Verification per driver
- For each driver, captured `snmpwalk` outputs of `1.3.6.1.2.1.17.2`, `1.3.111.2.802.1.1` and the vendor subtree,
  plus the CLI outputs of § 4.2, become simulator data and parser fixtures.
- Sources: real devices (the first verification network, § 13; later customers who send captures through the
  support bundle) and vendor virtual images.
- A driver is marked `verified` in its file only after the screen matched the CLI on a real device or image: root per
  tree, root ports, blocked ports, edge ports, a TC after a link change.

## 11. Product decisions and open questions (with recommendations)

| # | Question | Recommendation |
|---|---|---|
| S1 | Release STP visibility first (e.g. 1.12.0-a), or together with path trace in 1.12.0? | **first**, as soon as STP-1…STP-4 are ready: it is useful alone and de-risks path trace's STP use |
| S2 | Default flavour setting at the root group | **auto**; an explicit flavour per group/device remains a customer setting |
| S3 | How is the expected root configured? (The root itself is customer configuration, not a design input) | rules per scope (all / group) and tree, with a backup root; no rule = no expected-root alert; "Set current root as expected" one click |
| S4 | Alert defaults as in § 7 (port blocking off)? | **yes** |
| S5 | TC burst default 10 in 10 minutes (range 2–1000 / 1–120 min, per group/device)? | **yes**; small networks may lower it, large data-centre domains raise it |
| S6 | Ship the trap-triggered refresh (newRoot / topologyChange, standard and vendor traps)? | **yes**; it works when the customer's switches send traps, polling covers the rest |
| S7 | Use SSH for roles/guards when SNMP lacks them (one CLI login per switch every 30 min, range 10–1440 or off)? | **yes** by default where SSH credentials exist; per group/device off |
| S9 | Which vendor drivers are in the first slice? | **Cisco IOS / IOS-XE / NX-OS, HPE Comware, Aruba CX, Juniper Junos, Arista EOS**; then ArubaOS-Switch, Huawei VRP, MikroTik, FortiSwitch |
| S8 | History retention 90 days for changes, 30 days for TC samples? | **yes** |

## 12. Terms (en / he)

| English | Hebrew |
|---|---|
| Spanning tree | Spanning Tree (עץ פורש) |
| Root bridge | Root Bridge (גשר השורש) |
| Expected root | Root צפוי |
| Backup root | Root גיבוי |
| Root port / Designated / Alternate / Backup / Disabled | פורט Root / Designated / Alternate / Backup / מושבת |
| Forwarding / Blocking / Discarding / Learning / Listening | מעביר / חסום / חוסם (Discarding) / לומד / מאזין |
| Path cost to root | עלות עד ה-Root |
| Topology change | שינוי טופולוגיה |
| Topology-change burst | התפרצות שינויי טופולוגיה |
| Edge port | פורט קצה (Edge) |
| BPDU guard / Root guard / Loop guard | BPDU Guard / Root Guard / Loop Guard |
| Disabled by BPDU guard | הושבת על ידי BPDU Guard |
| Inconsistency | חוסר עקביות |
| Region | אזור MSTP |
| Instance | מופע (Instance) |
| Not available on this device | לא זמין בהתקן הזה |
| Set current root as expected | קבע את ה-Root הנוכחי כצפוי |

Role and state names stay in English inside the Hebrew UI (as on the switches), with a Hebrew tooltip.

## 13. First real-network verification environment

The owner's office network is the first real network STP visibility is tested on. Its equipment does not shape the
design.
- Its equipment: HPE Comware (core and access, IRF) and Aruba CX; probably RSTP.
- **Verified there (T-STP):**
  - BRIDGE-MIB, RSTP-MIB and the IEEE MSTP MIBs on Comware and Aruba CX;
  - the hh3c and CX vendor objects;
  - the Comware and CX SSH parsers;
  - RSTP detection and display;
  - optionally, in a maintenance window, a TC after unplugging a redundant link.
- **Verified only by simulators, documentation and vendor virtual images:**
  - Cisco IOS / NX-OS, Junos, Arista, Huawei, MikroTik, FortiSwitch;
  - MSTP with several instances and PVST / Rapid-PVST / VBST, unless present in the office;
  - Cisco STP traps.

  These stay `unverified` until checked on real equipment.
