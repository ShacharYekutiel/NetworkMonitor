# Failover-cluster WS-Man simulator (`tests/sim/winrm/cluster/`)

[infra-S4] S4-Q0, architecture § IT.9.8. A multi-node Windows Server Failover Cluster stand-in for the
`windows_failover_cluster` template, the cluster collection through member nodes (IT.9.1), the node preview
(IT.9.4) and the cluster access check (IT.9.5). Each node is the S3 simulator (`../server.py`: auth, operations,
faults, request log, control API, see `../README.md`) with `root/MSCluster` added from **one shared model**.

**The data is synthetic.** It was written from Microsoft's documentation as the team remembers it. Nothing was
recorded from a real cluster and every class, property, value and per-version difference is **unverified**
(IT.9.2, IT.9.9). Names are invented (`QA-CL-01`, `QA-CL-N1`), there are no IP addresses, GUIDs are uuid5 of
names, SIDs use the made-up domain identifier `S-1-5-21-1111111111-2222222222-3333333333`.
`backend/tests/test_infra_winrm_cluster_sim.py` asserts this.

## Files

| File | What |
|---|---|
| `model.py` | the shared model: `build(version, n)`, the security descriptor bytes, the state file (lock + atomic write) and the scripted changes (`SCENARIOS`) |
| `node.py` | one node process: the S3 simulator + `root/MSCluster` from the state file, node down / evicted, the cluster profiles |
| `cluster_sim.py` | the launcher: certificates, ports, the state file, N node processes, the violation listener, the control API |
| `build_cluster_fixtures.py` | writes `fixtures/<version>/cluster.json` (a 3-node cluster, for review; `--check`) |
| `fixtures/2012r2`, `2016`, `2019`, `2022`, `2025` | the initial state per version |
| `backend/tests/conftest_winrm.py` | pytest fixtures `winrm_cluster_sim_factory` and `winrm_cluster_sim` (3 nodes, 2022) |

## Run

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | backend/.venv/bin/python tests/sim/winrm/cluster/cluster_sim.py --password-stdin \
        [--nodes 3] [--version 2022] [--node-versions 2019,2022,2022] [--base-address 127.0.0.140] [--name-prefix QA-CL] [--full-ace] [--state-dir DIR] \
        [--capture FILE]

No password is stored anywhere: the caller generates one per run and pipes it in (as `../README.md`).

- **State directory.** `--state-dir` (and node.py's `--state`) must lie inside the system temporary directory,
  with plain directory names, and the state file is always `cluster.json` (`model.state_path`); anything else is
  refused. Node names (also from a capture file) must match `^[A-Za-z0-9][A-Za-z0-9-]{0,62}$`.
- **Names.** `--name-prefix P` (default `QA-CL`) names the cluster `P-01` and its nodes `P-N1` …: the E2E specs share
  one database, so each starts its cluster under its own prefix (`tests/e2e/lib/winrmSim.ts` `startWinrmCluster`).
- **Addresses.** The cluster's own address is `--base-address` (`127.0.0.140`); node *i* (`QA-CL-N<i+1>`) listens
  on base + 1 + *i* (`127.0.0.141`, …).
- **One credential for every node.** One HTTPS port and one HTTP port, free on every address. One test CA and one
  server certificate cover every node address, the cluster address, the node and cluster FQDNs
  (`qa-cl-n1.example.test`, …), `localhost` and `winrm.example.test`. So one `winrm` credential (port, CA, pin)
  serves the whole cluster.
- **Violations.** The cluster's own address has a listener on both ports. Any connection there is a **violation**:
  the product never connects to the cluster name (IT.9.1). `GET violations` lists them.
- **Start time.** Three nodes are ready in about 1 s here (the test asserts < 3 s).
- **READY line.** `READY {"cluster", "fqdn", "address", "version", "https_port", "http_port", "server_name",
  "ca_file", "cert_sha256", "client_certs", "profiles", "domain", "nodes": [{"name", "fqdn", "host", "https_url",
  "http_url", "os_version", "control_url", "pid", "state_dir"}], "control_url", "state_file", "state_dir", "pid",
  "start_s"}`.

## The shared model (`state_file`)

`{"format": "netmon-winrm-cluster/1", "synthetic": true, "version", "cluster", "dns_suffix", "classes": {class:
{"properties", "instances"}}, "sd": {"property", "readable_by", "aces": [{type, mask, sid, who}]}, "nodes":
{name: {"down", "clussvc", "events", "evicted"?}}, "seq"}`. Every node re-reads the file on every
`root/MSCluster` / `root/cimv2` request. Changes go through `model.update` / `model.run`: an exclusive lock on
`<state>.lock` and an atomic replace.

Initial 3-node cluster (all versions):
- **Nodes:** `QA-CL-N1`…`N3`, all up.
- **Roles** (`MSCluster_ResourceGroup`): `Cluster Group` and `Available Storage` (core, on N1); `QA-SQL01` (N1);
  `QA-FS01` (N2); `QA-VM01` (GroupType 111, N3).
- **Resources:** core `Cluster Name`, `Cluster IP Address` and `File Share Witness` (`CoreResource` true); two
  disks; one resource per role. `MSCluster_Resource` has the **real** class's properties (the owner's list from a
  3-node cluster, 2026-12-07, `model.RESOURCE_PROPERTIES`); a property outside a class's list fails the whole query
  with WMI's "invalid query" (`0x80041017`), as Windows does (`IsCoreResource` did, owner finding 2).
