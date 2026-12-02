# Infrastructure team — environment and working rules

For the developers of the second (infrastructure) team: architect, backend 1, backend 2, frontend, QA. The
contracts are in `docs/data-model.md`, `docs/api.md` and `docs/architecture.md` under the tags **`[teams-T]`**,
**`[dash-D1]`** and **`[infra-F0]`**; the task lists, file ownership and "done" definitions are in
`docs/architecture.md` § IT.4 (work breakdown). The design they come from is `docs/infra-monitoring.md`.

## Paths

`S=/tmp/claude-0/-home-user-NetworkMonitor/16ad14dd-a7d0-5876-b595-93e990b74b75/scratchpad`

| What | Where |
|---|---|
| Worktree (branch `infra`) | `$S/wt-infrateam` |
| Other worktrees (network line, e.g. `rel-1.8.1`) | elsewhere under `$S`; **never edit them** |
| Python venv (shared with the network line) | `$S/venv-depsbe314` — **read-only for us**: never `pip install` into it |
| `frontend/node_modules`, `tests/e2e/node_modules` | symlinks to the network worktree's — **no `npm install`** |

## Running tests

| Command | What it does |
|---|---|
| `$S/rinfra/betest.sh [pytest args]` | backend tests against DB `netmon_infra` (override with `DB=name`). Add `NETMON_DISABLE_TIMESCALE=1` in front for plain-PostgreSQL mode |
| `$S/rinfra/be-both.sh` | the full backend suite in both DB modes; logs in `$S/rinfra/be-ts.log` and `$S/rinfra/be-plain.log` — **shared names**: a run queued behind the lock truncates them, so until the wrapper takes a log prefix, run the two modes yourself with your own names: `flock -o $S/suite.lock $S/rinfra/betest.sh -q > $S/rinfra/be-ts-<you>.log 2>&1` and `NETMON_DISABLE_TIMESCALE=1 flock -o $S/suite.lock $S/rinfra/betest.sh -q > $S/rinfra/be-plain-<you>.log 2>&1`, `<you>` ∈ `b1`, `b2`, `fe`, `qa`, `ar` (same convention for `e2e.sh` output: `> $S/rinfra/e2e-<you>.log`) |
| `$S/rinfra/e2e.sh specs/<file>` | one Playwright spec against a server started from this worktree |

- All **full** runs (`be-both.sh`, `e2e.sh`) take the lock `$S/suite.lock`, which the network line uses too: they
  queue. Run the targeted tests of your task with `betest.sh -k …` first; run a full suite once per task, before you
  ask for review.
- A migration task runs its migration test in **both** modes (`betest.sh tests/test_infra_migrations.py` and
  `NETMON_DISABLE_TIMESCALE=1 betest.sh tests/test_infra_migrations.py`).
- PostgreSQL may be down after a container restart: `pg_isready -h localhost`; if it is down:
  `rm -f /var/lib/postgresql/16/main/postmaster.pid; pg_ctlcluster 16 main start`.
- Frontend: `cd $S/wt-infrateam/frontend && npx vitest run <path>`. Type-check with
  **`npx tsc -p tsconfig.app.json --noEmit`** — never `tsc -b`: it writes build-info into `node_modules`, which is a
  symlink shared with the network worktree. A full `npm run build` only when the task needs the built SPA for E2E
  (disk is tight).
- No coverage tool is installed: "done" criteria are stated as named test cases / asserted code sets, never as a
  coverage percentage.
- `backend/.gitignore` ignores `data/`: files under `backend/netmon/dashboards/data/` must be added with
  `git add -f <path>`.

## Disk

About 2.5 GB free. No installs, no image builds, no large downloads. Delete your own temporary files. Do not keep
Playwright traces (`--trace off` is the wrapper's default).

## Dependencies

- **No new Python package can be installed here** (the venv is shared). F0, D1 and T are designed to need **none**
  (everything they use is already a dependency: PyYAML, google-re2 via `netmon.util.saferegex`, httpx, ldap3).
  Later slices need new packages (pyVmomi for S1, pypsrp/pyspnego for S3, python-tds for S5, …); they are listed in
  `docs/architecture.md` § IT.5 and are imported **only inside their collector module**, lazily, so the rest of the
  suite runs without them (a missing package makes that source report "collector not installed", never an import
  error at start-up).
- **No new npm package.** D1's drag / resize is our own code (architecture § IT.2.6). `markdown-it` (already a
  dependency, MIT) renders the `text` widget. If a task seems to need a package, stop and tell the architect.

## Migrations

- Provisional numbers (main's head is `0027`): `0028_infra_teams` (T), `0029_infra_dashboards` (D1),
  `0030_infra_foundations` (F0), chained in that order. Never hard-code a number in a test: use
  `tests/infra_helpers.py` `revision_of("infra_teams")` (reads the script directory by slug).
- When `rel-1.8.1` (or any network release) reaches `main`, the architect merges `main` into `infra` and renumbers
  our unreleased migrations to follow main's new head (file name, `revision`, `down_revision`), in one commit, then
  runs `be-both.sh`. Developers do not renumber on their own.
- An infra build given to the owner for testing runs **on a throw-away database** until the infra slice is merged
  into a release: a DB that ran our provisional `0028` cannot be upgraded by a network release whose own `0028` is
  different.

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
