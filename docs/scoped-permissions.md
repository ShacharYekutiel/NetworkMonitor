# Scoped permissions — design (proposal, not scheduled)

Give people roles that can be limited to **part of the tree**: the whole system, a group subtree, or a
single device. For example, the network team are full administrators, and the security team are administrators
of the firewalls group only, with nothing more (or read-only access) elsewhere. NetworkMonitor is a product for
many different organisations, so the model is general. A small organisation that only wants today's *admin* and
*viewer* turns nothing on and nothing changes. A large organisation with many teams gets teams, roles (shipped or their own) and scopes.

- Status: **design only**, branch `scoped-permissions-design` (from `rel-1.9.0`). There is no product code. Nothing
  here is in `api.md` / `data-model.md` yet; § 9 sketches what those sections will say once the owner signs off.
- Hebrew summary for the owner: [scoped-permissions-summary.he.md](scoped-permissions-summary.he.md).
- Roadmap proposal: § 10.4 (the roadmap file itself is not edited by this branch).

## Owner decisions built in

| # | Decision | Where |
|---|---|---|
| D1 | What a user sees **outside** their scope is the organisation's choice: **hidden** or **read-only**. It is a system setting with a default, plus an override per team (and per directly assigned user) | § 2.6, § 3.1 |
| D2 (final) | **Roles = named sets of permissions from a stable catalogue.** The product ships default roles: **Viewer, Operator, Editor, Scope administrator**, plus the **System administrator** above them. Organisations **create their own roles** by picking permissions from the catalogue. Every role is assignable per scope (whole system, group subtree, single device). Explicit deny is a later option only | § 2.1–2.6, § 6.1, § 9, § 10 |
| D3 | Everything system-wide stays with **system administrators** only: users, teams and access, settings, features, notification channels, connection profiles (create/edit), global alert rules, template-library edits, discovery settings, upgrades, and so on. Scoped roles may **use** shared objects (read/choose) but never edit them | § 2.3, § 3.2 |
| D4 | Access is given to **teams**: directory groups (AD/LDAP and OIDC/Entra) or teams created inside NetworkMonitor. Assigning to a single user is also possible ("always offer the options"), but teams are the main path in the UI | § 2.2, § 5, § 6 |
| — | New feature behind its own toggle `scoped_access`, **OFF by default**. While OFF the system behaves **exactly** as today. Upgrading changes nobody's access | § 7 |
| — | Protections ON by default with an off switch; secrets are never shown; security findings stay visible; every preference is stored in the account; Hebrew RTL + English; works at phone width; audit for every access change, plus (optionally) for denied attempts | § 3, § 6, § 8 |
| — | NetworkMonitor never changes device configuration. No permission, scoped or system-wide, adds a write path to devices | § 2.3 |

---

## 1. What exists today (verified in `rel-1.9.0`)

### 1.1 Roles and users

- **Two roles.** `users.role text NOT NULL DEFAULT 'viewer' CHECK (role IN ('admin','viewer'))`
  (`backend/netmon/migrations/versions/0001_initial.py:24`). No later migration changes this check. API tokens carry
  their own `role` with the same two values (`0006_phase2b3.py:302`).
- **Break-glass rule.** At least one **active local admin** must remain: `_active_local_admins` /
  `_is_active_local_admin` (`backend/netmon/api/auth.py:566-579`) give `409 last_admin` on demote, deactivate or
  delete (`auth.py:656-701`).
- **Directory users get their role at every login.**
  - **AD/LDAP** (`backend/netmon/auth/ldap.py:538-549`): `admin_group_dn` is checked first, then
    `viewer_group_dn`. Membership is tested with `memberOf:1.2.840.113556.1.4.1941:=` (nested groups,
    `auth/ldap_pure.py:117`). If the user is in neither group, the login is refused with `not_in_group`.
  - **Kerberos SSO** uses the same group lookup without a password bind (`lookup_sync`, `ldap.py:557-612`).
  - **OIDC/Entra** (`backend/netmon/auth/oidc.py:97-117`): `map_role` reads the `roles` claim (app roles, the
    default) or the `groups` claim. Group overage (`_claim_names.groups`) is refused with `oidc_group_overage`.
  - On login, an existing directory user whose role changed is updated, audited as `user.ldap_role_change`, and has
    `token_version` bumped (all other sessions end) (`api/auth.py:336-347`; OIDC equivalent `api/sso.py:560-570`).
  - **So the directory-group → role mapping already exists, but only for two fixed groups (or claim values).** There
    are no teams, no stored group memberships, and no per-object access.

### 1.2 How API routes are guarded

There are three dependency aliases in `backend/netmon/api/deps.py:198-200`:
- `Viewer`: `current_user`, meaning any signed-in user or token.
- `Admin`: `require_admin` (`deps.py:184`), which gives `403 forbidden "Administrator role required"`.
- `SessionUser`: `require_session`, meaning cookie sessions only, never a token.

A script that splits every `@router.<verb>` signature by dependency counts **283 HTTP/WebSocket routes**:

| Guard | Routes | Notes |
|---|---|---|
| `Admin` (incl. assistant `AdminSession` = admin + cookie) | **195** | all writes on inventory, rules, channels, profiles, discovery, settings, users, kiosk, AWS; the 24 assistant/AI routes (`api/assistant_chat.py:26-36`, `api/assistant_features.py:28-35`) |
| `Viewer` | **~69** | almost all reads: tree, devices, sensors, history, events, syslog/traps, flows, topology, maintenance, reports, config-backup **metadata**, templates, dashboard, MAC search |
| `SessionUser` | 9 | own sessions, tokens, chat links |
| unauthenticated / own scheme | ~10 | setup, login, SSO start/callbacks, health, public settings, kiosk (screen token), `/ws` (cookie checked inside) |

The few writes a viewer can make all concern their own account: `PATCH /api/auth/me`, password, own sessions,
own tokens (viewer role only), and chat links. **A viewer cannot acknowledge, pause, or create maintenance windows**
(for example `POST /api/sensors/{id}/acknowledge` is `Admin`, `api/sensors.py:626`). So today there is no
"operator".

**Inline role checks outside the dependencies** (about 20, each must move to the policy layer):
- `user.role == "admin"` decides whether secrets are revealed: HTTP-sensor header values are masked for
  non-admins (`services/serialize.py:333-339`, used by `api/sensors.py:161,374`, `api/dashboard.py:20`,
  `api/ports.py:258`, `api/chatack.py:81`).
- The same check controls admin-only fields in `flows.status` (`api/flows.py:68`) and `ingest.status`
  (`api/ingest.py:222`), template library status (`api/templates.py:25`), audit lines in the timeline
  (`api/timeline.py:45`), token checks (`api/tokens.py:37,55,101`) and chat-ack `can_acknowledge`
  (`api/chatack.py:89,109,162,232`).

**No route checks *which object* is accessed.** Every id-based route (`/api/devices/{id}`, `/api/sensors/{id}`,
`/api/devices/{id}/config/...`, `/api/maintenance-windows/{id}`, …) only checks the role. Once scopes exist,
every one of these is an IDOR candidate (§ 8.2).

### 1.3 Frontend

- `useAuth().isAdmin = user?.role === 'admin'` (`frontend/src/hooks/auth.tsx:128`). It is used **194 times in 46
  files**: buttons, menu sections (`components/shell/MenuPanel.tsx:86` `menuSections({ isAdmin, features })`),
  forms. Routes for the assistant are wrapped in `<AdminOnly>` (`frontend/src/router.tsx:40`). Everything else is
  routed for everyone, and the page decides what to show.
- There is one boolean and no per-object notion. Every `isAdmin` call site becomes a capability question (§ 4.4).

### 1.4 API tokens

- Personal tokens `nmt_…`, stored as SHA-256 (`backend/netmon/auth/tokens.py`). A token has a role, and the
  effective role is `min(token role, owner role)` (`effective_role`, `tokens.py:59`; applied in
  `deps.py:136-141`). The owner is read at every request, so demoting the owner narrows the token immediately.
- Barred paths: `/api/auth/`, `/api/users`, `/api/tokens`, `/api/assistant`, `/api/incidents`, `/api/aws/`
  (`tokens.py:28-30`; guard in `app.py:205`).
- Kiosk screens use a separate token (`kiosk_screens.token_hash`) and **already have a scope**:
  `scope_group_id` (`0007_phase3.py:407`) limits a wall screen to a group subtree. This is the only existing
  per-subtree filter for viewing, and a useful precedent.

### 1.5 WebSocket

- `/ws` authenticates the cookie once and registers the client with `is_admin` (`api/ws.py:50-52`).
- `Hub.broadcast(type, data, admin_only=False)` (`realtime/hub.py:81-100`) sends **every message to every
  socket**. Only `admin_only` messages (discovery progress/results, ingest receivers, flow exporters, topology
  refresh, digest, correlation incidents, Telegram poller, AWS) are limited to admin sockets.
- Messages that go to everyone include: `sensor.update`, `sensor.ack`, `sensor.severity`, `group.status` /
  `device.status` with `status_counts` (`runtime.py:652`), `event.created/updated`, `device_incident.updated`,
  `maintenance.changed`, `config.changed`, `ports.updated`, `topology.updated`, `new_device.detected`,
  `report.run`, `features.changed`. Live syslog/trap topics go to every subscriber (`broadcast_topic`,
  `ingest/pipeline.py:1042,1088`).
- **This is the largest confidentiality gap once scopes exist.** A scoped user's browser would receive names,
  statuses and messages of every device. `send_to_user` (`hub.py:104`) already exists for per-user messages.