- **Networks:** `Cluster Network 1` and `Cluster Network 2` are up. `Cluster Network 3` has Role 0 and is down, so
  it is excluded from the rollup.
- **Interfaces:** two per node.
- **Disks** (`MSCluster_DiskPartition`): CSV1, CSV2 (91 % used) and `Q:`.
- **CSVs:** two.
- **System logs:** N1 has one information record (1201); N2 has a warning (1126) and an error (1069). These are
  FailoverClustering records, `ComputerName` = the node.

Per-version differences. These are **synthetic choices for the tests, not facts about Windows**:

| Version | Descriptor property | `ClusterFunctionalLevel` | Other |
|---|---|---|---|
| 2012 R2 | `SecurityDescriptor` (the product's second guess) | absent (level 8 implied) | `MSCluster_ClusterSharedVolume` without `Caption` |
| 2016 / 2019 / 2022 / 2025 | `Security_Descriptor` (the first guess) | 9 / 10 / 11 / 12 | — |

The template's `cluster` query has a `>=6.3` variant without `ClusterFunctionalLevel` (becb950). The tests pick
each query's variant with the product's `choose_variant` and assert that a version's queries fail only where the
chosen variant asks for a property the fixture lacks.

## Profiles

The S3 profiles keep their meaning on every node (`../README.md`). The cluster adds three accounts. Each one
accepts the run's password over Basic and NTLM, and has a client certificate `qa-cert-<profile>`:

| Profile | Account | Cluster |
|---|---|---|
| `cluster_read` | `qa-cl-read` | a read ACE (`0x1`) in the descriptor (`Grant-ClusterAccess -ReadOnly`, the expected setup); `MSCluster_Cluster` denied (below) |
| `cluster_none` | `qa-cl-none` | no cluster access: WMI `0x80041003` on `root/MSCluster` only (`root/cimv2` reads work) |
| `cluster_full` | `qa-cl-full` | a full ACE (`0x3`) for the account itself, **only with `--full-ace`** (fixture `full_ace=True`) or a `grant` → excess `cluster full access` |

**`MSCluster_Cluster` needs full cluster access** (the state's `class_access`, default
`{"MSCluster_Cluster": "full"}`), as on the owner's real cluster (2026-12-07): an account without its own full ACE
(and not `domain_admin`, an administrator) gets the WMI *provider's* access denied for any select of that class —
WS-Man's "The WMI provider returned an 'access denied' error" with the provider's `0x80070005` (the WS-Man code
`0x80338105` is from memory, unverified). Every other `root/MSCluster` class answers it. `set_class_access` opens a
class to every account (synthetic, for the descriptor tests). A served capture has no such restriction.

The default descriptor has these ACEs:
- full for `BUILTIN\Administrators`, `SYSTEM` and `NT SERVICE\ClusSvc` (a service SID with a made-up hash; real
  clusters probably grant it, unverified). The product reads none of these as a group, so the default run has no
  note;
- read for `qa-nonadmin`, `qa-local-admin` and `qa-cl-read`.

`--full-ace` adds qa-cl-full's full ACE. The product cannot tell that user SID from a group SID (no token), so
every other account then gets the note `cluster_access_via_group_unknown`.

`Win32_UserAccount` on every node lists the accounts with their SIDs (`<domain SID>-<RID>`), so the product reads
the account SID with its exact `Domain` + `Name` filter.

## Scripted changes (test side only)

Send them as `POST scenario {"op", ...}` on the launcher's control API, or `WinrmCluster.scenario(op, **kw)` in
pytest. The product never changes the monitored system; these are the simulator's own changes.

| op | Arguments | Effect |
|---|---|---|
| `failover` | `group`, `to`? | the role and its resources move (default: the next up node); 1641 (information) on the new owner |
| `node_down` | `node`, `move_roles`? | the instance **refuses connections** (and drops the open ones); `State` 1, interfaces failed, roles moved; 1135 (error) on every up node |
| `node_up` | `node` | listening again; `State` 0 |
| `pause` / `resume` | `node`, `drain`? | `State` 2, `NodeDrainStatus` 2 and roles moved off (drain); the node still answers |
| `fail_resource` / `restore_resource` | `resource`, `group_state`? | resource `State` 4, its role failed (2); 1069 (error) on the owner node |
| `lose_witness` | — | the witness resource failed, `WitnessDynamicWeight` 0; 1564 (error) on its owner |
| `evict` | `node` | gone from `MSCluster_Node` / interfaces; its instance answers `root/MSCluster` with `0x8004100E` (not a cluster node) |
| `add_node` | `name` | a node in the model only (no instance answers for it) |
| `clussvc` | `node`, `svc_state` | that node's `ClusSvc` state (`Win32_Service`) |
| `add_event` | `node`, `etype`, `code`, `message`, `t`? | a FailoverClustering record in that node's System log |
| `set_aces` / `grant` | `aces` / `sid`, `mask`, `kind`?, `who`? | the cluster's security descriptor |
| `set_sd` | `prop`?, `readable_by`? | rename / remove (`null`) the descriptor property; `readable_by: "full"` → accounts without a full ACE get `0x80041003` when they select it (IT.9.9-4); `"none"` → nobody may |
| `set_instances` | `cls`, `match`, `values` | any other change of a `root/MSCluster` class |
| `clussvc_hidden` | `hidden`? | ClusSvc's own service descriptor gives the account no read ACE: `Win32_Service` leaves ClusSvc out for every account but `domain_admin`, on every node (0 rows, no fault; owner finding 3) |
| `set_class_access` | `cls`, `readable_by` (`all` \| `full`) | who may enumerate that class (`full`: full cluster access only) |

## Control APIs

- **Launcher** (plain HTTP on 127.0.0.1, `control_url`): `GET health`, `GET state`, `POST scenario`,
  `GET violations`, `DELETE violations`.
- **Each node** (`nodes[].control_url`, HTTPS on 127.0.0.1 with the cluster's CA): the S3 calls (`log`, `faults`,
  `instances`, `eventlog`, `registry`). This listener is separate from the node's WS-Man listeners, so it still
  answers while the node is down. The S3 `eventlog` call adds records to that node's own log only.

## Serving a capture (S4-Q4)

`--capture FILE` serves a `netmon infra-capture` file of a cluster binding (source `winrm_cluster`,
`backend/netmon/infra/harness/capture.py`). It starts one node per captured node, under its placeholder name
(`HOST-n`).
- **Shared model.** `root/MSCluster` comes from the collection node's answers.
- **Each node's `root/cimv2`.** Each node serves its own captured answers.
- **Security descriptor.** It is rebuilt from the captured ACEs (the bytes were dropped). An unreadable descriptor
  stays unreadable (`readable_by: none`).

The profiles, scripted changes and control APIs work as with the fixtures.

## Not covered

- **Kerberos.** NTLM, Basic and client certificates cover the cluster tests; the KDC simulator's SPN is
  `winrm.example.test`.
- **The cluster's operational channel.** It is not read (IT.9.2).
- **Real per-version differences.** They come from the stop (S4-Q3) and capture files (S4-Q4).
