# [infra-S4] Windows Server Failover Clustering — task breakdown

Architect, 2026-12-04. Contract: architecture.md § IT.9, data-model.md § [infra-S4], api.md § [infra-S4]. Design:
infra-monitoring.md § 2.4, § 4.7.4, § 10.1 row S4. Owner items 14–17 of `docs/dev/infra-pending-owner.md` — build behind
their provisional defaults (template values, settings, or not-yet-built options; reversible, no migration).

Roles: **B1**, **B2**, **FE2**, **QA**, **AR**. S4 needs **no new library and no new kind**: everything is S3's
WinRM stack.

**Done (every task)**, in addition to IT.4, S1, S2, S3: `infra_servers` OFF → nothing new; both DB modes; the simulator
request log shows only S3's allowed WS-Man operations, on node addresses only — **never a request to the cluster
device's own host**; no secret anywhere (the cluster has no credential; node credentials follow S3); import-rule test
covers new collector modules; contract readings in the commit body.

## Backend 1 (loader, kinds use, template, cluster access check)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S4-01 | Loader: `queries[].each_node`, `template.members` (IT.9.3), per-node cursor id `<query>@<device id>`; rows of `each_node` queries gain `node` | — (**start now**) | `templates/schema2.py`, `tests/test_template_schema2_part1.py` (extend) | every new message once; existing digests unchanged; `each_node` refused outside a `service` + `winrm` template | S |
| S4-02 | Cluster access check (IT.9.5): pure security-descriptor parser (`infra/winrm/cluster_access.py`: self-relative SD → ACEs; full-access mask), the account SID read (`Win32_UserAccount` exact filter), the excess entry / notes merged into the collection node's report in S3's `prepare_job` | S4-Q0 | `infra/winrm/cluster_access.py`, `infra/winrm/privileges.py` (one merge step; B1's S3 file), `tests/test_infra_cluster_access.py` | SD vectors (direct full ACE, read-only ACE, group ACE → note, malformed → note `cluster_access_unknown`); simulator profiles: read granted / no access / full access; nothing blocks while the SD is unreadable | M |
| S4-03 | Template `microsoft/windows_failover_cluster.yaml` (IT.9.2 / IT.9.6: queries, value maps, sets, rollups, views, `members`, `each_node` service and events queries with `events` declaration (prefix `Cluster`, subject `node`), dashboard "Failover cluster"), en + he; the commit lists classes / properties checked per fixture version | S4-01, S4-Q0 | `templates/library/microsoft/windows_failover_cluster.yaml`, `tests/test_infra_cluster_template.py` | bind preview per fixture version: every query `ok` (2012 R2: `csv_state` `not_present` allowed); `roles` auto-add per owner item 16 default; role owner change → one `infra_attr_change` event; disks `days_to_full`; dashboard copies | M |
| S4-04 | Cluster membership hint on a server: `windows_server` gets a cheap probe query (`service_state` `ClusSvc`) → fact `cluster_member: bool` on the binding; template version bump (upgrade only adds) | S4-03 | `templates/library/microsoft/windows_server.yaml`, `tests/test_infra_windows_templates.py` (extend) | the fact on a node fixture, absent on a standalone one; upgrade preview only adds | S |

## Backend 2 (database, runtime, nodes, API)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S4-M | Migration `0035_infra_cluster` + ORM (`infra_cluster_sources`, relation source `winrm`, cursor id width) | — (**start now**) | `migrations/versions/0035_infra_cluster.py`, `models/infra_cluster.py`, `models/__init__.py` (one line), `tests/test_infra_migration_cluster.py` | up / down / up both modes; downgrade removes `winrm` relations and long cursor ids; populated `0034` DB unchanged | S |
| S4-05 | **Collection through nodes** (IT.9.1) in the planner: collection node from `node_order` + usability (privilege state, back-off, `node_failures` with `infra_cluster_node_retry_s`), immediate move to the next node on connect / tls / auth / timeout, `each_node` queries into every member node's job, per-node cursors, cluster collection state mirrored "via node", all-nodes-failed message listing each node's reason; setting key | S4-M, S4-01 | `infra/collector/runtime.py`, `infra/collector/writer.py` (attribution hook), `services/settings.py` (append), `tests/test_infra_cluster_collection.py` | simulator (3 nodes): node1 down → node2 serves in the same job; node1 back after the retry time → order restored; blocked node never serves (sim log: no cluster query to it); `each_node` events from all three with their own cursors; **no request ever to the cluster device's host**; all down → one failure naming each node | L |
| S4-06 | Nodes ↔ devices: preview (S1 matching rules reused from `infra/inventory/hosts.py` — extract the pure matcher to a shared module if needed, S1 tests unchanged), confirm (create / link / skip, optional `windows_server` binding with dry run, ≤ 100 per transaction), `pending_nodes` applied after the first collection, `member_of` relations (source `winrm`), new-node event, evicted node marking, unlink, unbind `devices` choice | S4-05 | `infra/servers/cluster.py`, `infra/inventory/hosts.py` (pure matcher extraction only), `tests/test_infra_cluster_nodes.py` | nothing created before confirm; ambiguous never linked; new node → one `infra_sync` event, nothing created; evicted node → kept, marked; unlink deletes only the relation; unbind keep / pause / delete only for created devices | M |
| S4-07 | API (+ reading S4-F1: `WinrmHost.cluster_member` from the relation or the S4-04 fact in the existing page statement of `GET /api/infra/servers` (S3-08's code, B2's), filter `cluster_member`, sort `cluster_member`; tests: relation case, fact-only case, neither, statement count per page unchanged) (`api/infra_clusters.py`, `schemas/infra_clusters.py`): list / one / nodes preview / confirm / unlink / node order; bind preview `cluster` block (seed node, `seed_not_cluster_node`, counts) + apply body; `CollectionState.via_device_*`; audit; `config.changed` per binding | S4-06, S4-03 | `api/infra_clusters.py`, `schemas/infra_clusters.py`, `infra/servers/cluster_bind.py`, `infra/bindings/preview.py` (one hook), `api/bindings.py` (body key + unbind choice), router (one line), `tests/test_infra_clusters_api.py` | dry run ≤ 60 s, nothing stored; seed not a member → 422; node order must be a permutation; viewer sees no admin-only data; feature OFF → 409 everywhere | M |
| S4-08 | *Only if owner item 17 = "pause = maintenance":* follow window for a paused node (S1 `follow.py` with `infra_follow = 'cluster_node'`, shared `maintenance_windows` CHECK — **network lead first**), as a follow-up on `0035` | owner answer | `infra/inventory/follow.py`, migration follow-up | as S1-12's follow-window cases | S |

## Frontend (FE2)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S4-F1 | Bind dialog `cluster` block: seed node picker (`GET /api/infra/servers?sort=cluster_member` — members first; a node already in another cluster device shows that cluster's name; "in a cluster, not set up yet" when the name is null), node preview table (match, link / create / skip, ambiguous not linkable), group + optional `windows_server` template, counts / caps | — (**start now**, contract-mocked) | `components/infra/bindings/ClusterBindBlock.tsx` (+ test), `api/infraClusters.ts`, `infra.{en,he}.json` (`infra.s4.*`) | Vitest: body shape, `seed_not_cluster_node` text, ambiguous rows; he / en, phone | M |
| S4-F2 | Cluster device card: cluster facts, nodes with state / collecting / privilege state / OS version, **node order editor** (drag + buttons, keyboard), node failures with times, new / evicted nodes with add / unlink, quorum and witness | S4-F1 | `components/infra/cluster/ClusterCard.tsx`, `NodeOrder.tsx` (+ tests), `components/infra/server/*` (one mount) | Vitest: order permutation sent, unlink confirm, via-node collection text; he / en, phone | M |
| S4-F3 | Node device strip "Member of cluster X (via node collecting: yes / no)" and, on a `windows_server` device with `cluster_member` and no cluster binding, a banner "This server is in a failover cluster — set up cluster monitoring" opening the bind dialog with this server as seed | S4-F2, S4-04 | `components/infra/server/*` (strip / banner) | Vitest: banner only when the fact is true and no cluster binds it; he / en | S |
| S4-F4 | Settings row `infra_cluster_node_retry_s`; event list shows `vendor.subject` (node) for `Cluster` events | S4-07 | `components/infra/settings/*` (row), events list cell (shared, one optional cell) | Vitest | S |

## QA

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S4-Q0 | WS-Man simulator additions (IT.9.8): `root/MSCluster` classes, **multi-node** (N instances sharing one cluster model through a JSON state file; scripted failover, node down, paused node, failed resource, lost witness), per-node System logs with FailoverClustering events, profiles (read granted / no cluster access / full access SD), fixtures 2016 / 2019 / 2022 / 2025 (+ 2012 R2); fixture `winrm_cluster_sim(n=3)` | — (**start now**) | `tests/sim/winrm/cluster/*`, `backend/tests/conftest_winrm.py` (extend) | three nodes start < 3 s; a scripted failover is seen by all nodes; requests to any address but the nodes' are logged as violations | M |
| S4-Q1 | Backend end-to-end, both DB modes: bind via seed → nodes linked / created → sets, rollups, forecast → role failover event → node down → collection moves → node blocked (excess) never serves → cluster events from all nodes (cursors across a restart) → node evicted / added → unbind choices | S4-07, S4-05 | `backend/tests/test_infra_cluster_e2e.py` | green; the "no request to the cluster host" assertion at every step | L |
| S4-Q2 | OFF is today + E2E (he / en, 1280 / 390): `i26-cluster-off.spec.ts`, `i27-cluster-bind.spec.ts` (seed, node preview, create / link), `i28-cluster-card.spec.ts` (nodes, order editor, failover shown, events with node); `test_infra_off.py` entries | S4-F1…F4, S4-Q1 | `tests/e2e/specs/i26…i28`, `tests/e2e/lib/winrmSim.ts` (extend), `backend/tests/test_infra_off.py` | as listed; suite lock | L |
| S4-Q3 | **Owner test round draft** `docs/dev/infra-s4-stop.md` (structure of `infra-s1-stop.md`; ground rules: no password pasted anywhere, NetworkMonitor changes nothing, any change on the cluster done by the owner by hand and undone): **Part A in Hebrew**, Part B in English. Steps: (1) the S3 account on every node (as `infra-s3-stop.md`); (2) by the owner's admin: `Grant-ClusterAccess -User <account> -ReadOnly` and the WMI read ACE on `root\MSCluster` (guide section added by AR); (3) a cluster device with the cluster name; (4) bind with a seed node, node preview, link the existing node devices; (5) nodes, roles with owner node, resources, networks, CSV / disks vs Failover Cluster Manager; (6) optional: the owner moves one non-critical role to another node → "role moved" event; (7) optional: pause / drain a node during a maintenance slot → node `warning` (owner item 17); (8) stop WinRM on the collection node (or block it) → collection continues via the next node; (9) cluster events in the Logs / event list with the node name; (10) Kerberos to the cluster name for information (IT.9.9-1); (11) capture (S4-Q4); (12) undo. Questions IT.9.9-1…5 | S4-Q1 | `docs/dev/infra-s4-stop.md` | AR review | S |
| S4-Q4 | Capture for cluster bindings: per-node answers, consistent placeholders across nodes, security-descriptor bytes dropped | S4-05 | `backend/netmon/infra/harness/capture.py` (cluster part), `tests/test_infra_capture.py` (extend) | round trip through the multi-node simulator; no original name / SID / address | S |

## Architect

| ID | Task |
|---|---|
| S4-AR | Contracts (IT.9, data-model / api § [infra-S4]); `docs/setup/windows-read-access.md` (+ `.he.md`) gains the cluster section (`Grant-ClusterAccess -ReadOnly`, `root\MSCluster` read ACE — run by the customer's admin; `Test-NetmonReadAccess.ps1` gains a read-only cluster check); reviews; renumber `0035` at the next main merge; S4-08 network-lead clearance if owner item 17 says so. |

## Order, parallel start, collisions

**Start now:** S4-01 (B1), S4-M (B2), S4-Q0 (QA), S4-F1 (FE2). **B1:** S4-01 → S4-02 → S4-03 → S4-04. **B2:** S4-M → S4-05
→ S4-06 → S4-07 (→ S4-08 if decided). **FE2:** S4-F1 → S4-F2 → S4-F3 → S4-F4. **QA:** S4-Q0 → S4-Q4 → S4-Q1 → S4-Q2 →
S4-Q3. Critical path: S4-Q0 → S4-05 → S4-06 → S4-07 → S4-Q1 → S4-Q2.

**Ownership.** B1: `templates/schema2.py`, `infra/winrm/cluster_access.py`, `infra/winrm/privileges.py`, the two
Microsoft templates. B2: `migrations/versions/0035_*`, `models/infra_cluster.py`, `infra/servers/cluster*.py`,
`infra/collector/runtime.py`, `infra/collector/writer.py`, `infra/bindings/preview.py`, `api/bindings.py`,
`api/infra_clusters.py`, `infra/inventory/hosts.py` (matcher extraction, S1 tests unchanged). Shared append-only:
`models/__init__.py`, `services/settings.py`, router, `infra.{en,he}.json`, the events list cell (FE2, one optional
cell; network-line page, flagged). QA: `tests/sim/winrm/cluster/*`, specs i26–i28.

## Runtime rules (S4-05 / S4-06 readings, lead-accepted 7a5c911)

Not owner decisions; reversible implementation defaults.

1. The node retry clock (`infra_cluster_node_retry_s`) lives in the collector's memory; `node_failures` is stored for
   display. A restart retries every node at once.
2. A node's failure inside a cluster pass does not count toward that node's own authentication back-off (only its own
   jobs do); the cluster device never counts an authentication failure.
3. A node whose (device, `winrm`) collection is `blocked`, or whose account has unaccepted excess rights while the
   protection is ON, never serves; the cluster pass runs no privilege check of its own (the node's `windows_server`
   jobs do).
4. Member nodes = the binding's `node_order`, then its `member_of` (source `winrm`) devices; an evicted node keeps its
   relation (marked by the `nodes` set's `present = false`) and stays in the order until unlinked.
5. An `each_node` query gives one merged result per pass (every node's rows with `node`); a node that failed only its
   `each_node` query makes the pass `partial`, its name in the query's message.
6. (S4-06) `infra_cluster_sources` gains `created_nodes` (node devices the cluster created: an unbind deletes / pauses
   only these) and `node_notices` (`{"<node>": "added" | "evicted"}`, each change announced once) — in the
   provisional `0035`; data-model § [infra-S4] to be updated by AR. Created nodes are bound with defaults, no
   per-device dry run (as the AD import); a created node's `host` is its name plus the cluster's DNS suffix when known
   (`MSCluster_Node` has no address, so matching is by name only).
