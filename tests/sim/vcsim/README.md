# vcsim harness — vSphere simulator for the [infra-S1] tests (task S1-Q0)

govmomi's **vcsim** (pinned in `VERSION`: govmomi **v0.56.2**, commit `10a792ca`, **Apache-2.0**) plus what vcsim
does not model: per-version `about` strings and the account's privileges. Contract: `docs/architecture.md` § IT.6.9
and § IT.6.13 (row S1-Q0). Test tool only: CI and developer machines, never in the image.

| File | What |
|---|---|
| `VERSION` | shell-sourceable pins: tag, commit, release asset + **SHA-256 (TODO DevOps)**, Go toolchain, module hashes |
| `fetch.sh` | gets the binary: `VCSIM_BIN` / cache / release tarball (checksummed) / module-proxy build |
| `run.sh` → `vcsimctl.py` | starts vcsim (+ shim) on a free port with a fresh test CA, prints `READY {json}`; `start` / `stop` |
| `privshim.py` | HTTPS reverse proxy in front of vcsim answering the privilege calls from a fixture; call log; control API |
| `privileges/*.json`, `universe.txt` | shim profiles (read-only, excess, cannot read, …) and the privilege universe |
| `models/base/` | vcsim's default vCenter model saved with `object.save` (host-independent tokens) |
| `models/versions.json` | the per-version `about` / ESXi `product` strings (7.0.3, 8.0.3, 9.1.0, 9.2.0) |
| `models/regen.sh`, `tools/savemodel/` | regenerate `models/base` (only when the pinned govmomi changes) |
| `aboutpatch.py` | rewrites `AboutInfo` strings (models and shim) |
| `smoke.py` | pyVmomi client (`--user`, the password on stdin with `--password-stdin`; without it a dummy password, for an `--any-login` vcsim): login, `about`, one `WaitForUpdatesEx` round, optional power-off / privilege checks |
| `backend/tests/conftest_vcsim.py` | pytest fixtures `vcsim`, `vcsim_factory`, `vcsim_bin`, `vcsim_python`; marker `vcsim` |
| `backend/tests/test_infra_vcsim_harness.py` | the harness's own tests |

Python: stdlib only (any Python ≥ 3.10; the fixture uses the backend interpreter). Tools: `bash`, `openssl` (test
CA), `curl` + `sha256sum` + `tar` (release path), `go` ≥ 1.21 (build path; `GOTOOLCHAIN` fetches the pinned one).

## For DevOps (CI job `vsphere-sim`, task S1-D1)

```bash
# 1. the binary (last stdout line = absolute path; progress on stderr)
VCSIM_BIN="$(tests/sim/vcsim/fetch.sh | tail -n 1)"          # --auto: release if SHA-256 known, else build
# VCSIM_BIN="$(tests/sim/vcsim/fetch.sh --release | tail -n 1)" # strict: release tarball + committed SHA-256 only
export VCSIM_BIN
# 2. the vcsim-marked tests, both DB modes (fixtures start / stop vcsim themselves)
cd backend
TEST_DATABASE_URL=… .venv/bin/pytest -m vcsim -rs
NETMON_DISABLE_TIMESCALE=1 TEST_DATABASE_URL=… .venv/bin/pytest -m vcsim -rs
```

**`fetch.sh [--auto|--release|--build] [--savemodel] | --print-path`**

| Exit | Meaning |
|---|---|
| 0 | binary ready; its absolute path is the last stdout line |
| 1 | `VCSIM_BIN` set but not a vcsim binary / `--print-path`: nothing there |
| 2 | usage |
| 3 | **SHA-256 mismatch** of the release tarball (never papered over by a build, also in `--auto`) |
| 4 | release path unavailable: `RELEASE_SHA256` still the placeholder, or the download failed |
| 5 | module-proxy build failed (or a module hash differs from `VERSION`) |

| Variable | Default | Meaning |
|---|---|---|
| `VCSIM_BIN` | — | use this binary as is (no download, no checksum — the caller vouches for it) |
| `VCSIM_CACHE` | `${XDG_CACHE_HOME:-$HOME/.cache}/netmon-vcsim/v0.56.2` | binary at `<cache>/bin/vcsim`; build path keeps toolchain + module cache there (~480 MB; `go clean -modcache` with the same `GOMODCACHE` empties it — files are read-only) |
| `VCSIM_GO` | `go` | bootstrap Go for the build path (≥ 1.21; it downloads `go1.25.5` via `GOTOOLCHAIN`) |
| `VCSIM_GOPROXY` | `https://proxy.golang.org` | module proxy; `GOSUMDB` is forced to `sum.golang.org` |

