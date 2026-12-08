# Infrastructure team — environment and working rules

For the developers of the second (infrastructure) team: architect, backend 1, backend 2, frontend, QA. The
contracts are in `docs/data-model.md`, `docs/api.md` and `docs/architecture.md` under the tags **`[teams-T]`**,
**`[dash-D1]`**, **`[infra-F0]`**, **`[infra-S1]`** and **`[infra-S2]`**, **`[infra-S3]`**; the task lists, file ownership and "done" definitions are in
`docs/architecture.md` § IT.4 (work breakdown), for S1 § IT.6.13, for S2 `docs/dev/infra-s2-plan.md`, for S3 `docs/dev/infra-s3-plan.md` (product
defaults waiting for the owner: `docs/dev/infra-pending-owner.md`). The design they come from is `docs/infra-monitoring.md`.

## Paths

`S=/tmp/claude-0/-home-user-NetworkMonitor/49a22c3e-3499-5658-9366-a0a71341b974/scratchpad` (this machine, session
of 2026-12-03; a new session has its own scratchpad — the lead's `ENV.md` there is authoritative)

| What | Where |
|---|---|
| Worktree (branch `infra`) | `/home/user/NetworkMonitor` — the only branch we commit to; the repository is a full clone (not shallow) |
| Python venv | `backend/.venv` (Python 3.14; `.[dev,kerberos]` + `botocore` installed) — **our own venv**: a task that adds a dependency installs it here (`backend/.venv/bin/pip install …`), after DevOps added it to `pyproject.toml` |
| Node | Node **24** in `/opt/node24/bin` — always `export PATH=/opt/node24/bin:$PATH` first (the system Node 22 breaks some Vitest tests; CI uses 26). `frontend/node_modules` and `tests/e2e/node_modules` are installed in the worktree |
| vcsim (S1) | `$S/vcsim/bin/vcsim` — a local build of govmomi v0.56.2 (architecture § IT.6.9); `tests/sim/vcsim/` (task S1-Q0) takes over |
| Branches never touched | `main`, `rel-1.8.1`, `ops`, `release-premium` |

## Running tests

| Command | What it does |
|---|---|
| `$S/rinfra/betest.sh [pytest args]` | backend tests (`backend/.venv/bin/pytest -rs`) against `postgres://postgres:postgres@localhost:5432`, data dir `$S/devdata`. **Default = TimescaleDB mode** (TimescaleDB is installed; PostgreSQL 16 preloads it). `NETMON_DISABLE_TIMESCALE=1` in front = plain-PostgreSQL mode |
| `flock -o $S/suite.lock $S/rinfra/betest.sh -q -p no:cacheprovider > $S/rinfra/be-ts-<you>.log 2>&1` | full suite, TimescaleDB mode |
| `NETMON_DISABLE_TIMESCALE=1 flock -o $S/suite.lock $S/rinfra/betest.sh -q -p no:cacheprovider > $S/rinfra/be-plain-<you>.log 2>&1` | full suite, plain mode |
| `cd /home/user/NetworkMonitor && flock -o $S/suite.lock tests/e2e/run.sh specs/<file> --trace off > $S/rinfra/e2e-<you>.log 2>&1` | one Playwright spec against a server started from the worktree (`SKIP_BUILD=1` only when the SPA in `backend/netmon/static` is current) |

`<you>` ∈ `b1`, `b2`, `fe`, `qa`, `ar`, `devops`.

- **Both DB modes** for every backend task that touches the database; a migration task runs its migration test in
  both (`betest.sh tests/test_infra_migration_<slug>.py` and the same with `NETMON_DISABLE_TIMESCALE=1`).
- **One lock for everything heavy:** full backend suites and every E2E run take `$S/suite.lock` — the E2E lab uses
  fixed 127.0.0.x addresses, so only one `run.sh` may run on this box at a time. Run your targeted tests (`-k …`)
  first; a full suite once per task, before you ask for review.
- PostgreSQL may be down after a container restart: `pg_isready -h localhost`; if it is down:
  `rm -f /var/lib/postgresql/16/main/postmaster.pid; pg_ctlcluster 16 main start`.
- Ruff (inside `backend/`): `.venv/bin/ruff format --no-cache --check . && .venv/bin/ruff check --no-cache .`.
- Frontend (with Node 24 on `PATH`): `cd frontend && npx vitest run <path>`; type-check with
  **`npx tsc -p tsconfig.app.json --noEmit`** (never `tsc -b`: it writes build-info into `node_modules`). A full
  `npm run build` only when the task needs the built SPA for E2E.
- **Keep the failure text:** every verification run writes `-rf --tb=short` output to a log file; never keep only
  `| tail -3`. A failure whose text is lost cannot be root-caused (see "Open test issues" below).
- Tests that need vcsim (S1) are marked `vcsim` and skip with a reason when the binary is missing.
- No coverage tool is installed: "done" criteria are stated as named test cases / asserted code sets, never as a
  coverage percentage.
- `backend/.gitignore` ignores `data/`: files under `backend/netmon/dashboards/data/` must be added with
  `git add -f <path>`.

## Open test issues

An intermittent failure stays here until its root cause is found; it is never closed by a green re-run, and nothing
is pushed on re-runs.

| Test | Seen | What is known | Status |
|---|---|---|---|
| `tests/test_infra_vsphere_notinstalled.py::test_app_starts_with_pyvmomi_hidden` | 2026-12-04 and 2026-12-06, local, "TimescaleDB mode" runs only | **root cause (kept log, 2026-12-06):** the verification loop ran `NETMON_DISABLE_TIMESCALE=$m` with `m` empty, i.e. the variable **set to the empty string**, not unset. The test's subprocess inherits `os.environ`, and `Settings` rejects `''` for the boolean `NETMON_DISABLE_TIMESCALE` (`bool_parsing`), so the app never starts. Explains every observation: only that mode, only those loops (CI and the documented commands unset it; the 30-run reproduction did not set it). Unset: the module passes; empty: it fails, every time | **closed** (harness). TimescaleDB mode means the variable **unset** (`env -u NETMON_DISABLE_TIMESCALE`), never `=`. The product side (an empty value in an `.env` stops the app) went to the network lead (shared `config.py`) |
| `frontend/src/components/infra/vsphere/VcenterCard.test.tsx` › "excess: accept needs the explicit step and sends the digest + confirm literal; the mark stays" | 2026-12-06, local, once in a full `vitest run src/components` (Node 24, wt-fehooks at cd70e37); kept log `$S/vitest-components-run1-vcentercard-fail.log` | **root cause:** a test-only race with the session. `DashWrap` renders the card next to an `AuthProvider` that is still loading; the card's privilege text (`vs-priv-blocking`) renders at once from `initial`, but every admin control (`vc-accept`, `vc-check`, confirm hosts, conditions, rule actions) waits for `isAdmin`, i.e. for `/api/setup/status` then `/api/auth/me`. The test did `await findByTestId('vs-priv-blocking')` then `getByTestId('vc-accept')` at once: when the two auth requests had not answered yet (a slow worker), "Unable to find vc-accept". Deterministic with `/api/auth/me` 30 ms late (temporary delay in `mockFetch`): 8 of 20 tests of the file fail the same way; the viewer test passed for the wrong reason (absent = not loaded yet). A random 0–25 ms delay on every mocked response found the same race in `promote.test.tsx` (`source-keep`) and a second kind in the conditions test (the switch clicked while the first PUT was still in flight: it is disabled then, the PUT is recorded when it starts). Not a product race: in the app `AppRoutes` shows only Loading while auth is `loading`, so the card never renders before the role is known | **closed** (test). `renderCard` waits for the session (`auth-resolved`, with its role; the viewer test asserts `viewer`), `promote.test` finds `source-keep` with `findBy`, the conditions test waits for the switch to be enabled. infra/vsphere: 0 failures in 10 runs with random 0–25 ms response delays and 5 runs with `/api/auth/me` 40 ms late. **Follow-up, closed (2026-12-06):** the same pattern (admin control `getBy` before the session is known) failed under `/api/auth/me` +40 ms in 19 tests of 8 other files (storage/ClusterCard, sql/InstanceCard, sql/AgDialog, sensors/EffectiveBound, exchange/OrgCard, sharepoint/FarmCard, cluster/ClusterCard, server/ServerPage) and then 2 more (server/windows). One helper for all infra tests, `frontend/src/components/infra/testAuth.tsx` (`<AuthResolved />` + `await waitForAuth(role?)`; DashWrap and `src/test/v13.tsx` unchanged): every render helper waits for the session, viewer tests assert `viewer`. The random-delay stress over `src/components/infra` found three more test races of the "recorded when it starts" kind (exchange withdraw → opt-out, the vSphere bind 409 re-read, the conditions switch) and **one product race**: the Exchange / SharePoint member confirm (card dialog and the bind dialog's Apply) was enabled before the organisation / farm device (its group) had answered, so created servers were sent without `group_id` and landed in a group the server picked. Fixed in the components (the confirm waits for the group while a server is created), with a test each that holds the device request. src/components/infra: 0 failures with `/api/auth/me` +40 ms (3 runs, was 19) and with random 0–25 ms delays (10 runs) |
| `tests/e2e/specs/i17-vmware-dependency.spec.ts:179` (beforeAll; at e0f1e47 the poll is lines 106–131) — the line-119 wait for the vCenter's 4 hosts sees 0 after 120 s | CI shard 2 on e1f0325, 266ac85, dc16fc6 and e0f1e47 (job 146028717805); once locally | Not reproduced in local reruns (QA: i17 alone 12/12, i16+i17 26, i11–i17 80, i01–i17 168, i14–i17 ×3 123). **Ruled out:** session slots keyed per device, the feature-apply timeout, release vs proxy vcsim, (2) results held in the writer queue (e0f1e47 dump: load `ok`, `result_queue` 0, `write_failures` 0). **e0f1e47 dump:** binding 27 / device 37 created 09:49:03Z, `detected_at` 09:49:03Z with `detected_version` null, `first_run` null; collection `failed`, `last_attempt_at` 09:50:03Z, `connect` / `refused`, "BrokenPipeError: [Errno 32] Broken pipe", no back-off, no later attempt up to ~09:51:03Z. **Reading:** `last_attempt_at` is the job's *finished* time (`collector/writer.py` `_checked_at`), and lag (start − due) cannot show a late due time, so "started 60 s late" and "started at the bind, ran 60 s" are both possible; with the `about` query every 15 s, no attempt finishing in the next 60 s points to jobs that each run ~60 s (60 s = `CONNECT_TIMEOUT_S × 2`, the per-address wait in `VsphereSession.open`; also `RELOAD_S` and the default first-collection spread). The "BrokenPipeError: [Errno 32] Broken pipe" text with `connect` / `refused` comes from `vsphere/session.py` `_failure` (login in `open`) or `collector/sessions.py` `run_job` (`about` in `open`): both run on the connection `RetrieveContent` kept alive. **Fixed (with tests that fail on e0f1e47):** (A) `run_binding_soon` was a no-op while the collector was starting (`runtime.py` `run_binding_soon` returned while `running` was False; `begin()` sets it after `load_settings()` + `reload()` while `FeatureManager.apply` already shows the area ON): now kept per binding (`infra_soon_queue_max`, drops logged) and run once it is up — real, but i17's `setFeatures` awaits `begin()`, so not proven to be i17's path; (B) a reused keep-alive connection reset / closed by the server is retried once at once on a fresh connection (`VsphereSession._fresh_on_stale`, `test_infra_vsphere_stale.py`: real vcsim behind a proxy that resets the connection reproduces "BrokenPipeError: Broken pipe"). **Local reproducer of the same symptom (2026-12-06, not root-caused):** in one pytest process,
`tests/test_infra_vsphere_stale.py` followed by `tests/test_infra_vsphere_session.py` makes
`test_login_verify_with_test_ca_and_logout` see `BrokenPipeError` on the `Login` that follows `RetrieveContent` on
a brand-new connection to a brand-new vcsim (about 1 run in 4; never with the session module alone, 6/6; with the
asyncio proxy and with a threaded proxy alike; no single stale test triggers it alone). The retry logs in, but vcsim
then counts 3 sessions: the first `Login` had reached the server, so a broken pipe does not prove the request was not
processed (a duplicate session expires on the server). Points to process-level state left by earlier vSphere
connection failures (B1's 8 backend failures in a run shared with another suite are the same text). The full suite's
order runs the session module before the stale module; the later vSphere modules pass after it (3/3).
**Not explained yet:** what takes ~60 s per job. Next dump to add: the collection-status sensor's `duration_ms`, the job's `started_at` | **fixed, pending CI** — closed only when i17 is green in CI; reopen with the dump if it fails again |

## Disk

About 59 GB free on this machine (2026-12-03). Still: no image builds unless the task is DevOps's, no large downloads
outside the scratchpad, delete your own temporary files, and do not keep Playwright traces (`--trace off`).

## Dependencies

- **Python:** `backend/.venv` is ours, so a package **may** be installed into it — but only one that is (or is being)
  added to `backend/pyproject.toml` by its task (DevOps for S1's `pyvmomi`, architecture § IT.6.11), so the venv never
  holds what CI and the image do not. F0, D1 and T need none (PyYAML, google-re2 via `netmon.util.saferegex`, httpx,
  ldap3). Later slices' packages are listed in `docs/architecture.md` § IT.5 / § IT.6.11 and are imported **only
  inside their collector module**, lazily, so the rest of the suite runs without them (a missing package makes that
  source report "collector not installed", never an import error at start-up).
- **Simulators / tools** (vcsim, …): built or downloaded into the scratchpad or `tests/sim/<name>/` by their task,
  pinned (version + checksum), never installed system-wide. A download or install that the permission system denies
  is reported to the lead, never worked around.
- **No new npm package.** D1's drag / resize is our own code (architecture § IT.2.6); S1's windowed VM list too
  (§ IT.6.10). `markdown-it` (already a dependency, MIT) renders the `text` widget. If a task seems to need a package,
  stop and tell the architect.

## Migrations

- **Merge notes for the main → infra merge after 1.8.1** (network-line lead, 2026-12-03): rel-1.8.1 changed the
  connection-profile test flow (`ProfileTestDialog`; stored-secret rule now "only a device whose EFFECTIVE credentials
  are the profile", `backend/netmon/services/conn_profiles.py` `device_may_use`, commit 1b3970b on rel-1.8.1). The
  vSphere / http_api test paths (S1-F5, S1-09) must follow the same rule after the merge; expect small conflicts in
  `frontend/src/components/profiles/*`.

- Provisional numbers (main's head is `0030_dropped_sources` since the 1.8.1 merge, which renumbered ours +3):
  `0031_infra_teams` (T), `0032_infra_dashboards` (D1), `0033_infra_foundations` (F0), `0034_infra_kiosk_display` (D1),
  `0035_infra_vmware` (S1), `0036_infra_netapp` (S2), `0037_infra_windows` (S3), `0038_infra_cluster` (S4),
  `0039_infra_sql` (S5), `0040_infra_exchange` (S6), `0041_infra_sharepoint` (S7); S8 takes `0042`. Chained in that order. Never hard-code a number in a test: use
  `tests/infra_helpers.py` `revision_of("infra_teams")` (reads the script directory by slug).
- When `rel-1.8.1` (or any network release) reaches `main`, the architect merges `main` into `infra` and renumbers
  our unreleased migrations to follow main's new head (file name, `revision`, `down_revision`), in one commit, then
  runs `be-both.sh`. Developers do not renumber on their own.
- An infra build given to the owner for testing runs **on a throw-away database** until the infra slice is merged
  into a release: a DB that ran our provisional `0028` cannot be upgraded by a network release whose own `0028` is
  different. The same holds after each renumbering: a database stamped with a retired provisional number (e.g. the old
  `0038_infra_sharepoint`) is recreated (`down -v`), never migrated in place; the app refuses to start on it
  ("schema revision 0038 is unknown … Recreate the database", `netmon.db.migrate.lineage_mismatch`). When a
  renumbering adds a main migration with a schema object, add it to `LINEAGE_MARKERS` (by slug).

## Owner rules (binding on every task)

1. Every feature behind its own toggle, **OFF by default**, also after an upgrade. OFF = the product behaves exactly
   as before (a test proves it for every task that touches a shared path).
2. Protections **ON** by default, each with an off switch.
3. The product **never changes configuration** on monitored targets.
4. Give the user the choice (never decide silently: delete / keep / transfer, apply / skip).
5. Every user preference in the account (`useAccountPref`), never in browser storage.
6. Hebrew (RTL) and English, phone width (≤ 640 px) for every screen; E2E in both languages and at phone width.
7. Vendor-neutral, general-public product: no customer names, addresses or layouts in code, tests or docs (except
   `docs/infra-monitoring.md` § 11).
8. No secrets in API responses, logs, audit values or WebSocket frames.
9. Product rule (a) any size: no hard-coded ceilings; every limit is a setting with a stated reason.
10. Product rule (b) all vendor-supported versions, detected automatically; older versions best effort; newer
    versions partial, never failing as a whole.

## Working agreements

- **Commit directly to `infra`** (no task branches, no pull requests: the owner opens PRs only when he asks). Several
  developers commit to the same worktree concurrently, so: re-read a file right before you edit it; `git add` **only
  explicit paths** of your task (never `git add -A` / `.`, never someone else's untracked files); if git reports
  `index.lock`, wait a few seconds and retry (never delete the lock while another git command may be running); one
  commit per finished task step, message `area: [tag] task id summary` (conventions.md), with the contract readings /
  deviations listed in the body — the architect reads them and folds them into the contracts. The team lead gives the
  commit trailer.
- Each task owns the files listed for it in architecture § IT.4. Editing a file owned by another open task needs a
  word with its owner first; editing a **network-line file** (marked "shared" in the task) needs the change described
  in the task and a note in the commit message for the network architect.
- Contract wrong or unbuildable? Report it to the architect with file:line; do not diverge silently.
- i18n: infra strings go in their own files `frontend/src/i18n/locales/infra.en.json` / `infra.he.json`, merged into
  the default namespace under the top-level key `infra` (keys `infra.dash.*`, `infra.teams.*`, `infra.f0.*`) by a
  two-line change in `frontend/src/i18n/index.ts` (task D1-F1). Never edit or reorder keys in the shared
  `en.json` / `he.json` except where a task says so.
