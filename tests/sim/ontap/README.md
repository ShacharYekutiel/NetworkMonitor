# ONTAP REST mock (`tests/sim/ontap/`)

[infra-S2] S2-Q0, architecture § IT.7.10. A NetApp ONTAP REST API stand-in for the `rest_get` kind, the
`storage_api` credential, the privilege check and the `netapp_ontap` template. Standard library only (plus the
`openssl` CLI for the per-run test CA).

**The fixtures are synthetic.** They were written from NetApp's ONTAP REST reference as the team remembers it.
Nothing was recorded from a real system, and every path and field is unverified per release (IT.7.4). After the
owner's stop (S2-Q3), responses recorded on the owner's 9.12.1 and sanitised by the S2-Q4 capture tool replace the
9.12.1 set. All names are invented (`qa-cluster-01`, `svm1`, `vol_svm1_001`). Addresses come from the RFC 5737
documentation ranges, serial numbers are `QA…` placeholders and UUIDs are uuid5 values of the object names.
`backend/tests/test_infra_ontap_mock.py` asserts this.

## Files

| File | What |
|---|---|
| `server.py` | the mock (HTTPS, Basic, GET only, `fields`, filters, paging, faults, request log, control API) |
| `build_fixtures.py` | writes `fixtures/<release>/` (deterministic; `--check` compares with the committed files) |
| `fixtures/9.8`, `9.12.1`, `9.19.1` | one JSON file per endpoint plus `_fields.json` (the field paths the release knows) |
| `gen_scale.py` | the scale profile: the small cluster with 5 000 volumes and 2 000 LUNs (`server.py --scale`; not committed) |
| `profiles.py` | the account name per profile (no password: see "Run") |
| `backend/tests/conftest_ontap.py` | pytest fixtures `ontap_mock_factory(release=…, scale=…)` and `ontap_mock` (9.12.1) |

## Run

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | python3 tests/sim/ontap/server.py --password-stdin --release 9.12.1 [--scale] \
        [--host 127.0.0.1] [--port 0] [--state-dir DIR]

**No password is stored in the repository.** The caller generates one per run and pipes it in on stdin
(`--password-stdin`, one line, at least 12 characters); every profile account accepts it. The pytest fixture does
this with `secrets.token_urlsafe` and hands it to the tests as `OntapMock.password`. The READY line, the request
log and the state directory never hold it.

It prints `READY {"url", "host", "port", "server_name", "ca_file", "cert_sha256", "release", "scale", "profiles",
"login": "per_run", "control_url", "state_dir", "pid"}` and stops on SIGTERM / SIGINT. Start time is under 2 s
(the scale profile takes longer: it generates 7 000 records). The certificate covers `127.0.0.1`, `localhost`,
`ontap.netmon.test` and the listen host. Use the CA file, or pin `cert_sha256` with verify off.

## The small cluster (per release)

`qa-cluster-01` with 2 nodes (HA pair), 4 aggregates (two above 90 % used), 40 volumes (3 SVM roots, one offline,
one restricted, two above 95 %, 5 DP destinations, 3 protected), 10 LUNs (7 mapped, one offline), 24 disks (1
broken, 2 spare, 1 unassigned, 1 reconstructing), 3 SVMs (`svm_dr` is a stopped `dp_destination`), 8 Ethernet ports
(one enabled port in a broadcast domain is down), 17 LIFs: 8 SVM LIFs (one down, one not home) and 9 cluster-scoped ones without `svm` (per node two cluster LIFs,
node management and intercluster, plus `cluster_mgmt`; one down, one not home), 3 SnapMirror relationships (one
unhealthy with a 3-day lag) and 12 EMS events (9 of severity emergency / alert / error).