**`RELEASE_SHA256` in `VERSION`** is the line of `vcsim_Linux_x86_64.tar.gz` from the release's `checksums.txt`
(`https://github.com/vmware/govmomi/releases/download/v0.56.2/checksums.txt`, read 2026-12-04; recorded in
`RELEASE_SHA256_SOURCE`), so `--release` and `--auto` use the verified release tarball. `--auto` falls back to the
module-proxy build only when the download fails (exit 4; a mismatch exits 3 and is never papered over); the build
(hosts: `proxy.golang.org`, `sum.golang.org`; about 40 s with a cold cache) checks both module hashes against
`VERSION` in addition to Go's checksum database. Bumping `GOVMOMI_TAG` means reading the new release's
`checksums.txt` into `RELEASE_SHA256` again. A build is **not** byte-comparable to the release
binary (different toolchain / flags); `<cache>/bin/vcsim.origin` says which one the cache holds.

## Running it: `run.sh` / `vcsimctl.py`

```
run.sh [run|start] [--version default|7.0.3|8.0.3|9.1.0|9.2.0] [--esx] [--shim PROFILE] [--about VERSION]
       [--state-dir DIR] [--host 127.0.0.1] [--port N] [--any-login | --password-stdin [--username U]]
       [--vcsim-bin PATH] [--ready-timeout S] [-- <extra vcsim flags, e.g. -vm 800 -host 20>]
run.sh stop --state-dir DIR
```

- `run` (default) stays in the foreground and stops everything on SIGTERM / SIGINT / SIGHUP; `start` detaches, waits
  for READY, prints the same line and returns (state dir from `--state-dir`, else a new temp dir named in the line);
  `stop --state-dir DIR` stops it. Without `--state-dir`, `run` removes its temp dir on exit (`VCSIM_KEEP_STATE=1`
  keeps it).
- Port: a free TCP port in **20000–32000** (below the ephemeral range, as `tests/e2e/run.sh`), retried up to 3 times.
- TLS: a fresh **test CA** per start (EC P-256, 2 days): server certificate for `127.0.0.1`, `localhost`,
  `vcsim.netmon.test` and the listen host; vcsim gets `-tlscert` / `-tlskey`. Verify with `ca_file`, or pin
  `cert_sha256` (SHA-256 of the DER leaf).