### 1.6 Areas, one line each (what scopes must handle)

| Area | Today | Scope relevance |
|---|---|---|
| Inventory | `load_inventory` loads the whole tree into memory (`services/status.py:236`); status roll-ups per group are cached in the runtime | filter after load; roll-ups per viewer (§ 3.4) |
| Assistant | admin + cookie only, read-only DB transaction (`assistant/tools.py:372`), about 16 tools over the whole inventory (`assistant/tools_core.py`: search_devices, get_device, list_problems, list_events, topology_neighbors/path, find_mac_or_ip, availability, list_groups, …) | tools must run with the caller's scope (§ 4.5) |
| Reports | `reports.scope_group_ids/scope_device_ids`, both empty = everything (`reports/data.py:44-66`). **No owner column**: a run records `created_by` as text. Every viewer reads every report and run | owner + run-time scope (§ 4.6) |
| Find / MAC search | `GET /api/search/mac` (Viewer), tree search on the client | filter (§ 3.1) |
| Dashboard / NOC | `/api/dashboard` counts over the whole inventory; overview map; kiosk | counts over visible only |
| Events | `events.device_id` (nullable) | filter by device; system events with no device are hidden from scoped users |
| Syslog / traps / flows | `syslog_messages.device_id`, `traps.device_id` (nullable: unknown source); `flow_exporters.device_id` | by source device; unmatched sources are system-wide only |
| Topology | `topology_links.a_device_id/b_device_id` (b may be null, i.e. unmanaged), neighbours | links that cross the scope boundary (§ 3.2) |
| Config backups | Viewers see status + version metadata; content, diff, search, export, download are Admin (`api/configbackup.py:3`) | content is secret-adjacent (§ 3.2, § 8) |
| Connection profiles | global named credential sets; assignment per group or device (`0019_connection_profiles.py`); groups also carry inherited `snmp_credentials`/`ssh_credentials` | shared credentials crossing scopes — the main escalation path (§ 8.1) |
| Discovery | profiles target a group (`discovery_profiles.group_id`), admin-only, active probing | system-wide in v1 (§ 3.2) |
| Templates | built-in + user library; apply to device (Admin) | use vs edit |
| Alert rules | `alert_rules.sensor_id` NULL = **all sensors**, otherwise one sensor (`0001_initial.py:131`); no group scope | scoped rules need a new scope (§ 3.2) |
| Event rules | `scope IN ('global','group','device')` (`0006_phase2b3.py:207`) | already scopable |
| Maintenance windows | `scope IN ('global','group','device')` (`0004_phase2b1.py:112`) | already scopable |
| Notification channels | global, Admin | shared objects: use only |
| Audit log | `audit_log` with actor, action, entity, `device_id`, `changes` (`0006_phase2b3.py:256`); feature `audit`; Admin read | access changes + denied attempts (§ 8.4) |
| Settings / features | `settings` key/value; `feature_<name>_enabled` (`services/features.py:44`) | system-wide only |

---

## 2. The model

### 2.1 Three parts

An **assignment** = *who* (team or user) + *role* + *where* (scope).

```
principal (team | user)  ──has──▶  role (default or custom = set of catalogue permissions)  ──on──▶  scope (system | group subtree | device)
```

A user's access is the union of all assignments that apply to them: directly, or through any team they belong to.
`users.role` (admin/viewer) stays as the **system-wide** assignment, so nothing has to be rewritten on upgrade (§ 7).

### 2.2 Who: teams first, users as an option (D4)

| Option | Pros | Cons |
|---|---|---|
| A. Users only | simplest | does not scale; directory users are created at first login, so access cannot be prepared in advance |
| B. Teams only | one place to manage | a one-off person needs a team of one |
| **C. Teams (primary) + direct user assignment (secondary)** — recommended | the UI leads with teams; a direct assignment is available behind "Assign to a single user" | two paths to explain in "why does X have access" (solved by the explanation view, § 6.2) |

A **team** has a name, a description and a membership source:
- `local`: members are picked in NetworkMonitor.
- `ldap`: one directory group DN; nested membership via the same matching rule as today.
- `oidc`: one value of the `groups` or `roles` claim.

Directory memberships are refreshed **at login** (the same moment the role is refreshed today) and stored, so the
UI can show members and "why" (§ 5).

### 2.3 Permission catalogue (stable, grouped by area)

The catalogue is the **contract**. Every API route declares exactly one permission (§ 4.3), and every role is a set
of catalogue permissions.

**Stability rules:**
- A permission key (`area.action`) is never renamed or reused.
- A permission that becomes obsolete is kept as an alias of its replacement.
- A permission that is split (for example `inventory.edit` into `inventory.edit` + `sensors.edit`) maps the old key
  to **both** new keys in every role that had it, so nobody loses or gains anything.
- The catalogue has a version number (`catalogue_version`); each release that changes it says what changed in the
  release notes (§ 2.5).

**Two kinds of permission:**
- **Scoped** (S): checked against the object's position in the tree. Grantable on any scope.
- **System-wide only** (G): never grantable through a group or device assignment. In this design they are held only
  by the System administrator role (owner decision D3), so a custom role cannot contain them. The catalogue still
  lists them (with a lock icon in the editor), so the boundary is visible and the model can allow selected ones at
  system scope later (Q4).

**Dependencies (implied permissions):** ticking a permission ticks what it needs. Unticking a needed permission
unticks its dependants. The editor shows "needed by …" next to it. The server stores the **closure**, so a role can
never hold a permission without its prerequisites.

#### Scoped permissions

| Area | Key | What it allows | Implies |
|---|---|---|---|
| **View** | `inventory.view` | tree, groups, devices, sensors, status, history, ports, device incidents, maintenance and rules **that apply** (read-only) | — |
| | `events.view` | events of in-scope devices | `inventory.view` |
| | `logs.view` | syslog, traps, flows of in-scope sources | `inventory.view` |
| | `topology.view` | topology of in-scope devices (stubs per § 3.1) | `inventory.view` |
| | `configbackup.status` | config-backup status and version **metadata** (what a viewer sees today) | `inventory.view` |
| | `reports.view` | reports shared with the principal and their runs | `inventory.view` |
| **Operate** | `alerts.acknowledge` | acknowledge/unacknowledge sensors and device incidents (UI and chat ack) | `inventory.view` |
| | `monitoring.pause` | pause/resume sensors and devices | `inventory.view` |
| | `maintenance.manage` | create/edit/delete maintenance windows whose scope is inside the scope | `inventory.view` |
| | `checks.run_now` | "check now", port refresh, topology refresh of an in-scope device | `inventory.view` |
| | `configbackup.run` | "back up now" | `configbackup.status` |
| **Configure** | `inventory.edit` | edit group/device/sensor settings, add sensors, create devices and subgroups inside the scope, move within the scope | `inventory.view` |
| | `templates.apply` | apply library templates to in-scope devices | `inventory.edit` |
| | `credentials.use` | choose a connection profile **shared with the team** (§ 3.2); set device-level own credentials | `inventory.edit` |
| | `dependencies.edit` | set dependency parents inside the scope | `inventory.edit` |
| | `topology.edit` | manual links between in-scope devices | `topology.view`, `inventory.edit` |
| | `rules.manage` | alert rules and event rules whose scope is inside the scope, sending to channels shared with the team | `inventory.view` |
| | `reports.manage` | create/edit/run reports whose scope is inside the scope | `reports.view` |
| **Own** | `inventory.delete` | delete devices, sensors, subgroups under the scope root | `inventory.edit` |
| | `configbackup.content` | view, diff, search, download, export of in-scope configs (redaction per § 3.2) | `configbackup.status` |
| | `configbackup.trust` | accept/reset SSH host keys, SSH test | `configbackup.run` |
| | `discovery.import` | import results of scans shared with the team into the scope (§ 3.2) | `inventory.edit` |
| | `access.delegate` | grant roles inside the scope (only when delegation is enabled, § 3.5) | `inventory.view` |
| **Assistant** | `assistant.use` | ask the assistant, tools filtered by scope (only when `scoped_assistant` is on, Q8) | `inventory.view` |

#### System-wide only permissions (System administrator)

| Area | Key |
|---|---|
| Access | `access.manage` (users, teams, roles, assignments, sharing), `audit.read` |
| Settings | `settings.manage` (every Settings tab), `features.manage` |
| Shared objects | `channels.manage`, `profiles.manage`, `templates.library`, `rules.global` (global alert/event rules), `maintenance.global` |
| Collection | `discovery.manage`, `ingest.manage` (syslog filters, receivers, flow exporters), `newdev.manage` |
| Integrations | `directory.manage` (LDAP/SSO), `kiosk.manage`, `aws.manage`, `assistant.manage` |
| System | `system.maintain` (backup/restore, upgrades, test clock), `tokens.others` |

No permission writes to a device: NetworkMonitor only reads (SNMP get/walk, SSH `show` commands for config
backup, flow and syslog reception), and no permission for writing will be added.

### 2.4 Default roles shipped with the product

| Default role | Key | Catalogue set (closure) | In one sentence |
|---|---|---|---|
| **Viewer** | `viewer` | View area | Read, exactly what a viewer sees today |
| **Operator** | `operator` | Viewer + Operate area | Handles alerts without changing configuration |
| **Editor** | `editor` | Operator + Configure area | Changes how things are monitored; no delete, no config content |
| **Scope administrator** | `scope_admin` | Editor + Own area (except `access.delegate`, `assistant.use`, which follow their settings) | Everything an administrator can do today, limited to the scope |
| **System administrator** | `admin` | everything, including all system-wide permissions | Today's administrator. Assignable only at system scope; it is `users.role = 'admin'` or a system-scope assignment |