| Release | Differences (synthetic choices for the tests, **not** facts about ONTAP) |
|---|---|
| 9.8 | no `metric.*` (cluster, nodes, aggregates, volumes) and no `ha.takeover_check`: asking for them → `400` |
| 9.12.1 | everything above except `ha.takeover_check` (→ `400`, as the owner's 9.12.1P5 answered on 2026-12-07); the account's role at the top level (`role.name`) |
| 9.19.1 | as 9.12.1 with `ha.takeover_check`, but the account's role per application (`applications[].role.name`); `role.name` is a known field with no value |

### Serving a capture (S2-Q4)

`netmon infra-capture --binding <id> --out FILE` (admin CLI on the server; `backend/netmon/infra/harness/capture.py`)
runs a binding's `rest_get` queries once through the normal collector path. It writes the answers as one JSON file
(`"format": "netmon-capture/1"`, a `_comment` with the release and the date, `endpoints: {path: document}`). Names,
host names (any `a.b.c` token, host / domain / address keys), addresses (IPv4, IPv6, MAC), serial numbers, UUIDs and
e-mail addresses are replaced by stable placeholders (`vol-3`, `host-1.example.invalid`, `192.0.2.7`, `SERIAL-0001`,
`00000000-0000-4000-8000-000000000001`). **Free text is safe by default:** a string is kept only under a known-safe
key (enumerations, times, the version text, codes, object names and paths); EMS messages, comments, descriptions and
every other string become `[text: <length class>]`. `--keep-free-text` keeps them (names and addresses still
replaced), prints a warning and marks the file `"free_text": "kept"`. The file holds no
header, credential, host or query string. A binding whose template's feature is OFF is refused.
`server.py --capture FILE` serves the captured endpoints over the release's fixtures; the accounts and roles stay
the fixture's. The owner's 9.12.1 capture replaces the synthetic 9.12.1 set this way (S2-Q3 step 12).

## ONTAP side (`/api/...`)

- **HTTP Basic** on every request. The accounts are the profiles below and the password is the run's password
  (see "Run"). A wrong or missing login gets `401` with `WWW-Authenticate: Basic`.
- **GET only.** Any other method gets `405` and is logged.
- **`fields=a,b.c`** reduces each record to those paths plus the key (`*` / `**` return everything). Without
  `fields`, a collection returns only the key and `name`, as ONTAP does. An unknown field gets
  `400 {"error": {"message": "The value \"x\" is invalid for field \"fields\"", "code": "262197", "target": "fields"}}`.
  An unknown query parameter gets `400` with code `262179`. These error codes are synthetic.
- **Filters:** any known field path as a parameter. `a|b` means OR. A value can start with `!`, `>`, `>=`, `<` or
  `<=`, and `*` is a wildcard. Comparisons are numeric, then ISO time, then text. Examples:
  `message.severity=emergency|alert|error`, `time=>2026-12-01T10:00:00Z`. A date-time
  with fractional seconds (`time=>2026-12-07T10:13:44.405435Z`) is refused with an ONTAP-style 400, as
  9.12.1P5 does (seconds precision only).
- **Paging:**
  - `max_records=N` returns N records in key order (or `order_by=<field> [asc|desc]`);
  - `_links.next.href` is a relative link on the same path, carrying the same parameters plus `start.<key>=<last key>`;
  - the keys are `uuid`, except `name` for disks, accounts and roles and `index` for EMS events;
  - `return_records=false` returns only `num_records`;
  - `return_timeout` (0–120) is accepted.
- `list_destinations_only=true|false` is accepted on `/api/snapmirror/relationships`; the name itself is unverified.
- A single record is read as `/<collection>/<key>`; a role as `/api/security/roles/<owner uuid>/<name>`.

### Account profiles

| Profile | Account | Role | Answers |
|---|---|---|---|
| `ro` | `qa-ro` | predefined `readonly` (cluster) | everything |
| `custom_ro` | `qa-custom-ro` | custom `qa_readonly_custom`: read-only paths, `/api/security` `none` | everything |
| `admin` | `qa-admin` | predefined `admin` (excess) | everything |
| `custom_rw` | `qa-custom-rw` | custom `qa_volumes_rw`: `/api` readonly plus `/api/storage/volumes` `read_create_modify` | everything |
| `svm_ro` | `qa-svm-ro` | `vsadmin-readonly`, owner SVM `svm1` | `403` on nodes, aggregates, disks, ports, EMS and other owners' roles; volumes, LUNs, LIFs, SVMs, SnapMirror and accounts filtered to `svm1`; `/api/cluster` readable |
| `no_role_read` | `qa-no-role-read` | `readonly` | `403` on `/api/security/*` (the privilege check reads `unknown`) |

Every profile is only ever a GET client: the mock has no write path.

## Control API (`/__mock/...`, same port and CA, no login, never in the request log)

| Call | Effect |
|---|---|
| `GET health` | `{"ok": true, "release"}` |
| `GET log` / `DELETE log` | the request log: `{"seq", "ts", "method", "path", "query", "user", "status"}` per ONTAP request. It never holds a header or a password. A TLS handshake that the client abandons (pin mismatch) writes nothing |
| `PUT faults` `{"faults": [{"fault", "path"?, "times"?, …}]}` / `GET` / `DELETE` | faults, matched by path prefix (default `/`). `times` is how many responses a fault affects (default: every one). The list is replaced on each PUT |
| `POST ems` `{"events": [{"severity"?, "name"?, "log_message"?, "node"?, "time"?}]}` | appends EMS events with the next index; `time` defaults to now (UTC) |
| `POST records` | `{"path", "key", "set": {"space.used": 1}}` changes a record, `{"path", "key", "delete": true}` removes it, `{"path", "add": {…}}` adds one; `{"path": "/api/cluster", "set": …}` changes the cluster document |

### Faults

| Fault | Parameters | Response |
|---|---|---|
| `redirect` | `host` (default `other-host.test`) | `302`, `Location: https://<host><path>?<query>` |
| `unauthorized` | — | `401` |
| `unavailable` | — | `503` with `Retry-After: 5` |
| `slow` | `seconds` (default 5) | waits, then answers normally |
| `oversized` | `bytes` (default 20 000 000) | a `_padding` string of that size in the body |
| `foreign_next` | — | `_links.next.href` on `https://other-host.test` |
| `next_other_path` | — | the next link points to another collection path |
| `next_loop` | — | the next link repeats the current request |
| `empty_page` | `after_records` | the first page that starts at or after that many records is empty and has no next link (the `return_timeout` quirk) |

## Tests

`backend/tests/test_infra_ontap_mock.py` (no database) covers: start and stop under 2 s; verify with the test CA;
pin (a wrong pin leaves the log empty); Basic; GET only; fields and filters per release; paging (40 volumes at 15 per
page, and 5 000 at 1 000 per page = 5 requests); every profile's account and role documents; the SVM and
`no_role_read` scopes; every fault; record changes; fixture hygiene.