- Login: **no password is stored in the repository.** The caller generates one per run and pipes it in on stdin
  (`--password-stdin`, one line); the user is `--username` (default `netmon-test`). The pytest fixture generates
  it with `secrets.token_urlsafe` and exposes it as `vc.password` (with `vc.username`); the E2E helper
  (`tests/e2e/lib/vcsim.ts`) does the same with its own random login. `vimctl.py` and `smoke.py` take the password
  the same way (`--password-stdin`). vcsim then refuses any other pair with `InvalidLogin`; `--any-login`
  accepts any pair (vcsim's default) and needs no password. The password is **never** written to the READY line,
  `ready.json`, the `env` file or a log (vcsim's own `GOVC_URL` output goes to `/dev/null`). It does reach vcsim's
  own command line (`-password`), which is how vcsim takes it.
- Ready = `GET /sdk/vimServiceVersions.xml` answers with verification on (start to READY ≈ 0.4–0.7 s, also with
  a saved model or the shim; the contract's "< 5 s" is asserted by the harness test). Model size flags raise the wait to 600 s (`-vm 800 -host 20` ≈ 70 s: 1 600 VMs, 21 hosts — **800 VMs
  per resource pool**, the standalone host has its own pool; `-vm 800 -host 20 -standalone-host 0` = 800 VMs,
  20 hosts, ≈ 35 s).

**READY line** (`READY ` + JSON, also `<state>/ready.json`; shell exports in `<state>/env`):

| Field | |
|---|---|
| `url` | `https://host:port/sdk` — what the product connects to (the shim when there is one) |
| `host`, `port`, `server_name` | listen address; `vcsim.netmon.test` is in the certificate (name-bound TLS tests) |
| `login` | `per_run` (the `--username` and the password piped in with `--password-stdin`) or `any` |
| `ca_file`, `cert_sha256` | test CA (PEM) and the leaf's SHA-256 pin |
| `version`, `model` | `about.version` the client sees; `generated` / `saved:<v>` / `esx` |
| `vcsim_url`, `vcsim_port`, `vcsim_pid`, `vcsim_args` | vcsim itself (behind the shim when there is one) |
| `shim` | `null`, or `{profile, control_url, calls_file, about}` |
| `state_dir` | `certs/`, `model/` + `home/` (saved models), `vcsim.log`, `shim.log`, `shim-calls.jsonl`, `env` |

`env` exports `VCSIM_URL VCSIM_HOST VCSIM_PORT VCSIM_SERVER_NAME VCSIM_LOGIN VCSIM_CA_FILE
VCSIM_CERT_SHA256 VCSIM_VERSION VCSIM_DIRECT_URL VCSIM_SHIM_CONTROL_URL VCSIM_STATE_DIR`.

## Per-version models (vcsim always says 6.5.0)

`--version V` loads `models/base` with the strings of `models/versions.json` (`aboutpatch.py`):

| Model | vCenter `about` | hosts' `config.product` | pyVmomi 9.1.2.0 negotiates | intended `version_status` (S1-06) |
|---|---|---|---|---|
| `default` (generated) | 6.5.0, api 6.5 | ESXi **8.0.2** (vcsim's mismatch) | `version11` (6.5) | — |
| `7.0.3` | 7.0.3, api 7.0.3.0 | ESXi 7.0.3 | `v7_0_3_0` | `best_effort` |
| `8.0.3` | 8.0.3, api 8.0.3.0 | ESXi 8.0.3 | `v8_0_3_0` | `supported` |
| `9.1.0` | 9.1.0, api 9.1.0.0 | ESXi 9.1.0 | `v9_1_0_0` | `supported` |
| `9.2.0` | 9.2.0, api 9.2.0.0 | ESXi 9.2.0 | **`version10` (6.0)** — unknown to pyVmomi, falls back to vcsim's `priorVersions` (6.0, 5.5) | `newer` |

Each covers: the version probe (`about.version`, `apiType`, `apiVersion`, `vimServiceVersions.xml`), host product
version via `summary.config.product.*` / `config.product`, and vcsim's normal API behaviour on the **default
inventory** (1 datacenter, 1 cluster `DC0_C0` of 3 hosts, 1 standalone host, 4 VMs, 1 local datastore, 1 DVS, the
two vcsim alarms). Only the strings differ; no per-version API behaviour is modelled. Build numbers are
illustrative. A saved model ignores size flags; for size × version use the shim: `--about 8.0.3 -- -vm 800 -host 20`
(also for `--esx`): every `AboutInfo` and every `*.product.<field>` property in a response is rewritten and
`vimServiceVersions.xml` reports the matching api version.

Regenerate `models/base` (pinned govmomi changed): `models/regen.sh` (needs `fetch.sh --savemodel`, i.e. the build
path). It replaces the vcsim home dir, address and port by `@@VCSIM_HOME@@` / `@@VCSIM_ADDR@@` / `@@VCSIM_PORT@@`
(filled at start), drops the saving session, and sets the empty VM enums `faultToleranceState` → `notConfigured`,
`recordReplayState` → `inactive` (see "Not simulated").

## Privilege shim (`--shim PROFILE`)

vcsim (v0.56.2, checked 2026-12-03): `privilegeList` empty, `HasPrivilegeOnEntities` "granted" for every id,
`FetchUserPrivilegeOnEntities` **answers** with the Admin role's 482 ids for any user name (the earlier note
"MethodNotFound" in the contracts is not what this build does), roles are not enforced. The shim (HTTPS, same test
CA) forwards every request to vcsim and replaces only:

- `Fetch` of `AuthorizationManager.privilegeList` and the `privilegeList` property in `RetrieveProperties(Ex)` /
  `ContinueRetrievePropertiesEx` → the profile's `privilege_list`;
- `HasPrivilegeOnEntities` / `FetchUserPrivilegeOnEntities` → computed from `granted`, or a `MethodNotFound` /
  `NoPermission` fault per `methods`. The call is still forwarded first: an unauthenticated call keeps vcsim's
  `NotAuthenticated`.

| Profile | `HasPrivilegeOnEntities` | `FetchUserPrivilegeOnEntities` | granted beyond read | product state meant |
|---|---|---|---|---|
| `read_only` | answers | answers | — | `read_only` |
| `excess` | answers | answers | `VirtualMachine.Interact.PowerOff`, `…PowerOn`, `Host.Config.Maintenance` everywhere; `Authorization.ModifyPermissions` on the root folder `group-d1` only | `excess` (4 ids) |
| `excess_plus` | answers | answers | `excess` + `Datastore.Delete` | `excess`, new digest |
| `excess_subset` | answers | answers | `VirtualMachine.Interact.PowerOff` | subset keeps an acceptance |
| `fetch_only` | MethodNotFound | answers | as `excess` | `excess` via `fetch_user_privileges` |
| `cannot_read` | MethodNotFound | MethodNotFound | — | `unknown`, method `none` (the contract's "method missing") |
| `no_permission` | NoPermission | NoPermission | — | `unknown` |
| `empty_list` | answers | answers | PowerOff; `privilegeList` **empty** | must not read as `read_only` |
| `passthrough` | vcsim's | vcsim's | everything | proxy + call log only |

Fixture format: `{"privilege_list": "universe.txt" | [ids], "granted": {"*": [ids on every entity], "<moref>":
[extra ids on that entity]}, "methods": {"HasPrivilegeOnEntities" | "FetchUserPrivilegeOnEntities": "answer" |
"method_not_found" | "no_permission"}, "intercept": true}`. `universe.txt` = vcsim's 482 ids (not a vendor list).
The read set of the contract (`System.Anonymous`, `System.Read`, `System.View`) equals vcsim's `ReadOnly` role.

**Control API** (same port, JSON, test CA): `GET /__shim/health`; `GET /__shim/profile`; `PUT /__shim/profile`
`{"profile": "<name>"}` or `{"fixture": {…}}` (switch without a restart: "a new privilege later" etc.);
`GET /__shim/calls` → `{"calls": [{seq, t, method, this_type, this, host, intercepted, fault, status, profile}]}`
(every request; `host` = the `Host` header the client sent — open question IT.6.12-2); `DELETE /__shim/calls`.
A client that fails a pin check after the handshake leaves **no** entry (S1-02 "no SOAP body reached the server").
Headers are forwarded in both directions only when the name is an RFC 7230 token and the value carries no CR, LF or
other control character (HTAB allowed); others are dropped (`safe_headers`), as is such a status reason phrase.

## pytest (`backend/tests/conftest_vcsim.py`, loaded by `tests/conftest.py`)

```python
@pytest.mark.vcsim
def test_x(vcsim_factory, vcsim_python):
    vc = vcsim_factory(version="8.0.3", shim="excess")      # or about="9.1.0", esx=True, args=["-vm", "50"]
    vc.url, vc.ca_file, vc.cert_sha256, vc.server_name   # READY fields as attributes
    vc.username, vc.password                             # this run's login (None with any_login)
    vc.shim_set_profile("read_only"); vc.shim_calls(); vc.shim_clear_calls(); vc.ssl_context()
```

`vcsim` = one default instance. Everything started is stopped at teardown. Without the binary, every
`vcsim`-marked test (and every fixture user) is skipped: *"vcsim binary not found (looked at …): run
tests/sim/vcsim/fetch.sh (govmomi v0.56.2) or set VCSIM_BIN to a vcsim binary"*. `vcsim_python` is this interpreter
when it has pyVmomi, else `$VCSIM_PYTHON`, else a skip. Product code needs no hook: it just connects to `vc.url`.

## Not simulated / vcsim artefacts (know these before writing a test)

- **No per-version API behaviour**: models change version strings only. Properties / counters that differ by
  version, the 9.x tagging endpoints, and units per version are not modelled.
- **Privileges** only through the shim; vcsim never enforces a role (a `ReadOnly` user may power off a VM directly
  on vcsim). Whether a real Read-only session may call either privilege method remains open (IT.6.12-1).
- **`Host` header** routing (IT.6.12-2): vcsim ignores it; the shim only records it.
- **Power-off sources** (IT.6.12-3): vcsim records a user power-off task (`TaskReasonUser`); guest shutdown, HA and
  the vSphere Client paths are not distinguishable.
- **Alarms** (IT.6.12-4): only `alarm.HostErrorAlarm` and `alarm.VmErrorAlarm` exist.
- **Generated models** (`default`, `--esx`, size flags) carry an **empty `faultToleranceState` enum**: pyVmomi
  9.1.2.0 cannot parse it, so reading a VM's whole `runtime` / `summary` raises `AttributeError`. Read property paths
  (`runtime.powerState`, as the mirror does). The saved models fix the value.
- Reading an unset VM `snapshot` with pyVmomi's accessor raises on vcsim; through a `PropertyCollector` path it
  works.
- **Host maintenance mode is not notified**: vcsim's `EnterMaintenanceMode_Task` / `ExitMaintenanceMode_Task` set
  `runtime.inMaintenanceMode` without a property-collector update, so an incremental `WaitForUpdatesEx` never reports
  it; only a full read sees it (`backend/tests/test_infra_vmware_e2e.py` lowers `infra_vsphere_resync_interval_s` for
  that step). Power-off and `RelocateVM_Task` (vMotion) are notified normally.
- `WaitForUpdatesEx` truncates at about 100 objects per call even with `maxObjectUpdates=1000` (820 objects → 9
  rounds), so truncation is exercised on any model above ~100 objects.
- **9.2 model**: pyVmomi falls back to the 6.0 namespace (vcsim lists only 6.0 / 5.5 as prior versions; a real
  9.2 would list 9.x / 8.x) — so it degrades more than a real newer vCenter would; e.g. `HostSystem.config` is not
  readable there.
- **Certificate pin with pyVmomi**: its `thumbprint` argument is checked only as a fallback after a failed chain
  verification, and not on SmartConnect's first request (`vimServiceVersions.xml`) — with a non-verifying context a
  wrong pin is never noticed. `smoke.py --pin` checks the pin in an `SSLContext.wrap_socket` override instead.
- vcsim's default hosts report ESXi 8.0.2 under a 6.5.0 vCenter (impossible in reality); use a saved model when
  host and vCenter versions matter.