These four steps match the four questions organisations ask: can they see it, can they handle its alerts, can they
change how it is monitored, do they own it. A system-scope **Scope administrator** ("Administrator of all
devices") has every inventory power over the whole tree but no system-wide power. It is offered because
organisations ask for "admin without user management".

Mapping from today: `users.role = 'admin'` = System administrator at system scope; `users.role = 'viewer'` =
Viewer at system scope. Today's viewer cannot acknowledge (`api/sensors.py:626` is `Admin`), so Operator is a new
power.

#### Read-only defaults with "duplicate" vs editable defaults with "reset" — decision

| | **A. Default roles read-only; "Duplicate" to customise** (chosen) | B. Default roles editable with "Reset to default" |
|---|---|---|
| Meaning | "Operator" means the same in every installation, in the docs, in support answers and in the Hebrew summary | "Operator" means whatever this installation made of it |
| Future permissions | can be added to default roles automatically and safely: the product owns them | automatic addition to an edited default role would silently widen or contradict local edits; not adding it makes "default" stale |
| Upgrade/rollback | default rows are rewritten from code at startup; nothing to merge | needs a three-way merge between old default, new default and local edits |
| Auditing | an assignment of "Viewer" is self-explanatory | every audit reader must check the current definition |
| Cost to the organisation | one click ("Duplicate") to get an editable copy | none |

**Chosen: A.** Default roles are read-only templates, defined in code and re-synced at every start. "Duplicate"
creates a custom role prefilled with the same permissions and records `copied_from` so the editor can show a diff.
This satisfies "always offer the options" (any variation is one duplicate away) without losing the stable meaning
of the shipped names.

### 2.5 Custom roles

- Created by system administrators (and by delegated scope administrators if that option is on, § 3.5) from
  scratch, from a preset, or by duplicating any role.
- **Name** (unique, case-insensitive; both languages may be given: `name_en`, `name_he`, falling back to the one
  that is set), **description**, **permissions** (scoped only, closure enforced).
- **Assignable on any scope.** At system scope it applies to the whole tree. Its permissions are still scoped
  permissions, so it never grants a system-wide one.
- **A role in use cannot be deleted.** The delete dialog lists "who uses this role" (teams, users, scopes) with links.
  Archiving is allowed instead: the role can no longer be chosen for new assignments, and existing assignments keep
  working.
- **Editing a role in use** changes access for everyone assigned it. The save dialog shows "This affects N teams
  and M users on K scopes" and the permissions added/removed. Everything is audited.
- **New permissions in future releases:**
  - **Default roles** get them automatically when the release puts them in that role's set. The release notes and
    a one-time notice in *Users & access → Roles* say which ones.
  - **Custom roles never get them silently.** The Roles screen shows "**New permissions available** (3)" with a
    badge on each custom role. The administrator opens a role, sees the new permissions highlighted, and ticks or
    dismisses them. A custom role stores `catalogue_version_seen`; the badge disappears when the administrator has
    reviewed the role.
  - **Split permissions** (stability rules, § 2.3) are mapped automatically in custom roles, because that preserves
    exactly what the role could do before.
- **Export / import** as a JSON file (`netmon-roles.json`: catalogue version, roles with keys, names,
  descriptions and permissions). Import shows a preview: new, changed, conflicting names, unknown permission keys
  (dropped with a warning). Nothing is assigned by an import. It is useful for moving a role design between a test
  and a production installation, or sharing it between organisations.

### 2.5a Presets

Presets fill the role editor quickly; they are not stored roles. Suggested presets, each a catalogue set:
- "NOC: acknowledge and maintenance only" (`alerts.acknowledge`, `maintenance.manage`)
- "Read-only + config backups" (`View` + `configbackup.content`)
- "Monitoring engineer, no delete" (= Editor)
- "Security auditor: logs and configs, no changes" (`View` + `configbackup.content`)
- "Report author" (`View` + `reports.manage`)

### 2.6 Scope and inheritance

- **Scope kinds:** `system`, `group` (the group and everything beneath it, recursively), `device` (the device and
  its sensors).
- **Sensor-level scope: not worth it.** A sensor has no meaning without its device. Access to one sensor but not
  its device would leave the device page half-empty and complicate every list. The cost is real (every sensor
  query filtered twice) and the use case is rare. It can be revisited; the `scope_kind` check is extendable.
- **Inheritance:** an assignment on a group applies to the whole subtree, including groups and devices created
  later and devices moved in later. That is the point of a group scope.
- **Allow-only vs allow + deny:**

| | Allow-only (recommended for v1) | Allow + explicit deny / stop inheritance |
|---|---|---|
| Rule | effective = union | deny wins, or a deeper rule cuts inheritance |
| Explain | "you have X here because of A" | "you would have X because of A, but B denies it" |
| Risk | a too-broad grant must be fixed by narrowing it | order and precedence mistakes; harder to audit |
| Need | most "except this one" needs are met by assigning to the right subgroups | genuinely needed only for "admin of everything except the HR switches" |

**Recommendation:** allow-only now. Explicit deny is a later option. The data model keeps a nullable `effect`
column with `'allow'` as the only accepted value, so deny can be added without a redesign (§ 9.1).

### 2.7 Effective permission resolution

For user *U*, object *O* (a group, device or sensor) and permission *P*:

1. If the feature is OFF, today's rule applies: `users.role` (and the token rule). Nothing below runs.
2. If *U* is a system administrator, the answer is **allow**, for every permission.
3. Otherwise, collect the assignments of *U* (direct + every team *U* is a member of), including the system-scope
   Viewer derived from `users.role = 'viewer'` when *U* is not `scoped_only`. Archived roles still count.
4. Keep the assignments whose scope **contains** *O*: system; a group that is *O*'s group or an ancestor of it; the
   device itself (for a device or its sensors).
5. Effective permissions on *O* = the **union** of the permission sets of those roles.
6. *P* is allowed if it is in that union. System-wide permissions are allowed only by step 2.

**Union is the default and the recommendation.** The alternatives were considered:

| Rule | Behaviour | Verdict |
|---|---|---|
| **Union of permissions** (chosen) | every applicable role adds what it has | predictable, matches how directory groups are understood, no ordering; with read-only default roles in a strict ladder, union = "highest wins" for them |
| Highest role wins (pick one role) | only one role's set counts | undefined for custom roles that are not comparable (role A: ack only; role B: reports only) |
| Nearest scope wins (deepest assignment replaces inherited ones) | a device-level assignment overrides the group's | lowering by depth, which is an implicit deny; surprising ("I gave them Viewer on one switch and they lost Editor on it") |
| Intersection | every role must allow | makes adding a team reduce access; nobody expects that |

Consequences, spelled out:
- **Several teams, same scope:** union (Operator from team A + "Report author" from team B ⇒ both sets).
- **A deeper assignment can raise:** Viewer on "Sites" + Scope administrator on "Sites/Firewalls" ⇒ Scope
  administrator on Firewalls, Viewer on the rest of Sites.
- **A deeper assignment cannot lower:** Editor on "Sites" + Viewer on "Sites/Firewalls" ⇒ still Editor on
  Firewalls. Lowering is a deny in disguise, so it belongs to the later deny option. The UI warns when an
  assignment adds nothing ("Team Y already has these permissions here through 'Sites'").
- **Visibility outside the scope** (D1) is not a permission. It is a property of the principal: the team's
  `outside_visibility` (`inherit` | `hidden` | `read_only`), resolved against the system default. For a user, the
  effective visibility is **read-only if any** of their teams or their direct setting resolves to read-only,
  otherwise hidden. "Read-only outside" grants exactly the View area (`inventory.view`, `events.view`, `logs.view`,
  `topology.view`, `configbackup.status`) on everything not covered by an assignment, and nothing more.

### 2.8 What "full permissions on a subtree" means precisely

"Full" = **Scope administrator** on that group. Concretely, inside the subtree they can do everything today's
admin can do to groups, devices and sensors: create, edit, delete, move within the subtree, pause, acknowledge,
maintenance, templates, scoped rules and reports, config-backup content, host keys. Outside the subtree they
follow the visibility setting. They **cannot**:
- delete or move the **scope root** itself (it anchors their assignment; a system administrator does it);
- edit any shared object (profile, channel, template library, global rule, global maintenance window);
- change anything system-wide.

---

## 3. Hard design questions — recommended answers

### 3.1 Visibility outside the scope (D1)

**Setting** `scoped_outside_visibility` = `hidden` (default) | `read_only`, plus an override per team and per
directly assigned user (`inherit` by default). Recommended default **hidden**: protections ON by default. An
organisation that wants context (NOC-style) flips it once.

| Surface | **Hidden** | **Read-only** |
|---|---|---|
| Tree | Only in-scope objects. The **ancestors** of a scope root are shown as **path-only** nodes: name only, no status, no counts, not clickable. Option `scoped_show_ancestor_names` (default on); when off, the scope roots appear as top-level entries | Everything, as a viewer sees it today; out-of-scope objects carry a small "read-only" mark |
| Counts (dashboard, group badges, NOC, overview map) | Computed over **visible** objects only; ancestor nodes show no counts | Over everything |
| Find, tree search, MAC/IP search | Only visible results; a MAC learnt on a hidden switch gives the same answer as "not found" | Everything |
| Events, device incidents | Events whose `device_id` is in scope; system events (no device) hidden | All device events; system events (no device) still hidden — they are system-wide |
| Syslog / traps / flows | Messages whose matched source device is in scope; unknown sources hidden. Flows: exporters attached to in-scope devices; the remote IPs in those flows are shown as plain addresses (that is your device's traffic), never resolved to the name of a hidden device | Everything a viewer sees |
| Topology | In-scope devices and links between them. A link from an in-scope device to a hidden device is shown as a **stub**: "neighbour outside your access", with the port on **your** side and the system name **your** device reports over LLDP/CDP (that is your device's data), no status, no link. Unmanaged neighbours of in-scope devices are shown as today | Everything; actions only in scope |
| Dependencies | A dependency parent outside the scope is shown as "a device outside your access" (no name, no status) | Name and status, read-only |
| Maintenance windows | Windows on in-scope objects + **global** windows (they affect your devices; name and times only) | All windows, read-only outside |
| Alert rules | Rules on in-scope sensors + global rules (read-only, "applies to your devices": name, statuses, delay, channel **names**) | Same (rules are configuration, not inventory) |
| Reports | Own reports + reports shared with the team; runs show only what the report's owner could see at run time | Same |
| Assistant (if allowed for scoped users, Q8) | Tools see only visible objects; a question about something hidden is answered as "I can't find that among the devices you have access to", never "you are not allowed" | Tools see everything read-only |
| WebSocket | Only messages about visible objects (§ 4.6) | Everything visible |
| Errors | `404` for hidden objects (§ 8.3) | `403` for an action on a visible, out-of-scope object |

### 3.2 Shared objects that cross scopes (D3)

Default for every shared object: **scoped users may read/use; only system administrators create or edit.**

| Object | Recommended rule | Options offered |
|---|---|---|
| **Connection profiles** | A system administrator marks each profile as usable by specific teams (`connection_profile_teams`), or by "all teams". A holder of `credentials.use` may **choose** a shared profile for an in-scope group/device; profile secrets are never shown (they aren't today). **Default: a profile is shared with no team.** Using a shared credential at an address the scoped user controls is the main escalation path, so sharing is a deliberate act | (a) explicit sharing per team (default); (b) setting "all profiles usable by every holder of `credentials.use`"; (c) per-team **address ranges**: a shared profile may only be used on devices whose address is in the team's allowed CIDRs |
| **Inherited group credentials** from above the scope root | Devices keep inheriting as today (that is how most installs are set up). But a scoped user who **creates** a device or **changes the address/port** of one whose effective credentials come from outside their control (inherited from above the scope root, or a profile not shared with them) gets `403 credential_out_of_scope`, unless the address is inside the team's allowed ranges (option c) or the setting `scoped_repoint_shared_credentials` is on (default **off**) | as left |
| **Templates** | Apply = `templates.apply`. Library edits, user templates, AI drafts = system administrator | — |
| **Notification channels** | A scoped rule may send only to channels a system administrator shared with the team (`notification_channel_teams`); channel configuration (URLs, tokens) is never shown | (a) explicit sharing (default); (b) "every channel usable by scoped rules" |
| **Alert rules** | Global rules (`sensor_id IS NULL`) stay system-wide. New: rule scope `group`/`device` (an `alert_rules.scope_kind/scope_id` pair, mirroring event rules and maintenance) so a team with `rules.manage` can write "all sensors in Firewalls → security-team channel". A rule with scope inside the user's scope is editable by holders of `rules.manage` on that scope | (a) scoped rules (recommended); (b) no rules for scoped users in v1 (slice 3 then adds them) |
| **Maintenance windows** | Operator+ may create/edit windows whose scope is inside their scope. Global windows: system administrator | — |
| **Event rules** | Already scopable (global/group/device). Scoped event rules with `rules.manage`, global ones for system administrators | — |
| **Dependencies** | `dependencies.edit` may set a parent **within** their scope. A parent set by a system administrator outside the scope is kept and shown per § 3.1 | option: allow any parent visible to them (read-only mode) |
| **Topology links** to outside devices | Stubs (§ 3.1). Manual links: `topology.edit` may create links only between in-scope devices | — |
| **Events / logs** from outside sources | Never shown under hidden; source → device matching decides (§ 3.1) | — |
| **Flows between scopes** | A conversation is visible to the user who sees **either** exporter's device; remote endpoints are shown as IPs | — |
| **Dashboard counts** | Over visible objects (§ 3.1) | — |
| **Find results** | Visible only; identical "no result" for hidden (no existence oracle) | — |
| **Assistant** | Runs with the caller's scope (§ 4.5) | Q6 |
| **Reports** | Owner + run-time scope (§ 4.6); scope ⊆ owner's scope | — |
| **Config backups** | Content for Scope admin only, with setting `scoped_config_content` = `redacted` (default: secrets replaced by `<redacted>` using the existing `netmon.assistant.redact.redact_secrets`) \| `full` \| `none`. Shared SNMP communities and SSH secrets often appear in configs, so full content would leak an organisation-wide secret to a one-device admin | as left |
| **Discovery** | Discovery profiles, scans and settings are system-wide (active probing with credentials). v1: no scanning by scoped users. Option (slice 4): a system administrator shares a discovery profile with a team; a Scope admin may run it and import results only into their subtree (`discovery.import`) | (a) none (v1 default); (b) shared profiles; (c) scoped users define scans within their address ranges |
| **New-device detection** | Detections on ports of in-scope switches only | — |
| **Unmanaged neighbours** | Shown on in-scope devices | — |

### 3.3 Moving devices between subtrees

A move (`POST /api/tree/move`, `api/groups.py:397`) needs `inventory.edit` on **both** source and destination
(on each), plus `inventory.delete` on the source when the move takes the object out of every scope the user
manages (it disappears for them, which is a delete in effect). The **move preview** already exists: extend it with
"you will lose access to this device after the move" and with a list of credential / rule / maintenance changes.
A scope root cannot be moved by a scoped user.

### 3.4 Creating devices (manual and via discovery)

- Manual: `inventory.edit` creates devices only inside their scope; credentials per § 3.2.
- Discovery: see § 3.2 (system-wide in v1).
- New devices inherit the scope automatically by their position. No extra assignment is needed.

### 3.5 Safeguards: who manages roles and assignments, and delegation

**Default:** only system administrators (`access.manage`) create, edit, archive, import or export roles, and
create or remove assignments and team bindings.

**Delegation (option).** Can a holder of `access.delegate` on a scope grant access inside it?

| Option | Notes |
|---|---|
| A. No | access stays with system administrators; simplest to audit |
| **B. Yes, inside their scope, with roles not stronger than their own** (recommended as the option, setting `scoped_delegation`, default **off**) | rules below; useful for large organisations where each team owns its subtree |
| C. B + delegates may create local teams and custom roles | adds team/role ownership; later, if asked |

Rules for B (all enforced on the server):
1. The new assignment's scope must be inside a scope where the delegate holds `access.delegate`.
2. **"Not stronger than their own":** the role's permission set must be a **subset** of the delegate's effective
   permissions **on that scope** (a set comparison, so it also works for custom roles). A role containing
   `access.delegate` can be granted only if the delegate holds it, so delegation does not spread further unless the
   system administrator allows it.
3. A delegate may remove only assignments inside their scope whose role is also not stronger than their own.
4. **No self-escalation:** nobody may create, change or remove an assignment whose principal is themselves or a team
   they belong to. Nobody may edit a role that is assigned to themselves (directly or through a team) unless they
   are a system administrator. A system administrator editing a role assigned to themselves is harmless (they
   already have everything).
5. Delegates choose from **existing** teams and users and from roles a system administrator marked "available for
   delegation" (`roles.delegable`, default true for Viewer/Operator/Editor, false for Scope administrator and every
   custom role until marked).
6. Every delegated change is audited with `delegated=true` and shown to system administrators in a "Recent access
   changes" card.

### 3.6 Self-lockout and break-glass

- **Unchanged and still enforced:** at least one active **local** system administrator (`last_admin`,
  `api/auth.py:566-579`). The feature never weakens it: `users.role='admin'` of a local account is a system
  administrator regardless of teams, roles or assignments.
- The System administrator role cannot be edited, archived or exported as a custom role; default roles are
  read-only (§ 2.4).
- A system administrator cannot remove their own system-admin status through access screens (same `409 last_admin`
  family).
- Deleting a team, changing its directory binding, or editing/archiving a role in use shows the users who would lose
  access. A typed confirmation is required if any user would lose **all** access.
- **Break-glass:** `netmon reset-password` (`backend/netmon/cli.py:301`) stays the way back in for the local admin.
  New: `netmon access disable`, a CLI that sets `feature_scoped_access_enabled=false` and restores today's behaviour
  instantly, even if the UI is unreachable.

### 3.7 API tokens

A token **never exceeds** its owner. Recommended model: **inherit and optionally narrow**:
- `api_tokens.role` stays (admin/viewer) for compatibility. A new optional `api_tokens.scope_limit`
  (`{kind, id}` or null) and `max_role_id` (any role, default or custom) narrow it further.
- Effective = owner's effective permissions ∩ token role ∩ token scope limit, computed at **every** request (the
  owner is read already, `deps.py:136`), so removing the owner from a team narrows their tokens immediately.
- Scoped-only users may create tokens, with the same narrowing; barred paths stay barred.

### 3.8 Per-user WebSocket filtering

See § 4.6. Every message carries the device/group ids it is about. The hub drops messages the client cannot see.
A change in a user's access closes their sockets (as a role change does today, `hub.py:82`) so they reconnect with
the new filter.

### 3.9 Caching and performance (10–5,000 devices)

- The tree is small (groups ≤ a few thousand, devices ≤ 5,000), already loaded in memory by `load_inventory`.
- Per user, compute an **access map** once: `{group_id → permission bitset, device_id → permission bitset}` (the catalogue has < 64 scoped permissions, so one int per node), plus a
  `visible_device_ids` set. Cost: O(groups + devices), about 1 ms at 5,000 devices.
- Cache it in the process keyed by `(user_id, access_version)`. `access_version` is one integer in `settings`,
  bumped on any change to teams, members, assignments, roles, the tree structure (group/device create, move,
  delete) or the visibility settings. A cache entry with an old version is recomputed on next use.
- SQL list endpoints receive the `visible_device_ids` array (`= ANY(:ids)`), or use a recursive CTE for group
  scopes, the pattern already used by `reports/data.py:53-66`. With 5,000 ids an array parameter is fine. For
  partitioned/hypertable tables (measurements, syslog, flows), filter by `device_id = ANY(...)`, which uses the
  existing device indexes.
- System administrators skip all of it (one `if`).

### 3.10 Audit

- Every change to teams, membership (local), directory mappings, assignments, roles, visibility settings and
  profile/channel sharing is audited with before/after (`access.*` actions). A role change records the
  permissions added and removed **and** the number of affected users at that moment. Role import records the file
  name, the catalogue version and every role created or changed.
- Accepting or dismissing "new permissions available" on a custom role is audited (`role.review`).
- Directory membership changes found at login: `team.member_sync` with added/removed teams.
- **Denied attempts** (`access.denied`, with permission, object, route): setting `audit_access_denied`
  (default **on**, rate-limited per user and route to 1/minute so it cannot flood the log).
- Scoped administrators can read audit lines whose `device_id` is in their scope (option `scoped_audit_read`,
  default off); the full log stays system-admin.

---

## 4. Enforcement architecture

### 4.1 One authorization layer

New package `netmon.authz`:

```
authz/
  catalogue.py   # Permission enum, implies-graph, GLOBAL set, default-role sets, catalogue_version
  principal.py   # Principal(user_id, is_system_admin, access_map, visible ids, token limits, feature_on)
  policy.py      # can(principal, perm, obj) / require(...) / visible_device_ids(...)
  filters.py     # SQLAlchemy/text filter helpers per table (devices, sensors, events, syslog, traps, flows, ...)
  deps.py        # FastAPI dependencies: Perm("inventory.edit", obj=device_from_path)
```

- **Feature OFF:** `Principal` is built from `users.role` exactly as today. `can()` is true for every scoped
  permission for admin, `inventory.view` only for viewer, and global permissions for admin only. This reproduces
  today's matrix, and it is checked by a test that compares the declared permission of each route with today's
  dependency (§ 4.3).
- **Feature ON:** access map as in § 3.9.

### 4.2 Route declarations

Every route declares its permission and how to find the object:

```python
@router.patch("/api/devices/{device_id}")
async def patch_device(device_id: int, body: DeviceIn, p: Authz["inventory.edit", Device.path("device_id")], ...)
```

For list endpoints, `p.filter(table)` returns the WHERE clause. For create endpoints, the **target** (parent group)
is checked. For updates that move an object, both old and new parents are checked (§ 3.3). `Admin` / `Viewer` stay
as aliases for `Authz["<global>"]` / `Authz["inventory.view"]` during the migration, so slices can land gradually.

### 4.3 No route left unguarded

A test enumerates `app.routes` (283 today) and fails if any route:
- has no `authz` declaration (the dependency stores its permission on the route; the test reads it), unless it is
  on an explicit allowlist of unauthenticated routes (setup, login, SSO, health, public settings, kiosk);
- has an id path parameter (`{device_id}`, `{sensor_id}`, `{group_id}`, `{window_id}`, `{rule_id}`, `{run_id}`,
  …) but declares a scoped permission **without** an object resolver.

A second test is generated from the same table: for each scoped route it creates a user scoped to group A and
calls the route on an object in group B, expecting `404` (hidden) or `403` (read-only).

### 4.4 Frontend capability map

- `GET /api/auth/me` (and the WebSocket `hello`) gain `access`:

```json
{"system_admin": false, "feature_on": true, "outside_visibility": "hidden",
 "global": [], "scopes": [{"kind":"group","id":12,"roles":["scope_admin"],"permissions":["inventory.view","…"],"via":[{"team":4,"role":"scope_admin"}]}]}
```

- One helper: `can(perm, obj)` in `hooks/auth.tsx`. It resolves the object's ancestors from the tree already in
  the client cache. `isAdmin` becomes `can('settings.manage')` and similar. The 194 call sites are migrated by area
  (one PR per area). When the feature is OFF, `can()` reproduces `isAdmin` exactly.
- The UI hides what the user cannot do, but the server is the authority. A hidden button is never the protection.

### 4.5 Assistant

`ToolCtx` gains the caller's `Principal`. `_inventory` and every tool apply `visible_device_ids` before formatting.
`topology_path` stops at hidden devices and reports "path continues outside your access". `find_mac_or_ip` follows
§ 3.1. Answers never confirm that a hidden object exists. The digest and correlation features (background,
system-wide) stay system-admin only.

### 4.6 WebSocket fan-out filter

- `Hub.broadcast(type, data, *, device_ids=…, group_ids=…, admin_only=…)`. Every call site (about 30, listed in
  § 1.5) passes the ids it concerns. A message without ids is treated as **system-wide**: only system
  administrators receive it while the feature is ON (fail closed).
- `_Client` stores the user's access map (version-stamped). The check is a set lookup per message.
- `group.status` with `status_counts`: for scoped clients, counts are recomputed over their visible devices when
  the roll-up changes. Optimisation: clients with an identical access map share one computation.
- Live syslog/trap topics: filtered by the message's `device_id`; unknown sources go to system admins only.

### 4.7 Background jobs

- **Reports** get `owner_user_id`. At run time the scheduler builds the owner's `Principal` **now** (not at
  creation) and intersects the report scope with it. If the owner is gone or has lost all access, the run is
  skipped with an event `report_skipped_owner_access`. Recipients get what the owner could see at that moment.
- **Kiosk screens** keep their own `scope_group_id`; created only by system administrators.
- **Notifications** are not user-scoped: a rule sends what its scope covers to its channels (the scope of a scoped
  rule was checked when it was saved).
- Engine, poller, ingest, discovery: unchanged (system context).

---

## 5. Directory integration

| Source | Team bound to | How membership is read | When |
|---|---|---|---|
| AD/LDAP (password login) | a group DN | for each LDAP-bound team: the existing nested test (`memberOf:…1941:=DN`). Optimisation: read `tokenGroups` once (AD computes the nested SIDs) and compare with the team's stored `objectSid`, falling back to per-group tests | every login (as the role today) |
| Kerberos SSO | same as LDAP | `lookup_sync` + the same team tests | every login |
| OIDC (Entra) | a `groups` value (object id) or an app-role value | same claim as `role_source` | every login |
| Local | — | picked in the UI | on change |

**Login rule changes** (only when the feature is ON):
- Today a directory user must be in the admin or viewer group (`not_in_group`). With the feature ON, being in
  **any** team bound to their directory group is enough: such a user is created as `scoped_only`, with no
  system-wide role.
- The admin/viewer group DNs keep mapping to the system-wide role exactly as today.
- **OIDC group overage** (more than ~200 groups) stays an error, as today. The recommendation in the UI is to use
  app roles: one app role per team.

**A directory group disappears or a user leaves it:**
- At the next login, membership is recomputed: lost teams lose their assignments for that user (audited). Sessions
  are ended when access was reduced (`token_version` bump, as role changes do today).
- Between logins, sessions stay valid at most `min(12 h, session_max_age_h)` (existing rule for directory users).
- A team whose group DN no longer resolves gets a warning badge ("directory group not found at last check") and is
  **not** deleted automatically. Its members are kept until their next login, when they drop out.
- Option (later): a periodic background sync of directory memberships for faster removal.

---

## 6. UX

### 6.1 Screens (Settings → *Users & access*)

The Users tab is split into four tabs, shown only when the feature is ON (when OFF, today's Users tab is unchanged):
1. **Users**: as today + columns "System role" and "Teams"; filter by team; user details show effective access.
2. **Teams**: list; create a team: name, source (Local / AD group / Microsoft group or app role), "Outside your
   access: use the default / hidden / read-only"; members (local) or directory group (with a "test with a user
   name" button that reuses the LDAP test path).
3. **Roles**: default roles (lock icon, "Duplicate") and custom roles, each with: plain-language summary, number
   of assignments, "New permissions available" badge. Buttons: *New role*, *Import roles*, *Export roles*.
4. **Access** (assignments): table *Who · Role · Where · Since · By*. "Grant access" dialog:
   (1) who: **team** (default) or "a single user";
   (2) where: tree picker (whole system / group / device);
   (3) role: a picker that shows the default roles as **cards** (one-line description, "includes …"), followed
   by custom roles, with a search box once there are more than six;
   (4) review: a summary sentence ("Security team will be **Scope administrators** of **Sites › Firewalls**
   and everything under it"), plus a warning if it adds nothing or widens an existing grant.

Plus **Settings → Access → Shared objects**: for each connection profile and channel, "usable by teams".

### 6.1a Role editor

```
┌ New role ─────────────────────────────────────────────────────────────┐
│ Name (English) [Firewall operators     ]  Name (Hebrew) [מפעילי חומות]  │
│ Description    [Ack + maintenance on firewalls                ]       │
│ Start from: ( ) empty  (•) preset [NOC ▾]  ( ) copy of role [Operator ▾]│
│ 🔍 [search permissions…]                        [Expand all] [Collapse]│
│ ▸ View (5/6)        ☑ See devices and sensors   ☑ See events  …         │
│ ▸ Operate (2/5)     ☑ Acknowledge alerts  ☑ Maintenance windows  ☐ …    │
│ ▸ Configure (0/7)                                                       │
│ ▸ Own (0/5)                                                             │
│ ▸ System-wide 🔒   (System administrator only — shown for reference)    │
│ ── Summary ────────────────────────────────────────────────────────────│
│ This role can see devices, events and logs in its scope, acknowledge   │
│ alerts and plan maintenance. It cannot change monitoring settings,     │
│ delete anything or see configuration files.                            │
│ ── Compared with Operator ─────────────────────────────────────────────│
│ − Pause/resume   − Check now   − Back up now                           │
│                                              [Cancel] [Save role]      │
└────────────────────────────────────────────────────────────────────────┘
```

- **Grouped checkboxes** by area. A tri-state on the area header ticks the whole area. Each line has a plain
  label, a one-line help text (in the user's language) and the API key in small monospace (for script writers).
- **Search** filters lines by label, help text or key, in both languages.
- **Dependencies:** ticking a line ticks what it implies, with a short note ("also turned on: See devices"). A
  needed line cannot be unticked while a dependant is ticked; its tooltip says "needed by …".
- **Presets** (§ 2.5a) fill the boxes; nothing is linked to the preset afterwards.
- **Plain-language summary**, generated from the set: what it can do, then what it cannot (always mentions delete,
  configuration files and system settings when they are absent).
- **Diff** against the role it was copied from (`copied_from`), or against any role chosen in a dropdown.
- **Save of a role in use**: "This change affects 3 teams and 41 users on 5 scopes", with the added/removed lines.
- **Delete**: disabled while the role is in use. The dialog lists "Used by" (team/user → scope, with links) and
  offers *Archive* instead.
- **Default roles** open in the same editor, read-only, with a *Duplicate* button.
- **"New permissions available"**: new lines are highlighted with a "New in 1.x" chip; buttons *Add selected* and
  *Not needed*.
- **Phone:** areas become accordions; the summary and diff move to a sticky bottom sheet.

### 6.2 "Access" tab on a group / device page

Visible to system administrators (and to delegates, if delegation is on). Lists everyone with access here and
**why**:

> **Dana Levi** — Scope administrator · inherited from group *Firewalls* via team *Security team* (AD group
> `CN=SecTeam,…`) · also Viewer system-wide via her system role

Buttons: "Grant access here" (prefilled scope), "Remove" (on direct assignments here; inherited rows link to their
source). A "Check a permission" box answers "Can Dana delete devices here?" with yes/no and the chain of reasons.

### 6.3 "View as …" preview

A system administrator picks a user (or team) and the UI switches to a read-only preview using that principal's
capability map. The server enforces it with a header `X-Netmon-View-As` honoured only for system administrators
and for GET requests. A banner shows "Viewing as Dana — read-only preview", with an exit button. Audited
(`access.view_as`).

### 6.4 Empty states

- A scoped user with no visible objects: "You don't have access to any devices yet. Ask your administrator." plus
  the list of their teams.
- Access tab with nobody: "Only system administrators have access here."
- Teams list empty: an explanation and two buttons (Create local team / Use a directory group).
- Custom roles empty: "The default roles cover most needs. Create your own role to pick exact permissions."

### 6.5 Phone layout

The role picker is a vertical card list. Access tables become stacked cards (who / role / where). The explanation
line wraps. The tree picker is a full-screen sheet. RTL: chevrons and path separators (`›`) are mirrored by the
existing direction utilities.

### 6.6 Vocabulary (English / Hebrew)

| English UI label | Hebrew | Notes |
|---|---|---|
| Users & access | משתמשים והרשאות | tab |
| Team | צוות | |
| Role | תפקיד | a named set of permissions |
| Permission | הרשאה | one line in the catalogue |
| Default role | תפקיד מובנה | shipped, read-only |
| Custom role | תפקיד מותאם | |
| Duplicate | שכפול | |
| New permissions available | הרשאות חדשות זמינות | |
| System administrator | מנהל מערכת | today's admin |
| Scope administrator | מנהל תחום | "administrator of this group/device" |
| Administrator of all devices | מנהל כל הרכיבים | system-scope Scope administrator |
| Editor | עורך | changes monitoring settings |
| Operator | מפעיל | handles alerts |
| Viewer | צופה | today's viewer |
| Scope | תחום | |
| Whole system | כל המערכת | |
| Access (assignment) | שיוך הרשאה | |
| Grant access | מתן הרשאה | |
| Outside your access | מחוץ לתחום שלך | |
| Hidden / Read-only | מוסתר / קריאה בלבד | |
| Inherited from … via … | בירושה מ… דרך … | |
| View as … | תצוגה בתור… | |
| Shared with teams | משותף עם צוותים | |
| Archive | העברה לארכיון | |

---

## 7. Migration and compatibility

- **Upgrade:** migration `00NN_scoped_access` only **adds** tables and nullable columns, and inserts the four
  default roles (their permission sets are re-synced from code at every start). `users.role` is untouched. No
  assignment rows are created. The feature setting `feature_scoped_access_enabled` = false. Result: identical behaviour, and every
  test of today's matrix still passes.
- **Turning the feature ON with no teams:** still identical. Admins are system administrators (the derived
  system-wide assignment), viewers are viewers on the whole system. Access changes only when someone creates
  teams/assignments.
- **Turning it OFF again:** today's behaviour instantly. `scoped_only` users **cannot sign in** while OFF (message:
  "Your access depends on team-based permissions, which are turned off") because they have no role in today's
  model. Falling back to viewer would widen their access. Assignments are kept for when it is turned on again.
- **Rollback (downgrade migration):** drops the new tables and columns. `scoped_only` users are set
  `is_active=false` first (fail closed: never widen). Audit lines with new actions stay as text.
- **API compatibility:** existing routes keep their paths and shapes. New fields are additive (`access` in `/me`,
  `owner_user_id` in reports, `scope_kind/scope_id` in alert rules, optional token limits). A script with an
  admin token of a system administrator sees no difference. Error bodies keep the `{"error":{"code",…}}` shape.
- **Tokens:** existing tokens keep `role`. Their effective access = min(token role, owner's effective access).

---

## 8. Security review

### 8.1 Privilege-escalation paths and mitigations

| Path | Mitigation |
|---|---|
| Use a shared credential at an attacker-controlled address (create device / change host / choose profile) | profiles shared per team (default none); `credential_out_of_scope` on re-pointing inherited credentials; optional per-team address ranges (§ 3.2) |
| SSRF through device address or HTTP-sensor URL edits | the existing egress guard (`services/security.py`: link-local/metadata always blocked, loopback opt-in) applies to every role; optional per-team address ranges also bound sensor targets |
| Edit a shared profile, template, channel webhook, global rule | global permissions; never in a scoped role, default or custom |
| Exfiltrate via channels | scoped rules may only target channels shared with the team; channel configuration never shown |
| Config backup download leaking organisation-wide secrets | `scoped_config_content=redacted` by default; Scope admin only |
| Assistant answering about hidden objects | tools filtered by principal; no existence confirmation |
| Report e-mails | report data = owner's current visibility at run time; recipients are free-form as today (they only receive what the owner could see). Option: allowed recipient domains |
| Moving an object out of someone else's scope / into one's own | move needs rights on both ends (§ 3.3) |
| Re-parenting a dependency to learn an outside device's status | parents within scope only (default) |
| Token with more than the owner | intersection at every request |
| Custom role combining permissions into an escalation, or containing a system-wide one | system-wide keys rejected (`permission_not_grantable`); closure enforced; credential, egress and scope-root guards apply to every role regardless of its permissions |
| Editing a role one holds, to widen it | only system administrators edit roles; delegates cannot edit roles at all |
| Importing a roles file with a hidden widening | import is a preview + explicit apply, system administrators only, never assigns, rejects system-wide keys |
| Self-granting | only system administrators manage access (delegation off by default; when on, only roles that are a subset of the delegate's own permissions, never to themselves or their own teams, § 3.5) |
| Directory group rename / reuse | teams bind to DN **and** objectSid/object id when available; a mismatch disables the binding with a warning |
| Stale WebSocket after a change | sockets closed on access change; filter version-stamped |

### 8.2 IDOR on id-based routes

Every route with an id resolves the object, finds its device/group, and calls `policy.require`. Child ids are
checked against the parent in the path (for example `/api/devices/{device_id}/config/versions/{version_id}` must
verify that the version belongs to that device). Objects without a tree position (rules, windows, reports, report
runs) resolve their scope from their own columns. The generated test in § 4.3 covers all of them.

### 8.3 404 vs 403

- **Hidden** object (not visible to the user): `404 not_found`, the same body as a non-existent id. No existence
  oracle.
- **Visible but not allowed** (read-only outside, or missing permission inside): `403 forbidden` with code
  `insufficient_access` and `details: [{"permission": "inventory.edit"}]`, so the UI can explain.
- Global permission missing: `403 forbidden` (as today).
- Counts, search, autocomplete and validation errors never mention hidden objects. For example, "name already
  exists" in a hidden sibling group is answered generically: uniqueness is per parent and the parent is in scope,
  so this does not arise for creations inside the scope.

### 8.4 Audit

§ 3.10. New actions: `access.grant`, `access.revoke`, `access.change`, `team.create/update/delete`,
`team.member_add/remove`, `team.member_sync`, `role.create/update/duplicate/archive/delete/review/import/export`, `access.share_profile`,
`access.share_channel`, `access.settings`, `access.denied`, `access.view_as`.

### 8.5 Tests

- Matrix test feature OFF = today (every route, admin vs viewer vs token).
- Route-declaration test (§ 4.3).
- Generated IDOR test per scoped route, hidden and read-only modes.
- Catalogue tests: one test per permission (allowed with it, denied without it, dependency closure), default-role sets frozen by a snapshot test, export/import round-trip.
- Resolution tests: union across teams, raise-deeper, no-lower, visibility "any read-only wins".
- WebSocket: a scoped client receives no message about a hidden device (all message types).
- Assistant tools under a scoped principal.
- Report run with owner access reduced between creation and run.
- Directory: membership change at login, missing group, overage.
- E2E (Playwright, both languages, phone width): grant team access, view-as, a scoped admin's day, empty states.

---

## 9. API and data-model sketch

### 9.1 Tables (migration `00NN_scoped_access`, `down_revision` = the head at implementation time)

```sql
CREATE TABLE roles (                      -- default (shipped) and custom roles
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  key varchar(48) NULL UNIQUE,            -- 'viewer','operator','editor','scope_admin' for defaults; NULL for custom
  builtin boolean NOT NULL DEFAULT false, -- true = read-only, re-synced from code at startup
  name_en varchar(64) NULL, name_he varchar(64) NULL,   -- at least one; defaults take labels from i18n
  description text NOT NULL DEFAULT '',
  copied_from_id integer NULL REFERENCES roles(id) ON DELETE SET NULL,
  delegable boolean NOT NULL DEFAULT false,
  archived_at timestamptz NULL,
  catalogue_version_seen integer NOT NULL DEFAULT 0,
  created_by integer NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (builtin = (key IS NOT NULL)), CHECK (name_en IS NOT NULL OR name_he IS NOT NULL OR builtin));
CREATE UNIQUE INDEX ux_roles_name_en ON roles (lower(name_en)) WHERE name_en IS NOT NULL;
CREATE UNIQUE INDEX ux_roles_name_he ON roles (lower(name_he)) WHERE name_he IS NOT NULL;
CREATE TABLE role_permissions (           -- stores the closure (implied permissions included)
  role_id integer REFERENCES roles(id) ON DELETE CASCADE,
  permission varchar(48) NOT NULL,        -- catalogue key; validated by the application (catalogue is code)
  PRIMARY KEY (role_id, permission));
CREATE TABLE teams (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name varchar(128) NOT NULL, description text NOT NULL DEFAULT '',
  source text NOT NULL CHECK (source IN ('local','ldap','oidc')),
  directory_ref varchar(1024) NULL,       -- DN or claim value
  directory_sid varchar(184) NULL,        -- objectSid / object id when known
  outside_visibility text NOT NULL DEFAULT 'inherit' CHECK (outside_visibility IN ('inherit','hidden','read_only')),
  allowed_cidrs cidr[] NOT NULL DEFAULT '{}',
  last_directory_check_at timestamptz NULL, directory_missing boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX ux_teams_name ON teams (lower(name));
CREATE TABLE team_members (team_id integer REFERENCES teams(id) ON DELETE CASCADE,
  user_id integer REFERENCES users(id) ON DELETE CASCADE,
  origin text NOT NULL CHECK (origin IN ('manual','directory')), synced_at timestamptz NULL,
  PRIMARY KEY (team_id, user_id));
CREATE TABLE access_assignments (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  team_id integer NULL REFERENCES teams(id) ON DELETE CASCADE,
  user_id integer NULL REFERENCES users(id) ON DELETE CASCADE,
  role_id integer NOT NULL REFERENCES roles(id) ON DELETE RESTRICT,   -- a role in use cannot be deleted
  scope_kind text NOT NULL CHECK (scope_kind IN ('system','group','device')),
  group_id integer NULL REFERENCES groups(id) ON DELETE CASCADE,
  device_id integer NULL REFERENCES devices(id) ON DELETE CASCADE,
  effect text NOT NULL DEFAULT 'allow' CHECK (effect IN ('allow')),   -- 'deny' later
  delegated boolean NOT NULL DEFAULT false,
  created_by integer NULL, created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((team_id IS NULL) <> (user_id IS NULL)),
  CHECK ((scope_kind='group') = (group_id IS NOT NULL) AND (scope_kind='device') = (device_id IS NOT NULL)));
CREATE UNIQUE INDEX ux_access_assignment ON access_assignments
  (COALESCE(team_id,0), COALESCE(user_id,0), role_id, scope_kind, COALESCE(group_id,0), COALESCE(device_id,0));
CREATE TABLE connection_profile_teams (profile_id integer REFERENCES connection_profiles(id) ON DELETE CASCADE,
  team_id integer REFERENCES teams(id) ON DELETE CASCADE, PRIMARY KEY (profile_id, team_id));
CREATE TABLE notification_channel_teams (channel_id integer REFERENCES notification_channels(id) ON DELETE CASCADE,
  team_id integer REFERENCES teams(id) ON DELETE CASCADE, PRIMARY KEY (channel_id, team_id));
ALTER TABLE users ADD COLUMN scoped_only boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN outside_visibility text NOT NULL DEFAULT 'inherit';
ALTER TABLE api_tokens ADD COLUMN scope_kind text NULL, ADD COLUMN scope_id integer NULL,
  ADD COLUMN max_role_id integer NULL REFERENCES roles(id) ON DELETE SET NULL;
ALTER TABLE reports ADD COLUMN owner_user_id integer NULL REFERENCES users(id) ON DELETE SET NULL;  -- NULL = system (existing reports)
ALTER TABLE alert_rules ADD COLUMN scope_kind text NULL, ADD COLUMN scope_id integer NULL;           -- NULL = today's semantics
```

Notes:
- **The catalogue lives in code** (`netmon/authz/catalogue.py`: keys, area, labels, help texts in both languages,
  implies-graph, system-wide flag, version, aliases/splits). `role_permissions` stores keys. At startup:
  1. default roles are re-synced from code (insert missing rows, rewrite their permission sets);
  2. aliases and splits are applied to custom roles (same rights as before);
  3. unknown keys (only possible after a downgrade of the code) are ignored when evaluating and kept in the row,
     so re-upgrading restores them.
- A token whose `max_role_id` points to an archived role keeps working (archive ≠ delete).
- The deletion of a group or device cascades to its assignments (audited as `access.revoke` with
  `reason=object_deleted`).
- Existing reports have `owner_user_id NULL` = system-owned: visible to system administrators, and to scoped users
  only when shared (Q10).

### 9.2 Settings

| Key | Default | Meaning |
|---|---|---|
| `feature_scoped_access_enabled` | false | the toggle |
| `scoped_outside_visibility` | `hidden` | system default (D1) |
| `scoped_show_ancestor_names` | true | path-only ancestors in hidden mode |
| `scoped_config_content` | `redacted` | `redacted` / `full` / `none` |
| `scoped_repoint_shared_credentials` | false | § 3.2 |
| `scoped_profiles_all_teams` / `scoped_channels_all_teams` | false | § 3.2 option (b) |
| `scoped_delegation` | false | § 3.5 |
| `scoped_audit_read` | false | § 3.10 |
| `audit_access_denied` | true | § 3.10 |
| `scoped_assistant` | false | Q8 |
| `access_version` | 0 | cache invalidation (internal) |
| `catalogue_version_notified` | 0 | which release's "new permissions" notice was shown (internal) |

### 9.3 Endpoints (system administrator — `access.manage` — unless noted)

| Endpoint | Purpose |
|---|---|
| `GET/POST /api/teams`, `GET/PATCH/DELETE /api/teams/{id}` | teams |
| `GET/PUT /api/teams/{id}/members` | local members (directory teams: read-only list) |
| `POST /api/teams/{id}/directory-test` `{username}` | is this user in the bound group? |
| `GET /api/permissions` (any signed-in user) | the catalogue: keys, area, labels, help, implies, system-wide flag, `catalogue_version`, `new_since` |
| `GET /api/roles` (any signed-in user: names + summaries; admins: + usage counts) | default + custom roles |
| `POST /api/roles` `{name_en,name_he,description,permissions[],copied_from_id?}` | create (server adds implied permissions, rejects system-wide keys with `422 permission_not_grantable`) |
| `GET/PATCH /api/roles/{id}` | read / edit (`409 role_builtin` for defaults) |
| `POST /api/roles/{id}/duplicate` | copy any role into a new custom role |
| `POST /api/roles/{id}/archive`, `/unarchive` | hide from new assignments |
| `DELETE /api/roles/{id}` | `409 role_in_use` with `details: [{team_id|user_id, scope}]` while assigned |
| `GET /api/roles/{id}/usage` | who uses this role, where |
| `POST /api/roles/{id}/review` `{accept: [keys], dismiss: [keys]}` | "new permissions available" |
| `GET /api/roles/export` → `netmon-roles.json`; `POST /api/roles/import?dry_run=1` | export / import (preview, then apply) |
| `GET/POST /api/access`, `DELETE /api/access/{id}` | assignments (filters: team, user, role, group, device); delegates allowed per § 3.5 |
| `GET /api/access/explain?user_id=&device_id=` / `&group_id=` [`&permission=`] | effective permissions + the chain of reasons per permission |
| `GET /api/groups/{id}/access`, `GET /api/devices/{id}/access` | the Access tab |
| `PUT /api/connection-profiles/{id}/teams`, `PUT /api/notification-channels/{id}/teams` | sharing |
| `GET /api/auth/me` (any user) | + `access` capability map |

Error codes: `insufficient_access` (403), `credential_out_of_scope` (403), `scope_root_protected` (409),
`role_builtin` (409), `role_in_use` (409), `permission_not_grantable` (422), `delegation_exceeds_own` (403),
`self_assignment` (403), `assignment_no_effect` (200 with a warning field, not an error), `last_admin` (409,
existing), `feature_disabled` (409, existing), `scoped_only_feature_off` (401 at login).

---

## 10. Slicing into PRs / releases

### 10.1 The slices

| # | Slice | Delivers | Tests | Effort |
|---|---|---|---|---|
| S0 | **Authorization layer + catalogue, no behaviour change** | `netmon.authz` with the full catalogue (keys, implies, system-wide flag, version), every route declares a permission, inline `role == "admin"` checks moved, route-enumeration test, OFF-matrix test, frontend `can()` replacing `isAdmin` (same answers) | matrix + enumeration; vitest for `can()` | **L** (283 routes, 46 frontend files; mechanical but wide) |
| S1 | **Teams + default roles at system scope** | tables, toggle, Teams / Roles (default roles read-only) / Access screens, local + directory teams, system-scope assignments with the four default roles (Operator and Editor are new powers system-wide), audit | resolution (union), directory login, audit, E2E | M |
| S2 | **Scoped viewing** | group/device scopes for viewing; visibility hidden/read-only; filtered lists, counts, search, events/logs/flows, topology stubs; **WebSocket filter**; 404 policy; report owner + run-time scope | generated IDOR (read routes), WebSocket per message type, reports | L |
| S3 | **Scoped writes for every permission** | ack, pause, maintenance, edit, delete, templates apply, profile use + sharing, `credential_out_of_scope`, scoped alert rules (`scope_kind`), event rules, config content (redacted), move rules, Access tab + explanation, view-as | generated IDOR (write routes), escalation tests § 8.1, E2E security-team scenario | L |
| S4 | **Role editor (custom roles)** | create/duplicate/edit/archive/delete-guard, grouped checkboxes + search + presets + summary + diff, usage view, "new permissions available", export/import | per-permission allow/deny, closure, delete guard, import preview, upgrade with a new permission (fixture catalogue v+1) | **M** |
| S5 | **Delegation (option)** | `access.delegate`, subset rule, self-assignment guard, delegable roles | escalation tests | S |
| S6 | **Assistant and discovery for scoped users (options)** | principal-aware tools, `scoped_assistant`; shared discovery profiles + import into scope | tool tests, discovery import | M |
| S7 | **Later options** | explicit deny / stop inheritance, periodic directory sync, scoped audit read | — | M each |

**Default roles first, role editor second — but in the same release train, and S4 can start in parallel with S2.**
- The default roles need no editor, and they unblock S2/S3 testing with fixed, well-known permission sets.
- The editor is pure UI + CRUD on top of the catalogue S0 already defines. It does not depend on S2/S3 code, only on
  the catalogue and the `roles` table (S1).
- Shipping the editor before scoped writes (S3) would let organisations build roles whose permissions do nothing
  yet. So S4 is **released** with or after S3, even if it is developed earlier.

Effort: default roles (part of S1) ≈ **S** on top of teams; role editor (S4) ≈ **M**; the catalogue itself
(part of S0) ≈ **S**, but it is the part that needs the most care, because it is a contract.

### 10.2 Staged options

- **Option A — "Operator first" (recommended).** S0 → S1 (release: teams + system-wide Operator/Editor; immediate
  value for NOCs, low risk) → S2 (scoped viewing) → S3 + S4 (scoped writes + role editor, including the owner's
  security-team case) → S5/S6 by demand. Each release is useful on its own, and the riskiest part (filters +
  WebSocket) lands before scoped writes.
- **Option B — "Owner's case first".** S0 → S1+S2+S3+S4 in one release. The security-team scenario and custom roles
  come sooner; one large, high-risk release; harder to review.
- **Option C — "Scoped viewer first, then everything".** S0 → S1 → S2, release, then S3+S4. Like A, but holds
  Operator-at-scope back until the editor is ready.

### 10.3 Risks

- **S0 width:** a missed route equals a hole. Mitigated by the enumeration test, which makes it impossible to merge
  an undeclared route.
- **Catalogue churn:** a badly cut catalogue forces splits later. Mitigated by the stability rules (§ 2.3) and by
  cutting along what the code already separates (one permission per route group).
- **Custom-role foot-guns** (for example `inventory.edit` without `credentials.use` still lets a role re-point a
  device using inherited credentials): `credential_out_of_scope` applies to every role, whatever permissions it
  has.
- **WebSocket fan-out cost** with many scoped clients: shared computation per identical access map; measured with
  5,000 devices × 50 clients in the perf test.
- **Count leaks** in places nobody remembers (badges, tooltips, CSV exports): the per-surface checklist in § 3.1
  becomes QA's checklist.
- **Directory edge cases** (overage, renamed groups) cause support load: clear errors and the "test with a user
  name" button.
- **Overlap with the in-flight branches** (alert rules, connection profiles, topology) means merge churn: S0 should
  start right after a release cut.

### 10.4 Roadmap proposal (for the roadmap owner to place)

"Scoped permissions" as one roadmap item with stages: 1.10 = S0 (no visible change), 1.11 = S1 (teams + default
roles system-wide), 1.12 = S2, 1.13 = S3 + S4 (role editor); S5/S6 by demand. Total for the owner's case ≈
3×L + 2×M.

---

## 11. Options and open questions for the owner (each with a recommendation)

| # | Decision | Options | Recommendation |
|---|---|---|---|
| Q1 | Default for "outside the scope" when the organisation has not chosen | hidden / read-only | **hidden** (protections on by default); one switch to change |
| Q2 | The default roles | Viewer, Operator, Editor, Scope administrator (+ System administrator) / fewer / more | **these four**; anything else is a custom role |
| Q3 | Default roles read-only with "Duplicate", or editable with "Reset" | read-only / editable | **read-only + Duplicate** (§ 2.4) |
| Q4 | May a custom role at **system** scope include selected system-wide permissions (e.g. `audit.read`, `kiosk.manage`)? | never (D3 as written) / a short allowlist | **never** for now; revisit per request (the catalogue already marks them) |
| Q5 | Resolution when several roles apply | union / highest role / nearest scope | **union**; a deeper assignment can add but not remove |
| Q6 | Explicit deny | later option / never | **later option** |
| Q7 | Shared connection profiles for scoped users | explicit sharing per team / all profiles / address ranges | **explicit sharing**, address ranges as an extra option |
| Q8 | Assistant for scoped users | system admins only / scoped users with filtered tools | **system admins only** at first; filtered option in S6 |
| Q9 | Config content for scoped roles that have `configbackup.content` | redacted / full / none | **redacted** |
| Q10 | Existing reports when the feature turns on | system-owned (system admins only) / visible to all viewers as today | **system-owned**, plus a "share with teams" action |
| Q11 | Discovery for scoped users | none / shared profiles / own scans in address ranges | **none** in the first scoped release; **shared profiles** later |
| Q12 | Delegation | off / on, limited to roles not stronger than one's own | available as an option, **off** by default |
| Q13 | Denied-attempt audit | on / off by default | **on**, rate-limited |
| Q14 | Offer "Administrator of all devices" (Scope administrator at system scope) | offer / don't | **offer** |
| Q15 | Directory users only in a team group (not in admin/viewer group) may sign in | yes when the feature is ON / no | **yes** (otherwise teams are useless for directory users) |
| Q16 | Role names in two languages | both fields / one name | **both fields, either optional** |
| Q17 | Release staging | A / B / C (§ 10.2) | **A** |

## Worked example (illustration only)

An organisation has: AD group `NetOps` (network team), AD group `SecOps` (security team), and a tree
`HQ › Firewalls › {Check Point A, Check Point B}`, `HQ › Switches`, `Branches › …`.

1. Turn on *Settings → Features → Scoped access*. Nothing changes yet.
2. Today's AD admin group is `NetOps`, so the network team stay **system administrators** (no action).
3. Create team **Security team**, source *AD group* `CN=SecOps,…`, outside visibility *read-only* (they want to see
   the topology around the firewalls).
4. Grant access: **Security team → Scope administrator → HQ › Firewalls**.
5. Share the SSH profile "Firewalls SSH" with Security team (so they can back up configs of new firewalls).
   Optionally give the team the address range `10.0.250.0/24`.
6. Create a channel "SecOps Teams" (system admin) and share it with Security team. The team then writes a scoped
   alert rule "Firewalls → SecOps Teams".

A SecOps member signs in with AD and sees:
- the whole tree read-only;
- full control of Firewalls: add a third Check Point, add sensors, pause, acknowledge, maintenance, download a
  redacted config, delete a decommissioned box;
- no Settings, Users, channels or profile editing.

If the organisation chose *hidden* instead, they see `HQ` as a path-only name, then Firewalls and its devices,
nothing else, and the dashboard counts only the firewalls.
