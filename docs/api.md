# NetworkMonitor — API Contract (Phase 1 + Phase 2a + Phase 2b-1 + Phase 2b-2 + Phase 2b-3 + Phase 3 + Phase 3b)

Items marked **[2a]** are the Phase 2a contract (discovery, device templates, `snmp_custom`/`snmp_disk`,
Telegram). The Phase 2a endpoints are specified in [§ Phase 2a](#2a-phase-2a-endpoints).
Items marked **[2b-1]** are specified in [§ Phase 2b-1](#2b-1-phase-2b-1-contract).
Items marked **[2b-2]** are specified in [§ Phase 2b-2](#2b-2-phase-2b-2-contract).
Items marked **[2b-3]** are specified in [§ Phase 2b-3](#2b-3-phase-2b-3-contract).
Items marked **[3]** are specified in [§ Phase 3](#3-phase-3-contract).
Items marked **[3b]** are specified in [§ Phase 3b](#3b-phase-3b-contract).
Items marked **[1.3]** (release 1.3: sensor impact, important ports, interface selection on template apply,
connected hosts / CSV on ports, LAG degraded, IRF) are specified in [§ Release 1.3](#13-release-13-contract).
Items marked **[1.3.1]** (IRF ports important, named value maps) are specified in
[§ Release 1.3.1](#131-release-131-contract).
Items marked **[premium]** (connected device kind per port, home network map, signed-in browsers) are specified in
[§ Premium UI additions](#premium-premium-ui-additions).
Items marked **[severity]** (alert severity: levels, mapping, overrides, filters, notification rule severities) are
specified in [§ Alert severity](#severity-alert-severity).
Items marked **[tree-move]** (moving devices and groups between groups, single and bulk) are specified in
[§ Moving devices and groups](#tree-move-moving-devices-and-groups).
Items marked **[profiles]** (release 1.6.0: connection profiles for SNMP and SSH credentials) are specified in
[§ Connection profiles](#profiles-connection-profiles).
Items marked **[if-noise]** (sensor event debounce and flapping collapse, noisiest sensors, important-port
criteria and per-port importance, apply-template port filters) are specified in
[§ Interface sensor event noise](#if-noise-interface-sensor-event-noise).
Items marked **[prefs]** (UI preferences stored in the account: `User.preferences`, `PATCH /api/auth/me`
`preferences`) are specified in [§ Account UI preferences](#prefs-account-ui-preferences).
Items marked **[grouping]** (release 1.8.0: per-device alert grouping, device incidents, grouping overrides, rule
grouping mode, incident notifications, pending-notification visibility) are specified in [§ Per-device alert grouping](#grouping-per-device-alert-grouping).
Items marked **[existing]** (release 1.8.0: existing problems when an alert rule is created or enabled — preview, summary,
notify as new) are specified in [§ Existing problems on rule create / enable](#existing-existing-problems-on-rule-create--enable).
Items marked **[scope]** (release 1.8.0: a rule's scope — all sensors, or chosen sensors / sensor types / groups /
devices; scope preview) are specified in [§ Multi-sensor rule scope](#scope-multi-sensor-rule-scope).
Items marked **[notif-log]** (release 1.8.0: the notification send log — every delivery attempt and every decision
not to send, per channel; summary; channel last send / last error) are specified in
[§ Notification send log](#notif-log-notification-send-log).
Items marked **[backup-report]** (release 1.8.0: one report per configuration backup run, alert on the first failed
backup) are specified in [§ One report per configuration backup run](#backup-report-one-report-per-configuration-backup-run).
Items marked **[ops]** (My operations: the operations panel, server-side bulk actions, background exports;
migration `0042`, provisional) are specified in [§ My operations](#ops-my-operations).
**Cross-reference (infrastructure line, branch `infra`; not yet released):** items marked **[teams-T]** (teams),
**[dash-D1]** (dashboard builder; it **changes the shared `/ws` contract additively**, see § [dash-D1] WebSocket) and
**[infra-F0]** (infrastructure foundations) are specified at the end of this file.

This file is the contract between the backend (`backend/netmon/schemas`) and the frontend
(`frontend/src/api/types.ts`). **Field names are exact.** For the table semantics see
[data-model.md](data-model.md).

## Conventions

- **Base path:** `/api`. The WebSocket is at `/ws`.
- **Bodies:** requests and responses are `application/json; charset=utf-8`. A mutating request with any other
  content type gets `415 unsupported_media_type`, except bodiless POSTs.
- **Timestamps:** ISO-8601 UTC with a `Z` suffix, e.g. `"2026-11-04T12:00:00Z"`. Request query timestamps are
  ISO-8601.
- **IDs:** integers. **Nulls:** a field is always present, and its value is `null` when there is no value.
  The API never omits a key.
- **Partial updates:** `PATCH` takes a subset of the create fields. `PUT` is used only for `/settings` (a
  partial merge, see below).
- **Auth roles:**
  - `public`: no auth needed.
  - `viewer`: any logged-in user.
  - `admin`: the admin role only. A viewer calling an admin endpoint gets `403 forbidden`.

### Pagination
Collection endpoints return an envelope:

```json
{ "items": [ ... ], "total": 137, "page": 1, "page_size": 100 }
```

Query parameters:

- `page`: ≥ 1, default 1.
- `page_size`: 1–1000, default 100.

Sort orders are fixed per endpoint and stated below.

### Error format
Every error response, including 404 on an unknown `/api` path, 405 and 422, has this shape:

```json
{ "error": { "code": "validation_error", "message": "Human readable (English)", "details": [ { "loc": ["body","interval_s"], "msg": "must be >= 10" } ] } }
```

`details` is `null` unless stated otherwise. The frontend translates by `code`, and shows `message` only as a
fallback.

| HTTP | code | When |
|---|---|---|
| 400 | `bad_request` | Malformed request |
| 400 | `group_cycle` | `parent_id` would create a cycle |
| 400 | `invalid_sensor_type` | The type is not supported, or the type changed on PATCH |
| 401 | `unauthenticated` | No cookie, or the token is invalid or expired |
| 401 | `invalid_credentials` | Login failed |
| 403 | `forbidden` | Role too low, or a cross-origin mutating request |
| 403 | `setup_required` | Any endpoint except `/api/setup/*`, `/api/health`, `/api/settings/public` and `/api/auth/*` while there are no users (this check runs before routing, so it also answers unknown `/api` paths) |
| 404 | `not_found` | |
| 409 | `conflict` | A unique name already exists (`details`: `[{"field":"name"}]`) |
| 409 | `setup_already_done` | `POST /api/setup` when users exist |
| 405 | `method_not_allowed` | The path exists but not with this method |
| 409 | `sensor_paused` | `POST /api/sensors/{id}/run` on a sensor that is paused (or whose device is disabled) |
| 503 | **[1.10.0]** `check_not_saved` | `POST /api/sensors/{id}/run`: the check ran but its result write gave up on a lock / statement timeout (`details: [{"reason": "lock_timeout" \| "statement_timeout"}]`; § [1.10.0] Poll robustness) |
| 409 | `last_admin` | You may not delete, demote or deactivate the last active admin, or yourself |
| 415 | `unsupported_media_type` | |
| 422 | `validation_error` | Pydantic validation. `details` is a list of `{loc, msg}`. |
| 429 | `rate_limited` | Login throttling: 10 failures per 5 minutes per (IP, username) |
| 502 | `snmp_error` | An SNMP enumeration or test against the device failed (`message` gives the reason) |
| 502 | `smtp_error` / `webhook_error` | A test notification failed |
| 502 | **[2a]** `telegram_error` | A Telegram test send failed. `message` = Telegram's `description` (e.g. `Bad Request: chat not found`), or the transport error. The bot token never appears in it. |
| 409 | **[2a]** `scan_running` | A discovery scan is already running (`details`: `[{"scan_id": 12}]`), or the action needs a finished scan |
| 409 | **[2a]** `scan_not_running` | Cancel on a scan that is not running |
| 422 | **[2a]** `too_many_hosts` | Discovery targets expand to more than 4096 hosts (`details`: `[{"count": 65534, "max": 4096}]`) |
| 500 | `internal_error` | |

### Secret fields
`snmp_credentials.community`, `snmp_credentials.v3_auth_key`, `snmp_credentials.v3_priv_key`,
`smtp.password`, **[2a]** telegram `config.bot_token`, and discovery `options.extra_communities` /
`options.extra_v3[].v3_auth_key` / `options.extra_v3[].v3_priv_key` are **write-only** (for every role, admins
included).

- **Responses:** the field is always `null`, and a sibling boolean reports whether a value is stored:
  - `community_set`
  - `v3_auth_key_set`
  - `v3_priv_key_set`
  - `password_set`
  - **[2a]** `bot_token_set`
  - **[2a]** discovery options: see [Scan options in the API](#scan-options-in-the-api).
- **Requests:**
  - omitted, or `null` → keep the stored value;
  - `""` → clear it;
  - any other string → replace it.
- The `*_set` keys are ignored on input.
- A new credentials object (create, or switching from inherit) without `community` gets the default
  `"public"` — **[1.7.0]** for v1/v2c only: a v3 object has no community and always reports
  `community_set: false` (a `"public"` stored by older versions is ignored).
- **HTTP sensor headers:** `config.headers` of `http` sensors is returned with real values to admins only.
  Viewers get the header names with every value replaced by `"********"`.

## Auth flow

- **Mechanism:** a JWT (HS256, signed with `secret.key`) in an **httpOnly cookie** named `netmon_session`.
  - Cookie attributes: `HttpOnly; SameSite=Strict; Path=/; Secure` (when https, see `NETMON_COOKIE_SECURE`).
  - `Max-Age`: 43200 (12 h).
  - No bearer tokens in Phase 1. The frontend never sees the token, and its `fetch` calls use
    `credentials: "same-origin"`.
- **JWT claims:** `sub` (the user id, as a string), `role`, `tv` (`token_version`), `iat`, `exp`; [1.4.1] also `sid`
  and `at` — a logout revokes the session server-side and every session has an absolute lifetime, see
  [[1.4.1] Auth](#141-auth--changed).
- **A token is valid only if all of these hold:**
  - the signature is OK and it has not expired;
  - the user exists and `is_active`;
  - `tv == users.token_version`.

  The role is always re-read from the DB.
- **Sliding renewal:** when less than 6 h of validity remain, any authenticated response re-sets the cookie with
  a fresh 12 h token.
- **CSRF:** SameSite=Strict, plus the JSON-only content type. On top of that, for `POST/PUT/PATCH/DELETE`, if an
  `Origin` header is present and its host:port differs from the request `Host` (or `X-Forwarded-Host` when the
  proxy is trusted), the API returns `403 forbidden`.
- **WebSocket:** the browser sends the same cookie on `/ws`.
- **SPA boot sequence:**
  1. `GET /api/setup/status`. If `setup_required` → wizard.
  2. Otherwise `GET /api/auth/me`. A 401 → the login page.
  3. Otherwise the app.

  On any 401 later on, the SPA redirects to login.

## Common object shapes

```ts
type Status = "up" | "warning" | "down" | "paused" | "unknown";
type StatusCounts = { up: number; warning: number; down: number; paused: number; unknown: number; total: number };

type User = { id: number; username: string; email: string | null; role: "admin" | "viewer";
  language: "en" | "he"; is_active: boolean; last_login_at: string | null; created_at: string };

type SnmpCredentials = { version: "v1" | "v2c" | "v3"; port: number; timeout_s: number; retries: number;
  community: null; community_set: boolean;               // write-only (see Secret fields)
  v3_username: string | null;
  v3_security_level: "noAuthNoPriv" | "authNoPriv" | "authPriv" | null;
  v3_auth_protocol: "MD5" | "SHA" | "SHA224" | "SHA256" | "SHA384" | "SHA512" | null;
  v3_auth_key: null; v3_auth_key_set: boolean;            // write-only (see Secret fields)
  v3_priv_protocol: "DES" | "AES128" | "AES192" | "AES256" | null;
  v3_priv_key: null; v3_priv_key_set: boolean };

type Group = { id: number; parent_id: number | null; name: string; description: string;
  snmp_credentials: SnmpCredentials | null;               // null = inherit
  sort_order: number; status: Status; status_counts: StatusCounts;  // recursive sensor counts
  created_at: string; updated_at: string };

type Device = { id: number; group_id: number; name: string; host: string; description: string;
  enabled: boolean; snmp_credentials: SnmpCredentials | null;      // null = inherit
  effective_snmp_source: "device" | "group" | "default";
  effective_snmp_group_id: number | null;                 // set when source = "group"
  sort_order: number; status: Status; status_counts: StatusCounts;
  created_at: string; updated_at: string };

type Channel = { key: string; unit: string; warning_min: number | null; warning_max: number | null;
  down_min: number | null; down_max: number | null; last_value: number | null;
  status: "up" | "warning" | "down" | "unknown" };

type Sensor = { id: number; device_id: number; device_name: string; group_id: number;
  name: string; type: SensorType; config: Record<string, unknown>; interval_s: number;
  enabled: boolean; status: Status; status_message: string;
  status_message_l10n?: L10n | null;   // ONTAP 9.12.1P5 round, finding 8: infra sensors only (below)
  status_message_code?: MessageCode;   // [1.11 F] only when the message is a system text (§ [1.11 F] Message codes)
  last_check_at: string | null; last_status_change_at: string | null;
  stuck?: true; stuck_since?: string;  // [1.10.0] only while not checked for N intervals (§ Poll robustness)
  primary_channel: string; channels: Channel[]; sort_order: number;
  created_at: string; updated_at: string };

type SensorType = "ping" | "snmp_system" | "snmp_cpu" | "snmp_memory" | "snmp_interface" | "http" | "tcp_port" | "dns"
  | "snmp_custom" | "snmp_disk";                         // [2a]

type Event = { id: number; time: string; kind: "status_change" | "notification" | "system" | "discovery"; // [2a] discovery
  sensor_id: number | null; device_id: number | null; group_id: number | null;
  sensor_name: string | null; device_name: string | null;
  old_status: Status | null; new_status: Status | null; message: string };
// `kind` = every value of data-model `events_kind_check`; later phases add values in their "Type changes"
// tables (e.g. [infra-S2] `"infra_vendor_event"`). Clients and consumers (filters, rules, exports,
// forwarding) treat an unknown kind generically: shown as text, never an error.

type CheckResult = { ok: boolean;          // false = the check failed (timeout, refused, ...)
  status: Status; message: string; duration_ms: number; checked_at: string;
  channels: { key: string; unit: string; value: number | null; status: "up" | "warning" | "down" | "unknown" }[] };
```

`channels` are always ordered as in the type definition ([data-model.md](data-model.md)). The frontend
translates channel names with the i18n key `channel.<key>`.

---

## Endpoints

### Health

**`GET /api/health`** (public, also before setup) — liveness/readiness only. **[security] changed:** the
answer has exactly one key, so an anonymous caller learns only whether the service is up:

- `200 {"status": "ok"}` — the process answers and the database is reachable;
- `503 {"status": "fail"}` — the database is unreachable (not ready). Being a non-2xx code, `curl -f`, the
  Docker/compose healthchecks (`urlopen`), the installers and the production `wait_healthy` treat it as not
  healthy (before this change it was `200` with `"status": "degraded"` and the full body).

**`GET /api/health/details`** (any signed-in user or API token, any role; `401 unauthenticated` otherwise)
— the runtime details that `/api/health` used to return publicly. Used by the Settings page subtitle
(version · database · mode · poller · sensors scheduled), `ops/status.sh` (optional token file), CI and E2E.
`status` here is still `"ok"` | `"degraded"`.

```json
{ "status": "ok", "version": "0.1.0", "database": "ok", "timescale": true, "poller": "running",
  "sensors_scheduled": 42, "uptime_s": 3600, "test_mode": false, "trgm": true,
  "ingest": {"trap": "disabled", "syslog_udp": "disabled", "syslog_tcp": "disabled",
             "netflow": "disabled", "ipfix": "disabled", "sflow": "disabled"},
  "flows_rollup": "cagg", "kerberos": "disabled", "assistant": "disabled" }
```

- `database`: `"ok"` | `"error"`.
- `poller`: `"running"` | `"stopped"`.
- **[2b-1]** `test_mode`: `true` only when `NETMON_TEST_MODE=1` (the test clock is enabled), else `false`.
- `trgm`, `ingest` ([2b-3]), `flows_rollup`, `kerberos` ([3]), `assistant` ([3b]): see the release sections
  below (they were added to `/api/health` then and now live here).
- The version is also sent to signed-in users in the WebSocket `hello`; it is never public.

### Setup

**`GET /api/setup/status`** (public) → `200 {"setup_required": true}`.

**`POST /api/setup`** (public, only when there are no users, else `409 setup_already_done`)

Request:

```json
{ "username": "admin", "password": "S3cret-pass", "email": null, "language": "he" }
```

- `password`: 8–128 characters.
- `language` (optional, default `"en"`): it also becomes `settings.default_language`.

The endpoint creates the admin, the group `{"name":"Default","parent_id":null}` and the default settings, then
sets the session cookie. Response `201`: `{"user": User}`.

### Auth

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/auth/login` | public | `{"username":"admin","password":"..."}` | `200 {"user": User}` + Set-Cookie. Errors: `401 invalid_credentials`, `429 rate_limited`. |
| `POST /api/auth/logout` | viewer | — | `204`. Clears the cookie (Max-Age=0). |
| `GET /api/auth/me` | viewer | — | `200 {"user": User}` |
| `GET /api/auth/sessions` **[premium]** | viewer (browser session only) | — | `200 {"items": BrowserSession[]}`: the caller's signed-in browsers. See [§ Signed-in browsers](#premium-signed-in-browsers). |
| `DELETE /api/auth/sessions/{id}` **[premium]** | viewer (browser session only) | — | `204`. Ends that session of the caller; `404 not_found` for an unknown or another user's id. |
| `PATCH /api/auth/me` | viewer | `{"email": "...", "language": "he", "preferences": {...}}` (any subset; **[prefs]** `preferences` is a partial object merged key by key, see [§ Account UI preferences](#prefs-account-ui-preferences)) | `200 {"user": User}` |
| `PATCH /api/auth/me/preferences` | viewer | **[1.9]** `{"preferences": {...}}`: a JSON merge patch of the caller's preferences (object values merge field by field), see [§ Account UI preferences](#prefs-account-ui-preferences) | `200 {"user": User}` |
| `POST /api/auth/change-password` | viewer | `{"current_password":"...","new_password":"..."}` | `204`. Increments `token_version` and re-issues the cookie. Wrong current password: `401 invalid_credentials`. |

### Users (admin)

| Method & path | Request | Response |
|---|---|---|
| `GET /api/users` | — | Page of `User`, sorted by `username` |
| `POST /api/users` | `{"username","password","email"?,"role","language"?}` | `201 User` |
| `GET /api/users/{id}` | — | `User` |
| `PATCH /api/users/{id}` | subset of `{"email","role","language","is_active","password"}` | `User`. A role/active/password change increments `token_version`. |
| `DELETE /api/users/{id}` | — | `204`. `409 last_admin` when deleting yourself or the last admin. |

### Tree (viewer)

**`GET /api/tree`**: the full hierarchy for the side tree, in a single call. It is not paginated.

- Groups, devices and sensors are each sorted by `sort_order, name`.
- `primary_value` is the `last_value` of the primary channel.

```json
{ "groups": [
  { "id": 1, "name": "Default", "parent_id": null, "status": "down",
    "status_counts": {"up":5,"warning":0,"down":1,"paused":0,"unknown":0,"total":6},
    "children": [ /* same shape, recursive */ ],
    "devices": [
      { "id": 3, "name": "core-sw", "host": "10.0.0.2", "enabled": true, "status": "down",
        "status_counts": {"up":2,"warning":0,"down":1,"paused":0,"unknown":0,"total":3},
        "sensors": [
          { "id": 7, "name": "Ping", "type": "ping", "enabled": true, "status": "up",
            "status_message": "", "primary_channel": "latency_ms", "primary_value": 1.8, "primary_unit": "ms",
            "last_check_at": "2026-11-04T12:00:00Z" } ] } ] } ] }
```

The top-level `groups` holds the root groups (`parent_id = null`).

**[tree-move]** `POST /api/tree/move` (admin) moves devices and groups into another group in one all-or-nothing
call; see [§ Moving devices and groups](#tree-move-moving-devices-and-groups).

### Groups

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/groups` | viewer | Query: `parent_id` (int, or `root`). Omitted = all groups. | Page of `Group`, sorted by `sort_order, name` |
| `POST /api/groups` | admin | `{"name":"Branch TLV","parent_id":1,"description":"","snmp_credentials":null,"sort_order":0}` (only `name` is required) | `201 Group` |
| `GET /api/groups/{id}` | viewer | — | `Group` |
| `PATCH /api/groups/{id}` | admin | Subset of the create fields. `"snmp_credentials": null` = inherit. | `Group` **+ `warnings: MoveWarning[]`** ([infra-S7], [§ tree-move](#tree-move-moving-devices-and-groups)). Can return `400 group_cycle`. |
| `DELETE /api/groups/{id}` | admin | — | `204`. **Cascades** to child groups, devices and sensors. The UI must confirm first. |

### Devices

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/devices` | viewer | Query: `group_id`, `status`, `q` (an ILIKE match on name or host) | Page of `Device`, sorted by `name` |
| `POST /api/devices` | admin | See below | `201 Device` |
| `GET /api/devices/{id}` | viewer | — | `Device` |
| `PATCH /api/devices/{id}` | admin | Subset of the create fields. `"enabled": false` pauses all of its sensors. | `Device` **+ `warnings: MoveWarning[]`** ([infra-S7], [§ tree-move](#tree-move-moving-devices-and-groups)) |
| `DELETE /api/devices/{id}` | admin | — | `204` (cascades to its sensors) |
| `GET /api/devices/{id}/snmp/interfaces` | admin | — | See below. A timeout or auth failure → `502 snmp_error`. |
| **[1.3]** `GET /api/devices/{id}/ports.csv` | viewer | — | Ports × connected MACs as CSV ([§ 1.3](#13-release-13-contract)) |
| **[1.3]** `GET /api/devices/{id}/apply-template/interfaces` | admin | Query `template_id` | Interface choices of the apply dialog ([§ 1.3](#13-release-13-contract)) |
| **[template-switch]** `GET /api/devices/{id}/apply-template/replaces` | admin | Query `template_id` | Sensors the template replaces on this device ([§ below](#template-switch-apply-template-sensors-the-template-replaces)) |

Create request:

```json
{ "group_id": 1, "name": "core-sw", "host": "10.0.0.2", "description": "", "enabled": true,
  "snmp_credentials": { "version": "v2c", "port": 161, "timeout_s": 2, "retries": 1, "community": "private",
    "v3_username": null, "v3_security_level": null, "v3_auth_protocol": null, "v3_auth_key": null,
    "v3_priv_protocol": null, "v3_priv_key": null },
  "sort_order": 0,
  "auto_sensors": ["ping"] }
```

- `snmp_credentials`: `null` = inherit. When an object is given, every field is optional, and the defaults are
  the ones in [data-model.md](data-model.md).
- `auto_sensors` (optional, create only): sensor types to create right away with default config. Only types
  that need no required config are allowed: `ping`, `snmp_system`, `snmp_cpu`, `snmp_memory`.

**SNMP interface enumeration** walks `ifTable`/`ifXTable` using the effective credentials. Response:

```json
{ "items": [
  { "if_index": 1, "name": "Gi0/1", "descr": "GigabitEthernet0/1", "alias": "uplink", "type": 6,
    "speed_bps": 1000000000, "admin_status": "up", "oper_status": "up", "mac": "00:11:22:33:44:55",
    "existing_sensor_id": null } ] }
```

- `admin_status` and `oper_status` are IF-MIB names: `up`, `down`, `testing`, `unknown`, `dormant`,
  `notPresent`, `lowerLayerDown`.
- `existing_sensor_id` is the id of an `snmp_interface` sensor of this device that follows this interface
  (lowest id), or null. **[1.10 fix]** A sensor follows the interface at its `config.if_index` when it has no
  `if_name` or the interface's ifName / ifDescr equals it; when the device renumbered its interfaces and
  exactly one interface answers the sensor's `if_name`, the sensor follows **that** interface instead (it is
  re-pointed there at its next poll, see data-model § `snmp_interface`). So a port that only took over an old
  sensor's ifIndex is not marked and can be added. The list stays in ifIndex order (the UI sorts by name).
- To add interfaces, the frontend issues one `POST /api/sensors` per selected interface, with
  `type: "snmp_interface"` and `config: {"if_index": n, "if_name": name}`.

### Sensor types (viewer)

**`GET /api/sensor-types`**: static definitions, the same as [data-model.md](data-model.md).

```json
{ "items": [
  { "type": "ping", "requires_snmp": false, "primary_channel": "latency_ms",
    "config_fields": [
      { "key": "count", "type": "int", "required": false, "default": 4, "min": 1, "max": 20, "options": null },
      { "key": "timeout_ms", "type": "int", "required": false, "default": 1000, "min": 100, "max": 10000, "options": null },
      { "key": "packet_size", "type": "int", "required": false, "default": 56, "min": 16, "max": 1472, "options": null } ],
    "channels": [
      { "key": "latency_ms", "unit": "ms", "warning_min": null, "warning_max": 100, "down_min": null, "down_max": 500 },
      { "key": "packet_loss_pct", "unit": "%", "warning_min": null, "warning_max": 10, "down_min": null, "down_max": 50 } ] } ] }
```

- `config_fields[].type` is one of `int`, `str`, `bool`, `enum` (with `options: [..]`), `int_list`,
  `str_nullable`, `int_nullable`, `headers` (an object of string to string), **[2a]** `float` (`min`/`max` may
  be fractional).
- **[2a]** The list also contains `snmp_custom` and `snmp_disk` ([data-model.md](data-model.md)). For
  `snmp_custom` the listed channel `value` has `unit: ""`; the real unit is the sensor's `config.unit`, and
  `Sensor.channels[].unit` already carries it.
- The frontend translates field labels with the i18n key `sensorConfig.<type>.<key>`.

### Sensors

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/sensors` | viewer | Query: `device_id`, `group_id` (recursive), `status`, `type`, `q` (name) | Page of `Sensor`, sorted by `device_name, sort_order, name`. A `status` filter returns the "worst first" order: severity desc, then `last_status_change_at` asc. |
| `POST /api/sensors` | admin | See below | `201 Sensor` |
| `GET /api/sensors/{id}` | viewer | — | `Sensor` |
| `PATCH /api/sensors/{id}` | admin | Subset of `{name, config, interval_s, enabled, sort_order, channels}` (**[1.3]** + `impact`). `type` cannot change. `config` is merged over the stored config. | `Sensor` |
| **[1.3]** `POST /api/sensors/bulk-impact` | admin | `{"sensor_ids": [7, 8], "impact": "warning"}` | `{"updated": n}` ([§ 1.3](#13-release-13-contract)) |
| `POST /api/sensors/bulk-delete` | admin | `{"sensor_ids": [7, 8]}` | `{"deleted": n}` ([§ Sensor bulk delete](#sensor-bulk-delete)) |
| `DELETE /api/sensors/{id}` | admin | — | `204` |
| `POST /api/sensors/{id}/run` | admin | — (no body) | `200 CheckResult`. Runs the check now and persists it (measurements, status, events, WS) like a scheduled run. Does not move the schedule. A paused sensor (or disabled device) → `409 sensor_paused`. **[1.10.0]** The result write gave up on a lock / statement timeout → `503 check_not_saved` (nothing stored). |
| `POST /api/sensors/test` | admin | `{"device_id":3,"type":"http","config":{...}}`. You may send `"host"` instead of `device_id`; a test against an unsaved device then uses `"snmp_credentials"` from the body. | `200 CheckResult`. Persists **nothing**. |
| `GET /api/sensors/{id}/history` | viewer | Query: `range` = `1h`\|`24h`\|`7d`\|`30d` (default `24h`), **or** `from` + `to` (ISO). Optional `channels=latency_ms,packet_loss_pct`. | See below |

Create request:

```json
{ "device_id": 3, "name": "Web", "type": "http",
  "config": { "url": "https://{host}/", "keyword": "Welcome" },
  "interval_s": 60, "enabled": true, "sort_order": 0,
  "channels": [ { "key": "response_time_ms", "warning_max": 800, "down_max": 3000 } ] }
```

- `interval_s` defaults to `settings.default_interval_s`.
- `name` defaults to the localized type name, sent by the frontend. If it is missing (and for `auto_sensors`),
  the backend uses an English default: `Ping`, `System`, `CPU Load`, `Memory`, `HTTP`, `DNS`, `TCP <port>`, and
  `"<if_name>"` (or `Interface`) for interfaces.

**Channels in requests** hold threshold overrides only:

- Each entry is `{key, warning_min?, warning_max?, down_min?, down_max?}`.
- An unknown key → `422`.
- A threshold key that is present (including `null`) overwrites the stored value. A key that is absent keeps it.

**History**

- The bucket size is chosen from the span:

  | span ≤ | bucket |
  |---|---|
  | 1 h | 60 s |
  | 24 h | 300 s |
  | 7 d | 1800 s |
  | 30 d | 7200 s |
  | longer | `span / 400`, rounded up to a whole minute |

- Buckets with no data are **omitted**. The frontend draws gaps where `t` jumps by more than 2 × `bucket_s`.

```json
{ "sensor_id": 7, "from": "2026-11-03T12:00:00Z", "to": "2026-11-04T12:00:00Z", "bucket_s": 300,
  "channels": [
    { "key": "latency_ms", "unit": "ms",
      "points": [ { "t": "2026-11-03T12:00:00Z", "avg": 1.9, "min": 1.2, "max": 4.1 } ] } ] }
```

`t` is the bucket start.

**Sensor events:** `GET /api/sensors/{id}/events` returns the same as `/api/events?sensor_id={id}`.

### Events (viewer)

**`GET /api/events`**

- Query parameters:
  - `sensor_id`, `device_id`, `group_id` (recursive);
  - `kind`;
  - `status` (matches `new_status`);
  - `since`, `until` (ISO).
- Response: a page of `Event`, sorted by `time DESC, id DESC`.

### Dashboard (viewer)

**`GET /api/dashboard`**

```json
{ "sensor_counts": {"up":40,"warning":1,"down":2,"paused":3,"unknown":0,"total":46},
  "device_counts": {"up":10,"warning":1,"down":1,"paused":0,"unknown":0,"total":12},
  "group_count": 4,
  "recent_events": [ /* Event × up to 20, kind=status_change, newest first */ ],
  "problem_sensors": [ /* Sensor × up to 20, status down then warning, longest-in-state first */ ] }
```

**[1.8.1]** `problem_count` (integer, additive): the exact number of sensors in `down` or `warning` that are not
acknowledged — the same filter as `problem_sensors` (from [2b-1] on: not acknowledged), without its limit of 20; any
size. Use it for headline counts ("155 need attention"); `problem_sensors` itself is unchanged (at most 20).

### Notification channels (admin)

| Method & path | Request | Response |
|---|---|---|
| `GET /api/notification-channels` | — | Page of `NotificationChannel`, sorted by name |
| `POST /api/notification-channels` | `{"name":"Ops mail","type":"email","enabled":true,"config":{"to":["ops@example.com"]}}` | `201 NotificationChannel` |
| `GET /api/notification-channels/{id}` | — | `NotificationChannel` |
| `PATCH /api/notification-channels/{id}` | Subset (`type` cannot change). `config` is replaced as a whole. | `NotificationChannel` |
| `DELETE /api/notification-channels/{id}` | — | `204` |
| `POST /api/notification-channels/{id}/test` | — | `200 {"ok": true, "message": "sent"}`. On failure: `502 smtp_error` / `webhook_error` / **[2a]** `telegram_error`. |

The `NotificationChannel` shape:

```json
{ "id": 1, "name": "Ops hook", "type": "webhook", "enabled": true,
  "config": { "url": "https://hooks.example.com/x", "headers": {}, "verify_tls": true, "timeout_s": 10 },
  "created_at": "...", "updated_at": "..." }
```

#### Webhook payload
The alert engine sends a `POST` with `Content-Type: application/json` and `User-Agent: NetworkMonitor/<version>`.
A 2xx response counts as success. Any other response, or a timeout, writes a `notification` event, with no retry
in Phase 1.

```json
{ "event": "sensor.status_changed", "event_id": 991, "time": "2026-11-04T12:00:00Z",
  "old_status": "up", "new_status": "down", "message": "Host unreachable",
  "sensor": { "id": 7, "name": "Ping", "type": "ping" },
  "device": { "id": 3, "name": "core-sw", "host": "10.0.0.2" },
  "group":  { "id": 1, "name": "Default" },
  "rule":   { "id": 2, "name": "All down" },
  "url": "http://netmon.local:8080/sensors/7" }
```

- `url` is null when `public_base_url` is unset.
- A test send uses `"event": "test"`, with `old_status`, `new_status` and `rule` set to null and `sensor` /
  `device` / `group` set to null.

**Email:** the subject is `[NetworkMonitor] DOWN: core-sw / Ping`, in `settings.default_language`. The email has
a plain-text body and an HTML body with the same fields as the webhook payload.

### Alert rules (admin)

| Method & path | Request | Response |
|---|---|---|
| `GET /api/alert-rules` | Query: `sensor_id` (int, or `global`) | Page of `AlertRule`, sorted by name |
| `POST /api/alert-rules` | `{"name":"All down","sensor_id":null,"on_statuses":["down","up"],"delay_s":120,"enabled":true,"channel_ids":[1,2]}` | `201 AlertRule` |
| `GET /api/alert-rules/{id}` | — | `AlertRule` |
| `PATCH /api/alert-rules/{id}` | Subset. `channel_ids` replaces the whole set. | `AlertRule` |
| `DELETE /api/alert-rules/{id}` | — | `204` |

The `AlertRule` shape:

```json
{ "id": 2, "name": "All down", "sensor_id": null, "sensor_name": null, "on_statuses": ["down","up"],
  "delay_s": 120, "enabled": true, "channel_ids": [1,2], "created_at": "...", "updated_at": "..." }
```

`channel_ids` must be non-empty, and each id must exist (otherwise `422`).

**[scope]** `sensor_id` is kept for compatibility; a rule's coverage is its `scope` (all sensors, or chosen sensors /
types / groups / devices), see [§ Multi-sensor rule scope](#scope-multi-sensor-rule-scope).

### Settings

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/settings` | admin | — | `Settings` |
| `PUT /api/settings` | admin | Any subset of the top-level keys. `smtp` is merged field by field, and the secret rules apply to `password`. | `Settings`. A change to `retention_days` re-applies the Timescale retention policy. |
| `POST /api/settings/smtp/test` | admin | `{"to": "me@example.com"}` | `200 {"ok": true, "message": "sent"}`, or `502 smtp_error` |
| `GET /api/settings/public` | public | — | `{"default_language": "he"}`, used by the login and setup pages |

The `Settings` shape:

```json
{ "smtp": { "host": "smtp.example.com", "port": 587, "security": "starttls", "username": "netmon",
            "password": null, "password_set": true, "from_address": "netmon@example.com", "from_name": "NetworkMonitor" },
  "retention_days": 90, "event_retention_days": 365, "default_interval_s": 60,
  "default_language": "en", "public_base_url": null }
```

---

## WebSocket `/ws`

- **Connecting:** the client connects to `ws(s)://<host>/ws`, and the cookie authenticates it.
  - With no valid session, the server accepts and then closes immediately with code **4401**.
  - During setup, it closes with **4403**.
  - An open socket is closed with **4401** when its user's session is revoked (deactivated, deleted, role or
    password changed by an admin). After the user's own password change (the browser already holds the new
    cookie), it is closed with **4000**: the client just reconnects.
  - If an `Origin` header is present and does not match `Host` (same rule as the CSRF check), it closes
    with **1008**.
- **Who receives what:** every authenticated client receives every message (no subscriptions in Phase 1). Both
  viewers and admins receive messages. **[2a] Exception:** `discovery.*` messages go only to sockets whose user
  had role `admin` at connect time (a role change closes the socket with 4401, so this stays correct).
- **Frames:** text frames carrying JSON `{"type": string, "ts": ISO, "data": object}`.

**Server → client messages:**

| type | data | When |
|---|---|---|
| `hello` | `{"user": User, "version": "0.1.0", "timescale": true}` | Right after connect |
| `sensor.update` | `{"id":7,"device_id":3,"status":"up","status_message":"","last_check_at":"...","status_changed":false,"channels":[{"key":"latency_ms","value":1.8,"status":"up"}]}` | After every check, scheduled or run-now |
| `event.created` | `Event` | After an event is written |
| `device.status` | `{"id":3,"status":"down","status_counts":StatusCounts}` | The device's rollup status or counts changed |
| `group.status` | `{"id":1,"status":"down","status_counts":StatusCounts}` | Sent for every ancestor group whose rollup changed |
| `config.changed` | `{"entity":"group"\|"device"\|"sensor"\|"alert_rule"\|"notification_channel"\|"discovery_profile","id":7,"action":"created"\|"updated"\|"deleted"}` | After any successful mutation through the API. The client should invalidate its queries (e.g. `/api/tree`). **[2a]** adds `discovery_profile`. **[1.9]** adds `{"entity":"settings","id":0,"action":"updated"}` after a `PUT /api/settings` that changed a value (open Settings pages refetch; a form with unsaved edits keeps them and shows "another admin saved"). |
| **[2a]** `discovery.progress` | see [Discovery WS messages](#discovery-websocket-messages) | **Admins only** |
| **[2a]** `discovery.result` | see below | **Admins only** |
| **[2a]** `discovery.finished` | see below | **Admins only** |
| `pong` | `{}` | Reply to the client's `ping` |
| **[ws-burst]** `resync` | `{"reason":"overflow","dropped":512}` | Frames for this socket were dropped (see [Outbox, coalescing and `resync`](#ws-burst-outbox-coalescing-and-resync)). The client refetches everything it shows. Only to the socket concerned |

**Client → server:** `{"type":"ping"}`. Anything else is ignored.

**Keepalive and reconnect:**

- The server sends WS ping frames every 30 s.
- On close the client reconnects with backoff (1 s, 2 s, 5 s, then 10 s max), except after 4401, which sends it
  to login.
- After a reconnect the client refetches `/api/tree` and `/api/dashboard`. **[ws-burst]** It refetches every
  live query it shows (tree, dashboard, devices, sensors, events, incidents, logs, …), as on `resync`.

#### [ws-burst] Outbox, coalescing and `resync`

Improvement of existing behaviour (no toggle). Every socket has its own outbox: frames wait there until the
socket has taken the previous one. Before, a socket with 1 000 waiting frames was closed with **1008** — frames
broadcast in one event-loop tick cannot drain, so a dependency cascade of more than 500 child sensors (one
`sensor.update` and one `event.created` each) closed every open screen.

- **Coalescing.** These frame types carry the whole latest state of one entity; while a frame of the same type
  and entity still waits in the outbox, a new one **replaces it** (latest wins). It takes the waiting frame's
  place when only state frames were queued after that one; when any other frame (an event, a reply) was queued
  after it, the waiting frame is removed and the new one queued at the end. So a newer state never overtakes an
  event sent before it (`sensor.ack`, `event.created` with its severity): every state frame arrives between the
  same two events it was sent between:

  | type | entity key | why it may be coalesced |
  |---|---|---|
  | `sensor.update` | `data.id` | full status, message, last check and channel values. `status_changed` stays `true` (with that frame's `ts`) when the later frame did not change the status again |
  | `device.status`, `group.status` | `data.id` | full rollup status and counts |
  | `sensor.severity` | `data.id` | the current severity |
  | `sensor.pending` | `data.id` | the current pending notification (or `null`) |
  | `device_incident.updated` | `data.id` | the whole incident; clients refetch it anyway |
  | `config_backup.update` | `data.device_id` | the device's whole backup status |
  | `discovery.progress` | `data.scan_id` | absolute counters of the scan |

  Every other frame is an event in itself and is never coalesced or reordered: `event.created`, `event.updated`,
  `sensor.ack` (an acknowledge is an action of a person), `config.changed`, `maintenance.changed` (entered / left
  lists), `topology.*`, `ports.updated`, `discovery.result` / `discovery.finished`, the `*.batch` / `syslog.repeats`
  log frames, `assistant.*`, `notification_log.created`, the replies (`hello`, `pong`, `subscribed`) and the rest.
- **Bound.** At most `ws_queue_max_frames` (setting, default 10 000) frames wait per socket. When one more does
  not fit, the socket is **not** closed: the waiting coalescable frames are dropped; if the events left would
  still fill more than half the outbox they are dropped as well (so overflows are at least half an outbox apart
  and never rescan a full outbox frame after frame); then one `resync` frame is queued behind what is kept, and
  the new frame after it. A socket never has more than one `resync` waiting, and never more than
  `ws_queue_max_frames` + 1 frames. Nothing is dropped without a `resync` arriving after it.
- **`resync` on the client:** refetch every live query it shows (not one-off probes, previews or searches the user
  ran), mark the view as catching up ("Catching up…" next to the connection state) until the refetch is done. A
  burst of `resync` frames costs at most one refetch plus one more. Frames after the `resync` are applied as
  usual. A client that does not know `resync` ignores it (older clients: the next reconnect refetches).
- **Stuck consumer.** A send to one socket that makes no progress for `ws_send_timeout_s` (setting, default
  30 s) closes that socket with **1008**; the client reconnects (back-off above) and refetches.
- Routing is unchanged: a frame reaches exactly the sockets it reached before (admin-only, per user, topics).
  `resync` goes only to the socket whose outbox overflowed and carries no data of any entity.
- Kiosk sockets (`/ws/kiosk`) have no outbox: they get the debounced `kiosk.refresh` as before.

---

## [2a] Phase 2a endpoints

All shapes follow the Phase 1 conventions (always-present keys, `null` for no value, error envelope, pagination
envelope where stated). New TypeScript types:

```ts
type DeviceClass = "router" | "switch" | "access_point" | "printer" | "nas" | "server" | "workstation" | "unknown";
type ScanStatus = "running" | "completed" | "cancelled" | "failed";
type L10n = { en: string; he: string };

type ScanOptions = {
  ping: boolean; ping_timeout_ms: number;
  snmp: boolean; snmp_port: number | null; snmp_timeout_s: number;
  extra_communities: null; extra_communities_count: number;        // write-only list
  extra_v3: ExtraV3Out[]; extra_v3_count: number;
  tcp: boolean; tcp_ports: number[]; tcp_timeout_ms: number;
  dns: boolean };
type ExtraV3Out = { v3_username: string;
  v3_security_level: "noAuthNoPriv" | "authNoPriv" | "authPriv";
  v3_auth_protocol: "MD5" | "SHA" | "SHA224" | "SHA256" | "SHA384" | "SHA512" | null;
  v3_auth_key: null; v3_auth_key_set: boolean;
  v3_priv_protocol: "DES" | "AES128" | "AES192" | "AES256" | null;
  v3_priv_key: null; v3_priv_key_set: boolean };

type DiscoveryProfile = { id: number; name: string; targets: string[]; group_id: number; options: ScanOptions;
  schedule_enabled: boolean; schedule_every_hours: number;
  notify_new_hosts: boolean; notify_channel_ids: number[];
  last_run_at: string | null; next_run_at: string | null; last_scan_id: number | null;
  created_at: string; updated_at: string };

type DiscoveryScan = { id: number; profile_id: number | null; profile_name: string | null;
  trigger: "manual" | "scheduled"; status: ScanStatus;
  group_id: number | null; targets: string[]; options: ScanOptions;   // secrets removed
  total_hosts: number; scanned_hosts: number; found_hosts: number; new_hosts: number;
  error: string | null; created_by: string | null;                  // username
  started_at: string; finished_at: string | null };

type DiscoveryResult = { id: number; scan_id: number; ip: string; hostname: string | null; mac: string | null;
  ping_ok: boolean; ping_rtt_ms: number | null;
  snmp_ok: boolean; snmp_version: "v1" | "v2c" | "v3" | null;
  snmp_credential: "group" | "extra" | null;                       // which credential answered
  sys_name: string | null; sys_descr: string | null; sys_object_id: string | null;
  open_ports: number[]; device_class: DeviceClass; vendor: string | null;
  suggested_template: string; existing_device_id: number | null; is_new: boolean;
  imported_device_id: number | null };

type DeviceTemplate = { id: string; name: L10n; description: L10n; requires_snmp: boolean; priority: number;
  match: { device_classes: DeviceClass[] | null; vendors: string[] | null; requires_snmp: boolean;
           any_open_ports: number[] | null }[];
  entries: TemplateEntry[] };
type TemplateEntry =
  | { kind: "sensor"; type: SensorType; name: L10n; config: Record<string, unknown>;
      channels: ChannelOverride[]; interval_s: number | null; probe: boolean }
  | { kind: "snmp_interfaces"; oper_up_only: boolean; exclude_if_types: number[];
      include_name_regex: string | null; exclude_name_regex: string | null; max: number; channels: ChannelOverride[] }
  | { kind: "snmp_table"; walk_oid: string; label_oid: string | null; label2_oid: string | null;
      percent_of_column: string | null; name: L10n; config: Record<string, unknown>;
      channels: ChannelOverride[]; max: number };
type ChannelOverride = { key: string; warning_min?: number | null; warning_max?: number | null;
  down_min?: number | null; down_max?: number | null };

type ApplyTemplateResult = { device_id: number; template_id: string;
  created: { sensor_id: number; name: string; type: SensorType }[];
  skipped: { name: string; type: SensorType;
             reason: "exists" | "probe_failed" | "snmp_error" | "max_reached" | "no_rows"; message: string }[] };
// [next] + truncated_tables: {oid, max_rows}[] (see "[next] Configurable ceilings")

type TelegramChannelConfig = { bot_token: null; bot_token_set: boolean; chat_id: string;
  parse_mode: "HTML" | null; disable_notification: boolean };
```

`NotificationChannel.type` becomes `"email" | "webhook" | "telegram"`.

### Sensors: new types

`POST /api/sensors` examples:

```json
{ "device_id": 3, "name": "Clients HomeWiFi (na)", "type": "snmp_custom",
  "config": { "oid": "1.3.6.1.4.1.41112.1.6.1.2.1.8.2", "value_type": "gauge", "unit": "clients",
              "multiplier": 1, "label": "HomeWiFi (na)", "percent_of_oid": null, "expected": null, "match": "equals" },
  "channels": [ { "key": "value", "warning_max": 40 } ] }
```

```json
{ "device_id": 5, "type": "snmp_disk", "config": { "storage_descr": "/" } }
```

- Default names when `name` is missing: `snmp_custom` → `label`, else `SNMP <oid>` (cut to 128);
  `snmp_disk` → `Disk <storage_descr>`.
- `POST /api/sensors/test` works for both types (it is what the form's "Test" button uses).

**`GET /api/devices/{id}/snmp/storage`** (admin): walks `hrStorageTable` with the effective credentials, for
the `snmp_disk` picker. Timeout/auth failure → `502 snmp_error`.

```json
{ "items": [
  { "index": 31, "descr": "/", "type": "fixed_disk", "size_bytes": 115964116992, "used_bytes": 6512238592,
    "existing_sensor_id": null } ] }
```

- `type`: `ram` (.2), `virtual_memory` (.3), `fixed_disk` (.4), `removable_disk` (.5), `network_disk` (.10),
  `flash` (.9), `other` (anything else). Sorted by `index`. The UI preselects `fixed_disk` rows and hides
  `ram`/`virtual_memory`.
- `size_bytes` / `used_bytes`: `number | null` — null when the agent does not report `hrStorageSize` /
  `hrStorageUsed` / `hrStorageAllocationUnits` for the row. The UI shows "—" and no usage bar then.
- `existing_sensor_id`: an `snmp_disk` sensor of this device whose `config.storage_descr` equals `descr`, or null.

### Notification channels: `telegram`

Create:

```json
{ "name": "Ops Telegram", "type": "telegram", "enabled": true,
  "config": { "bot_token": "<token from @BotFather>", "chat_id": "-1001234567890",
              "parse_mode": "HTML", "disable_notification": false } }
```

Response (`NotificationChannel`):

```json
{ "id": 4, "name": "Ops Telegram", "type": "telegram", "enabled": true,
  "config": { "bot_token": null, "bot_token_set": true, "chat_id": "-1001234567890",
              "parse_mode": "HTML", "disable_notification": false },
  "created_at": "...", "updated_at": "..." }
```

- Create without `bot_token` (or with `""`) → `422` (loc `["body","config","bot_token"]`).
- **PATCH:** for `telegram`, `config` is still replaced as a whole **except `bot_token`**, which follows the
  secret rules: omitted or `null` → keep, a new string → replace. `""` → 422 (a telegram channel always needs a
  token). `bot_token_set` on input is ignored.
- `chat_id` must be a string (a JSON number → 422, so negative ids never lose precision).

#### Telegram messages [2a]
- Request: `POST {NETMON_TELEGRAM_API_BASE}/bot{bot_token}/sendMessage` with JSON
  `{"chat_id": "...", "text": "...", "parse_mode": "HTML", "disable_web_page_preview": true, "disable_notification": false}`
  (`parse_mode` key omitted when null). Timeout 10 s. `NETMON_TELEGRAM_API_BASE` defaults to
  `https://api.telegram.org`.
- Success: HTTP 200 and body `{"ok": true, ...}`.
- Failure → `TelegramError(message)`:
  - Telegram answered `{"ok": false, "error_code": 400, "description": "Bad Request: chat not found"}` (any
    status) → message = `description` (e.g. `Unauthorized`, `Forbidden: bot was blocked by the user`,
    `Too Many Requests: retry after 5`).
  - Non-JSON response → `Telegram returned HTTP <status>`.
  - Timeout → `Telegram request timed out`. Other transport errors → their text.
  - Every message is passed through a scrubber that replaces the bot token with `***` (httpx errors include
    the URL). The `httpx`/`httpcore` loggers must not log request URLs at INFO (set them to WARNING), so the
    token never reaches the log.
- Test endpoint: `502 telegram_error` with that message. Alert sends: a `notification` event as for other channels.
- **Text** (language = `settings.default_language`, same labels as the email templates):
  - `parse_mode = "HTML"`: first line `<b>{subject}</b>`, then one line per row `<b>{label}:</b> {value}`
    (values HTML-escaped with `html.escape(v, quote=False)`), then `<a href="{url}">{link label}</a>` when
    `url` is set. Test: `<b>[NetworkMonitor] Test notification</b>` + the test body line.
  - `parse_mode = null`: `{subject}\n\n` + `text_body(...)` of the email template.
  - Truncated to 4096 characters (Telegram's limit) on a line boundary, with `…` appended.

### Discovery notification payload [2a]
When a scheduled scan of a profile with `notify_new_hosts = true` finishes (`completed`), has `new_hosts > 0`
and is not the profile's baseline run, the backend sends one notification per channel in
`notify_channel_ids` (enabled channels only). Failures write a `notification` event.
The `discovery` event itself is written for **every** completed, non-baseline scheduled scan with
`new_hosts > 0`, also when `notify_new_hosts = false`; only the notifications are opt-in. Webhook body:

```json
{ "event": "discovery.new_hosts", "event_id": 1203, "time": "2026-11-04T03:00:12Z",
  "old_status": null, "new_status": null,
  "message": "Discovery \"LAN\": 2 new hosts",
  "sensor": null, "device": null, "group": { "id": 1, "name": "Default" }, "rule": null,
  "profile": { "id": 2, "name": "LAN" }, "scan_id": 57,
  "hosts": [ { "ip": "10.0.0.5", "hostname": "brn3c2af4.lan", "device_class": "printer", "vendor": "brother" },
             { "ip": "10.0.0.9", "hostname": null, "device_class": "unknown", "vendor": null } ],
  "url": "http://netmon.local:8080/discovery/scans/57" }
```

- `event_id` is the id of the `discovery` event written for this scan. `hosts` lists at most 50 hosts (by IP);
  `message` always has the full count. `url` is null without `public_base_url`.
- For `status_change` payloads the new keys `profile`, `scan_id`, `hosts` are **not** added (Phase 1 payload
  unchanged).
- Email/Telegram subject: en `[NetworkMonitor] New hosts discovered: LAN (2)`, he
  `[NetworkMonitor] התגלו מארחים חדשים: LAN (2)`. Body: one line per host
  `10.0.0.5 — brn3c2af4.lan — printer — brother` (missing parts omitted), then `+N more` / `ועוד N` when
  truncated, then the link. Class names in he: router נתב/חומת אש, switch מתג, access_point נקודת גישה,
  printer מדפסת, nas NAS, server שרת, workstation תחנת עבודה, unknown לא ידוע.

### Device templates [2a]

| Method & path | Role | Response |
|---|---|---|
| `GET /api/device-templates` | viewer | `{"items": DeviceTemplate[]}`, sorted by `priority` desc. Not paginated. |
| `GET /api/device-templates/{id}` | viewer | `DeviceTemplate`. Unknown id → `404 not_found`. |
| `POST /api/devices/{id}/apply-template` | admin | Body `{"template_id": "opnsense"}`. `200 ApplyTemplateResult`. Unknown template → `422` (loc `["body","template_id"]`). |

Example item:

```json
{ "id": "unifi_ap", "name": { "en": "UniFi access point", "he": "נקודת גישה UniFi" },
  "description": { "en": "Ping, system, CPU, memory, uplink port and clients per SSID/radio",
                   "he": "פינג, מערכת, מעבד, זיכרון, פורט Uplink ולקוחות לכל SSID/רדיו" },
  "requires_snmp": true, "priority": 80,
  "match": [ { "device_classes": ["access_point"], "vendors": ["ubiquiti"], "requires_snmp": true, "any_open_ports": null } ],
  "entries": [
    { "kind": "sensor", "type": "ping", "name": { "en": "Ping", "he": "פינג" }, "config": {}, "channels": [],
      "interval_s": null, "probe": false },
    { "kind": "snmp_interfaces", "oper_up_only": true, "exclude_if_types": [24], "include_name_regex": "^eth0$",
      "exclude_name_regex": null, "max": 1, "channels": [] },
    { "kind": "snmp_table", "walk_oid": "1.3.6.1.4.1.41112.1.6.1.2.1.8", "label_oid": "1.3.6.1.4.1.41112.1.6.1.2.1.6",
      "label2_oid": "1.3.6.1.4.1.41112.1.6.1.2.1.9", "percent_of_column": null,
      "name": { "en": "Clients {label}", "he": "לקוחות {label}" },
      "config": { "value_type": "gauge", "unit": "clients" }, "channels": [], "max": 16 } ] }
```

Apply semantics ([data-model.md § Device templates](data-model.md#device-templates-built-in-code)):

- Entries are processed in order. Probes run with the device's effective SNMP credentials, through the
  poller semaphore, up to 4 at a time per device. The whole call has a 120 s budget; entries not reached in
  time are skipped with reason `probe_failed`, message `Timed out`.
- Created sensors get `interval_s` = the entry's value or `settings.default_interval_s`, are scheduled
  (`scheduler.upsert`), and use names in the caller's language.
- Works on disabled devices too (sensors are created, and stay `paused`); probes are still attempted.
- **Serialized per device:** apply-template and discovery import take a per-device lock, so two concurrent
  applies on one device never create duplicates (the later one reports `exists` for what the first created).
- **[1.10 fix] Table rows by label:** a re-apply matches the sensors of an `snmp_table` entry to the rows by their
  label, as the keep-in-sync does, and re-points a sensor whose row the device renumbered (`exists` with message
  `Followed its row`; audited as `repointed` in `device.apply_template`). A newer duplicate of a row that an earlier
  apply created is removed (in `removed`) when nobody changed it, else reported (`exists`, message `Duplicate of
  sensor #<id>, changed by a user: not removed`); a sensor that cannot follow its row: `exists`, message `Its row is
  at another index now, which another sensor keeps: not moved`. **[1.10 fix] A row deleted on the device** (its
  sensor's own unique label is no row's label in a walk read in full): the sensor is paused exactly as the
  keep-in-sync pauses a gone row (`enabled = false`, status message `No longer present on the device`,
  `state.template_sync_missing`; never deleted, history kept; [1.10 fix] the channels' last value is cleared, by the
  sync's pause too, so it shows no number that may be another row's), reported as `exists` with message `No longer present
  on the device: paused` (at every apply while the row stays gone) and audited as `paused`; the other sensors then
  follow their rows (also onto the gone sensor's index), and a row added at that index gets its own sensor. The same
  when the index now holds a row with another label (an SSID replaced by another one, or renamed, at the same index):
  the old sensor is paused, the new label gets its own sensor. When
  the row comes back, the paused sensor follows it and is resumed (`exists`, message `Present on the device again:
  resumed`, audited as `resumed`; only a pause of the sync or of an apply, never a user's). A table that was not
  read in full (no answer, timeout, no rows, cut at the row ceiling) pauses and moves nothing. A sensor changed
  during the apply -> `409 conflict` (nothing written). Response shape unchanged. Rules in data-model §
  "Idempotency".
- One `config.changed {"entity":"device","id":<id>,"action":"updated"}` is broadcast (no per-sensor messages).
- Example response:

```json
{ "device_id": 9, "template_id": "opnsense",
  "created": [ { "sensor_id": 101, "name": "CPU Load", "type": "snmp_cpu" },
               { "sensor_id": 102, "name": "igb0", "type": "snmp_interface" } ],
  "skipped": [ { "name": "Ping", "type": "ping", "reason": "exists", "message": "" },
               { "name": "Interfaces", "type": "snmp_interface", "reason": "max_reached", "message": "3 more interfaces not added (max 16)" } ] }
```

### Discovery [2a] (all endpoints: admin)

#### Scan options in the API
- Responses (`ScanOptions`): `extra_communities` is always `null` with `extra_communities_count`;
  each `extra_v3` entry has its keys `null` with `*_set` booleans; `extra_v3_count` = its length.
- Requests: every option key is optional (defaults in [data-model.md § Scan options](data-model.md#scan-options)).
  `extra_communities`: a list of strings. `extra_v3`: a list of objects with the real keys.
  `extra_communities_count`, `extra_v3_count` and `*_set` are ignored on input.
- **Profile PATCH** of `options` is a field-by-field merge over the stored options. For the two secret lists:
  key omitted or `null` → keep the stored list; a list (also `[]`) → replace the whole list (v3 keys must be
  given again).

#### Profiles

| Method & path | Request | Response |
|---|---|---|
| `GET /api/discovery/profiles` | — | Page of `DiscoveryProfile`, sorted by name |
| `POST /api/discovery/profiles` | see below | `201 DiscoveryProfile`. Duplicate name → `409 conflict`. |
| `GET /api/discovery/profiles/{id}` | — | `DiscoveryProfile` |
| `PATCH /api/discovery/profiles/{id}` | subset of the create fields | `DiscoveryProfile` |
| `DELETE /api/discovery/profiles/{id}` | — | `204`. Its scans stay (`profile_id` → null). A running scan of it keeps running. |
| `POST /api/discovery/profiles/{id}/run` | — (no body) | `202 DiscoveryScan` (`trigger: "manual"`). `409 scan_running` if any scan runs. |

Create request:

```json
{ "name": "LAN", "targets": ["192.168.1.0/24", "192.168.10.1-30"], "group_id": 1,
  "options": { "snmp_port": null, "extra_communities": ["monitor"], "tcp_ports": [22, 80, 443, 9100] },
  "schedule_enabled": true, "schedule_every_hours": 24,
  "notify_new_hosts": true, "notify_channel_ids": [4] }
```

- Only `name`, `targets`, `group_id` are required. `group_id` must exist (422).
- Targets are validated and the host count checked (`422 validation_error` / `422 too_many_hosts`) on create
  and on PATCH of `targets`.
- `notify_channel_ids`: each id must exist (422). `notify_new_hosts: true` with an empty list is allowed
  (no notifications are sent). The `discovery` event does not depend on these fields: it is written for every
  completed, non-baseline scheduled scan with new hosts (see below).
- Profile mutations broadcast `config.changed` with `entity: "discovery_profile"`.

#### Scans

| Method & path | Request | Response |
|---|---|---|
| `POST /api/discovery/scans` | `{"targets": [...], "group_id": 1, "options": {...}}` (`options` optional) | `202 DiscoveryScan` with `status: "running"`, `profile_id: null`. `409 scan_running` (details `[{"scan_id": n}]`), `422 too_many_hosts`, `422 validation_error`. |
| `GET /api/discovery/scans` | Query: `profile_id` | Page of `DiscoveryScan`, sorted by `id` desc |
| `GET /api/discovery/scans/{id}` | — | `DiscoveryScan` (use it for polling, e.g. every 2 s, when the WS is down) |
| `POST /api/discovery/scans/{id}/cancel` | — (no body) | `200 DiscoveryScan` with `status: "cancelled"` (and `finished_at` set), always within **5 s**: if in-flight probes have not stopped by then, the server records the scan as `cancelled` anyway and lets the task wind down in the background (results it still writes stay). `409 scan_not_running` otherwise. |
| `DELETE /api/discovery/scans/{id}` | — | `204` (results cascade). `409 scan_running` while it runs. |
| `GET /api/discovery/scans/{id}/results` | Query: `only_new` (bool), `hide_existing` (bool), `device_class` (csv), `q` (case-insensitive **literal** substring of ip text / hostname / sys_name: `%`, `_` and `\` in `q` are escaped, so they match themselves) | Page of `DiscoveryResult`, sorted by `ip` ascending (inet order). Allowed while running (partial). |
| `POST /api/discovery/scans/{id}/import` | see below | `200` import result. `409 scan_running` while the scan runs. |

Scan example response:

```json
{ "id": 57, "profile_id": null, "profile_name": null, "trigger": "manual", "status": "running",
  "group_id": 1, "targets": ["192.168.1.0/24"],
  "options": { "ping": true, "ping_timeout_ms": 1000, "snmp": true, "snmp_port": null, "snmp_timeout_s": 1,
               "extra_communities": null, "extra_communities_count": 1, "extra_v3": [], "extra_v3_count": 0,
               "tcp": true, "tcp_ports": [22, 23, 53, 80, 443, 445, 631, 3389, 8080, 8443, 9100],
               "tcp_timeout_ms": 1000, "dns": true },
  "total_hosts": 254, "scanned_hosts": 31, "found_hosts": 6, "new_hosts": 2,
  "error": null, "created_by": "admin", "started_at": "2026-11-04T12:00:00Z", "finished_at": null }
```

Result example:

```json
{ "id": 812, "scan_id": 57, "ip": "192.168.1.1", "hostname": "OPNsense.localdomain", "mac": null,
  "ping_ok": true, "ping_rtt_ms": 0.42, "snmp_ok": true, "snmp_version": "v2c", "snmp_credential": "group",
  "sys_name": "OPNsense.localdomain",
  "sys_descr": "FreeBSD OPNsense.localdomain 14.1-RELEASE-p5 FreeBSD 14.1-RELEASE-p5 stable/24.7-n267758-... amd64",
  "sys_object_id": "1.3.6.1.4.1.8072.3.2.8", "open_ports": [22, 53, 80, 443],
  "device_class": "router", "vendor": "opnsense", "suggested_template": "opnsense",
  "existing_device_id": null, "is_new": true, "imported_device_id": null }
```

`snmp_credential`: `"group"` when credential index 0 answered, `"extra"` for any extra community / v3 entry,
null when SNMP did not answer.

#### Import

Request:

```json
{ "group_id": 1,
  "items": [ { "result_id": 812, "template_id": "opnsense", "name": null },
             { "result_id": 815, "template_id": "unifi_ap", "name": "AP Office" } ] }
```

- `group_id` optional → the scan's `group_id` (422 when both are null or the group does not exist).
- `items`: 1–256 entries, unique `result_id`. `template_id` must be a known template (whole request → 422).
  `name` optional (1–128 chars).
- **Time budget:** the whole import has a **90 s** budget. Each item's template apply gets
  `min(120 s, time left)`; items not started before the budget runs out are not attempted and return
  `errors[]` entries with code `internal_error`, message `Import time budget exceeded; retry the remaining hosts`
  (`device_id: null`). The response is still `200`.
- For each item (processed with concurrency 8; the order of `created`/`errors` follows `items`):
  - The result must belong to this scan, else item error `not_found`.
  - If `existing_device_id` (computed now) is not null → item error `device_exists` (with `device_id`).
  - Create the device: `host` = the IP text, `name` = `name` or `sys_name` or `hostname` or the IP (trimmed,
    cut to 128), `description` = `sys_descr` (first 500 chars) or `""`, `enabled: true`.
  - **SNMP credentials** (when SNMP did not answer → `null`). Let `C` = the stored credential that answered
    (`discovery_scans.credentials[index]`) and `G` = the **import group's** current effective credentials
    (group chain → built-in default). If `C` is index 0 **and** `C` equals `G` comparing every field except
    `timeout_s` and `retries` (**`port` included**, as are version, community and all v3 fields) →
    `snmp_credentials = null` (inherit). Otherwise the device gets its own copy of `C` with `timeout_s = 2`,
    `retries = 1`. So importing into a different group than the scan's, or after the group's credentials
    changed, or with an `snmp_port` override, gives the device its own (working) credentials.
    **[profiles] 1.6.0:** this rule (and the profile link) applies only to items with `save_snmp: true`;
    omitted / `false` → `snmp_credentials = null` (inherit), see [§ \[profiles\] Discovery](#profiles-discovery).
  - Apply the template (same code as apply-template; ping is never probed).
  - Set `discovery_results.imported_device_id`.
  - Broadcast one `config.changed` `{"entity":"device","action":"created"}` per device.

Response `200`:

```json
{ "created": [ { "result_id": 812, "device_id": 21, "device_name": "OPNsense.localdomain", "template_id": "opnsense",
                 "sensors_created": 9,
                 "sensors_skipped": [ { "name": "Disk /volume1", "type": "snmp_disk", "reason": "probe_failed",
                                        "message": "Storage '/volume1' not found" } ] } ],
  "errors": [ { "result_id": 815, "code": "device_exists", "message": "A device with this host already exists",
                "device_id": 4 } ],
  "warnings": [] }
```

**[infra-S7]** `warnings: MoveWarning[]` as for the moves ([§ tree-move](#tree-move-moving-devices-and-groups)); the
created devices have no binding yet, so it is `[]` today.

`errors[].code` ∈ `not_found`, `device_exists`, `internal_error`; `device_id` is null except for `device_exists`.
For an unexpected failure the `message` is the fixed text `Internal error` (details only in the server log);
the only other `internal_error` message is the time-budget one above.

**Client recovery** (the request may outlive a reverse proxy's timeout, e.g. a `504` after 60 s, while the
server keeps importing): on a `5xx`/network error from `POST .../import`, the client does **not** retry blindly.
It refetches `GET /api/discovery/scans/{id}/results` (and the tree): rows with `imported_device_id` set were
imported (show them as done, linking to the device); rows still without it and without `existing_device_id`
stay selected so the user can import them again. Re-importing an already-imported row is harmless — it
returns `device_exists`.

#### Discovery WebSocket messages
Sent to admin sockets only.

| type | data | When |
|---|---|---|
| `discovery.progress` | `{"scan_id":57,"status":"running","total_hosts":254,"scanned_hosts":31,"found_hosts":6,"new_hosts":2}` | Right after a scan starts, then at most once per second while counters change |
| `discovery.result` | `{"scan_id":57,"result": DiscoveryResult}` | Each time a host is found (row written) |
| `discovery.finished` | `{"scan_id":57,"status":"completed"\|"cancelled"\|"failed","total_hosts":254,"scanned_hosts":254,"found_hosts":11,"new_hosts":3,"error":null}` | Once, when the scan ends |

The client should refetch `GET /api/discovery/scans/{id}` and the results after a reconnect or after
`discovery.finished`.

---

## [2b-1] Phase 2b-1 contract

Dependencies + `unreachable`, maintenance windows, acknowledge, escalation, fingerprinting / re-identify, HPE
templates, topology. Table semantics: [data-model.md § Phase 2b-1](data-model.md#2b-1-phase-2b-1-additions).
All Phase 1/2a conventions apply. Everything below is **additive**: new keys appear in existing responses,
existing keys keep their meaning (except `Status` gaining a value).

### [2b-1] Errors
| HTTP | code | When |
|---|---|---|
| 400 | `dependency_cycle` | A dependency change (device, group, device move, group move, bulk apply) would create a cycle. `details: [{"device_ids": [3, 7, 3]}]` |
| 409 | `not_acknowledgeable` | Acknowledge on a sensor whose status is not `down`/`warning` |
| 409 | `topology_refresh_running` | Refresh requested while one runs (`details: [{"refresh_id": 12}]`) |
| 400 | `link_not_manual` | PATCH of a discovered (lldp/cdp) link |

### [2b-1] Type changes
```ts
type Status = "up" | "warning" | "down" | "paused" | "unknown" | "unreachable";        // [2b-1] unreachable
type StatusCounts = { up: number; warning: number; down: number; paused: number; unknown: number;
  unreachable: number; total: number };                                              // [2b-1] unreachable

type Acknowledgement = { by: string | null;        // username snapshot
  at: string; comment: string; status: "down" | "warning" };

type Dependency = { mode: "inherit" | "none" | "device"; device_id: number | null; device_name: string | null;
  sensor_id: number | null; sensor_name: string | null };
type EffectiveDependency = { device_id: number; device_name: string;
  sensor_id: number | null; sensor_name: string | null;   // the resolved dependency sensor (null = whole device)
  source: "device" | "group"; group_id: number | null;    // group_id set when source = "group"
  parent_down: boolean };
type MaintenanceRef = { window_id: number; name: string; ends_at: string };

type DeviceIdentity = { device_class: DeviceClass; vendor: string | null; model: string | null;
  confidence: "high" | "medium" | "low"; classified_by: "snmp" | "fingerprint" | "ports" | "none";
  suggested_template: string; snmp_ok: boolean; sys_object_id: string | null; sys_descr: string | null;
  open_ports: number[]; fingerprint: Fingerprint | null; identified_at: string };
type Fingerprint = {
  http: { port: number; scheme: "http" | "https"; status: number | null; title: string | null; server: string | null;
          realm: string | null; markers: string[]; redirects: number; error: string | null }[];
  ssh: { port: number; banner: string | null } | null;
  telnet: { port: number; banner: string | null } | null };
```

- `Sensor` gains `acknowledgement: Acknowledgement | null`, `in_maintenance: boolean`.
- `Device` gains `dependency: Dependency`, `effective_dependency: EffectiveDependency | null`,
  `in_maintenance: boolean`, `maintenance: MaintenanceRef | null`, `identity: DeviceIdentity | null`.
- `Group` gains `dependency: Dependency` (`mode: "inherit"` at a root means none).
- `Event` gains `in_maintenance: boolean`; `kind` gains `"acknowledge" | "maintenance"`.
- `AlertRule` gains `escalation_after_s: number | null`, `escalation_channel_ids: number[]`,
  `repeat_every_s: number | null`.
- `Settings` gains `timezone: string` and `topology_refresh_min: number`.
- `DiscoveryResult` gains `fingerprint: Fingerprint | null`, `model: string | null`,
  `classified_by: "snmp" | "fingerprint" | "ports" | "none"`, `confidence: "high" | "medium" | "low"`.
- `ScanOptions` gains `fingerprint: boolean` (default true) and `fingerprint_timeout_ms: number`
  (default 2000, 500–5000).
- `DeviceTemplate.match[]` gains `enterprises: number[] | null`. `TemplateEntry` kind `snmp_table` gains
  `skip_zero: boolean`, `filters: {oid: string; in: number[] | null; not_in: number[] | null}[]`,
  `interval_s: number | null`.
- `config_fields[].type` gains `value_map`; `snmp_custom.value_type` gains `"enum"` with config keys
  `value_map: Record<string, {status: "up" | "warning" | "down"; text: string}>` and
  `value_map_default: "up" | "warning" | "down"`.
- Tree (`GET /api/tree`): devices gain `in_maintenance: boolean`, `parent_device_id: number | null`
  (effective); sensors gain `acknowledged: boolean`. `status_counts` include `unreachable`.

Query filters: `GET /api/sensors` and `GET /api/devices` accept `status=unreachable`; `GET /api/sensors`
gains `acknowledged` (bool). `GET /api/events` accepts `kind=acknowledge|maintenance` and gains
`in_maintenance` (bool).

### [2b-1] Dependencies

Device/group create and PATCH accept:

```json
{ "dependency": { "mode": "device", "device_id": 2, "sensor_id": null } }
```

- `mode` required in the object; `device_id` required for `device` and must exist (422,
  loc `["body","dependency","device_id"]`); `sensor_id` optional, must belong to `device_id` (422). For
  `inherit`/`none` the ids must be null (422). Omitted `dependency` on create = `{"mode":"inherit"}`.
- Device example response fragment:

```json
{ "dependency": { "mode": "inherit", "device_id": null, "device_name": null, "sensor_id": null, "sensor_name": null },
  "effective_dependency": { "device_id": 2, "device_name": "branch-gw", "sensor_id": 11, "sensor_name": "Ping",
                            "source": "group", "group_id": 4, "parent_down": false },
  "in_maintenance": false, "maintenance": null }
```

- A cycle → `400 dependency_cycle`. Devices/groups mutations broadcast `config.changed` as today.
- **Bulk apply** `POST /api/devices/dependencies` (admin):
  `{"items": [{"device_id": 5, "dependency": {"mode":"device","device_id":1,"sensor_id":null}}]}` (1–1000
  items, unique `device_id`). Atomic: all or nothing, cycles checked on the final state. `200 {"updated": [5, ...]}`.
  One `config.changed {"entity":"device","id":<id>,"action":"updated"}` per changed device.

### [2b-1] Acknowledge (admin)

| Method & path | Request | Response |
|---|---|---|
| `POST /api/sensors/{id}/acknowledge` | `{"comment": "Replacing PSU, ETA 14:00"}` (`comment` optional, ≤ 1000 chars) | `200 Sensor`. `409 not_acknowledgeable` unless the status is `down`/`warning`. Re-ack replaces the comment. |
| `DELETE /api/sensors/{id}/acknowledge` | — | `200 Sensor` (idempotent: not acknowledged → 200 unchanged, no event) |

Both write an `acknowledge` event (`event.created`) and broadcast `sensor.ack`. Viewers → `403 forbidden`.

```json
{ "acknowledgement": { "by": "admin", "at": "2026-11-05T09:12:00Z", "comment": "Replacing PSU", "status": "down" } }
```

### [2b-1] Maintenance windows

```ts
type MaintenanceWindow = { id: number; name: string; enabled: boolean;
  scope: "global" | "group" | "device"; group_id: number | null; group_name: string | null;
  device_id: number | null; device_name: string | null;
  kind: "once" | "weekly";
  starts_at: string | null; ends_at: string | null;                 // once
  weekdays: number[] | null; start_time: string | null;             // weekly: ISO 1=Mon..7=Sun, "HH:MM" local
  duration_min: number | null;                                      // weekly
  timezone: string;                                                 // settings.timezone, informational
  comment: string;
  active_now: boolean;
  occurrence_start: string | null; occurrence_end: string | null;   // current occurrence if active, else next; null = none left
  created_by: string | null; created_at: string; updated_at: string };
```

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/maintenance-windows` | viewer | Query: `scope`, `group_id`, `device_id`, `active` (bool), `include_past` (bool, default true) | Page of `MaintenanceWindow`, sorted: active first, then `occurrence_start` asc (nulls last), then `id` |
| `POST /api/maintenance-windows` | admin | see below | `201 MaintenanceWindow` |
| `GET /api/maintenance-windows/{id}` | viewer | — | `MaintenanceWindow` |
| `PATCH /api/maintenance-windows/{id}` | admin | subset; `scope`/`kind` changes must send the matching fields | `MaintenanceWindow` |
| `DELETE /api/maintenance-windows/{id}` | admin | — | `204` |
| `GET /api/maintenance-windows/{id}/occurrences` | viewer | Query `days` 1–90 (default 14) | `{"items":[{"start":"...","end":"..."}]}` (≤ 100, from now; a current occurrence is included) |
| `GET /api/maintenance/active` | viewer | — | `{"now":"...","windows": MaintenanceWindow[], "device_ids": number[]}` (devices currently covered) |

Create examples:

```json
{ "name": "Firmware night", "scope": "group", "group_id": 4, "kind": "once",
  "starts_at": "2026-11-10T22:00:00Z", "ends_at": "2026-11-11T02:00:00Z", "comment": "HPE firmware 16.11" }
```
```json
{ "name": "Weekly backup", "scope": "device", "device_id": 9, "kind": "weekly",
  "weekdays": [7], "start_time": "02:00", "duration_min": 90 }
```

- `enabled` defaults true, `comment` "". Validation (422 with loc): scope/id consistency (the other id must be
  null; the referenced group/device must exist), `once`: `starts_at < ends_at`, span ≤ 366 d, weekly fields
  null; `weekly`: `weekdays` 1–7 distinct non-empty, `start_time` `^([01]\d|2[0-3]):[0-5]\d$`, `duration_min`
  1–10080, once fields null. A `once` window entirely in the past is allowed (record).
- Mutations broadcast `config.changed {"entity":"maintenance_window",...}`; the tracker re-evaluates
  immediately (`maintenance.changed` follows when coverage changed).

### [2b-1] Escalation fields (alert rules)

```json
{ "name": "Core down", "sensor_id": null, "on_statuses": ["down","up"], "delay_s": 60, "enabled": true,
  "channel_ids": [1], "escalation_after_s": 900, "escalation_channel_ids": [4], "repeat_every_s": 3600 }
```

Defaults: `null`, `[]`, `null`. Validation in [data-model.md](data-model.md#2b-1-escalation-and-persistent-alert-state).
PATCH: `escalation_channel_ids` replaces the set; sending `escalation_after_s: null` also clears
`escalation_channel_ids`.

### [2b-1] Notification payload additions
Every sensor notification (webhook body; email/Telegram use the same data) gains three keys; the test payload
has them as `null`/`false`/`null`:

```json
{ "event": "sensor.escalation", "stage": "escalation", "after_maintenance": false,
  "problem_since": "2026-11-05T08:40:00Z", "...": "Phase 1 keys unchanged" }
```

| stage | `event` | Sent to | Subject en / he |
|---|---|---|---|
| `problem` | `sensor.status_changed` | rule channels | `[NetworkMonitor] DOWN: core-sw / Ping` (unchanged); after maintenance: `[NetworkMonitor] DOWN (after maintenance): …` / `… (לאחר תחזוקה)` |
| `recovery` | `sensor.status_changed` (`new_status: "up"`) | every channel in `notified_channel_ids` | unchanged |
| `escalation` | `sensor.escalation` | `escalation_channel_ids` | `[NetworkMonitor] ESCALATION DOWN: core-sw / Ping` / `[NetworkMonitor] הסלמה DOWN: …` |
| `reminder` | `sensor.reminder` | rule channels | `[NetworkMonitor] REMINDER DOWN: …` / `[NetworkMonitor] תזכורת DOWN: …` |

`event_id`, `old_status`, `new_status`, `message`, `time` refer to the status_change event that opened (or
changed) the problem — for `recovery`, to the `up` event (so `time` is the recovery time). `problem_since` is
always the **start of the problem**, also in `recovery` payloads (downtime = `time − problem_since`). Email/Telegram bodies gain a row "Problem since" / "בעיה מאז" (in `settings.timezone`).

### [2b-1] Dashboard
`GET /api/dashboard` gains:

```json
{ "problem_sensors": [ /* down/warning, NOT acknowledged (Phase 1 order) */ ],
  "acknowledged_sensors": [ /* Sensor × up to 20, acknowledged, down then warning, oldest ack first */ ],
  "acknowledged_count": 2,
  "unreachable_devices": [ { "id": 7, "name": "ap-2", "host": "10.0.1.20", "parent_device_id": 2, "parent_device_name": "branch-gw" } ],
  "maintenance": { "active_window_ids": [3], "device_count": 12 } }
```
`unreachable_devices`: devices whose rollup status is `unreachable`, up to 50, by name. `sensor_counts` /
`device_counts` include `unreachable`.

### [2b-1] Settings
- `timezone` (IANA, validated), `topology_refresh_min` (0 or 5–1440). A change of `topology_refresh_min`
  reschedules the topology loop; a change of `timezone` re-evaluates maintenance immediately.
- `POST /api/setup` accepts optional `"timezone"`; an invalid zone is **ignored** (the default — `TZ` if valid,
  else `UTC` — is stored, a warning is logged, setup succeeds), since the wizard sends the browser zone without
  a field to correct it. `PUT /api/settings` still answers 422 for an invalid zone. `GET /api/settings/public` gains
  `timezone` (viewers need it to render windows).

### [2b-1] Re-identify
**`POST /api/devices/{id}/identify`** (admin, no body): runs the discovery probe against `device.host`: SNMP
identity + subtree probes with the device's effective credentials (retries 0, 25 s SNMP budget), TCP connect
to the default discovery port list, fingerprinting, classification, template suggestion. No ping, no DNS. Total
budget 40 s. Stores the result in `devices.identity` and returns `200 DeviceIdentity`. Broadcasts
`config.changed` (device updated). Applying the suggested template is a separate call (existing
`apply-template`). Discovery import also fills `identity` from the result.

### [2b-1] Discovery fingerprinting
- Runs after the TCP probe for found hosts with open 80/443/8080/8443/22/23, when `options.fingerprint`.
  Each probe has `fingerprint_timeout_ms` (connect + read); all of a host's fingerprint probes run
  concurrently and share the scan's TCP connect semaphore (256).
- HTTP: `GET /` with `Host: <ip or target hostname>`, `User-Agent: NetworkMonitor/<version> (discovery)`,
  `Accept: text/html`, no cookies/credentials, TLS verification **off** (fingerprinting only; the TLS setting
  of sensors is unaffected), at most **2** redirects and only when the `Location` resolves to the **same host**
  (same IP literal or the same target hostname) on a port in {80, 443, 8080, 8443}; anything else stops (the
  last response is used). Body read is capped at **64 KiB** (streamed; the rest is discarded).
- SSH: connect, read one line (no client banner is sent). Telnet: connect, read (nothing sent).
- Results: `fingerprint` on the result row and the WS `discovery.result`.

### [2b-1] Topology

```ts
type TopologyNode =
  | { key: string; kind: "device"; device_id: number; name: string; host: string; group_id: number;
      status: Status; in_maintenance: boolean; device_class: DeviceClass | null;   // from identity
      x: number | null; y: number | null; in_filter: boolean }
  | { key: string; kind: "neighbor"; neighbor_id: number; name: string;          // sys_name, else chassis id
      chassis_id: string; mgmt_address: string | null; sys_descr: string | null;
      x: number | null; y: number | null; in_filter: true };
type LinkEnd = { node: string; device_id: number | null; neighbor_id: number | null;
  if_index: number | null; port: string;
  sensor_id: number | null;            // snmp_interface sensor of that device with this if_index
  sensor_status: Status | null; oper_status: number | null;     // last oper_status channel value (1 = up)
  in_bps: number | null; out_bps: number | null; in_util_pct: number | null; out_util_pct: number | null };
type TopologyLink = { id: number; source: "lldp" | "cdp" | "manual"; a: LinkEnd; b: LinkEnd;
  stale: boolean; missed_refreshes: number; first_seen: string; last_seen: string };
type TopologyRefresh = { id: number; trigger: "manual" | "scheduled"; status: "running" | "completed" | "failed";
  started_at: string; finished_at: string | null; devices_total: number; devices_ok: number;
  devices_failed: number; links_found: number; error: string | null };
```

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/topology` | viewer | Query: `group_id` (recursive), `include_stale` (bool, default true) | `{"nodes": TopologyNode[], "links": TopologyLink[], "last_refresh": TopologyRefresh \| null, "refresh_running": boolean}` |
| `POST /api/topology/refresh` | admin | — | `202 TopologyRefresh` (`running`). `409 topology_refresh_running`. |
| `GET /api/topology/links` | admin | Query: `device_id`, `source`, `stale` | Page of `TopologyLink`, sorted by `id` |
| `POST /api/topology/links` | admin | `{"a_device_id":1,"a_if_index":24,"a_port":"24","b_device_id":5,"b_neighbor_id":null,"b_if_index":null,"b_port":"uplink"}` | `201 TopologyLink` (`source: "manual"`). Exactly one of b ids (422); `a_port` defaults to the ifName of `a_if_index` when given. A port stored as the index default (or null) is **resolved when read** — `switch_ports.name`, else the `snmp_interface` sensor's `if_name`, else the index — so a link created before the first port-inventory run shows the name once the inventory exists. |
| `PATCH /api/topology/links/{id}` | admin | subset of the create fields | `TopologyLink`; discovered link → `400 link_not_manual` |
| `DELETE /api/topology/links/{id}` | admin | — | `204` (any source; a discovered one returns on the next refresh if still reported) |
| `DELETE /api/topology/links?stale=true` | admin | — | `200 {"deleted": n}` (removes all stale links; `stale=true` is required, else 422) |
| `PUT /api/topology/layout` | admin | `{"positions": [{"node": "d:12", "x": 120.5, "y": -40}]}` (1–5000; unknown keys ignored) | `204`. Upsert. |
| `DELETE /api/topology/layout` | admin | — | `204` (clears all positions → auto-layout) |
| `GET /api/topology/dependency-suggestions` | admin | Query `root_device_id` (optional) | see below |

Graph rules:
- With `group_id`: device nodes of the group subtree (`in_filter: true`) plus every node linked to them
  (`in_filter: false` for devices outside the group); only links touching an in-filter device.
- Discovered links identical (same endpoints and ports) to a manual link are omitted. Position = the layout
  row, else `null`.
- Node keys: `d:<device_id>`, `n:<neighbor_id>`.

Dependency suggestions response:

```json
{ "root_device_id": 1,
  "items": [ { "device_id": 5, "device_name": "sw-floor2", "suggested_parent_id": 1, "suggested_parent_name": "core-sw",
               "current": { "mode": "inherit", "device_id": null, "device_name": null, "sensor_id": null, "sensor_name": null },
               "effective_parent_id": null, "hops": 1 } ] }
```
Only devices reached from the root are listed (root excluded), sorted by `hops`, then name. Apply via
`POST /api/devices/dependencies`.

### [2b-1] Test clock (QA only)
With env **`NETMON_TEST_MODE=1`** only (otherwise the routes answer `404 not_found`):
`PUT /api/test/clock` (admin) `{"offset_s": 3600}` → `200 {"now": "...", "offset_s": 3600}`. It shifts
`rt.clock.now()` (used by the maintenance tracker, the alert loop, `active_now`/occurrences and the event times
written by those two components) and wakes both loops. `offset_s` −31536000…31536000; `0` resets. The poller,
JWT expiry and DB `now()` are not affected. Never enabled by installers or compose. When enabled, the server
logs a `WARNING` at startup ("NETMON_TEST_MODE is enabled: PUT /api/test/clock is available — never use this
in production"), writes the same text as a `system` event, and `GET /api/health/details` reports `"test_mode": true`.

### [2b-1] WebSocket additions

| type | data | When / who |
|---|---|---|
| `sensor.update` | unchanged shape; `status` may be `unreachable`; gains `"acknowledged": bool` | all |
| `sensor.ack` | `{"id":7,"device_id":3,"acknowledgement": Acknowledgement \| null}` | ack, unack, auto-clear; all |
| `maintenance.changed` | `{"active_window_ids":[3],"entered_device_ids":[9,10],"left_device_ids":[]}` | coverage changed (window boundary, CRUD, timezone change); all. Clients refetch tree/devices/sensors/dashboard. |
| `topology.updated` | `{"reason":"refresh"\|"link"\|"layout","refresh_id":12\|null}` | refresh finished (also failed), link CRUD, layout save/reset; all. Clients refetch `GET /api/topology`. |
| `topology.refresh` | `{"refresh": TopologyRefresh}` | refresh started and finished; admins only |
| `config.changed` | `entity` gains `"maintenance_window"`, `"topology_link"` | as today |
| `device.status` / `group.status` | `status_counts` include `unreachable` | as today |

---

## [2b-2] Phase 2b-2 contract

Switch ports view (port inventory, MAC/IP search) and the vendor template library. Table semantics and
algorithms: [data-model.md § Phase 2b-2](data-model.md#2b-2-phase-2b-2-additions). All Phase 1/2a/2b-1
conventions apply. Everything is **additive**: new keys in existing responses, new endpoints, new WS types.
No endpoint performs SNMP on a GET: ports data is read from the last snapshot.

### [2b-2] Errors
| HTTP | code | When |
|---|---|---|
| 409 | `ports_disabled` | `POST /api/devices/{id}/ports/refresh` on a device whose port inventory and ARP collection are both not effective (`details: [{"port_inventory": "auto", "arp_collect": "auto", "effective_class": "server"}]`) |
| 409 | `ports_refresh_running` | A run for this device is in progress (`details: [{"device_id": 3}]`) |
| 404 | `not_found` | `GET /api/devices/{id}/ports/{if_index}` for an ifIndex not in the snapshot |
| 422 | `validation_error` | `GET /api/search/mac` without exactly one of `q` / `ip`, a `q` that is not 6–12 hex digits after removing separators, or an invalid `ip` |

### [2b-2] Type changes
```ts
type SensorType = /* … */ | "snmp_walk_count";                       // [2b-2]
type InventoryMode = "auto" | "on" | "off";
type TemplateSkipReason = "exists" | "probe_failed" | "snmp_error" | "max_reached" | "no_rows"
  | "not_applicable";                                                // [2b-2]
```

- `Device` gains `port_inventory: InventoryMode`, `arp_collect: InventoryMode`, `ports_effective: boolean`,
  `arp_effective: boolean`, `effective_class: DeviceClass` (identity class, else detected class, else
  `"unknown"`). Device create / PATCH accept `port_inventory` and `arp_collect` (422 on other values; omitted on
  create = `"auto"`). A change makes the device due at once (first run within ~60 s).
- `Settings` gains `port_inventory_min: number` (0 or 5–1440), `uplink_mac_threshold: number` (1–1000),
  `port_mac_retention_days: number` (1–365), `reverse_dns: boolean`. A change of `port_inventory_min`
  takes effect on the next scheduler pass.
- `GET /api/sensor-types` lists `snmp_walk_count` (config `oid` str, `count_values` int_list, `label` str,
  `max_rows` int; channels `rows`, `matched`, `unmatched`, unit `#`, primary `matched`) and the new
  `snmp_custom` field `percent_base` (enum `["total","sum"]`, default `"total"`).
- `ApplyTemplateResult.skipped[].reason` may be `not_applicable`.
- `DeviceTemplate`, `TemplateEntry` and the match rule gain keys (below).

### [2b-2] Ports

```ts
type PortKind = "physical" | "lag" | "vlan" | "mgmt" | "other";
type PortState = "up" | "down" | "admin_down" | "absent";
type ConnectedKind = "none" | "client" | "ap" | "switch";   // **changed [premium]**: see § Premium UI additions
type IfStatus = "up" | "down" | "testing" | "unknown" | "dormant" | "notPresent" | "lowerLayerDown";
type SourceState = "ok" | "empty" | "error" | "skipped" | "unmapped";

type PortPoe = { admin_enabled: boolean | null;
  detection: "disabled" | "searching" | "delivering" | "fault" | "test" | "other_fault" | null;
  power_class: number | null;          // 0–4
  power_w: number | null };            // null on every device in 2b-2 (no vendor column yet)

type PortMac = { mac: string;          // "aa:bb:cc:dd:ee:ff"
  vlan: number | null; vendor: string | null; locally_administered: boolean;
  ip: string | null; ips: string[];    // ip = newest (may be a last-known, non-present one; then ips = [])
  hostname: string | null;             // reverse DNS of ip
  device_id: number | null; device_name: string | null;   // a monitored device whose host equals ip
  first_seen: string; last_seen: string };

type PortNeighbor = { link_id: number; source: "lldp" | "cdp" | "manual"; kind: "device" | "neighbor";
  device_id: number | null; neighbor_id: number | null;
  name: string;                        // device name, else neighbour sys_name, else chassis id
  port: string;                        // the remote port text
  device_class: DeviceClass | null;    // effective class (devices only)
  status: Status | null;               // device rollup status (devices only)
  mgmt_address: string | null };

type Port = { if_index: number; name: string; descr: string; alias: string; kind: PortKind;
  if_type: number | null; admin_status: IfStatus; oper_status: IfStatus;
  state: PortState; alert: boolean; alert_reasons: ("sensor" | "errors" | "poe_fault")[];
  speed_bps: number | null; duplex: "full" | "half" | "unknown" | null; mac: string | null;
  last_change_at: string | null;
  pvid: number | null; mode: "access" | "trunk" | null; untagged_vlans: number[]; tagged_vlans: number[];
  poe: PortPoe | null;                 // null = no PoE row for this port
  in_bps: number | null; out_bps: number | null;
  in_errors_delta: number | null; out_errors_delta: number | null;
  is_uplink: boolean; uplink_reason: "neighbor" | "mac_count" | null;
  connected_kind: ConnectedKind; trunk: boolean;   // [premium] value set changed, + connected_kind_source / _override
  neighbor: PortNeighbor | null;       // primary neighbour
  mac_count: number;
  first_mac: PortMac | null;           // null for uplinks
  macs: PortMac[];                     // all present MACs; [] for uplinks (count only)
  sensor_id: number | null; sensor_status: Status | null;  // linked snmp_interface sensor
  collected_at: string };

type PortDetail = Port & {
  neighbors: PortNeighbor[];           // all non-stale neighbours of the port
  macs_hidden: boolean;                // true when is_uplink and include_uplink_macs was not set
  sensor: Sensor | null };             // the full linked sensor (channels with last values)

type HealthItem = { category: "cpu" | "memory" | "temperature" | "poe" | "psu" | "fan";
  status: Status; value: number | null; unit: string; text: string;
  sensor_ids: number[]; primary_sensor_id: number };

type PortInventoryStatus = { last_run_at: string | null; last_ok_at: string | null;
  duration_ms: number | null; error: string | null; running: boolean; next_run_at: string | null;
  sources: { if_xtable: SourceState; duplex: SourceState; bridge: SourceState; vlans: SourceState;
             fdb: SourceState; poe: SourceState; arp: SourceState };
  fdb_mib: "q_bridge" | "bridge" | null; vlan_mib: "static" | "current" | null;
  ports: number; macs: number; arp_entries: number;
  arp_sources: number };               // devices currently collecting ARP (global; 0 → no IPs anywhere)
// next_run_at = last_run_at + port_inventory_min (now when never run); null when the interval is 0 or nothing is effective.
// running = a run of this device is in progress (in-memory).

type DevicePorts = { device_id: number; ports_effective: boolean; arp_effective: boolean;
  port_inventory: InventoryMode; arp_collect: InventoryMode; effective_class: DeviceClass;
  status: PortInventoryStatus;         // never-run devices: nulls, zeros, sources all "skipped"
  settings: { interval_min: number; uplink_mac_threshold: number };
  health: HealthItem[];
  ports: Port[];                       // all kinds, sorted by if_index; the last snapshot even when no longer effective
  remembered: RememberedPort[] };      // [1.11] always present; [] when nothing is remembered

// [1.11, migration 0054] What is kept for a port absent from the latest inventory run (its settings are never
// deleted for that; they follow the port by name when it is back, data-model.md § "[1.11] Port settings
// remembered by name"). One item per port name, sorted by name.
type RememberedPort = { name: string;           // the port's ifName (else ifDescr) when it was last seen
  if_index: number | null;             // where the rows are kept now; null = parked (applied to no port)
  last_seen: string | null;            // end of the last inventory run that saw the port; null = not known (e.g. backfilled)
  connected_kind: string | null;       // its connected-equipment override, if any
  important: boolean | null;           // its importance override, if any
  links: number;                       // topology link ends remembered for it
  conditions: number };                // ifIndex-keyed event conditions (flap, Link-down) remembered for it
```

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/devices/{id}/ports` | viewer | Query `kind` (repeatable; default all) | `200 DevicePorts` |
| `GET /api/devices/{id}/ports/{if_index}` | viewer | Query `include_uplink_macs` (bool, default false; then the MAC list is returned for uplinks too, capped at 1000) | `200 PortDetail`, `404 not_found` |
| `POST /api/devices/{id}/ports/refresh` | admin | — (no body) | `202 {"device_id": 3, "queued": true}`. Runs ports (if effective) and ARP (if effective) for this device now; `409 ports_disabled`, `409 ports_refresh_running`. `ports.updated` follows. When the device needs class detection (no identity, `detected_at` missing/old) the detection runs inside the request first (SNMP, 10 s budget), so the `202` / `409 ports_disabled` can take up to ≈ 10 s. |
| `GET /api/search/mac` | viewer | Query **exactly one** of `q` (MAC in any notation — `aa:bb:cc:dd:ee:ff`, `aa-bb-…`, `aabb.ccdd.eeff`, `aabbccddeeff` — or a prefix of 6–11 hex digits) and `ip` (IPv4) | `200 MacSearchResult` |

`GET /api/devices/{id}/ports` example (trimmed):

```json
{ "device_id": 3, "ports_effective": true, "arp_effective": false,
  "port_inventory": "auto", "arp_collect": "auto", "effective_class": "switch",
  "status": { "last_run_at": "2026-11-05T10:00:00Z", "last_ok_at": "2026-11-05T10:00:00Z", "duration_ms": 2140,
              "error": null, "running": false, "next_run_at": "2026-11-05T10:10:00Z",
              "sources": { "if_xtable": "ok", "duplex": "ok", "bridge": "ok", "vlans": "ok", "fdb": "ok",
                           "poe": "ok", "arp": "skipped" },
              "fdb_mib": "q_bridge", "vlan_mib": "static", "ports": 13, "macs": 14, "arp_entries": 0,
              "arp_sources": 2 },
  "settings": { "interval_min": 10, "uplink_mac_threshold": 5 },
  "health": [ { "category": "cpu", "status": "up", "value": 7, "unit": "%", "text": "", "sensor_ids": [41], "primary_sensor_id": 41 },
              { "category": "psu", "status": "down", "value": null, "unit": "", "text": "0/1", "sensor_ids": [44], "primary_sensor_id": 44 } ],
  "ports": [
    { "if_index": 1, "name": "1", "descr": "1", "alias": "Reception PC", "kind": "physical", "if_type": 6,
      "admin_status": "up", "oper_status": "up", "state": "up", "alert": false, "alert_reasons": [],
      "speed_bps": 1000000000, "duplex": "full", "mac": "00:1a:1e:00:01:01", "last_change_at": "2026-11-05T07:13:20Z",
      "pvid": 1, "mode": "access", "untagged_vlans": [1], "tagged_vlans": [],
      "poe": { "admin_enabled": true, "detection": "delivering", "power_class": 3, "power_w": null },
      "in_bps": 18233.6, "out_bps": 90211.2, "in_errors_delta": 0, "out_errors_delta": 0,
      "is_uplink": false, "uplink_reason": null, "connected_kind": "client", "trunk": false,
      "neighbor": null, "mac_count": 1,
      "first_mac": { "mac": "00:50:56:01:00:01", "vlan": 1, "vendor": "VMware, Inc.", "locally_administered": false,
                     "ip": "10.0.0.11", "ips": ["10.0.0.11"], "hostname": "pc-reception.lan",
                     "device_id": null, "device_name": null,
                     "first_seen": "2026-11-04T08:00:00Z", "last_seen": "2026-11-05T10:00:00Z" },
      "macs": [ { "mac": "00:50:56:01:00:01", "...": "same as first_mac" } ],
      "sensor_id": null, "sensor_status": null, "collected_at": "2026-11-05T10:00:00Z" },
    { "if_index": 10, "name": "10", "...": "...", "state": "up", "is_uplink": true, "uplink_reason": "neighbor",
      "connected_kind": "switch", "trunk": true,
      "neighbor": { "link_id": 7, "source": "lldp", "kind": "device", "device_id": 5, "neighbor_id": null,
                    "name": "access-1", "port": "Ten-GigabitEthernet1/0/49", "device_class": "switch",
                    "status": "up", "mgmt_address": "10.0.0.5" },
      "mac_count": 2, "first_mac": null, "macs": [] } ] }
```

Search result:

```ts
type MacLocation = { mac: string; vendor: string | null; locally_administered: boolean;
  ip: string | null; ips: string[]; hostname: string | null;
  device_id: number; device_name: string; device_host: string;
  if_index: number; port: string; port_alias: string; vlan: number | null;
  is_uplink: boolean; present: boolean; first_seen: string; last_seen: string;
  best: boolean };                     // the most likely access port of this MAC (≤ 1 per MAC)
type ArpHit = { ip: string; mac: string; hostname: string | null; source_device_id: number;
  source_device_name: string; present: boolean; first_seen: string; last_seen: string };
type MacSearchResult = { query: { mac: string | null; mac_prefix: string | null; ip: string | null };
  items: MacLocation[];                // ≤ 200
  arp: ArpHit[] };                     // ≤ 50; the ARP rows behind the answer
```

- `q` with 12 hex digits → exact MAC (`query.mac` normalised); 6–11 → prefix on the hex digits
  (`query.mac_prefix` lower-case hex, e.g. `"00505601"`). The server turns the prefix into the stored colon
  form and searches `mac LIKE '00:50:56:01%'` (odd digit count: `'0050560'` → `'00:50:56:0%'`), served by the
  index `ix_port_macs_mac_prefix` (`varchar_pattern_ops`, migration 0005); never `replace(mac, ':', '')`. `ip` → the MACs that `arp_entries` maps that IP to
  (present first, then newest), then their locations (`query.ip`).
- `items` sort: `best` desc, `present` desc, `is_uplink` asc, `last_seen` desc, `device_name`, `if_index`.
  `best` = for each MAC, its first row in that order if it is `present` and not an uplink.
- Uplink status in search uses the same rule as the port view.

### [2b-2] Device templates

```ts
type TemplateRule = { device_classes: DeviceClass[] | null; vendors: string[] | null; requires_snmp: boolean;
  any_open_ports: number[] | null; enterprises: number[] | null;
  sys_object_id_prefixes: string[] | null;            // [2b-2]
  sys_descr_regex: string | null };                    // [2b-2]
type TemplateFilter = { oid: string; in: number[] | null; not_in: number[] | null };
type Confidence = "high" | "medium" | "low";
type TemplateEntry =
  | { kind: "sensor"; type: SensorType; name: L10n; config: Record<string, unknown>; channels: ChannelOverride[];
      interval_s: number | null; probe: boolean;
      when: TemplateFilter[];                          // [2b-2]
      confidence: Confidence | null; notes: string }   // [2b-2]
  | { kind: "snmp_interfaces"; oper_up_only: boolean; exclude_if_types: number[]; include_name_regex: string | null;
      exclude_name_regex: string | null; max: number; channels: ChannelOverride[];
      confidence: Confidence | null; notes: string }
  | { kind: "snmp_table"; walk_oid: string; label_oid: string | null; label2_oid: string | null;
      percent_of_column: string | null; name: L10n; config: Record<string, unknown>; channels: ChannelOverride[];
      max: number; skip_zero: boolean; filters: TemplateFilter[]; interval_s: number | null;
      entity_sensor_scale?: true;  // [1.2.1] present only when set
      confidence: Confidence | null; notes: string };
type DeviceTemplate = { id: string; name: L10n; description: L10n; requires_snmp: boolean; priority: number;
  match: TemplateRule[]; entries: TemplateEntry[];
  version: number; verified: boolean; verified_note: string; vendor: string | null;   // [2b-2]
  source: "builtin" | "user"; overrides_builtin: boolean; file: string };             // [2b-2]
type TemplateLoadError = { source: "builtin" | "user"; file: string; template_id: string | null;
  path: string; message: string };
type TemplateLibraryStatus = { loaded_at: string; builtin_count: number; user_count: number;
  overridden: string[];                // ids of built-ins replaced by user files, sorted
  user_dir: string;                    // absolute path of ${NETMON_DATA_DIR}/templates (admins only, else "")
  errors: TemplateLoadError[] };       // admins only, else []
```

| Method & path | Role | Response |
|---|---|---|
| `GET /api/device-templates` | viewer | `{"items": DeviceTemplate[], "library": TemplateLibraryStatus}` — items sorted by `priority` desc, then `id`. `library.errors`/`user_dir` are filled for admins only. |
| `GET /api/device-templates/{id}` | viewer | `DeviceTemplate` (unchanged otherwise) |
| `POST /api/device-templates/reload` | admin | — (no body). Re-reads the built-in library and the user directory, swaps the registry atomically. `200 TemplateLibraryStatus` (always 200: a bad file — invalid syntax, too large, too deeply nested, any validation error — is only an entry in `errors`, never a 500, and never removes the other templates). Broadcasts `templates.reloaded`. |
| `POST /api/devices/{id}/apply-template` | admin | unchanged; `template_id` is validated against the **current** registry (user templates included). |

`POST /api/discovery/import` validates `template_id` against the current registry too (unknown → 422, loc as
today).

### [2b-2] WebSocket additions

| type | data | When / who |
|---|---|---|
| `ports.updated` | `{"device_id": 3, "ok": true, "collected_at": "2026-11-05T10:00:00Z", "arp_source": false}` | After every port/ARP run of a device (scheduled or manual), also failed ones (`ok: false`); all. `arp_source` = this run collected ARP for the device (`arp_effective`), so clients know without their own cache. Clients refetch `GET /api/devices/{id}/ports` (and an open port modal). |
| `templates.reloaded` | `{"loaded_at": "...", "count": 19, "error_count": 0}` | After `POST /api/device-templates/reload` (not at startup); all. Clients invalidate the templates queries. |
| `config.changed` | unchanged; a device PATCH of `port_inventory` / `arp_collect` is a normal `device` update | as today |

**Client behaviour on `ports.updated`** (replaces the earlier "refetch everything" recommendation — with many
switches that refetched every few seconds):
- `data.device_id` = the device whose ports view / port modal is open → refetch `GET /api/devices/{id}/ports`
  and the open port detail at once;
- `data.arp_source` is true (an **ARP source**; older servers without the key: `arp_effective` from the cached `/api/devices`) → IPs/hostnames shown
  elsewhere may have changed: mark the open ports view / port detail stale, refetch them **debounced** (trailing,
  at most once per 30 s, only while a view/detail is open, so a wall-screen dashboard with no focus events also
  updates) and also on the next window focus;
- any other device → nothing;
- MAC/IP search results (`mac-search`) are **not** invalidated (the user re-runs the search).

---

## [2b-3] Phase 2b-3 contract

Feature toggles, traps, syslog, event rules/sensors, flapping, SIEM forwarding, LAG, Active Directory login,
audit log, device timeline, Microsoft Teams, API tokens. Table semantics: [data-model.md § Phase
2b-3](data-model.md#2b-3-phase-2b-3-additions); flows: architecture.md § 12. All earlier conventions apply.
Everything is **additive**. Every feature is **OFF by default**; a disabled feature's endpoints answer `409
feature_disabled` (data-model § Feature toggles lists the exceptions).

### [2b-3] Errors
| HTTP | code | When |
|---|---|---|
| 409 | `feature_disabled` | The endpoint belongs to a feature that is OFF. `details: [{"feature": "traps"}]` |
| 409 | `sensor_passive` | `POST /api/sensors/{id}/run` / `POST /api/sensors/test` for `trap` / `syslog` / `port_flap` |
| 400 | `not_event_sensor` | `/clear` or `/conditions` on a sensor that is not an event sensor |
| 409 | `builtin_rule` | `DELETE` of a built-in event rule |
| 409 | `ldap_managed` | Password / role / email change of an LDAP user (`PATCH /api/users/{id}`, `POST /api/auth/change-password`, `PATCH /api/auth/me` email) |
| 409 | `last_admin` | (extended) the action would leave no active **local** admin |
| 503 | `directory_unavailable` | AD login when no DC answered, the service bind failed, or the bind password is unreadable |
| 429 | `rate_limited` | (extended) also: 5 failed directory logins per username in 15 min; 20 invalid API tokens per IP in 5 min |
| 400 | `invalid_cursor` | A malformed or foreign `cursor` |
| 502 | `teams_error` | Teams test send failed (`message` = HTTP status + first 200 chars of the body; the URL never appears) |
| 502 | `forward_error` | SIEM test send failed (connect/TLS error text) |
| 403 | `forbidden` | (extended) an API token used on `/api/auth/*`, `/api/users*`, `/api/tokens*` |

### [2b-3] Type changes
```ts
type SensorType = /* … */ | "trap" | "syslog" | "port_flap";
type NotificationType = "email" | "webhook" | "telegram" | "teams";
type EventKind = /* … */ | "notification_sent" | "port_change";
type FeatureName = "traps" | "syslog" | "event_alerts" | "lag" | "ldap" | "audit" | "timeline"
  | "flapping" | "siem_forwarding";   // Teams channels and API tokens are always available (no toggle)
type Features = Record<FeatureName, boolean>;

type User = { /* Phase 1 fields */ source: "local" | "ldap"; display_name: string | null;
  ldap_synced_at: string | null };
```
- `Device` gains `source_addresses: string[]` (create/PATCH; ≤ 16 IPv4/IPv6 addresses, 422 otherwise),
  `source_address_conflicts: {address: string; device_id: number; device_name: string}[]` (read-only),
  `event_sensor_optout: ("trap" | "syslog" | "port_flap")[]` (read-only; managed by sensor create/delete).
- `SensorTypeInfo` (`GET /api/sensor-types`) gains `passive: boolean`; the three event types are listed.
- `Sensor` for event types: `config` `{}`, `channels` = `[{"key":"active",…}]`; PATCH accepts `name`,
  `enabled`, `sort_order` only (other keys ignored). `POST /api/sensors` with an event type creates it (one per
  device per type, `409 conflict` `details: [{"field":"type"}]`) and removes it from `event_sensor_optout`;
  `DELETE` of an event sensor adds the type to `event_sensor_optout`.
- `Port` (2b-2) gains (null/[]/false while `lag` is OFF):
  `lag: {if_index: number; name: string; attached: boolean | null} | null`, `lag_members: number[]`,
  `vlans_from_lag: boolean`; `PortMac` gains `via_lag: boolean`; `PortInventoryStatus.sources` gains `lag:
  SourceState` and the status gains `lag_mib: "ieee8023" | "if_stack" | "both" | null`; `MacLocation` gains
  `lag_members: string[]`.
- `AlertPayload` (webhook/Telegram/email/Teams) gains `"after_flapping": boolean` (like `after_maintenance`).
- `GET /api/health` (now `/api/health/details`) gains `"trgm": bool` and `"ingest": {"trap": ReceiverState, "syslog_udp": ReceiverState,
  "syslog_tcp": ReceiverState}` with `ReceiverState = "listening" | "disabled" | "error"`.

### [2b-3] Feature toggles and settings
- `GET /api/settings/public` gains `features: Features` and `ldap: {"domain": "example.net", "netbios_domain":
  "EXAMPLE"} | null` (null while `ldap` is OFF).
- `Settings` gains every key of data-model § Settings keys. Changes go through `PUT /api/settings` (partial
  merge). `feature_*_enabled` changes are applied at runtime and broadcast as `features.changed`. Unknown
  keys are ignored (not stored, no 422) — this includes `feature_teams_enabled` / `feature_api_tokens_enabled`
  from earlier builds (Teams and API tokens are no longer toggles). Turning
  `ldap` ON validates the stored `ldap` config (422 with the missing fields).
- Secret handling (same rules as § Secret fields):
  - `trap_communities`: response `null` + `trap_communities_count`; request omitted/`null` keep, list (also
    `[]`) replaces.
  - `trap_v3_users[]`: each `auth_key`/`priv_key` `null` + `auth_key_set`/`priv_key_set` in responses; in a
    request, an entry with the same `username` as a stored entry keeps a key given as `null`/omitted, `""`
    clears, a string replaces; the list replaces the stored list.
  - `ldap.bind_password`: response `null` + `bind_password_set` + `bind_password_unreadable`; request rules as
    `smtp.password`. `ldap` is merged field by field.
- `siem_targets[]` has no secrets.

```json
{ "feature_traps_enabled": true, "feature_syslog_enabled": true, "feature_event_alerts_enabled": true,
  "feature_lag_enabled": true, "feature_ldap_enabled": false, "feature_audit_enabled": true,
  "feature_timeline_enabled": true, "feature_flapping_enabled": true,
  "feature_siem_forwarding_enabled": false,
  "trap_retention_days": 30, "syslog_retention_days": 30, "audit_retention_days": 365,
  "trap_community_check": "any", "trap_communities": null, "trap_communities_count": 0,
  "trap_v3_users": [ { "username": "netmon-trap", "security_level": "authPriv", "auth_protocol": "SHA",
     "auth_key": null, "auth_key_set": true, "priv_protocol": "AES128", "priv_key": null, "priv_key_set": true } ],
  "ingest_unknown_sources": "store", "ingest_ignored_sources": ["10.9.0.0/16"],
  "flap_threshold": 5, "flap_window_min": 10, "flap_quiet_min": 15, "event_linkdown_scope": "important",
  "siem_targets": [ { "id": "a1b2c3", "name": "QRadar", "enabled": true, "host": "siem.example.net", "port": 6514,
     "protocol": "tls", "tls_verify": true, "kinds": ["syslog","trap"], "min_severity": 7, "sources": [],
     "include_unknown": false } ],
  "ldap": { "servers": ["dc1.example.net","dc2.example.net"], "security": "ldaps", "tls_verify": true,
     "domain": "example.net", "netbios_domain": "EXAMPLE", "base_dn": "DC=example,DC=net",
     "bind_dn": "svc-netmon@example.net", "bind_password": null, "bind_password_set": true,
     "bind_password_unreadable": false,
     "admin_group_dn": "CN=NetMon-Admins,OU=Groups,DC=example,DC=net",
     "viewer_group_dn": "CN=NetMon-Viewers,OU=Groups,DC=example,DC=net", "timeout_s": 5 } }
```

### [2b-3] Cursor pages (traps, syslog, timeline)
These large, append-only collections use **keyset pagination** instead of the page envelope (exact counts are
too expensive): query `limit` (1–500, default 100) and `cursor` (opaque string from the previous response);
response `{"items": [...], "next_cursor": "…" | null, "limit": 100}`, sorted `time DESC, id DESC`. Counts come
from the `/stats` endpoints. Time range: `since` / `until` (ISO); `since` defaults to `until − 24 h`
(`until` defaults to now); a range longer than 31 days → 422.

### [2b-3] Traps (viewer; feature `traps`)
```ts
type TrapVarbind = { oid: string; name: string | null; type: string; value: string; display: string };
type Trap = { id: number; time: string; source_ip: string; agent_addr: string | null;
  device_id: number | null; device_name: string | null;
  version: "v1" | "v2c" | "v3"; pdu: "trap" | "inform"; security_name: string | null;
  trap_oid: string; trap_name: string | null; uptime_ticks: number | null;
  summary: string; varbinds: TrapVarbind[]; matched_rule_ids: number[] };
```
| Method & path | Request | Response |
|---|---|---|
| `GET /api/traps` | Query: `device_id`, `group_id` (recursive), `unknown` (bool: only unattributed), `source_ip`, `trap_oid` (prefix), `rule_id` (in `matched_rule_ids`), `q` (substring of `summary`, 1–200 chars, case-insensitive), `since`, `until`, `cursor`, `limit` | cursor page of `Trap` |
| `GET /api/traps/{id}` | — | `Trap`, `404` |
| `GET /api/traps/stats` | same filters (no cursor) | `TrapStats` |

```ts
type TrapStats = { since: string; until: string; bucket_s: number;   // 60 | 300 | 900 | 3600 | 21600 | 86400 (≈ 60 buckets)
  buckets: { t: string; count: number }[]; total: number;
  top_sources: { device_id: number | null; device_name: string | null; source_ip: string; count: number }[];  // ≤ 10
  top_traps: { trap_oid: string; trap_name: string | null; count: number }[] };                              // ≤ 10
```

### [2b-3] Syslog (viewer; feature `syslog`)
```ts
type SyslogMessage = { id: number; time: string; device_time: string | null; source_ip: string;
  device_id: number | null; device_name: string | null; transport: "udp" | "tcp";
  format: "rfc5424" | "rfc3164" | "raw"; facility: number; severity: number;
  hostname: string; program: string; pid: string; msgid: string; structured_data: string | null;
  message: string; truncated: boolean; matched_rule_ids: number[] };
type SyslogStats = { since: string; until: string; bucket_s: number;
  buckets: { t: string; counts: number[] }[];        // 8 entries, index = severity
  total: number; by_severity: number[];              // 8
  top_sources: { device_id: number | null; device_name: string | null; source_ip: string; count: number }[];
  top_programs: { program: string; count: number }[] };
```
| Method & path | Request | Response |
|---|---|---|
| `GET /api/syslog` | Query: `device_id`, `group_id`, `unknown`, `source_ip`, `severity_max` (0–7), `facility` (repeatable), `program` (repeatable, case-insensitive exact), `hostname`, `rule_id`, `q` (substring of `message`, 1–200), `since`, `until`, `cursor`, `limit` | cursor page of `SyslogMessage` |
| `GET /api/syslog/{id}` | — | `SyslogMessage` |
| `GET /api/syslog/stats` | same filters | `SyslogStats` |

### [2b-3] Ingest status, unknown sources, forwarding (feature: `traps` or `syslog`; forwarding: `siem_forwarding`)
```ts
type ReceiverStatus = { kind: "trap" | "syslog_udp" | "syslog_tcp"; port: number; enabled: boolean;
  state: "listening" | "disabled" | "error"; error: string | null; since: string | null };
type IngestCounters = { received: number; stored: number; forwarded: number;
  dropped: { rate_limited: number; queue_full: number; too_large: number; parse_error: number;
    ignored_source: number; unknown_source: number; bad_community: number; v3_auth: number;
    unsupported: number; db_error: number } };
type ForwarderStatus = { id: string; name: string; state: "connected" | "connecting" | "idle" | "error" | "disabled";
  sent: number; dropped: number; errors: number; queue: number; last_error: string | null };
type IngestStatus = { receivers: ReceiverStatus[]; counters_since: string;
  counters: { trap: IngestCounters; syslog: IngestCounters };
  rate_per_min: { trap: number; syslog: number };          // last 5 min average
  queue: { trap: number; syslog: number; capacity: number };
  tcp_connections: number; nat_suspected: boolean; nat_address: string | null;
  v3_failures: { time: string; source_ip: string; engine_id: string; username: string; reason: string }[];   // admins only, else []
  forwarders: ForwarderStatus[];                            // admins only, else []
  trgm: boolean; timescale: boolean;
  // [1.8.1] the unknown-source policy and the senders whose messages it drops (any viewer).
  // dropped_senders / _24h: rows of the dropped-sender list (all / last_seen within 24 h), as of the
  // last flush (<= 10 s old); pending: senders noted in memory since then; evicted: senders pushed out
  // of the in-memory set by the cap before a flush (since start). The number of dropped messages is
  // counters.{trap,syslog}.dropped.unknown_source.
  unknown_sources: { policy: "store" | "drop"; dropped_senders: number; dropped_senders_24h: number;
    pending: number; max_senders: number; evicted: number } };
type UnknownSource = { source_ip: string;
  syslog_count: number; trap_count: number;        // STORED messages without a device in the window
  first_seen: string; last_seen: string;           // over stored and dropped messages ([1.8.1] first_seen)
  last_hostname: string;                           // from the newest stored syslog message; "" when none
  ignored: boolean;
  // [1.8.1] policy "drop": messages of this sender were dropped (sender recorded, content never kept)
  dropped: boolean; dropped_syslog_count: number; dropped_trap_count: number };
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/ingest/status` | viewer | — | `IngestStatus` |
| `GET /api/ingest/unknown-sources` | viewer | Query `days` (1–30, default 7) | `{"items": UnknownSource[]}` (≤ 200, by `last_seen` desc; one item per address). **[1.8.1]** Also lists senders whose messages were dropped by `ingest_unknown_sources = "drop"` (`dropped: true`, `dropped_*_count`, `first_seen` / `last_seen`; `syslog_count` / `trap_count` 0 and `last_hostname` "" unless messages of it were also stored). An address that is a device source is not listed. |
| `POST /api/ingest/unknown-sources/assign` | admin | `{"source_ip": "10.0.0.12", "device_id": 3}` | `200 {"device_id": 3, "source_addresses": ["10.0.0.12"], "reassigning": true}`; `422` invalid IP / already a source of this device; `404` device. Audited `ingest.assign_source`; `config.changed` device. **[1.8.1]** Works the same for a dropped sender: its dropped-sender entry is removed and its next messages are stored for the device (dropped messages cannot be recovered). |
| `POST /api/ingest/forwarders/test` | admin | `{"target_id": "a1b2c3"}` or `{"target": SiemTarget}` (unsaved) | `200 {"ok": true, "message": "sent"}`; `502 forward_error` |

"Ignore source" is `PUT /api/settings {"ingest_ignored_sources": [...]}` (the UI appends).

### [2b-3] Event rules (read: viewer; write: admin; feature: `traps` or `syslog`)
```ts
type TrapMatch = { trap_oids: string[]; varbinds: { oid: string; op: "eq" | "ne" | "contains" | "regex" | "exists" | "absent"; value: string | null }[];
  ports: "any" | "important" };
type SyslogMatch = { severity_max: number | null; facilities: number[]; programs: string[];
  text: string | null; text_regex: boolean };
type EventRule = { id: number;
  name: string;            // built-in rules with their default name: in the request user's language (he/en)
  kind: "trap" | "syslog"; enabled: boolean;
  builtin: string | null;                       // builtin_key
  priority: number; scope: "global" | "group" | "device"; group_id: number | null; device_id: number | null;
  scope_name: string | null;                    // group or device name
  match: TrapMatch | SyslogMatch; action: "warning" | "down" | "ignore";
  key_varbind_oid: string | null; key_regex: string | null;
  clear_match: TrapMatch | SyslogMatch | null; clear_after_min: number | null;
  active_conditions: number; last_matched_at: string | null; created_at: string; updated_at: string };
```
| Method & path | Request | Response |
|---|---|---|
| `GET /api/event-rules` | Query `kind` | `{"items": EventRule[]}` sorted `priority, id` (not paginated; ≤ 500 rules, enforced on create → 422) |
| `POST /api/event-rules` | `EventRule` writable fields (`name`, `kind`, `enabled`?, `priority`?, `scope`, `group_id`, `device_id`, `match`, `action`, `key_varbind_oid`?, `key_regex`?, `clear_match`?, `clear_after_min`?) | `201 EventRule` |
| `GET /api/event-rules/{id}` | — | `EventRule` |
| `PATCH /api/event-rules/{id}` | subset (`kind` immutable → 422). Removes the rule's conditions. | `EventRule` |
| `DELETE /api/event-rules/{id}` | — | `204`; `409 builtin_rule` |
| `POST /api/event-rules/{id}/reset` | — (built-in only, else 404) | `EventRule` |
| `POST /api/event-rules/test` | `{"rule": <writable fields>, "hours": 24}` (1–168) | `{"scanned": 1000, "matched": 12, "cleared": 3, "items": [ {"kind": "trap", "id": 991, "time": "...", "device_name": "sw1", "text": "linkDown …", "result": "raise" \| "clear" \| "ignore", "key": "5"} ]}` — newest stored records of that kind (≤ 5000 scanned, ≤ 50 items), no side effects; scope respected |

Validation (422, `details` with `loc`): data-model § Event rules. `config.changed` entity `event_rule`.

### [2b-3] Event sensors (feature `event_alerts`, except `/conditions` and `/clear`)
```ts
type EventCondition = { id: number; source: "rule" | "flap"; rule_id: number | null; rule_name: string | null;
  key: string; status: "warning" | "down"; first_at: string; last_at: string; count: number; message: string;
  last_kind: "trap" | "syslog" | null; last_ref_id: number | null; expires_at: string | null };
```
| Method & path | Role | Response |
|---|---|---|
| `GET /api/sensors/{id}/conditions` | viewer | `{"items": EventCondition[]}` (worst, newest first); `400 not_event_sensor` |
| `POST /api/sensors/{id}/clear` | admin | `200 Sensor` (status `up`); audited `sensor.clear_events` |

### [2b-3] Microsoft Teams channel (always available)
`notification_channels.type = "teams"`, `config`: `{"url": "https://prod-12.westeurope.logic.azure.com/workflows/…/triggers/manual/paths/invoke?api-version=…&sig=…"}`.
- `url` is **secret**: responses `"url": null, "url_set": true, "url_host": "prod-12.westeurope.logic.azure.com",
  "legacy": false`; requests follow § Secret fields; required on create; must be `https://`, ≤ 2048 chars.
  `legacy = true` when the host ends with `webhook.office.com` or `outlook.office.com` (UI warning).
- Test: `POST /api/notification-channels/{id}/test` → `200` / `502 teams_error`.
- No feature toggle: create/patch/test/send never answer `409 feature_disabled`.
- Body sent (problem example, `en`):
```json
{ "type": "message",
  "attachments": [ { "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": null,
    "content": { "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
      "version": "1.4", "msteams": { "width": "Full" },
      "body": [
        { "type": "TextBlock", "text": "DOWN: core-sw / Ping", "weight": "Bolder", "size": "Medium",
          "color": "Attention", "wrap": true },
        { "type": "FactSet", "facts": [
          { "title": "Status", "value": "up → down" }, { "title": "Device", "value": "core-sw (10.0.0.2)" },
          { "title": "Sensor", "value": "Ping" }, { "title": "Message", "value": "Host unreachable" },
          { "title": "Since", "value": "2026-11-08 12:00 (Asia/Jerusalem)" }, { "title": "Rule", "value": "All down" } ] } ],
      "actions": [ { "type": "Action.OpenUrl", "title": "Open in NetworkMonitor", "url": "https://netmon.example.net/sensors/7" } ] } } ] }
```
  `color`: `Attention` down, `Warning` warning/escalation/reminder, `Good` recovery; the title prefix follows the
  existing stage subjects (`ESCALATION:`, `REMINDER:`, `RECOVERED:`); Hebrew texts when `default_language = he`
  (then `"version": "1.5"` and `"rtl": true` on the card, which Teams supports; otherwise 1.4). `actions` is omitted without
  `public_base_url`. Test send: title "NetworkMonitor test message", no facts.

### [2b-3] LAG
No new endpoints; fields above. `lag` OFF → the fields are null/[]/false and walks #13/#14 are not sent.

### [2b-3] Active Directory (feature `ldap`; test endpoints work while OFF)
**Login:** `POST /api/auth/login` request unchanged (`username` now 1–256 chars, `password` 0–1024). Errors:
`401 invalid_credentials` (every credential/account/group reason — the reason is only in the audit log),
`429 rate_limited`, `503 directory_unavailable`. Response `{"user": User}` (`source: "ldap"` for AD users).
Login failure reasons (audit `reason`): `bad_password`, `unknown_user`, `inactive`, `empty_password`,
`not_in_group`, `account_disabled`, `account_locked`, `account_expired`, `password_expired`,
`password_must_change`, `not_permitted`, `ambiguous_user`, `ldap_disabled`, `directory_unavailable`,
`rate_limited`, `token_invalid`.

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/ldap/test` | admin | `{"ldap": <partial LDAP settings>}` or `{}` (stored); merged over the stored config, secret rules apply | `200 LdapTestResult` |
| `POST /api/ldap/test-user` | admin | `{"username": "jdoe", "password": "…", "ldap": <optional partial>}` | `200 LdapUserTestResult` (no user is created; counts toward the directory guard; the password is never logged or audited) |

```ts
type LdapServerResult = { server: string;           // "dc1.example.net:636"
  ok: boolean; security: "ldaps" | "starttls"; latency_ms: number | null;
  tls: { subject: string; issuer: string; not_after: string; verified: boolean } | null;
  active_directory: boolean;                         // rootDSE supportedCapabilities has 1.2.840.113556.1.4.800
  error: string | null };                            // e.g. "certificate verify failed: hostname mismatch"
type LdapTestResult = { ok: boolean; discovered_via_dns: boolean; servers: LdapServerResult[];
  service_bind: { ok: boolean; error: string | null };
  base_dn: { ok: boolean; error: string | null };
  admin_group: { dn: string; found: boolean } | null; viewer_group: { dn: string; found: boolean } | null;
  message: string };
type LdapUserTestResult = { ok: boolean;
  steps: { step: "connect" | "service_bind" | "search_user" | "account_state" | "user_bind" | "groups";
           ok: boolean; detail: string; server: string | null }[];
  user: { dn: string; sam_account_name: string; user_principal_name: string | null; display_name: string | null;
          mail: string | null; disabled: boolean; locked: boolean } | null;
  role: "admin" | "viewer" | null; reason: string | null };   // reason code as above
```

**Users API changes:** `User` gains `source`, `display_name`, `ldap_synced_at`. `POST /api/users` creates
local users only. `PATCH /api/users/{id}` for an LDAP user: `is_active`, `language` allowed; `password`,
`role`, `email` → `409 ldap_managed`. `POST /api/auth/change-password` for an LDAP user → `409 ldap_managed`.
`last_admin` counts active **local** admins. Session cookie: for LDAP users the sliding renewal stops at 12 h
after the login (then 401 → login page).

### [2b-3] Audit log (admin; feature `audit`)
```ts
type AuditEntry = { id: number; time: string; actor_type: "user" | "token" | "system" | "anonymous";
  actor_user_id: number | null; actor_name: string; token_id: number | null; ip: string | null;
  action: string; entity_type: string | null; entity_id: number | null; entity_name: string | null;
  device_id: number | null; source: "local" | "ldap" | "token" | null; reason: string | null;
  changes: Record<string, [unknown, unknown]> };
```
| Method & path | Request | Response |
|---|---|---|
| `GET /api/audit` | Query: `since`, `until`, `actor` (substring of `actor_name`), `actor_user_id`, `action` (exact or prefix ending in `.`, e.g. `device.`), `entity_type`, `entity_id`, `device_id`, `ip`, `page`, `page_size` | page envelope of `AuditEntry`, `time DESC, id DESC` (counts are cheap here: indexed, bounded volume) |
| `GET /api/audit/export.csv` | same filters | `200 text/csv; charset=utf-8` with BOM, `Content-Disposition: attachment; filename="netmon-audit-<from>-<to>.csv"`, columns `time,actor_type,actor_name,ip,action,entity_type,entity_id,entity_name,source,reason,changes` (`changes` as compact JSON), ≤ 100 000 rows (header `X-Netmon-Truncated: true` when cut), streamed |

### [2b-3] Device timeline (viewer; feature `timeline`)
```ts
type TimelineKind = "status" | "notification" | "ack" | "maintenance" | "trap" | "syslog" | "port" | "audit";
type TimelineItem = { kind: TimelineKind; id: number; time: string;
  title: string;                         // short English fallback; the UI builds texts from the fields
  status: Status | null; old_status: Status | null;     // status, port, notification
  severity: number | null;               // syslog
  sensor_id: number | null; sensor_name: string | null;
  message: string;                       // event message / trap summary / syslog message (≤ 500) / audit action
  ref: { type: "event" | "trap" | "syslog" | "audit"; id: number };
  actor: string | null };                // ack / audit
```
`GET /api/devices/{id}/timeline` — query `kinds` (repeatable; default all available: `trap`/`syslog` only when
those features are ON, `audit` only for admins with `audit` ON, `port` always selectable), `since`, `until`,
`cursor`, `limit` (1–200, default 50) → cursor page of `TimelineItem` (`time DESC`, ties by kind order above,
then `id DESC`). `404` device.

### [2b-3] API tokens (always available)
No feature toggle: `/api/tokens*` never answer `409 feature_disabled` and `Authorization: Bearer` is always
accepted (subject to the rules below).
```ts
type ApiToken = { id: number; name: string; prefix: string; role: "admin" | "viewer";
  user_id: number; username: string; created_at: string; expires_at: string;
  last_used_at: string | null; last_used_ip: string | null; revoked_at: string | null;
  state: "active" | "expired" | "revoked" };
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/tokens` | viewer (session only) | Query `all` (admin: every user's tokens) | `{"items": ApiToken[]}` (own; newest first) |
| `POST /api/tokens` | viewer (session only) | `{"name": "backup-script", "role": "viewer", "expires_days": 90}` (`role` ≤ own role → else 422; 1–365) | `201 {"token": "nmt_…", "item": ApiToken}` — the only time the token text is returned |
| `DELETE /api/tokens/{id}` | owner or admin (session only) | — | `204` (sets `revoked_at`; idempotent) |

Usage: `Authorization: Bearer nmt_…` on any other `/api/*` endpoint, with the effective role min(token role,
owner's role). Bearer requests skip the CSRF Origin check, never set cookies, and get `401 unauthenticated`
when the token is unknown/expired/revoked or the feature is OFF.

### [2b-3] WebSocket additions

**Client → server:** `{"type":"subscribe","topics":["syslog","trap"]}`, `{"type":"unsubscribe","topics":[…]}`
→ server answers `{"type":"subscribed","data":{"topics":["syslog"]}}`. Unknown topics are ignored. Topics of a
disabled feature are accepted but receive nothing.

| type | data | When / who |
|---|---|---|
| `syslog.batch` | `{"items": SyslogMessage[], "skipped": 0}` | ≤ 1/s while new records exist; subscribers of `syslog` only |
| `trap.batch` | `{"items": Trap[], "skipped": 0}` | same for `trap` |
| `features.changed` | `{"features": Features}` | after a toggle change; all. Clients refetch `/api/settings/public`. |
| `ingest.receiver` | `{"receiver": ReceiverStatus}` | a receiver changed state (listening/error/disabled); admins only |
| `config.changed` | `entity` gains `"event_rule"`, `"api_token"` (owner's sockets and admins) | as today |
| `sensor.update` | unchanged; event sensors send it on status/condition changes | all |

## [3] Phase 3 contract

Config backup, flows, new-device alerts, SSO (Kerberos, OIDC), reports, NOC kiosk, acknowledge from
Telegram/Teams. Table semantics: [data-model.md § Phase 3](data-model.md#3-phase-3-additions); flows and
decisions: architecture.md § 13. All earlier conventions apply. Everything is **additive** and every feature is
**OFF by default**; a disabled feature's endpoints answer `409 feature_disabled` (exceptions: data-model § [3]
Feature toggles; kiosk endpoints answer `404`).

### [3] Errors
| HTTP | code | When |
|---|---|---|
| 409 | `backup_running` | `POST …/config/backup` while a backup of that device runs (the request is merged; `details: [{"device_id": 3}]`) — informational, the UI shows "already running" |
| 409 | `host_key_mismatch` | Accepting a host key whose fingerprint differs from the presented one (it changed again) |
| 400 | `no_host_key_change` | Accept on a device whose host key is not in state `changed` |
| 422 | `invalid_private_key` | SSH private key does not parse (no key material in the message) |
| 502 | `ssh_error` | `POST …/ssh/test` failed: `message` = error code + detail (`auth_failed: Permission denied`), `details: [{"error": "auth_failed", "step": "auth"}]` |
| 422 | `invalid_keytab` | Keytab upload not parseable / unsupported version |
| 401 | `sso_failed` | Kerberos/OIDC sign-in failed (reason only in the audit log) |
| 401 | `sso_ntlm` | The browser offered NTLM instead of Kerberos (`message` explains the intranet-zone/SPN setup) |
| 409 | `sso_conflict` | OIDC user name clashes with a local/AD user (callback → `/login?sso_error=sso_conflict`) |
| 502 | `oidc_error` | `POST /api/sso/oidc/test`: discovery/JWKS fetch failed (proxy/TLS text) |
| 409 | `report_running` | `POST /api/reports/{id}/run` while that report runs |
| 410 | `ack_expired` | Ack token expired |
| 400 | `ack_invalid` | Ack token malformed or signature invalid |
| 409 | `ack_stale` | The problem the token names is no longer active (recovered or a newer problem) |
| 502 | `telegram_error` | (extended) "Take over this bot" / poller test failed |
| 404 | `not_found` | (kiosk) any kiosk guard failure — deliberately indistinguishable |

### [3] Type changes
```ts
type SensorType = /* … */ | "config_backup" | "new_mac";
type EventKind = /* … */ | "config_change" | "new_device";
type FeatureName = /* 2b-3 names */ | "config_backup" | "flows" | "new_device_alerts" | "sso_kerberos"
  | "sso_oidc" | "reports" | "noc" | "chat_ack";
type User = { /* 2b-3 */ source: "local" | "ldap" | "oidc" };
type TimelineKind = /* 2b-3 */ | "config" | "new_mac";
type EventCondition = { /* 2b-3 */ source: "rule" | "flap" | "backup_failed" | "host_key" | "config_changed" | "new_mac" };
type EventRule = { /* 2b-3 */ action: "warning" | "down" | "ignore" | "config_backup" };
type SshCredentials = { username: string; port: number;
  password: null; password_set: boolean;                 // write-only (secret rules as SnmpCredentials)
  private_key: null; private_key_set: boolean;
  passphrase: null; passphrase_set: boolean;
  enable_password: null; enable_password_set: boolean;
  legacy_algorithms: boolean; credentials_unreadable: boolean };
```
- `Group` gains `ssh_credentials: SshCredentials | null`. `Device` gains `ssh_credentials: SshCredentials |
  null`, `effective_ssh_source: "device" | "group" | "none"`, `effective_ssh_group_id: number | null`,
  `config_backup: "auto" | "on" | "off"`, `config_backup_driver: string | null`, `newdev_excluded_ports:
  number[]`. Create/PATCH accept them (secret rules as `snmp_credentials`).
- `GET /api/settings/public` `features` gains the 8 names; gains `sso: {"kerberos": {"auto_login": true} | null,
  "oidc": {"button_label": "Sign in with Microsoft"} | null}` (null while the feature is OFF).
- `GET /api/health` (now `/api/health/details`) gains `"flows_rollup": "cagg" | "table" | null` and `ingest` gains `"netflow"`, `"ipfix"`,
  `"sflow"` receiver states; `"kerberos": "ready" | "unavailable" | "disabled" | "error"`.
- `Settings` gains every key of data-model § [3] Settings keys (secret rules: `kerberos.keytab` is uploaded through
  its own endpoint, never in `PUT /api/settings`; `oidc.client_secret` write-only with `client_secret_set`).
- `AlertPayload` (webhook) gains `"ack_url": string | null` (set when `chat_ack` is ON and `public_base_url` is set,
  stages problem/escalation/reminder).
- `TelegramChannelConfig` gains `ack_buttons: boolean`, `ack_link: boolean`; Teams config gains `ack_link`; email
  config gains `ack_link`.

### [3] Config backup (feature `config_backup`)
```ts
type BackupStatus = { device_id: number; device_name: string; group_id: number;
  eligible: boolean; reason: "ok" | "disabled_device" | "mode_off" | "no_credentials" | "no_driver" | "host_key_changed";
  mode: "auto" | "on" | "off"; driver: string | null; driver_source: "override" | "template" | "sys_object_id" | null;
  last_attempt_at: string | null; last_result: "ok" | "unchanged" | "failed" | "cancelled" | null;
  last_error: string | null; last_message: string | null; last_trigger: "schedule" | "manual" | "event" | "retry" | null;
  last_duration_ms: number | null; last_success_at: string | null; last_change_at: string | null;
  consecutive_failures: number; next_due_at: string | null; running: boolean; versions: number;
  host_key: HostKey | null };
type HostKey = { algorithm: string; fingerprint: string; state: "pinned" | "changed"; pinned_at: string;
  presented_algorithm: string | null; presented_fingerprint: string | null; changed_at: string | null;
  accepted_by: string | null };
type ConfigVersion = { id: number; device_id: number; version_no: number; collected_at: string;
  trigger: "schedule" | "manual" | "event" | "retry"; driver: string; sha256: string; masked: boolean;
  size_bytes: number; lines: number; added: number; removed: number; initial: boolean; is_latest: boolean };
type ConfigDriver = { id: string; name: string; version: number; confidence: "verified" | "unverified";
  mode: "shell" | "exec"; commands: string[]; match_templates: string[]; notes: string };
type BackupRunnerStatus = { running: number; queued: number; concurrency: number; next_schedule_at: string | null;
  last_schedule_at: string | null; eligible_devices: number; drivers: ConfigDriver[];
  driver_errors: { file: string; error: string }[] };
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/config-backups` | viewer | Query `group_id` (recursive), `result`, `q` (device name), `page`, `page_size` | page of `BackupStatus` (devices with mode ≠ off or with versions), by device name |
| `GET /api/config-backups/status` | viewer | — | `BackupRunnerStatus` |
| `POST /api/config-backups/run` | admin | `{"device_ids": [3, 4]}` or `{}` (all eligible) | `202 {"queued": 24}`; audited `config.backup_all` |
| `GET /api/config-backups/search` | admin | Query `q` (2–200 chars), `regex` (bool), `group_id`, `all_versions` (bool), `since`, `until` | `{"items": [{"device_id": 3, "device_name": "sw1", "version_id": 88, "collected_at": "…", "matches": [{"line": 120, "text": " vlan 20"}], "more": false}], "truncated": false}` (≤ 200 devices, ≤ 20 lines each); `422` invalid regex |
| `GET /api/config-backups/export.zip` | admin | Query `group_id` | `200 application/zip` streamed, `Content-Disposition: attachment; filename="netmon-configs-<yyyymmdd-hhmm>.zip"`, one `<device name>.cfg` per device (latest; names sanitised, duplicates suffixed `-<id>`); audited `config.export`. **[ops]/[next]** At most `config_export_direct_max_devices` devices (setting, default 2000, 1–10 000, by name; § [ops] settings: the ZIP is built in memory, so the max is the measured safe size; more devices: the background `export.config_zip`); when there are more, the export says so: header `X-Netmon-Truncated: true`, a `NETMON-EXPORT-INCOMPLETE.txt` file in the archive ("contains N of M devices"), `devices_total` in the audit entry and a `system` event (see "[next] Configurable ceilings") |
| `GET /api/devices/{id}/config` | viewer | — | `BackupStatus` |
| `POST /api/devices/{id}/config/backup` | admin | — | `202 {"queued": 1}`; `409 backup_running` (merged); `400` with `details: [{"reason": "no_credentials"}]` when not eligible |
| `GET /api/devices/{id}/config/versions` | viewer | `page`, `page_size` | page of `ConfigVersion`, newest first |
| `GET /api/devices/{id}/config/versions/{vid}` | admin | — | `ConfigVersion & {"content": string}`; audited `config.view` (at most once per user/device/10 min) |
| `GET /api/devices/{id}/config/versions/{vid}/download` | admin | — | `200 text/plain; charset=utf-8`, attachment `<device>_<yyyymmdd-hhmm>.cfg`; audited `config.export` |
| `GET /api/devices/{id}/config/diff` | admin | Query `from` (version id), `to` (version id, default latest) | `{"from": ConfigVersion, "to": ConfigVersion, "diff": string, "added": 12, "removed": 3, "truncated": false}` (unified diff text) |
| `POST /api/devices/{id}/config/host-key/accept` | admin | `{"fingerprint": "SHA256:…"}` | `200 HostKey`; `400 no_host_key_change`; `409 host_key_mismatch`; audited `config.host_key_accept` |
| `DELETE /api/devices/{id}/config/host-key` | admin | — | `204` (pin reset); audited `config.host_key_reset` |
| `POST /api/devices/{id}/ssh/test` | admin | `{"ssh_credentials": <partial, optional, merged over effective>, "driver": "<id>" \| null}` | `200 {"ok": true, "steps": [{"step": "connect" \| "host_key" \| "auth" \| "prompt" \| "setup" \| "command", "ok": true, "detail": "ssh-ed25519 SHA256:…", "ms": 120}], "driver": "hpe_comware", "output_preview": "first 20 lines, masked"}`; failure → `502 ssh_error`. Never stores a version. Allowed while the feature is OFF (explicit admin test, like the 2b-3 LDAP test endpoints); a pinned key is enforced; with no pin the key is pinned (TOFU) only while the feature is ON — while OFF the fingerprint is only reported. |

`config.changed` entities gain `config_backup` (status changes: `{"entity": "config_backup", "id": <device id>}`).

### [3] Flows (viewer; feature `flows`)
```ts
type FlowExporter = { id: number; address: string; device_id: number | null; device_name: string | null;
  state: "accepted" | "pending" | "ignored"; protocols: ("netflow5" | "netflow9" | "ipfix" | "sflow5")[];
  sampling_override: number | null; sampling_seen: number | null; first_seen: string; last_seen: string;
  records_per_s: number;               // last 5 min
  both_directions_warning: boolean; unsampled_warning: boolean };
type FlowCounters = { received_datagrams: number; records: number; stored_rows: number;
  dropped: { rate_limited: number; queue_full: number; parse_error: number; no_template: number;
    unknown_exporter: number; ignored_exporter: number; over_budget: number; unsupported: number;
    exporter_limit: number; aggregation_overflow: number; db_error: number } };
type FlowStatus = { receivers: ReceiverStatus[];           // kinds "netflow" | "ipfix" | "sflow" (2b-3 shape)
  counters_since: string; counters: FlowCounters; records_per_s: number; budget_per_s: number;
  queue: number; queue_capacity: number; templates: number; rollup: "cagg" | "table" | null;
  storage_bytes: number | null };                          // admins only (pg_total_relation_size), else null
type FlowQuery = { exporter_id?: number; device_id?: number; if_index?: number; direction?: "in" | "out";
  since?: string; until?: string; limit?: number };        // limit 1–`flow_top_limit_max` (setting, default 100; [1.11 F] was a fixed 100; above it 422 naming the key), default 10; range ≤ 31 d (conversations ≤ 24 h)
type FlowTopItem = { key: string;                          // ip / "tcp/443" / conversation key
  label: string;                                          // "10.0.0.9 (srv1.example.net)" / "https (tcp/443)"
  ip?: string; hostname?: string | null; device_id?: number | null;     // talkers
  protocol?: number; port?: number; app?: string | null;                // applications
  src_ip?: string; dst_ip?: string; src_port?: number; dst_port?: number; in_if?: number; out_if?: number;  // conversations
  bytes: number; packets: number; flows: number; share: number };       // share of the total, 0–1
type FlowTop = { since: string; until: string; source: "minute" | "hour"; total_bytes: number;
  items: FlowTopItem[]; other_bytes: number };
type FlowSeries = { since: string; until: string; bucket_s: number; source: "minute" | "hour";
  interface: { exporter_id: number; if_index: number; name: string; speed_bps: number | null } | null;
  series: { key: string; label: string; direction: "in" | "out"; points: [string, number][] }[] };  // bits/s per bucket
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/flows/status` | viewer | — | `FlowStatus` |
| `GET /api/flows/exporters` | viewer | Query `state` | `{"items": FlowExporter[]}` |
| `PATCH /api/flows/exporters/{id}` | admin | `{"state": "accepted" \| "ignored", "device_id": 3 \| null, "sampling_override": 4096 \| null}` | `FlowExporter`; audited `flows.exporter_update` |
| `DELETE /api/flows/exporters/{id}` | admin | — | `204` (its rows deleted in the background) |
| `GET /api/flows/top/talkers` | viewer | `FlowQuery` + `side` (`src` \| `dst` \| `both`) | `FlowTop` |
| `GET /api/flows/top/applications` | viewer | `FlowQuery` | `FlowTop` |
| `GET /api/flows/top/conversations` | viewer | `FlowQuery` (range ≤ 24 h → else 422) | `FlowTop` |
| `GET /api/flows/interfaces` | viewer | Query `exporter_id`, `since`, `until` | `{"items": [{"exporter_id": 1, "if_index": 5, "name": "Ten-GigabitEthernet1/0/49", "in_bytes": 0, "out_bytes": 0, "speed_bps": 10000000000}]}` (interfaces with traffic, by bytes desc) |
| `GET /api/flows/series` | viewer | `FlowQuery` + `split` (`none` \| `app` \| `host`, top 8 + other) | `FlowSeries` |

Requires `exporter_id` or `device_id` for interface-level queries; without both, tops are over all accepted
exporters (each flow counted once per exporter — the UI shows "may double count when several exporters see the
same traffic").

### [3] New-device alerts (feature `new_device_alerts`)
```ts
type KnownMac = { mac: string; state: "baseline" | "new" | "known" | "allowed"; vendor: string | null;
  locally_administered: boolean;
  first_seen: string; first_device_id: number | null; first_device_name: string | null;
  first_if_index: number | null; first_port_name: string | null; first_vlan: number | null;
  first_ip: string | null; first_hostname: string | null;
  last_seen: string; last_device_id: number | null; last_device_name: string | null;
  last_port_name: string | null; last_vlan: number | null;
  ip: string | null; hostname: string | null;                   // current (2b-2 MAC→IP, dns_cache)
  detected_at: string | null; ack_at: string | null; ack_by: string | null; ack_comment: string };
type AllowEntry = { id: number; prefix: string; bits: 24 | 28 | 36 | 48; vendor: string | null;
  comment: string; created_by: string | null; created_at: string };
type NewDeviceStatus = { learning: boolean; learning_until: string | null; scope_group_ids: number[];
  switches_in_scope: number; switches_baselined: number; known: number; new_unacknowledged: number;
  last_detection_at: string | null };
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/new-devices/status` | viewer | — | `NewDeviceStatus` |
| `GET /api/new-devices` | viewer | Query `state` (repeatable), `device_id`, `group_id`, `q` (MAC prefix / vendor / IP / hostname substring), `since` (detected or first seen), `page`, `page_size` | page of `KnownMac` (`new` first, then `detected_at`/`first_seen` desc) |
| `POST /api/new-devices/acknowledge` | admin | `{"macs": ["00:1b:21:aa:00:01"], "comment": "New laptop for Dana"}` (1–500) | `{"acknowledged": 1}`; conditions removed; audited `newdev.acknowledge` |
| `DELETE /api/new-devices/{mac}` | admin | — | `204` (forget); audited `newdev.forget` |
| `POST /api/new-devices/restart-learning` | admin | — | `NewDeviceStatus` (learning until now + `newdev_learning_days`); audited |
| `GET /api/new-devices/allowlist` | viewer | — | `{"items": AllowEntry[]}` |
| `POST /api/new-devices/allowlist` | admin | `{"prefix": "3c:a8:2a", "comment": "HP printers"}` (MAC, OUI or 28/36-bit prefix; separators `:` `-` `.` or none accepted) | `201 AllowEntry`; `409 conflict` duplicate; `422` invalid |
| `DELETE /api/new-devices/allowlist/{id}` | admin | — | `204` |

Excluding ports: `PATCH /api/devices/{id}` `newdev_excluded_ports`.

### [3] Single sign-on
**Kerberos** (feature `sso_kerberos`):

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/auth/sso/kerberos` | public | header `Authorization: Negotiate <b64>` (optional) | no header → `401` `WWW-Authenticate: Negotiate`, error body `{"code": "sso_challenge"}`; valid → `200 {"user": User}` + session cookie (+ `WWW-Authenticate: Negotiate <mutual>` when the context produced a token); NTLM → `401 sso_ntlm` **without** a new challenge; invalid → `401 sso_failed` without a challenge; AD lookup failures as 2b-3 (`401 invalid_credentials` mapped to `sso_failed`, `503 directory_unavailable`); throttled with the 2b-3 IP throttle (failures only) |
| `GET /api/sso/kerberos` | admin | — | `{"realms": ["EXAMPLE.NET"], "auto_login": true, "keytab_set": true, "keytab_uploaded_at": "…", "keytab_entries": [{"principal": "HTTP/netmonitor.example.net@EXAMPLE.NET", "kvno": 3, "enctype": 18, "enctype_name": "aes256-cts-hmac-sha1-96"}], "warnings": ["rc4_only" \| "no_http_principal"], "platform_supported": true, "state": "ready" \| "unavailable" \| "disabled" \| "error", "error": null}` |
| `PUT /api/sso/kerberos` | admin | `{"realms": [...], "auto_login": true}` | same shape |
| `POST /api/sso/kerberos/keytab` | admin | `multipart/form-data` field `file` (≤ 64 KiB) | same shape; `422 invalid_keytab`; audited `sso.keytab_upload` (no content) |
| `DELETE /api/sso/kerberos/keytab` | admin | — | same shape (feature turned OFF first → else `409 conflict`) |

The `/api/sso/kerberos*` admin endpoints work while the feature is OFF (prepare before enabling); only
`/api/auth/sso/kerberos` is gated.

**OIDC** (feature `sso_oidc`; the `/api/sso/oidc*` admin endpoints work while OFF):

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/auth/oidc/start` | public | Query `next` (relative path, default `/`) | `302` to the authorize endpoint + `Set-Cookie: netmon_oidc=…`; OFF → `409` JSON |
| `GET /api/auth/oidc/callback` | public | Query `code`, `state` (or `error`, `error_description`) | success: `200 text/html` (sets the session cookie, navigates to `next`); failure: `302 /login?sso_error=<code>` with code ∈ `sso_failed`, `sso_conflict`, `not_in_group`, `oidc_group_overage`, `oidc_error`, `feature_disabled`, `inactive` |
| `GET /api/sso/oidc` | admin | — | `{"tenant_id": "…", "client_id": "…", "client_secret": null, "client_secret_set": true, "client_secret_expires_at": null, "role_source": "app_roles", "admin_values": [...], "viewer_values": [...], "button_label": null, "redirect_uri": "https://netmonitor.example.net/api/auth/oidc/callback"}` (`redirect_uri` from `public_base_url`, else from the request) |
| `PUT /api/sso/oidc` | admin | the writable fields (secret rules) | same shape |
| `POST /api/sso/oidc/test` | admin | — | `200 {"ok": true, "issuer": "…", "jwks_keys": 3, "latency_ms": 420}`; `502 oidc_error` |

Logout (`POST /api/auth/logout`) unchanged; the SPA sets `sessionStorage['netmon.sso.skip'] = '1'` so the login
page does not sign in again automatically. Audit: `auth.login` with `source` `ldap` / `oidc` and new field value
`method` in `changes` (`{"method": [null, "kerberos"]}`); failures `auth.login_failed` with reasons `sso_failed`,
`sso_ntlm`, `sso_realm`, `sso_conflict`, `oidc_group_overage` + the 2b-3 reasons.

### [3] Reports (feature `reports`)
```ts
type ReportSection = "availability" | "top_alerts" | "flapping_ports" | "port_errors" | "config_changes"
  | "new_devices" | "top_talkers";
type Report = { id: number; name: string; enabled: boolean; language: "en" | "he";
  scope_group_ids: number[]; scope_device_ids: number[]; sections: ReportSection[];
  schedule: "weekly" | "monthly" | "none"; weekday: number | null; month_day: number | null; send_time: string | null;
  email_to: string[]; channel_ids: number[]; next_run_at: string | null;
  last_run: { id: number; status: ReportRunStatus; finished_at: string | null } | null;
  created_at: string; updated_at: string };
type ReportRunStatus = "running" | "ok" | "partial" | "failed";
type ReportRun = { id: number; report_id: number | null; report_name: string; trigger: "schedule" | "manual";
  period_start: string; period_end: string; started_at: string; finished_at: string | null;
  status: ReportRunStatus; language: "en" | "he"; created_by: string | null;
  deliveries: { target: string; ok: boolean; error: string | null; at: string }[] };
type AvailabilityRow = { device_id: number; device_name: string; group_name: string;
  sensor_id: number | null; availability: number | null;  // percent, 2 decimals; null = n/a
  measured_s: number; downtime_s: number; outages: number; longest_outage_s: number };
type ReportData = { generated_at: string; period_start: string; period_end: string; timezone: string;
  scope_label: string; sections: ReportSection[];
  notes: { section: ReportSection; note: "feature_off" | "no_data" }[];
  availability?: { overall: number | null; devices: AvailabilityRow[]; not_measured: { device_id: number; device_name: string }[];
    groups: { group_id: number; group_name: string; availability: number | null; devices: number }[] };
  top_alerts?: { sensor_id: number; sensor_name: string; device_name: string; notifications: number; problem_s: number }[];
  flapping_ports?: { device_id: number; device_name: string; if_index: number; port_name: string; episodes: number; transitions: number }[];
  port_errors?: { device_id: number; device_name: string; if_index: number | null; port_name: string; errors: number; source: "sensor" | "snapshot" }[];
  config_changes?: { device_id: number; device_name: string; changes: number; last_change_at: string; added: number; removed: number }[];
  new_devices?: { mac: string; vendor: string | null; ip: string | null; hostname: string | null; switch_name: string | null; port_name: string | null; detected_at: string; acknowledged: boolean }[];
  top_talkers?: { hosts: FlowTopItem[]; applications: FlowTopItem[] } };
```
| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/reports` | viewer | — | `{"items": Report[]}` (≤ 100, by name) |
| `POST /api/reports` | admin | writable fields | `201 Report`; validation per data-model (422); `config.changed` entity `report` |
| `GET /api/reports/{id}` | viewer | — | `Report` |
| `PATCH /api/reports/{id}` | admin | subset | `Report` (`next_run_at` recomputed) |
| `DELETE /api/reports/{id}` | admin | — | `204` (runs kept with `report_id` null) |
| `POST /api/reports/{id}/run` | admin | `{"period_start": "…", "period_end": "…", "send": false}` (default: the last scheduled period; ≤ 92 days) | `202 ReportRun` (`running`); `409 report_running` |
| `POST /api/reports/preview` | admin | `{"report": <writable fields>, "period_start", "period_end"}` | `202 ReportRun` (not sent; `report_id` null) |
| `GET /api/reports/runs` | viewer | Query `report_id`, `page`, `page_size` | page of `ReportRun`, newest first |
| `GET /api/reports/runs/{id}` | viewer | — | `ReportRun & {"data": ReportData}` |
| `GET /api/reports/runs/{id}/html` | viewer | — | `200 text/html; charset=utf-8`, attachment `netmon-report-<name>-<yyyymmdd>.html` (self-contained, the email body) |
| `POST /api/reports/runs/{id}/resend` | admin | `{"targets": ["email:ops@example.net", "channel:4"]}` (default: the failed ones) | `202 ReportRun` |

WS: `report.run` `{"run": ReportRun}` on start/finish (admins and viewers).

### [3] NOC kiosk (feature `noc`)
Management (admin):

| Method & path | Request | Response |
|---|---|---|
| `GET /api/kiosk-screens` | — | `{"items": KioskScreen[]}` |
| `POST /api/kiosk-screens` | writable fields | `201 {"token": "nmk_…", "url": "https://netmonitor.example.net/noc#nmk_…", "item": KioskScreen}` — token shown only here; `url` null without `public_base_url` (the UI builds it from `location.origin`) |
| `PATCH /api/kiosk-screens/{id}` | subset | `KioskScreen` (open kiosk WS connections receive `kiosk.refresh`) |
| `POST /api/kiosk-screens/{id}/regenerate` | — | `{"token", "url", "item"}`; old token invalid immediately (WS closed 4403) |
| `DELETE /api/kiosk-screens/{id}` | — | `204` |

```ts
type KioskWidget = "summary" | "down_devices" | "problems" | "recent_alerts" | "map" | "group_tiles";
type KioskScreen = { id: number; name: string; enabled: boolean; token_prefix: string;
  allowed_sources: string[]; scope_group_id: number | null; scope_group_name: string | null;
  widgets: KioskWidget[]; language: "en" | "he"; show_addresses: boolean; refresh_s: number;
  last_seen_at: string | null; last_seen_ip: string | null; created_at: string; updated_at: string };
type KioskView = { screen: { name: string; language: "en" | "he"; widgets: KioskWidget[]; refresh_s: number };
  generated_at: string; timezone: string;
  summary: { device_counts: StatusCounts; sensor_counts: StatusCounts; acknowledged: number; in_maintenance: number } | null;
  down_devices: { id: number; name: string; group: string; host: string | null;      // host only with show_addresses
    status: "down" | "unreachable"; since: string | null; acknowledged: boolean }[] | null;     // ≤ 100
  problems: { sensor_id: number; sensor_name: string; device_name: string; status: Status; message: string;
    since: string | null; acknowledged: boolean }[] | null;                                     // ≤ 50
  recent_alerts: { time: string; device_name: string; sensor_name: string; old_status: Status | null;
    new_status: Status | null; message: string }[] | null;                                      // ≤ 20
  group_tiles: { id: number; name: string; status: Status; counts: StatusCounts }[] | null;     // top-level groups of the scope
  map: { nodes: { id: number; name: string; status: Status; x: number | null; y: number | null; kind: string }[];
         links: { a: number; b: number; status: "up" | "down" | "unknown" }[] } | null };
```
Kiosk access (no session; header `X-Netmon-Kiosk: nmk_…`; guard per architecture § 13.7; every failure `404
not_found`, 30 failures per IP per 5 min → `429`):

| Method & path | Response |
|---|---|
| `GET /api/kiosk/view` | `KioskView` (widgets not configured are `null`); `Cache-Control: no-store` |
| WS `/ws/kiosk` | first client message `{"type": "kiosk_auth", "token": "nmk_…"}` within 5 s → `{"type": "kiosk.ready"}`; failure → close 4401; then server messages `{"type": "kiosk.refresh"}` (debounced 5 s) and close 4403 when the screen/feature is disabled or the token regenerated |

### [3] Acknowledge from chat (feature `chat_ack`)
| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/chat-ack/resolve` | viewer (session) | `{"token": "a1.…"}` | `200 {"sensor": Sensor, "device_name": "core-sw", "problem_since": "…", "event_id": 991, "active": true, "acknowledgement": Acknowledgement \| null, "can_acknowledge": true}`; `400 ack_invalid`; `410 ack_expired` (`active` false when stale — not an error here) |
| `POST /api/chat-ack/acknowledge` | admin (session) | `{"token": "a1.…", "comment": "On it"}` (≤ 1000) | `200 Sensor`; `409 ack_stale`; `409 not_acknowledgeable`; already acknowledged → `200` unchanged (idempotent); audited `sensor.acknowledge` with `changes.via = [null, "link"]` |
| `GET /api/chat-links` | viewer | Query `all` (admin) | `{"items": [{"id": 1, "user_id": 2, "username": "jdoe", "provider": "telegram", "display": "@jdoe", "linked_at": "…", "last_used_at": null}]}` |
| `POST /api/chat-links/codes` | viewer (session) | `{"provider": "telegram"}` | `201 {"code": "NM-7KQ2MZ4P", "expires_at": "…", "bot_usernames": ["NetMonOpsBot"], "instructions": "/link NM-7KQ2MZ4P"}` |
| `DELETE /api/chat-links/{id}` | owner or admin | — | `204`; audited `chatack.unlink` |
| `GET /api/chat-ack/telegram/status` | admin | — | `{"pollers": [{"bot_username": "NetMonOpsBot", "channel_ids": [4], "state": "polling", "last_error": null, "updated_at": "…"}]}` |
| `POST /api/notification-channels/{id}/telegram/take-over` | admin | — | `200 {"ok": true}` (calls `deleteWebhook`); `502 telegram_error`; audited |

API tokens (2b-3) are refused on `/api/chat-ack/*` and `/api/chat-links*` (`403 forbidden`).

**Telegram message additions** (problem/escalation/reminder, `chat_ack` ON): `sendMessage` gains `"reply_markup":
{"inline_keyboard": [[{"text": "Acknowledge", "callback_data": "a1.…"}]]}` (`ack_buttons`) or `[[{"text":
"Acknowledge", "url": "https://netmonitor.example.net/ack#a1.…"}]]` (`ack_link`). After a press:
`answerCallbackQuery {"callback_query_id", "text": "Acknowledged" | <reason>, "show_alert": <refusal>}` and
`editMessageReplyMarkup {"chat_id", "message_id", "reply_markup": {"inline_keyboard": [[{"text": "✓ jdoe 12:03",
"callback_data": "noop"}]]}}`. Reason texts (en/he): not linked → "Your Telegram account is not linked to
NetworkMonitor (My profile → Chat accounts)", not admin → "Only administrators can acknowledge", expired / invalid /
stale / already acknowledged.

**Teams card addition:** `actions` gains, before "Open in NetworkMonitor", `{"type": "Action.OpenUrl", "title":
"Acknowledge" | "אישור טיפול", "url": "https://netmonitor.example.net/ack#a1.…"}` (`ack_link`, stages
problem/escalation/reminder). **Email:** a button-styled link "Acknowledge" with the same URL (`ack_link`).
**Webhook:** `ack_url` (see Type changes).

### [3] Timeline
`TimelineKind` gains `config` (from `config_change` events, `ref.type = "event"`; viewers see the item, the diff
link is admin-only) and `new_mac` (from `new_device` events). Available when the respective features have data.

### [3] Audit actions (feature `audit`)
`config.view`, `config.export`, `config.backup_all`, `config.remask` [1.8.1], `config.host_key_accept`, `config.host_key_reset`,
`device.update` covers `ssh_credentials` (secrets as `***`), `flows.exporter_update`, `newdev.acknowledge`,
`newdev.forget`, `newdev.restart_learning`, `newdev.allowlist_create|delete`, `sso.keytab_upload`,
`sso.keytab_delete`, `sso.settings_update`, `report.create|update|delete|run|resend`,
`kiosk_screen.create|update|delete|regenerate`, `chatack.press` (Telegram, with reason), `chatack.link`,
`chatack.unlink`, `channel.telegram_take_over`; `sensor.acknowledge` gains `changes.via`.

### [3] WebSocket additions
| type | data | When / who |
|---|---|---|
| `config_backup.update` | `{"device_id": 3, "status": BackupStatus}` | attempt start/finish; all |
| `config_backup.changed` | `{"device_id": 3, "version": ConfigVersion}` | a new non-initial version; all |
| `flows.exporter` | `{"exporter": FlowExporter}` | new exporter / state change; admins |
| `new_device.detected` | `{"items": KnownMac[], "summary_count": 0}` | after a detection run with new MACs; all |
| `report.run` | `{"run": ReportRun}` | run start/finish; all |
| `chat_ack.poller` | `{"bot_username": "…", "state": "polling" \| "error", "last_error": null}` | admins |
| `config.changed` | `entity` gains `report`, `kiosk_screen`, `flow_exporter`, `mac_allowlist`, `config_backup` | as today |
| `features.changed` | 8 new names | as 2b-3 |

## [3b] Phase 3b contract

"Ask the network" assistant on Amazon Bedrock and the AI features. Table semantics:
[data-model.md § Phase 3b](data-model.md#3b-phase-3b-additions); flows and decisions: architecture.md § 14. All
earlier conventions apply. Everything is additive and **OFF by default**. **Every endpoint below is `admin`**
(viewer → `403 forbidden`) and **session only** (API tokens → `403 forbidden`), except where a row says otherwise.
While `assistant` is OFF the endpoints answer `409 feature_disabled` (`details: [{"feature": "assistant"}]`)
except the preparation endpoints listed in data-model § [3b] Feature toggles; an AI feature's own endpoints answer
`409 feature_disabled` with its own name while it is OFF, and `409 feature_idle` (`details: [{"feature":
"ai_config_diff", "needs": ["send_config_excerpts"]}]`) while ON but a dependency is missing.

### [3b] Errors
| HTTP | code | When / `message` (en; he in i18n) |
|---|---|---|
| 422 | `assistant_test_required` | Enabling (or changing a connection field while ON) without a valid `test_id`: "Run a successful Test connection first" |
| 422 | `credentials_required_for_endpoint_change` | An endpoint URL changed while stored credentials are kept (rule under "[3b] Assistant settings, test, certificate"); `details: [{"loc": ["body", "<field>"], "msg"}]`, field names only |
| 422 | `feature_dependency` | `assistant` ON while `audit` is OFF, or `audit` OFF while `assistant` is ON (`details: [{"feature": "assistant", "requires": "audit"}]`) |
| 409 | `feature_idle` | AI feature ON but a dependency is missing (see above) |
| 409 | `assistant_busy` | This user already has a running question (`details: [{"message_id": 340}]`) |
| 429 | `assistant_busy` | Global concurrency reached ("Too many questions are running, try again shortly") |
| 429 | `assistant_cap_reached` | `details: [{"cap": "user_daily" \| "monthly_tokens" \| "monthly_cost" \| "purpose_daily" \| "chat_hourly", "limit": 50, "used": 50, "resets_at": "…"}]` |
| 409 | `conversation_full` | 40 turns reached — start a new conversation |
| 422 | `model_not_allowed` | **[3b owner]** `POST /api/assistant/ask` with a `model_id` that is not one of the allowed chat models (`details: [{"loc": ["body", "model_id"], "model_id": "…", "allowed": ["us.anthropic…", …]}]`) |
| 422 | `invalid_certificate` | Upload not parseable, not a leaf (`CA:TRUE`), no Digital Signature usage, expired, unsupported key (`details: [{"reason": "…"}]`) |
| 422 | `invalid_private_key` | Key not parseable / wrong password (no key material in the message) |
| 422 | `key_mismatch` | Key does not match the certificate |
| 502 | `bedrock_throttled` | "Amazon Bedrock is busy (throttled). Try again in a minute." |
| 502 | `bedrock_quota` | "Your AWS account's Bedrock quota is exhausted for this model." |
| 502 | `bedrock_model_access` | "This model is not enabled for your AWS account in <region> (Bedrock → Model access)." |
| 502 | `bedrock_access_denied` | "AWS denied access: the role/user lacks bedrock:InvokeModel… on this model or profile." (+ AWS text) |
| 502 | `bedrock_model_invalid` | "The model ID is not valid in <region>. Use an inference profile ID (e.g. eu.anthropic…)." |
| 502 | `bedrock_unavailable` | "Amazon Bedrock could not answer right now." |
| 502 | `bedrock_validation` | AWS message (≤ 300 chars) |
| 502 | `aws_auth_failed` | "AWS rejected the credentials." (+ AWS error type) |
| 502 | `aws_token_expired` | AWS answered `ExpiredTokenException` / `ExpiredToken`: "AWS rejected the credentials: the session token has expired. …" — paste fresh temporary credentials (access key id, secret, session token). Same retry (forced credentials refresh) and `error` state as `aws_auth_failed` |
| 409 | `aws_session_token_required` | `access_key` mode with a temporary key id (`ASIA…`) and no `session_token`: the Test fails at the `credentials` step before any AWS call ("The access key id is a temporary key (ASIA…): it needs the session token. …") |
| 502 | `aws_clock_skew` | "The server clock differs from AWS time by more than 5 minutes (NTP)." (`details: [{"server_time": "…"}]`) |
| 502 | `rolesanywhere_failed` | AWS message + hint |
| 502 | `aws_network` | "Cannot reach <host>: <exception text>" (`details: [{"host": "…", "via": "direct" \| "proxy http://…"}]`) |
| 504 | `assistant_timeout` | "The answer took too long." |
| 502 | `kb_unavailable` | Knowledge Base test failed (AWS text) |
| 409 | `walk_running` | A walk of this device is running |
| 409 | `template_exists` | `POST /api/device-templates/user` with an existing id and `overwrite: false` |
| 422 | `invalid_template` | Template YAML fails validation (`details`: validator errors `[{"path": "sensors[2].oid", "error": "…"}]`) |

In an SSE stream, errors after the stream started arrive as `event: error` with the same `{code, message, details}`.

### [3b] Type changes
```ts
type FeatureName = /* phase-3 names */ | "assistant" | "ai_explain_alert" | "ai_correlation" | "ai_alert_notes"
  | "ai_config_diff" | "ai_syslog_digest" | "ai_rule_drafts" | "ai_template_drafts" | "ai_knowledge"
  | "ai_chat_ask" | "ai_report_summary";
type AlertRule = { /* … */ ai_note: boolean };                 // create/PATCH accept it
type Report = { /* … */ ai_summary: boolean };
type ReportRun = { /* … */ ai_summary_status: "ok" | "failed" | "skipped_cap" | "timeout" | "unverified_numbers" | "disabled" | null };
type ReportData = { /* … */ ai_summary: string | null };
type TelegramChannelConfig = { /* … */ ai_ask: boolean };
type EmailChannelConfig = { /* … */ ai_note_email: boolean };
type AssistantState = "disabled" | "unconfigured" | "ready" | "degraded" | "error";
```
- `GET /api/health` (now `/api/health/details`) gains `"assistant": AssistantState`.
- `GET /api/settings/public` `features` gains the 11 names (viewers see them too; all 3b UI is admin-only anyway).
- `GET /api/settings` gains the 3b scalar keys of data-model § [3b] Settings (except `assistant`, `assistant_kb`,
  which are only in `/api/assistant/settings` and `/api/assistant/knowledge`); `PUT /api/settings` accepts the
  scalar keys; `feature_assistant_enabled: true` / `feature_ai_knowledge_enabled: true` → `422
  assistant_test_required`.
- Audit `source` gains `"telegram"`.

### [3b] Assistant settings, test, certificate
```ts
type AssistantSettings = {
  enabled: boolean;                                   // = feature_assistant_enabled
  state: AssistantState; state_error: { code: string; message: string; at: string } | null;
  auth_mode: "roles_anywhere" | "access_key" | "default_chain";
  region: string; model_id: string; model_id_light: string | null;
  endpoint_url: string | null; control_endpoint_url: string | null;
  proxy_mode: "env" | "direct" | "custom"; proxy_url: string | null; prompt_caching: boolean;
  access_key_id: string | null;
  secret_access_key: null; secret_access_key_set: boolean; secret_access_key_unreadable: boolean;
  session_token: null; session_token_set: boolean; session_token_unreadable: boolean;  // optional, temporary (ASIA…) keys
  access_key_created_at: string | null;
  ra_region: string | null; ra_endpoint_url: string | null;
  ra_trust_anchor_arn: string | null; ra_profile_arn: string | null; ra_role_arn: string | null;
  ra_session_seconds: number;
  certificate: CertInfo | null;                       // uploaded or host files
  send_config_excerpts: boolean; redact_internal_ips: boolean; internal_cidrs: string[]; chat_redact_ips: boolean;
  prices: { currency: string; input_per_mtok: number | null; output_per_mtok: number | null;
            cache_read_per_mtok: number | null; cache_write_per_mtok: number | null };
  // [3b owner] models offered in the chat composer (writable, ≤ 8, unique ids, label ≤ 60 chars or null;
  // null/[] = default). NOT a connection field: changing it needs no new Test (a model_id change still does)
  chat_models: ChatModel[];
  chat_models_effective: ChatModel[];   // read-only: main model first (always allowed, the default), then the
                                        // configured entries; [] configured = [model_id, model_id_light if set]
  last_test: { ok: boolean; at: string; by: string; error_code: string | null } | null;
  warnings: ("cert_expiring" | "vpce_via_proxy" | "stream_buffered" | "cache_unsupported" | "access_key_old" | "key_file_mode"
             | "global_inference_profile" | "arn_accounts_differ" | "temporary_credentials")[];
  // temporary_credentials: access_key mode with a session token — they expire (hours); for the server use an
  // IAM user key, Roles Anywhere or the default chain
  // [3b owner decisions] data location per profile prefix, CSR flow
  profile: ProfileInfo; profile_light: ProfileInfo;            // classification of model_id / model_id_light
  profile_scopes: { scope: "global" | "geo" | "in_region" | "arn"; prefix: string;
                    explanation: { en: string; he: string } }[];   // the trade-off table shown in the form
  recommended: { region: "us-east-1"; profile_prefix: "us" };
  certificate_host_files: boolean;                             // NETMON_AWS_RA_CERT_FILE/_KEY_FILE in use
  csr: { subject: string; created_at: string; pem: string; key_unreadable: boolean } | null };  // pending CSR
type ChatModel = { id: string; label: string | null };      // id: model / inference-profile id ([A-Za-z0-9.:/_-]{1,256})
type ProfileInfo = { scope: "global" | "geo" | "in_region" | "arn" | null; prefix: string | null;
  geography: string | null; explanation: { en: string; he: string } | null;
  warning: "global_inference_profile" | null };              // global. → warning only, never refused
type CertInfo = { source: "uploaded" | "files"; subject: string; issuer: string; serial_hex: string; serial_decimal: string;
  not_before: string; not_after: string; key_type: "rsa" | "ec"; key_bits: number; sha256: string;
  chain: { subject: string; not_after: string }[]; uploaded_at: string | null; key_unreadable: boolean };
type AssistantTestStep = { step: "config" | "credentials" | "endpoint" | "converse" | "knowledge"; ok: boolean;
  detail: string; ms: number; error_code: string | null };
type AssistantTestResult = { ok: boolean; test_id: string | null; expires_at: string | null;
  steps: AssistantTestStep[]; via: string; endpoint_host: string; address_class: "private" | "public" | null;
  model_id: string; time_to_first_event_ms: number | null;
  usage: { input_tokens: number; output_tokens: number } | null; warnings: string[];
  error: { code: string; message: string } | null };
// step error_code: a mapped AWS code (api.md [3b] Errors) or "validation_error" (config step); warnings as in
// AssistantSettings (+ "stream_buffered", "global_inference_profile", "temporary_credentials" when the tested
// access-key settings carry a session token)
```
| Method & path | Request | Response |
|---|---|---|
| `GET /api/assistant/settings` | — | `AssistantSettings` (allowed while OFF) |
| `PUT /api/assistant/settings` | partial `AssistantSettings` writable fields + optional `"enabled": bool`, `"test_id": string` (secret rules for `secret_access_key` (≤ 256) and `session_token` (≤ 4096, base64 characters; whitespace removed): omitted/null keeps, `""` clears, string replaces; both stored encrypted, audited only as changed) | `AssistantSettings`; `422` validation; `422 credentials_required_for_endpoint_change` (rule below; checked before `assistant_test_required`); `422 assistant_test_required`; `422 feature_dependency`; audited `assistant.settings_update` (+ `feature.enable|disable`) |
| `POST /api/assistant/test` | `{"settings": <partial writable fields, optional>}` merged over stored | `200 AssistantTestResult` (also when `ok` is false — the step carries the code); `422 credentials_required_for_endpoint_change` when `settings` carry an endpoint URL that is not saved (rule below; nothing is sent); `429 rate_limited` (10 per admin per 10 min); audited `assistant.test` |
| `POST /api/assistant/cert` | `multipart/form-data`: `file` (PEM cert[+chain] or `.pfx`/`.p12`, ≤ 64 KiB), `key` (PEM, optional with PEM), `password` (optional) | `200 CertInfo`; `422 invalid_certificate` / `invalid_private_key` / `key_mismatch`; audited `assistant.cert_upload` (metadata) — refused `409 conflict` when host files are configured |
| `DELETE /api/assistant/cert` | — | `204`; `409 conflict` while `assistant` is ON with `auth_mode = roles_anywhere`; audited |
| `POST /api/assistant/cert/csr` | `{"common_name": "netmonitor-bedrock.example.net", "key_type": "rsa" \| "ec", "key_size": 2048 \| 3072 \| 4096 \| 256 \| 384 \| null, "organization": null, "organizational_unit": null}` | `200 {"subject", "created_at", "pem"}` — key generated and kept on the server (encrypted, never returned); replaces a pending CSR; `409 conflict` with host files; audited `assistant.csr_create`. Then `POST /api/assistant/cert` with only `file` (the issued certificate) uses the pending key (`422 key_mismatch` when it does not match) and clears the CSR |
| `GET /api/assistant/cert/csr` | — | `200 application/pkcs10` (`attachment; filename="netmonitor-bedrock.csr"`); `404` when none |
| `DELETE /api/assistant/cert/csr` | — | `204` (discard the pending CSR and its key); audited `assistant.csr_delete` |
| `POST /api/assistant/models` | `{"settings": <partial, optional>}` | `200 {"items": [{"id": "eu.anthropic.claude-…", "name": "…", "kind": "inference_profile" \| "foundation_model", "streaming": true, "status": "ACTIVE"}], "error": null}` (Anthropic only); on failure `200 {"items": [], "error": {"code", "message"}}`; `422 credentials_required_for_endpoint_change` as for the test |
| `GET /api/assistant/status` | — (409 while `assistant` is OFF) | `{"state", "state_error", "tools": [{"name": "search_syslog", "available": false, "reason": "feature_off:syslog"}], "features": [{"name": "ai_correlation", "enabled": true, "idle_reason": null, "status_line": "2 open incidents"}], "me": {"questions_today": 3, "daily_limit": 50, "running_message_id": null}, "month": UsageMonthSummary, "chat_models": ChatModel[] /* = chat_models_effective */, "default_model_id": "us.anthropic…" \| null}` |

**Endpoint change → stored credentials entered again (owner decision, as for AWS connections in 1.9.0).** Stored
credentials are never used against an endpoint URL that was not saved together with them: the requests signed with
them (Bedrock calls, Roles Anywhere `CreateSession`, Knowledge Base `Retrieve`) and the session token reach the
endpoint, and a signed request can be replayed to AWS within its validity window. So an admin without the key must
not be able to point an endpoint at their own host. `PUT /api/assistant/settings`, `POST /api/assistant/test` and
`POST /api/assistant/models` answer `422 credentials_required_for_endpoint_change` when
- `endpoint_url`, `control_endpoint_url` or `ra_endpoint_url` is **added or changed** (compared case-insensitively
  without a trailing slash), or `auth_mode` changes to one that uses stored material it did not use before while
  any endpoint URL (the Knowledge Base `endpoint_url` included) is configured, **and**
- the auth mode uses stored material that the request does not enter again: `access_key` → `secret_access_key`
  (when stored) and `session_token` (when stored; `""` clears it, which also satisfies the rule);
  `roles_anywhere` → the uploaded certificate key (`certificate`) and a pending CSR key (`csr`). These cannot travel
  in a `PUT`: delete the certificate (or the CSR), save the endpoint change, then upload the certificate and its key
  again (or generate a new CSR). **[1.10.0]** An uploaded certificate is confirmed with its private key
  (`certificate_private_key`, proof of possession; see "[1.10.0] Endpoint change re-entry" under the AWS
  connections); a CSR as before.

`PUT /api/assistant/knowledge` and `POST /api/assistant/knowledge/test` apply the same rule to the Knowledge Base
`endpoint_url` (added or changed) with the material of the assistant connection: they accept the write-only
`secret_access_key` and `session_token`, which must equal the stored ones (never stored or audited by these
endpoints); `certificate` / `csr` as above.

`message` names the fields to enter again; `details: [{"loc": ["body", "<field>"], "msg": "<what to do>"}]`, field
names only, never values. Removing endpoint URLs only (back to the AWS defaults) never needs re-entry.
`default_chain` has no stored material and is not affected, nor are host certificate files
(`NETMON_AWS_RA_*_FILE`). A test whose `settings` carry their own `secret_access_key` (and `session_token` when one
is stored) is not affected.

**[1.9] `default_chain` endpoint overrides are audited, not blocked (owner decision 6).** In `default_chain` the
server's own credentials (environment / container credentials / EC2 IMDSv2) sign the requests sent to the endpoint
overrides, so an override change redirects the host's credentials without any re-entry. Every
`PUT /api/assistant/settings` or `PUT /api/assistant/knowledge` that adds, changes or removes `endpoint_url`,
`control_endpoint_url`, `ra_endpoint_url` or the Knowledge Base `endpoint_url` (compared as above) while the
resulting `auth_mode` is `default_chain` — and a switch INTO `default_chain` while any of them is configured —
writes one extra audit row `assistant.endpoint_override_change` (entity `assistant` / `connection` or
`knowledge_base`, `reason: "default_chain_endpoint_override"`) in the same transaction:
`changes: {"<key>": [old_host, new_host], "auth_mode": [old, "default_chain"] /* on a switch only */, "note": [null,
"<explanation>"]}`, keys `endpoint_url` / `control_endpoint_url` / `ra_endpoint_url` / `kb.endpoint_url`; on a switch
every configured override is listed. Hosts are `scheme://host[:port]` only (lower case), never a path, query, user
info, credential or token. No row when no override changed (unrelated saves, the same URL in other case / with a
slash) or when the resulting mode is not `default_chain`. No block and no extra role check; the other modes keep
the re-entry rule above. `assistant.settings_update` is written as before.

**[1.9] Probes with the host's credentials are audited too (owner decision 6).** `POST /api/assistant/test`,
`POST /api/assistant/models` and `POST /api/assistant/knowledge/test` (admin, session only) send requests signed with
the host's own credentials to the overrides they use — draft (in the request's `settings`) or saved — without saving
anything. When the probe's effective `auth_mode` is `default_chain` (for the KB test: the active connection's) and it
uses at least one override, one audit row `assistant.endpoint_probe` is written per request (entity `assistant` /
`connection`, or `knowledge_base` for the KB test, `reason: "default_chain_endpoint_override"`):
`changes: {"<key>": [null, host], "operation": [null, "test" | "models" | "knowledge_test"], "draft": [null, bool],
"note": [null, "<explanation>"]}`. Only the overrides the operation actually calls are listed: *Test* →
`endpoint_url`, *List models* → `control_endpoint_url`, KB *Test* → `kb.endpoint_url` (`ra_endpoint_url` is never
used in `default_chain`); `draft` is true when one of them differs from the stored URL. Hosts only, as above. The row
is committed before the probe is sent, so it is kept whether the probe succeeds or fails (a request refused with `422`
/ `429` before that point writes none). No row in other modes or when the operation uses no override.

### [3b] Ask, stream, conversations
| Method & path | Request | Response |
|---|---|---|
| `POST /api/assistant/ask` | `{"conversation_id": 12 \| null, "question": "…", "model_id": "us.anthropic…" \| null}` (1–2000 chars; **[3b owner]** `model_id` optional, one of `chat_models_effective`, null/omitted = the main model) | `200 text/event-stream` (below); pre-stream errors as JSON: `422 model_not_allowed`, `409 feature_disabled`, `409 assistant_busy`, `429 assistant_busy`, `429 assistant_cap_reached`, `409 conversation_full`, `404` (not own conversation). The chosen model is used for every model call of that answer (tool rounds included), stored in the message's `model_id`, the `assistant.answer` audit (`model_id`) and the usage counters; the audit-title call stays on the light model; caps and limits are unchanged. Telegram `/ask` and the AI features keep the main / light models |
| `GET /api/assistant/messages/{id}/stream` | header `Last-Event-ID` (optional) | `200 text/event-stream`: replay + live; a finished message → its `done` immediately; not own → `404` |
| `POST /api/assistant/messages/{id}/cancel` | — | `200 {"status": "cancelled"}` (idempotent; a finished message → current status); audited `assistant.cancel` |
| `POST /api/assistant/messages/{id}/feedback` | `{"rating": 1 \| -1 \| 0, "comment": "…" \| null}` (0 clears, comment ≤ 1000) | `200 AssistantMessage`; audited `assistant.feedback` (rating only) |
| `GET /api/assistant/conversations` | Query `q` (title substring), `kind`, `page`, `page_size` | page of `AssistantConversation` (own), by `last_message_at` desc |
| `GET /api/assistant/conversations/{id}` | — | `AssistantConversation & {"messages": AssistantMessage[]}` (own only, else 404) |
| `PATCH /api/assistant/conversations/{id}` | `{"title": "…"}` (1–200) | `AssistantConversation` |
| `DELETE /api/assistant/conversations/{id}` | — | `204`; a running message is cancelled first; audited |
| `DELETE /api/assistant/conversations` | — | `200 {"deleted": 17}` (all own); audited |

```ts
type AssistantConversation = { id: number; kind: "chat" | "explain" | "rule_draft" | "template_draft";
  channel: "web" | "telegram"; title: string; language: "en" | "he"; message_count: number;
  ref: { sensor_id: number | null; event_id: number | null } | null;
  created_at: string; last_message_at: string };
type AssistantStep = { call_id: string; round: number; tool: string; label_key: string;   // i18n "assistant.tool.search_syslog"
  args: Record<string, unknown>;                // as the model sent them (placeholders shown translated for the admin)
  state: "running" | "done"; ok: boolean | null; rows: number | null; truncated: boolean;
  ms: number | null; error: string | null };
type AssistantMessage = { id: number; conversation_id: number; seq: number; role: "user" | "assistant";
  purpose: string; content: string;            // Markdown; links only nm:<ref>
  notes: { round: number; text: string }[]; steps: AssistantStep[];
  sources: { ref: string; label: string; url: string | null }[];   // url set only for kb/<n>
  status: "running" | "complete" | "cancelled" | "error" | "limit_reached"; error: { code: string; message: string } | null;
  notices: string[]; model_id: string | null; model_calls: number; tool_calls: number;
  usage: { input_tokens: number; output_tokens: number; cache_read_tokens: number; cache_write_tokens: number };
  cost_estimate: number | null; currency: string | null; duration_ms: number | null;
  feedback: 1 | -1 | null; feedback_comment: string | null; created_at: string; finished_at: string | null };
```
**SSE events** (`text/event-stream; charset=utf-8`, `Cache-Control: no-store`, `X-Accel-Buffering: no`; each event
`id: <n>`; `: keepalive` every 15 s):

| event | data |
|---|---|
| `start` | `{"conversation_id": 12, "message_id": 340, "user_message_id": 339, "language": "he", "redaction": false}` |
| `step` | `AssistantStep` (state `running`, then `done`); `done` adds `"refs": ["device/12", "sensor/7"]` (new refs the UI may link) |
| `delta` | `{"text": "…"}` (append to the current round's text) |
| `round_end` | `{"round": 1, "reason": "tool_use"}` (the UI moves the round's text into `notes`) |
| `notice` | `{"code": "limit_reached" \| "truncated_context" \| "retrying" \| "kb_unavailable", "message": "…"}` |
| `done` | `{"message": AssistantMessage}` (authoritative final content; links already validated) |
| `error` | `{"code": "bedrock_throttled", "message": "…", "details": []}` — followed by `done` with status `error` |

Example:
```
id: 1
event: start
data: {"conversation_id":12,"message_id":340,"user_message_id":339,"language":"en","redaction":false}

id: 2
event: step
data: {"call_id":"tooluse_1","round":1,"tool":"list_problems","label_key":"assistant.tool.list_problems","args":{},"state":"running","ok":null,"rows":null,"truncated":false,"ms":null,"error":null}

id: 3
event: step
data: {"call_id":"tooluse_1","round":1,"tool":"list_problems","label_key":"assistant.tool.list_problems","args":{},"state":"done","ok":true,"rows":2,"truncated":false,"ms":41,"error":null,"refs":["device/3","sensor/7","device/9","sensor/31"]}

id: 4
event: delta
data: {"text":"Two sensors are down: [core-sw / Ping](nm:sensor/7) since 11:58"}

id: 5
event: done
data: {"message":{…}}
```

### [3b] Tools (closed allow-list; schemas offered to the model)
Each tool is sent as `{"toolSpec": {"name", "description", "inputSchema": {"json": <JSON Schema>}}}`. All objects
have `"additionalProperties": false`; times are ISO-8601 strings; `since`/`until` default to the last 24 h;
`limit` defaults to 20. Result envelope: `{"ok": true, "tool", "rows", "truncated", "data", "untrusted_fields",
"note"}` / `{"ok": false, "tool", "error", "detail"}` (architecture § 14.4). Every item carries `ref`.

| Tool | Input (JSON Schema, compact) | Caps | Output items (projection) |
|---|---|---|---|
| `search_devices` | `{query?: string≤100, group_id?: int, status?: ("up"\|"warning"\|"down"\|"unreachable"\|"paused"\|"unknown")[], vendor?: string≤50, limit?: 1–50}` | 50 | `id, ref, name, host, group_path, status, status_counts, vendor, model, sys_descr (≤200, untrusted), in_maintenance, acknowledged_problems` |
| `get_device` | `{device_id: int}` | sensors 100 | device fields above + `sensors[] {id, ref, name, type, status, message (≤200), last_check_at, primary_value, unit}`, `problems[]`, `depends_on[] {id, ref, name, status}`, `dependents_count`, `maintenance_now` |
| `list_problems` | `{group_id?: int, include_acknowledged?: bool (true), statuses?: [...], limit?: 1–100}` | 100 | `counts: {down_count, warning_count, unreachable_count}` (the requested statuses; every matching sensor, not only the listed ones; no combined total — down = in fault, warning is separate) + `items`: `sensor_id, ref, sensor_name, device_id, device_ref, device_name, status, message, since, acknowledged, ack_comment (≤200)` |
| `search_sensors` | `{query?: string≤100, device_id?: int, group_id?: int, type?: string, status?: [...], limit?: 1–100}` | 100 | `id, ref, name, type, device_name, status, message, last_check_at` |
| `get_sensor_history` | `{sensor_id: int, since?, until?, channel?: string}` | range ≤ 31 d, ≤ 48 buckets | `channels[] {key, unit, min, avg, max, last, buckets[[time, avg]]}` |
| `list_events` | `{device_id?, sensor_id?, group_id?, kinds?: string[], status?: string, since?, until?, limit?: 1–200}` | range ≤ 31 d, 200 | `id, ref, time, kind, device_name, sensor_name, old_status, new_status, message (≤200)` |
| `list_maintenance` | `{device_id?, group_id?, active_only?: bool, since?, until?}` | 50 | `id, ref, name, scope, target_name, next/current occurrence, recurrence summary, active` |
| `topology_neighbors` | `{device_id: int, include_stale?: bool (false)}` | 100 | `local_port, neighbor_device_id, neighbor_ref, neighbor_name (untrusted when not a device), remote_port, source, stale, last_seen` |
| `topology_path` | `{from_device_id: int, to_device_id: int}` | ≤ 16 hops | `hops[] {device_id, ref, name, status, out_port, in_port}`, `found` |
| `get_device_ports` | `{device_id: int, only_down?: bool, query?: string≤50, vlan?: int, limit?: 1–200}` | 200 | `if_index, ref, name, alias (untrusted), kind, oper, admin, speed_mbps, vlan_untagged, vlans_tagged (≤20), lag, neighbor, mac_count, errors_24h, last_change` |
| `find_mac_or_ip` | `{mac?: string, ip?: string}` (exactly one) | 50 | as `MacSearchResult` items: `mac, vendor, ip, hostname (untrusted), device_ref, device_name, port_ref, port_name, vlan, last_seen, is_uplink` |
| `availability` | `{device_ids?: int[≤100], group_id?: int, since: string, until: string}` | ≤ 92 d, 100 rows | `AvailabilityRow` fields + `ref` |
| `list_groups` | `{parent_id?: int}` | 500 | `id, ref, name, parent_id, status, device_count` |
| `get_timeline` | `{device_id: int, kinds?: string[], since?, until?, limit?: 1–100}` | ≤ 7 d | timeline items (`kind, time, summary (≤200, untrusted for trap/syslog), ref`); [1.10.0] while infrastructure is in use ([1.11 stage D]: was "an infra area is ON"; the collector's plan has a device) and the device has templates / collection state / a Windows server record: `infra {bindings, collection, windows, note}` — `get_infra_status`'s fields for the same range (`changed_since` = changed since `since`; `error`, `os` untrusted) |
| `search_syslog` | `{device_id?, group_id?, severity_max?: 0–7, program?: string≤50, text?: string≤100, since?, until?, limit?: 1–100}` | ≤ 7 d, 100 | `id, ref, time, device_name, host (untrusted), severity, facility, program, message (≤500, untrusted)` |
| `syslog_stats` | `{device_id?, group_id?, since?, until?, by: "severity"\|"program"\|"device"\|"hour"}` | ≤ 31 d, 50 buckets | `key, count` |
| `search_traps` | `{device_id?, trap_oid?: string, text?: string≤100, since?, until?, limit?: 1–100}` | ≤ 7 d, 100 | `id, ref, time, device_name, trap_name, trap_oid, summary (≤300, untrusted)` |
| `flow_top` | `{kind: "talkers"\|"applications"\|"conversations", device_id?, exporter_id?, if_index?, direction?: "in"\|"out", side?: "src"\|"dst"\|"both", since?, until?, limit?: 1–25}` | § 13.3 ranges, 25 | `FlowTopItem` fields (`hostname` untrusted) + `ref` (`flows/<query>`) |
| `flow_interface_series` | `{device_id: int, if_index: int, since?, until?, split?: "none"\|"app"\|"host"}` | ≤ 60 points/series, 9 series | `interface, series[] {label, direction, points[[time, bps]]}` |
| `list_new_devices` | `{state?: string[], device_id?, since?, limit?: 1–100}` | 100 | `mac, vendor, ip, hostname (untrusted), switch_name, port_name, vlan, state, detected_at, ref` |
| `config_versions` | `{device_id: int, limit?: 1–20}` | 20 | `ConfigVersion` metadata + `ref` |
| `config_diff` | `{device_id: int, from_version_id?: int, to_version_id?: int}` (default: previous → latest) | 400 lines / 16 KiB | `from, to, added, removed, diff (masked, untrusted), truncated, ref` |
| `config_search` | `{text: string 2–100}` (literal) | 20 devices × 5 lines | `device_ref, device_name, version_ref, lines[] {line, text (masked, untrusted)}` |
| `list_notification_channels` | `{}` | 100 | `id, name, type, enabled` (rule drafts only) |
| `search_knowledge` | `{query: string 3–300}` | `results` ≤ 10, 1500 chars each | `ref ("kb/<n>"), title, source_url, score, text (untrusted)` |
| `export_table` [1.8.0] | `{table_ref: "table/<message>/<seq>", format?: "xlsx"\|"csv" ("xlsx")}` | — | `status: "download_ready", file_ref, format, source_tool` (purpose `ask` only; see *[1.8.0] Assistant table export*) |
| `list_aws_connections` [1.10.0] | `{}` | 50 | `id, name (untrusted), is_default, auth_mode, region, proxy_mode, endpoint_overrides [{service, region, host}], used_by [{kind, access_mode}], last_test {ok, at, error_code, account}, certificate {subject_cn, not_after}, chains [{consumer, state, error_code}]` — admins only (others `feature_disabled`), offered while `assistant` is ON; never a secret, key id, ExternalId or full URL (architecture § 15.1.19) |
| `list_cloud_resources` [idea-S6] | `{type?: AWS resource type, vpc?: id or Name ≤256, name?: string≤100, account_id?: 12 digits, region?: string≤32, added_since?: ISO time, include_deleted?: bool (false), limit?: ≥1 (50), cut to the setting}` | `assistant_infra_cloud_max` (100) | `id, type, resource_id, name (untrusted), vpc_id, vpc_name (untrusted), account_id, region, state, first_seen, last_seen, deleted_at` — newest first; offered while `assistant` and `aws_inventory` are ON; the stored inventory only (nothing asked of AWS); unknown VPC → `not_found` |
| `list_cloud_changes` [idea-S6] | `{since?, until?, vpc?, type?, kind?: "created"\|"updated"\|"deleted", resource_id?, limit?: ≥1 (100), cut to the setting}` | range ≤ `assistant_infra_changes_days` (31 d; default 7 d or less), `assistant_infra_changes_max` (200) | `time, kind, type, resource_id, name (untrusted), vpc_id, account_id, region, fields` (the changed fields' **names** only, never their values) — `assistant` and `aws_inventory` ON |
| `list_infra_objects` [idea-S6] | `{type?: "vm"\|"host" ("vm"), name?: string≤100, power?: "poweredOn"\|"poweredOff"\|"suspended", with_condition?: bool, limit?: ≥1 (50), cut to the setting}` | `assistant_infra_objects_max` (100) | `id, type, name (untrusted), power, ip, guest_os (untrusted), host (untrusted), conditions [names], device_id, source (untrusted), first_seen, last_seen` — removed objects never; `assistant` ON and infrastructure in use ([1.11 stage D]; was `infra_virtualization` ON) |
| `get_infra_status` [idea-S6] | `{device_id: int, since?: ISO time (24 h ago)}` | — | `device {id, name}, bindings [{template, version, paused, applied_at, updated_at, changed_since}], collection [{source, state, last_success_at, last_attempt_at, error_class, error (≤200, untrusted), auth_failures, backoff_until}], windows {os (untrusted), version, privileges} \| null, collection_status {status: collecting\|stale\|failing\|not_collected, line, sources [{source, status, since?, error_class?, backoff_until?}]}` ([1.10.0 fix NET-252] codes and times only, never the error text; the model is asked to state it; also in `get_timeline`'s `infra`) — `assistant` ON and infrastructure in use ([1.11 stage D]: was "any infra area ON"); status changes and alerts in the period come from `get_timeline` / `list_events` |
| `flow_search` [ש6 flows] | `{scope: "cloud"\|"device", filter?: string≤1000000 (""; the parser applies `aws_flowlogs_filter_max_chars`), view?: "talkers"\|"applications"\|"conversations" ("talkers"), since?, until?, side?: "src"\|"dst"\|"both", group?: "ip"\|"cidr"\|"eni"\|"subnet"\|"vpc" (cloud talkers), action?: "accept"\|"reject"\|"all" (cloud), device_id?: int (device), limit?: 1–1000 (10)}` | `assistant_flow_rows_max` (25; a larger `limit` is cut to it, `truncated`, `limit {asked, used, setting}`); ranges as the Flows page (default the last hour) | `scope, view, since, until, basis ("records"\|"conversations"\|"summaries"), total_bytes, shown_bytes, other_bytes, filter {normalized, empty, coarse, requests_replies}, items` (talkers `ip, label, hostname, name, group_kind, eni_id, subnet_id, vpc_id, bytes, packets, flows, share, device_ref`; applications `key, label, app, protocol, port, …`; conversations `label, src_ip, src_hostname, src_port, dst_ip, dst_hostname, dst_port, protocol, in_if, out_if, in_eni, out_eni, …`), `coverage {records_since, clipped, retention_h, unsearched_bytes?, top_conversations?}` ([1.10.0 fix] when the range starts before the retention boundary (`clipped`) or before the first records a source stored, the result `note` says how far back the records go ([1.10.0 fix NET-250] naming the earliest record actually stored, not the time of the first ingest) and asks the model to say it), cloud `sources [{id, name, records_from}], sources_total, names, degraded [{source_name, code, count, since}], degraded_total` — names untrusted; offered while `assistant` and (`aws_flow_logs` or `flows` + `flows_device_search_enabled`) are ON; a scope that is OFF is not offered ([1.10.0 fix] its value is left out of the `scope` enum of `flow_search` / `flow_requests_replies` / `flow_filter_check`); called anyway → `feature_disabled`; the search guard's `search_timeout` / `search_busy` → `timeout` (detail names the setting); an invalid filter → `invalid_arguments` with its position (architecture § 15.2.35) |
| `flow_requests_replies` [ש6 flows] | `{filter: string 1–1000000 (one port or one conversation; the parser applies `aws_flowlogs_filter_max_chars`), scope?: "cloud" ("cloud"; "device" → invalid_arguments: on-prem flows have no requests vs replies), since?, until?, bucket_s?: 60–86400, orientation?: "auto"\|"in"\|"out"}` | ≤ 31 d (default the last hour), `assistant_flow_windows_max` (25) windows per list | `since, until, coverage (the same `note` as `flow_search` when the range is not fully covered), filter {normalized, kind}, bucket_s, window_s, unit ("packets"), orientation, orientation_source, service, threshold_pct, min_requests, totals {received, replied, answered, pct}, buckets {state: count}, red_windows [{start, end, received, replied, answered, pct, text_en, text_he}] (text: "received N, answered A (x%)", A = `answered`), red_windows_total, missing_windows [{start, end, kind: "nodata"\|"skipdata"}], missing_windows_total, tcp_flags, syn {syn, syn_ack, syn_unanswered} \| null, syn_unanswered_windows [{start, end, syn, syn_ack, syn_unanswered}], syn_unanswered_windows_total, pending_from, sources, sources_total, names, degraded, degraded_total` (`truncated` when a list was cut) — `assistant` and `aws_flow_logs` ON; the same answer as `GET /api/flows/cloud/rr` |
| `flow_filter_check` [ש6 flows] | `{scope: "cloud"\|"device", filter: string≤1000000}` (the parser applies `aws_flowlogs_filter_max_chars`) | `assistant_flow_filter_errors_max` (10) errors, `assistant_flow_candidates_max` (10) candidates, `assistant_flow_rows_max` (25) terms / names / warnings, `assistant_flow_resolved_items_max` (20) values / labels / ids; each list with its total, `truncated` when one was cut | valid: `scope, valid: true, expr, normalized, empty, basis, coarse, terms [{field, op, negated, values, values_total, labels (untrusted), labels_total, start, end}], terms_total, resolved [{field, value, ids, ids_total, label (untrusted)}], resolved_total, warnings, warnings_total, requests_replies {eligible, kind, port, protocol, reason, explain}`; invalid: `scope, valid: false, expr, pointer, errors [{code, message, start, end, at, field, expected, suggestion, candidates [{kind, id, name (untrusted), detail (untrusted), account_id, region, vpc_id, subnet_id}], candidates_total, hint, setting}], errors_total` — gates as `flow_search`; no flow query |


[1.10.0] **Settings of the [idea-S6] tools** — configurable ceilings (`netmon.services.ceilings`,
docs/dev/ceilings-inventory.md; `PUT /api/settings`, admin; `GET /api/settings` returns them; outside
1–10 000 000 → 422). No fixed ceiling: the defaults are the values these tools had before, so nothing
changes unless an admin changes them. A `limit` the model asks for above the setting is cut to it and the
answer is marked truncated.

| Key | Default | Meaning |
|---|---|---|
| `assistant_infra_cloud_max` | 100 | AWS resources one `list_cloud_resources` answer may list |
| `assistant_infra_changes_max` | 200 | AWS changes one `list_cloud_changes` answer may list |
| `assistant_infra_changes_days` | 31 | the longest `since`–`until` range of `list_cloud_changes` (`range_too_large` beyond) |
| `assistant_infra_objects_max` | 100 | VMs or ESXi hosts one `list_infra_objects` answer may list |

### [1.8.0] Assistant table export (Excel / CSV)
Every table in a chat answer can be downloaded as **Excel (.xlsx)** or **CSV** (the user chooses). No new feature
flag (part of `assistant`), no migration.

- **Data tables.** For purpose `ask`, a successful tool result whose `data` holds a list of objects (the largest
  one) gets `"table_ref": "table/<message_id>/<seq>"` in its envelope (a known ref of the conversation). The system
  prompt asks the model to write `[Download](nm:<table_ref>)` under a Markdown table built from that result, or to
  call `export_table` when the user asks for a file; the web chat turns the link (and each `export_table` step)
  into a download control. `table/…` links have no SPA route and are not listed in `sources`.
- **Tables as shown.** A Markdown table of the answer with no data link directly under it gets a control
  labelled "as shown in the chat"; the file holds those cells (plain numbers become numbers) and says so.

| Endpoint | Query | Response |
|---|---|---|
| `GET /api/assistant/tables/{message_id}/{seq}` | `format=xlsx\|csv` (default `xlsx`) | `200` file, `Content-Disposition: attachment; filename="netmon-<tool>-<YYYYMMDD-HHMM>.<ext>"`, `Cache-Control: no-store`, `X-Netmon-Truncated: true` when capped |
| `GET /api/assistant/messages/{message_id}/tables/{index}` | `format=xlsx\|csv`; `index` = 0-based Markdown table of the answer, document order | `200` file `netmon-chat-table-<YYYYMMDD-HHMM>.<ext>` |

Access as the chat: admin role, interactive session (API tokens `403`), `assistant` ON (`409 feature_disabled`),
owner of the conversation only (any other message, tool call or index → `404 not_found`). A data table is rebuilt
from the system's data, never from the model's text: the tool runs again with its stored arguments (IP placeholders
translated with the conversation's map) at the tool call's `started_at` (time windows are the answer's; current
states are read at download time), with its `limit` raised to the export cap **5,000 rows**, read-only, 30 s
(`504 export_timeout`); the result passes the assistant redaction (secrets always, control characters removed;
addresses are real, as the chat shows them). Its tool gate must still be open (`409 feature_disabled`,
`details: [{tool, reason}]`); arguments that no longer validate → `409 export_unavailable`.

File: `.xlsx` with sheet *Data* (bold frozen header with a filter, column widths, numbers / booleans / ISO times as
real values, times in the system time zone, text starting with `= + - @`, tab or CR stored as text with
`quotePrefix`) and sheet *About* (report, question with secrets redacted, source, answer time, generated at with
zone, generated by, row count, "capped at N" when capped, time zone, a data note); both sheets right-to-left and in
Hebrew when the user's language is `he`. `.csv`: UTF-8 with BOM, the same formula guard as the audit CSV
(`'` prefix), then an empty line and the *About* rows as `# key, value`. Audited `assistant.export`
(`message_id, source: "data"|"shown", seq | index, tool, format, rows, capped`; no arguments, no cell data).

### [3b] Converse request (what the server sends; for the mock and reviewers)
```json
{ "system": [ {"text": "<system prompt>"}, {"cachePoint": {"type": "default"}} ],
  "messages": [ {"role": "user", "content": [ {"text": "<question, redacted> (Answer in English.)"} ]},
                {"role": "assistant", "content": [ {"toolUse": {"toolUseId": "tooluse_1", "name": "list_problems", "input": {}}} ]},
                {"role": "user", "content": [ {"toolResult": {"toolUseId": "tooluse_1", "status": "success",
                    "content": [ {"json": {"ok": true, "tool": "list_problems", "rows": 2, "truncated": false,
                                           "untrusted_fields": ["message"], "data": {"items": [ … ]}, "note": null}} ]}} ]} ],
  "toolConfig": { "tools": [ {"toolSpec": {…}}, …, {"cachePoint": {"type": "default"}} ], "toolChoice": {"auto": {}} },
  "inferenceConfig": { "maxTokens": 2000, "temperature": 0.2 } }
```
Tool errors are sent with `"status": "error"` and the error envelope as `json`. Drafts use `"toolChoice": {"tool":
{"name": "propose_alert_rule"}}` on the final call.

### [3b] AI features
| Method & path | Feature | Request | Response |
|---|---|---|---|
| `POST /api/assistant/explain` | `ai_explain_alert` | `{"sensor_id": 7, "event_id": 991 \| null, "refresh": false}` (event default: the sensor's current problem event; else the latest status change) | `200 text/event-stream` as ask (`start` has the new/cached conversation id; cached → `done` immediately); `404` sensor; audited `assistant.explain_alert` |
| `GET /api/incidents` | `ai_correlation` | Query `state` (repeatable), `since`, `page`, `page_size` | page of `Incident` (newest first) |
| `GET /api/incidents/{id}` | `ai_correlation` | — | `Incident & {"members": IncidentMember[]}` |
| `POST /api/incidents/{id}/summarize` | `ai_correlation` | — | `202 Incident` (forces a new AI summary within the 5-per-incident limit; `429 assistant_cap_reached`) |
| `POST /api/assistant/config-diff/explain` | `ai_config_diff` | `{"device_id": 3, "from": 80, "to": 88, "refresh": false}` | `200 DiffExplanation` (≤ 60 s; cached per pair); `409 feature_idle`; audited `assistant.diff_explain` |
| `GET /api/assistant/config-diff/flags` | `ai_config_diff` | Query `device_id`, `from`, `to` | `200 {"flags": DiffFlag[]}` (deterministic only, no model call) |
| `GET /api/assistant/digests` | `ai_syslog_digest` | Query `page`, `page_size` | page of `DigestSummary` (newest first) |
| `GET /api/assistant/digests/{day}` | `ai_syslog_digest` | `day` = `YYYY-MM-DD` | `Digest` |
| `POST /api/assistant/digests/{day}/run` | `ai_syslog_digest` | `{"send": false}` (last 7 days only) | `202 Digest` (`status: "running"`); `429 assistant_cap_reached` (> 5 manual per day) |
| `POST /api/assistant/rule-drafts` | `ai_rule_drafts` | `{"kind": "alert_rule" \| "event_rule", "description": "…" (5–1000)}` | `200 RuleDraft` (≤ 45 s; also when no draft is possible: `draft: null` + `cannot_draft`, see below); audited `assistant.rule_draft` (`cannot_draft: "model" \| "placeholder" \| null`) |
| `POST /api/assistant/template-drafts/walks` | `ai_template_drafts` | `{"device_id": 3, "presets": ["system", "entity", "host_resources", "enterprise", "if_sample", "entity_sensor"], "oids": ["1.3.6.1.4.1.25506.2.6"]}` (≤ 8 subtrees in total) | `202 SnmpWalk`; `409 walk_running`; `422` forbidden subtree (`details: [{"oid": "1.3.6.1.6.3.15", "reason": "never_walked"}]`); audited `assistant.template_walk` |
| `GET /api/assistant/template-drafts/walks/{id}` | `ai_template_drafts` | — | `SnmpWalk` (with `varbinds` when finished, ≤ 5000) |
| `POST /api/assistant/template-drafts/walks/{id}/cancel` | `ai_template_drafts` | — | `200 SnmpWalk` |
| `POST /api/assistant/template-drafts` | `ai_template_drafts` | `{"walk_id": 5, "template_id": "acme_x100" \| null, "notes": "…" \| null}` | `200 TemplateDraft` (≤ 90 s; `yaml: ""` + `cannot_draft` when no template is possible); audited `assistant.template_draft` |
| `POST /api/device-templates/user` | **always available** (admin, not an assistant endpoint; API tokens refused) | `{"yaml": "…" (≤ 256 KiB), "overwrite": false}` | `201 {"template": DeviceTemplate, "file": "acme/acme_x100.yaml", "library": TemplateLibraryStatus}`; `422 invalid_template`; `409 template_exists`; registry reloaded, `templates.reloaded` WS; audited `device_template.create_user` |
| `GET /api/assistant/knowledge` | (prepare: allowed while `ai_knowledge` OFF; needs `assistant` settings) | — | `{"enabled": false, "knowledge_base_id": "…", "region": null, "endpoint_url": null, "results": 5, "min_score": 0, "description": "…", "last_test": {…} \| null}` |
| `PUT /api/assistant/knowledge` | same | writable fields + `"enabled"`, `"test_id"` (+ write-only `secret_access_key`, `session_token`, **[1.10.0]** `certificate_private_key`: see "Endpoint change → stored credentials entered again") | same shape; `422 credentials_required_for_endpoint_change` when `endpoint_url` is added or changed without the connection's stored credentials; `422 assistant_test_required` for OFF→ON or KB field change while ON |
| `POST /api/assistant/knowledge/test` | same | `{"settings": <partial, optional>}` (+ the same write-only fields) | `200 {"ok", "test_id", "expires_at", "results": 3, "first_source": {"title", "url"}, "ms", "error"}`; `422 credentials_required_for_endpoint_change` as for the PUT (nothing is sent); audited `assistant.kb_test` |
| `GET /api/assistant/usage` | (allowed while `assistant` OFF) | Query `month` (`YYYY-MM`, default current) | `UsageReport` |

```ts
type Incident = { id: number; state: "open" | "resolved" | "stale"; opened_at: string; last_change_at: string;
  resolved_at: string | null; title: string; title_fields: { root: string; root_status: string; count: number;
  unit: "devices" | "sensors"; status: string };
  root_device: { id: number; name: string } | null; root_candidates: { id: number; name: string }[];
  ai: { title: string; summary: string; root_guess: { device_id: number; confidence: "low" | "medium" | "high" } | null;
        generated_at: string } | null;
  member_count: number; down: number; unreachable: number; warning: number; recovered: number };
type IncidentMember = { event_id: number; sensor_id: number | null; sensor_name: string | null; device_id: number | null;
  device_name: string | null; status: string; time: string; recovered_at: string | null; is_root: boolean };
type DiffFlag = { rule_id: string; severity: "high" | "medium" | "info"; title_key: string;   // i18n diffRisk.<rule_id>
  side: "added" | "removed"; lines: number[] };
type DiffExplanation = { device_id: number; from: number; to: number; flags: DiffFlag[];
  ai: { summary: string[]; risks: { severity: "high" | "medium" | "info"; title: string; explanation: string; lines: number[] }[];
        confidence: "low" | "medium" | "high"; truncated: boolean } | null;
  status: "ok" | "failed" | "skipped"; error: { code: string; message: string } | null;
  generated_at: string; usage: { input_tokens: number; output_tokens: number }; cost_estimate: number | null };
type DigestSummary = { day: string; status: "ok" | "failed" | "skipped" | "running"; unusual_count: number;
  new_types: number; total_messages: number; generated_at: string };
type Digest = DigestSummary & { language: "en" | "he"; baseline_days: number;
  stats: { by_severity: DigestRow[]; by_program: DigestRow[]; by_device: DigestRow[]; by_hour: [number, number][];
           new_types: { signature: string; sample: string; count: number; example: string; example_ref: string }[];
           sampled: boolean };
  ai_markdown: string | null; deliveries: { target: string; ok: boolean; error: string | null; at: string }[] };
type DigestRow = { key: string; ref: string | null; count: number; baseline: number | null; ratio: number | null; unusual: boolean };
type RuleDraft = { kind: "alert_rule" | "event_rule";
  draft: Record<string, unknown> | null;       // exactly the writable fields of AlertRule / EventRule create; null with cannot_draft
  // [3b owner] "cannot draft" is a normal outcome (200, same shape, no form is opened): the model answered
  // {cannot_draft: true, reason} (source "model": the text describes no condition/event to match, or it cannot be
  // expressed with the supported fields), or the server's deterministic backstop rejected a placeholder draft
  // (source "placeholder": empty draft, a `<UNKNOWN>`-style value, a placeholder name, no statuses / no match
  // criteria on a global event rule; generic reason). No validation and no repair round then:
  // explanation "", assumptions [], validation {ok: false, errors: []}.
  cannot_draft: { reason: string; source: "model" | "placeholder" } | null;
  language: "en" | "he";                       // detected from the description as in the chat (no letters → UI language);
                                               // name, explanation, assumptions and reason are written in it,
                                               // technical values (ids, OIDs, regexes, programs, kinds) unchanged
  explanation: string; assumptions: string[];
  validation: { ok: boolean; errors: { loc: (string | number)[]; msg: string }[] };
  conversation_id: number; usage: { input_tokens: number; output_tokens: number } };
// Event-rule drafts are normalised before validation: a pattern the model put into `text_regex` (a string) or
// under `pattern` / `regex` / `message` moves to `match.text` (with `text_regex: true` for regex keys), a single
// `program` becomes `programs: [...]`, `text_regex` is coerced to a boolean.
type SnmpWalk = { id: number; device_id: number; status: "running" | "ok" | "partial" | "failed" | "cancelled";
  subtrees: string[]; counts: Record<string, number>; total: number; error: string | null;
  // [maint-1.4] per-subtree outcome in walk order (standard subtrees first, own time budget each; architecture
  // § 14.8.7); [] for walks stored before. error_code: why the walk (first unfinished subtree) did not finish;
  // `error` is the device's / SNMP library's own text (English).
  outcomes: { subtree: string;             // an OID, or "enterprise" when sysObjectID could not be read
    status: "ok" | "truncated" | "timeout" | "error" | "skipped"; count: number;
    error_code: WalkErrorCode | null; error: string | null }[];
  error_code: WalkErrorCode | null;
  started_at: string; finished_at: string | null; varbinds?: [string, string, string][] };
type WalkErrorCode = "auth_failed"   // the device rejected the credentials (SNMPv3 wrong digest / unknown user /
                                     // security level / decryption, authorizationError, noAccess) — stops the walk
  | "unreachable"                    // no answer at all (down, SNMP off, wrong v1/v2c community) — stops the walk
                                     // when nothing was collected yet
  | "timeout"                        // a subtree ran out of its time budget (what it collected is kept)
  | "snmp_error";                    // any other SNMP error
type TemplateDraft = { walk_id: number; yaml: string; valid: boolean;
  errors: { path: string; error: string }[]; warnings: string[]; notes: string; repair_rounds: number;
  // [3b owner] as RuleDraft: the model's {cannot_draft, reason} (notes that are not about a device template, nothing
  // device-specific in the walk) or the backstop (empty YAML / `<UNKNOWN>` placeholders); yaml "", valid false
  cannot_draft: { reason: string; source: "model" | "placeholder" } | null;
  language: "en" | "he";                       // from the admin's notes (no letters / no notes → UI language): notes, reason
  conversation_id: number; usage: { input_tokens: number; output_tokens: number } };
type UsageMonthSummary = { month: string; tokens: number; token_cap: number; cost_estimate: number | null;
  cost_cap: number | null; currency: string | null; pct_of_cap: number; projection_pct: number;
  background_stopped: boolean };
type UsageReport = UsageMonthSummary & {
  by_day: { day: string; questions: number; tokens: number; cost_estimate: number | null }[];
  by_user: { user_id: number; username: string; questions: number; tokens: number; cost_estimate: number | null }[];  // user 0 = "system"
  by_purpose: { purpose: string; calls: number; tokens: number; cost_estimate: number | null }[];
  // [3b owner] per model / inference profile of the month (assistant_usage.model_id), tokens desc then id;
  // rows without any model call are left out; model_id "" = tokens counted without a model id (cost null).
  // cost: the recorded estimates (one price set for every model, at the prices valid when counted), null
  // without prices
  by_model: { model_id: string; calls: number; input_tokens: number; output_tokens: number;
              cache_read_tokens: number; cache_write_tokens: number; tokens: number; cost_estimate: number | null }[];
  top_tools: { tool: string; calls: number; errors: number; avg_ms: number }[];
  errors: { code: string; count: number }[]; feedback: { up: number; down: number };
  last_12_months: { month: string; tokens: number; cost_estimate: number | null }[] };
```
**Alert-note deliveries** (no endpoint; § 14.8.3): Telegram `editMessageText {"chat_id", "message_id", "text":
"<original html>\n\n<i>AI:</i> <note escaped>", "parse_mode": "HTML", "reply_markup": <unchanged>}`, fallback
`sendMessage {"chat_id", "text": "<i>AI note:</i> …", "reply_to_message_id": <id>}`; Teams follow-up Adaptive Card
(title "AI note: DOWN core-sw / Ping" | "הערת AI: …", TextBlock with the note, `Action.OpenUrl` to the sensor);
email reply `Subject: Re: <original subject>`, `In-Reply-To` / `References: <original Message-ID>`, plain text +
HTML with the note and "AI-generated".

**Telegram `/ask`** (no endpoint; § 14.8.9): `sendMessage` "Working on it…" / "עובד על זה…", then `editMessageText`
with `parse_mode: "HTML"`, ≤ 3500 chars + `\n\n<a href="<public_base_url>/assistant/c/<id>">Full answer</a>`.
Refusals (en/he): not linked, not admin, group chat, feature off, cap reached (with reset time), busy.

### [3b] Audit actions (feature `audit`, required by `assistant`)
`assistant.question`, `assistant.tool_call`, `assistant.answer`, `assistant.cancel`, `assistant.feedback`,
`assistant.export` [1.8.0], `assistant.conversation_delete`, `assistant.test`, `assistant.kb_test`, `assistant.settings_update`,
`assistant.endpoint_override_change` [1.9], `assistant.endpoint_probe` [1.9],
`assistant.cert_upload`, `assistant.cert_delete`, `assistant.csr_create`, `assistant.csr_delete`,
`assistant.explain_alert`, `assistant.diff_explain`,
`assistant.rule_draft`, `assistant.template_walk`, `assistant.template_draft`, `assistant.incident_summary`
(system), `assistant.alert_note` (system), `assistant.digest` (system or user for *Run now*),
`assistant.report_summary` (system), `device_template.create_user`; `alert_rule.update` covers `ai_note`,
`report.update` covers `ai_summary`. Field contents: architecture § 14.7. **Owner decision:** no question text in
the audit log — `assistant.question` / `assistant.answer` carry a **neutral audit `title`**, never the question
and never a conversation title derived from it: the light model writes a ≤ 6-word topic title after the answer
(usage purpose `title`; no IPs, hostnames, usernames, MACs, numbers or secrets — enforced again by post-processing);
`assistant.question` (written while it is not yet known), failed/cancelled answers and any failure use the generic
`"Assistant question"` / `"שאלה לעוזר"`; *Explain alert* uses `"Explain alert"`. `assistant.tool_call` has no
arguments (tool name, size, duration only).

### [3b] WebSocket additions
| type | data | When / who |
|---|---|---|
| `assistant.message` | `{"conversation_id": 12, "message_id": 340, "status": "complete"}` | a message of this user finished; **only the asking user's sockets** |
| `assistant.state` | `{"state": AssistantState, "error_code": null}` | state change; admins |
| `incident.update` | `{"incident": Incident}` | open / grow / AI summary / resolve; admins |
| `digest.ready` | `{"day": "2026-11-08", "status": "ok"}` | admins |
| `walk.update` | `{"walk": SnmpWalk}` (without varbinds) | progress every 2 s / finish; the requesting admin |
| `features.changed` | 11 new names | as 2b-3 |
| `templates.reloaded` | as 2b-2 | after `POST /api/device-templates/user` |

---

## [1.3] Release 1.3 contract

Improvements of core behaviour requested by the owner's network team after 1.2.0 in production (HPE Comware FF 5945
IRF, ArubaOS-Switch, Aruba CX). **Not feature-flagged** (owner decision): everything below is always active.
Semantics: [data-model.md § 1.3](data-model.md#13-release-13-additions); behaviour:
[architecture.md § 14](architecture.md#14-release-13-sensor-impact-important-ports-interface-selection-connected-hosts-lag-degraded-irf).

### [1.3] Type changes

```ts
type Impact = "critical" | "warning" | "none";
type Sensor = Sensor & { impact: Impact };          // GET/POST/PATCH sensor responses, sensor lists, dashboard
// GET /api/tree: every sensor node gains `impact: Impact`
// SensorCreate gains `impact?: Impact | null` (absent/null: snmp_interface -> by port importance, else "critical")
// SensorPatch gains `impact?: Impact` (also allowed on passive event sensors)

type ImportantReason = "uplink" | "lag" | "trunk" | "irf";   // [1.3.1] irf
type PortConnectedHost = { mac: string; ip: string | null; hostname: string | null; vendor: string | null;
  device_id: number | null; device_name: string | null };
type Port = Port & {                                // also PortDetail
  important: boolean;                               // important_reasons.length > 0
  important_reasons: ImportantReason[];             // in this order; trunks always listed (see settings)
  connected: { count: number;                       // MACs on the port (uplink: its mac_count, MACs not loaded)
               first: PortConnectedHost | null };   // = first_mac (null for uplinks / no MAC)
  neighbor_name: string | null;                     // primary neighbour's name (= neighbor.name)
  neighbor_mgmt_address: string | null };           // primary neighbour's management address

type ApplyTemplateRequest = { template_id: string;
  interfaces?: "important" | "none" | "all" | number[];   // default "important"; number[] = ifIndexes, ≤ 1000
  remove_unselected_interfaces?: boolean;                 // default false
  remove_sensor_ids?: number[] };                         // [template-switch] default []
type ApplyTemplateResult = ApplyTemplateResult & {
  removed: { sensor_id: number; name: string }[];         // [] unless remove_unselected_interfaces
  replaced: { sensor_id: number; name: string; type: SensorType }[] };  // [template-switch]
```

`status_counts` (device / group / dashboard `sensor_counts`) keep counting raw **sensor** statuses; only the
**device status** (and therefore group status, `device_counts`, tree, kiosk, `device.status` WS) honours impact.

### [1.3] Sensor impact
| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/sensors/bulk-impact` | admin | `{"sensor_ids": int[] (1–1000), "impact": Impact}` | `200 {"updated": n}` — `n` = sensors whose impact actually changed. An unknown id → `422 validation_error` (nothing changed). One `sensor.update` audit row per changed sensor (`changes.impact = [old, new]`). WS: `config.changed` (`device`, `updated`) once per affected device, then `device.status` / `group.status` as usual. |

No generic sensor bulk endpoint existed before 1.3; this is a new endpoint.

### Sensor bulk delete
| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/sensors/bulk-delete` | admin | `{"sensor_ids": int[] (1–1000)}` (duplicates are ignored) | `200 {"deleted": n}` — every listed sensor is deleted together with its history (measurements), in one transaction. As in `bulk-impact`, an unknown id → `422 validation_error` naming the unknown ids, and nothing is deleted. Each sensor is handled exactly as `DELETE /api/sensors/{id}`: one `sensor.delete` audit row per sensor (same `changes` as the single delete), a deleted event (passive) sensor type is added to its device's `event_sensor_optout`, the sensor is removed from the scheduler, its measurements are purged in the background, and WS `config.changed` (`sensor`, `deleted`) is sent per sensor. Viewer → `403`. |

### [1.3] Template apply: interface selection
`POST /api/devices/{id}/apply-template` takes the new request fields above.

- `"important"` (default): interfaces of the template's `snmp_interfaces` entries that are important
  ([data-model § Important ports](data-model.md#13-important-ports)), then the entry filters (`oper_up_only`,
  `exclude_if_types`, name regexes, `max`) as before. Without port inventory rows the server first runs a port
  inventory (only when it is effective for the device; up to ≈ 20 s inside the request). Still none: a switch
  (port inventory `on`, or class `switch`) → only LAG interfaces (ifType 161) are important; any other device
  (server, router, firewall, AP) → the 1.2 selection (as `"all"`).
- `"all"`: the 1.2 behaviour (entry filters + `oper_up_only` + `max`).
- `"none"`: no interface sensors.
- `number[]`: exactly these ifIndexes; `oper_up_only` and `max` are bypassed, the type / name filters are not.
  An ifIndex the device does not have → skipped `not_applicable` "Interface 99 not found"; one excluded by
  the template's filters → skipped `not_applicable` "Excluded by the template". Interfaces are only created
  through a template that has an `snmp_interfaces` entry.
- New interface sensors get `impact` `critical` on important ports, `warning` on the others; `critical` when
  the device has no port inventory.
- `remove_unselected_interfaces: true`: deletes this device's `snmp_interface` sensors whose ifIndex is not
  selected and reports them in `removed`. Selected = the ifIndexes of the list; `"none"` = nothing (all are
  removed); `"important"` / `"all"` = the interfaces passing the entries' type / name filters (and important,
  for `"important"`) **before** `oper_up_only` / `max`, so a down uplink keeps its sensor. With `"important"` /
  `"all"` nothing is removed when the template has no `snmp_interfaces` entry or the SNMP enumeration failed.
  Audited inside `device.apply_template` (`changes.removed`).
- A switch whose port inventory cannot run yet (no SNMP sensor so far, e.g. just imported by discovery) is
  applied in two steps inside the same request: all other entries first, then one bounded port inventory run,
  then the `snmp_interfaces` entries on its result (`created` / `skipped` are concatenated). Discovery import
  uses `"important"` the same way.

**`GET /api/devices/{id}/apply-template/interfaces?template_id=`** (admin) — the dialog's list:

```json
{ "items": [
  { "if_index": 3, "name": "Gi1/0/3", "alias": "", "oper_status": "up", "speed_bps": 1000000000,
    "kind": "physical", "important": true, "reasons": ["trunk"], "has_sensor": false, "sensor_id": null } ],
  "inventory": "ok" }
```

- `inventory: "ok"`: rows from the stored port inventory (`switch_ports`), importance as in the ports view.
  No inventory: one bounded port inventory run (≈ 20 s, only when effective; class detection first if needed);
  still none → `"missing"` and the rows come from the SNMP enumeration with `important: false` except LAG
  interfaces (`reasons: ["lag"]`). SNMP failure then → `502 snmp_error`.
- Rows are filtered by the template's `snmp_interfaces` type / name filters (all rows when it has none), sorted
  by ifIndex. `kind` is the 2b-2 `PortKind`. `sensor_id` = the `snmp_interface` sensor that follows that
  interface (lowest id; **[1.10 fix]** by its stored name after a renumbering, as `existing_sensor_id` of
  `GET /api/devices/{id}/snmp/interfaces`). Unknown `template_id` → `422`; unknown device → `404`.

### [template-switch] Apply template: sensors the template replaces
Rules: [data-model § Sensors a template replaces](data-model.md#template-switch-sensors-a-template-replaces).

**`GET /api/devices/{id}/apply-template/replaces?template_id=`** (admin; database only, no SNMP):

```json
{ "items": [
  { "sensor_id": 41, "name": "Memory", "type": "snmp_memory", "status": "down",
    "status_message": "HOST-RESOURCES-MIB hrStorageRam not found", "reason": "replaced",
    "from_template": null, "failing": true } ] }
```

- `reason`: `replaced` (type in the template's `replaces`) | `other_template` (created by another template;
  `from_template` = its id, null when not known). Sorted by `sort_order`, id. Empty list = nothing to offer
  (the dialog then looks as before). Unknown `template_id` → `422`; unknown device → `404`; viewer → `403`.

**`POST /api/devices/{id}/apply-template`** takes `remove_sensor_ids: int[]` (default `[]`, at most 1000,
duplicates ignored):

- Every id must be a current candidate of this device for this template (computed again under the per-device
  lock); otherwise `422 validation_error` (loc `["body","remove_sensor_ids"]`, the offending ids in the message)
  and nothing is created or deleted.
- The listed sensors are deleted in the **same transaction** as the new sensors (a switch applied in two steps:
  with the first step, which creates the CPU / memory sensors), each exactly as `DELETE /api/sensors/{id}`: one
  `sensor.delete` audit row per sensor, removal from the scheduler, measurements purged in the background, WS
  `config.changed` (`sensor`, `deleted`). `device.apply_template` audit gains `changes.replaced` (names with ids)
  when any were deleted.
- `ApplyTemplateResult` gains `replaced: [{sensor_id, name, type}]` (always present; `[]` when none).
- Empty list (the default) → nothing is deleted. NetworkMonitor never changes the device itself: only its own
  sensors are removed.
- Discovery import (new devices, no sensors yet) does not use this option; there is no multi-device apply.

### [1.3] Ports: CSV export
**`GET /api/devices/{id}/ports.csv`** (viewer): `text/csv; charset=utf-8`, UTF-8 **with BOM** (Excel / Hebrew),
`Content-Disposition: attachment; filename="ports-<device name>.csv"`, CRLF lines, spreadsheet formula guard
(a cell starting with `= + - @` is prefixed with `'`). Header:
`port,alias,status,vlan,mode,mac,ip,hostname,vendor,neighbor`. One row per port × present MAC (the MACs the
port view lists, including LAG MACs on members while `lag` is ON); a port without MACs and every uplink → one row
with empty mac/ip/hostname/vendor. `status` = `PortState`; `vlan` = the MAC's VLAN, else the port's PVID; `mode`
= `access` / `trunk` / empty; `neighbor` = `"<name> (<mgmt address>)"` (or the name only). `404` for an unknown
device.

### [1.3] Settings
| Key | Type | Default | Limits |
|---|---|---|---|
| `trunk_min_tagged_vlans` | int | 2 | 1–100 (else 422) |
| `event_linkdown_include_trunks` | bool | true | |

Both are in `GET/PUT /api/settings`; a change reloads the ingest configuration (important-port caches dropped).

### [1.3] Event conditions
`EventCondition.source` gains **`lag_degraded`** (on the device's `trap` sensor, `key` = the LAG ifIndex,
`rule_id` null, status `warning`, message `LAG BAGG1 degraded (1 of 2 members up)`).

### [1.3] Device templates
Template entries may carry `expect_from_probe` (sensor entries, only when set) and `when` (`snmp_table` entries,
only when set); `GET /api/device-templates*` returns them as stored ([data-model § 1.3](data-model.md#13-template-options)).

---

## [1.3.1] Release 1.3.1 contract

Patch release; not feature-flagged. Semantics: [data-model.md § 1.3.1](data-model.md#131-release-131-additions).

### [1.3.1] Ports
```ts
type ImportantReason = "uplink" | "lag" | "trunk" | "irf";   // order as listed
type Port = Port & {                     // also PortDetail
  irf_port: number | null };             // IRF port (1/2) of an IRF physical port (Comware), else null
type PortSources = PortSources & { irf: SourceState };   // ok | empty | unmapped | error | skipped
```
`important_reasons` contains `irf` for IRF physical ports; `GET /api/devices/{id}/apply-template/interfaces`
items list it in `reasons` (so "important" selects them). The CSV export is unchanged.

### [1.3.1] Sensor types and named value maps
```ts
type NamedValueMap = {
  title: { en: string; he: string };
  codes: { value: string; status: "up" | "warning" | "down"; mib: string;
           text: { en: string; he: string } }[];
  unknown: { en: string; he: string } };          // "{code}" = the value
// GET /api/sensor-types -> { items: SensorTypeInfo[]; value_maps: Record<string, NamedValueMap> }
// snmp_custom config gains value_map_ref?: "" | "hh3c_error_status"
//   (enum field; stored only when set, "" clears; with it value_map may be empty for value_type enum)
```
The check message of a code from the table is `<label>: <text> (<mib>, <code>)` in the server
`default_language`; the UI renders values and the value-map table from `value_maps` in the viewer's language.

### [1.3.1] Device templates
`snmp_table` entries may carry `label_format` and `rename_from` (only when set;
[data-model § 1.3.1](data-model.md#131-template-options-snmp_table)).


## [1.4.1] Release 1.4.1 contract (security hardening)

Additive unless marked **changed**. Design: [architecture § 15](architecture.md#15-release-141-security-hardening).

### [1.4.1] Settings
`GET /api/settings` returns, and `PUT /api/settings` accepts (admin, partial merge, audited like every key):

```ts
type Settings = Settings & {
  egress_allow_loopback: boolean;   // default false
  session_max_age_h: number;        // 1–720, default 168
  login_ip_max_failures: number;    // 0 (off) – 10000, default 20
  frame_ancestors: string[];        // ≤ 20 origins, default []
};
```
| Key | Meaning |
|---|---|
| `egress_allow_loopback` | `true`: webhook / Teams channels and HTTP sensors may target the server itself (`127.0.0.0/8`, `::1`, `localhost`). Link-local / cloud-metadata targets are blocked regardless. Private (RFC 1918) targets are never blocked. |
| `session_max_age_h` | Absolute lifetime of a login session, counted from the login. Users of source `ldap` / `oidc` end at `min(12, session_max_age_h)` hours. |
| `login_ip_max_failures` | Failed password logins per client address in 5 minutes, across all user names. `0` turns the address-wide cap off (the per-address-and-user limit of 10 stays). |
| `frame_ancestors` | Origins that may embed the application in a frame in addition to the application itself. Each entry: `scheme://host[:port]`, `http`/`https`, the host may start with `*.`; anything else → `422`. Stored lower-case without a trailing `/`. |

### [1.4.1] Egress filter (webhook, Teams, HTTP sensor) — **changed**
The server refuses to connect to loopback (unless `egress_allow_loopback`), link-local (`169.254.0.0/16` incl.
`169.254.169.254`, `fe80::/10`), the metadata aliases (`metadata`, `metadata.google.internal`, `metadata.goog`,
`100.100.100.200`), the unspecified address and multicast — for the URL itself, for every address its host name
resolves to, and for every redirect hop.

- `POST` / `PATCH /api/notification-channels` (`webhook`, `teams`) and `POST` / `PATCH /api/sensors` (`http`; the
  `{host}` placeholder is replaced by the device host first): a blocked `config.url` → `422 validation_error`
  with `details: [{loc: ["body","config","url"], msg: "Blocked target: <host> is not allowed (loopback /
  link-local / cloud metadata)…"}]`. A host name that does not resolve is not an error at save time.
- Existing rows are not changed. A send or check to a blocked target fails like any other delivery failure:
  `POST /api/notification-channels/{id}/test` → `502 webhook_error` / `teams_error` with that message; an HTTP
  sensor goes `down` with the message as its status text (no values).

### [1.4.1] Auth — **changed**
- **JWT claims** gain `sid` (session id: random per login, kept by the sliding renewal) and every session carries
  `at` (authentication time; before 1.4.1 only meaningful for AD sessions). A cookie without `sid` (issued before
  1.4.1) is answered `401`: every browser signs in once after the upgrade. API tokens are unaffected.
- **A session is valid only if**, in addition to the Phase 1 rules, its `sid` has not been revoked and
  `now < at + max`, where `max` is `session_max_age_h` (AD / OIDC: at most 12 h). The cookie `exp` and the sliding
  renewal never go past `at + max`.
- `POST /api/auth/logout` → `204`. **Revokes the session server-side**: the cookie that was presented (and every
  renewed copy of it) is answered `401` from then on; the user's other sessions stay signed in; the session's
  WebSockets are closed with `4401`. Optional body `{ "everywhere": true }` ends **all** sessions of the user
  instead (`token_version`; the audit row carries `changes.everywhere`).
- `POST /api/auth/login`: `429 rate_limited` also when the client address has reached `login_ip_max_failures`
  failed logins in the last 5 minutes (any user names; the response is the same as for the per-user limit). Only
  failures count; a success does not reset the address counter. The client address is the TCP peer, or the
  rightmost `X-Forwarded-For` entry when `NETMON_TRUST_PROXY=true`. Kerberos SSO attempts do not count.
- `POST /api/auth/change-password`: a wrong `current_password` (`401 invalid_credentials`) counts as a failed
  login: after 10 in 5 minutes for that user (from any address), or when the address cap is reached, the endpoint
  answers `429 rate_limited` until the window has passed. Audit: `auth.login_failed`, reason
  `bad_current_password`.

### [1.4.1] Response headers
Every response of the application (API, SPA, error envelopes) carries:

| Header | Value |
|---|---|
| `Content-Security-Policy` | `default-src 'self'; script-src 'self' 'sha256-…'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self' <frame_ancestors…>` (the hash is that of the SPA's inline theme bootstrap, computed from `index.html` at start) |
| `X-Frame-Options` | `SAMEORIGIN`; omitted while `frame_ancestors` is not empty |
| `X-Content-Type-Options` | `nosniff` |
| `Referrer-Policy` | `same-origin` |
| `Strict-Transport-Security` | `max-age=31536000`, only when the request arrived over HTTPS (directly, or `X-Forwarded-Proto: https` from the trusted proxy) |

Exceptions with their own policy: `/api/docs` (Swagger UI from its CDN, `frame-ancestors 'none'`),
`GET /api/reports/runs/{id}/html` (a stored document: `default-src 'none'; style-src 'unsafe-inline'; … sandbox`)
and the OIDC landing page of `GET /api/auth/oidc/callback` (`default-src 'none'` plus the hash of its one script).

## [1.4.2] Release 1.4.2 contract
Additive only; secrets stay write-only exactly as before (data-model § [1.4.2] Secrets at rest).

- **`SnmpCredentials`** (groups, devices) gains `credentials_unreadable` (bool): a stored secret is encrypted with a
  `secret.key` this server does not have; the `*_set` flags are then `false` and the secret must be entered again.
  Same meaning as `SshCredentials.credentials_unreadable` ([3]).
- **Audit:** the webhook channel `config.url` is masked like the Teams URL (`"***"` when set), and discovery
  profile `options.extra_communities` is masked (it was recorded in clear before 1.4.2).
- **Response header:** `Strict-Transport-Security` is `max-age=31536000` by default, `max-age=31536000;
  includeSubDomains` with `NETMON_HSTS_INCLUDE_SUBDOMAINS=true` (environment; production: `app.env`).
- **New-devices search** (`GET /api/new-devices?q=`): `%` and `_` match literally.

---

## [premium] Premium UI additions

Additions for the premium UI (design: `docs/design-system/premium/BUILD.md` §§ 4–5; the signed-in browsers list of
the My account page). Semantics and tables:
[data-model.md § Premium UI additions](data-model.md#premium-premium-ui-additions). No feature toggle. Neither reads
from or writes to a device: everything is computed from data the server already has (no SNMP on any of these
requests).

### [premium] Connected device kind per switch port

**Changed:** `Port.connected_kind` (`GET /api/devices/{id}/ports`, `GET /api/devices/{id}/ports/{if_index}`) gets a
new value set, and `null` replaces `"none"`. Two keys are added.

```ts
type ConnectedKind = "computer" | "phone" | "ap" | "printer" | "camera" | "server" | "switch" | "router" | "unknown";
type ConnectedKindSource = "lldp" | "cdp" | "oui" | "manual";

type Port = Port & {
  connected_kind: ConnectedKind | null;              // null: no link, or nothing learned behind the port
  connected_kind_source: ConnectedKindSource | null; // what the kind was derived from; null with a null kind
  connected_kind_override: ConnectedKind | null;     // the stored manual choice (also when the link is down)
};
```

| Source | Meaning |
|---|---|
| `manual` | A user's choice for this port (`connected_kind_override` is set), or a manual topology link to a monitored device (`connected_kind_override` is null) |
| `lldp` / `cdp` | The port's primary neighbour learned by LLDP / CDP: a monitored device (by its class) or an unmanaged neighbour (by its LLDP / CDP system capabilities, then its CDP platform / LLDP system description) |
| `oui` | The MAC table: the vendor of the single learned MAC (a small built-in, heuristic table), `computer` when it matches nothing; several MACs and no neighbour → `unknown` (or `phone` / `server` when one of them is a phone / hypervisor MAC) |

Old → new values (for clients still on the 2b-2 names): `"none"` → `null`; `"switch"` → `"switch"` or `"router"`;
`"ap"` → `"ap"`; `"client"` → any other kind. The rules, in priority order, are in the data model.

| Method & path | Role | Request | Response |
|---|---|---|---|
| `PUT /api/devices/{id}/ports/{if_index}/connected-kind` | admin | `{"kind": ConnectedKind \| null}` (`null` clears the choice) | `200 Port` (the port as the list shows it, with the new kind); `404 not_found` (device, or a port not in the snapshot); `422 validation_error` (`kind` missing or not a `ConnectedKind`) |

- Stored in `port_kind_overrides` (survives every refresh; deleted with the device). Never sent to the device.
  **[1.10 fix]** When the device renumbers its interfaces, the next port inventory run moves the choice with its
  port by name (as the interface sensors; data-model § "Port settings follow a renumbered port"), so the
  `if_index` of later requests is the port's new one.
- Audited (`switch_port.update`, entity `switch_port` / id = `if_index` / name `"<device> <port>"`, `device_id`
  set, `changes: {"connected_kind": [old, new]}`) when the value changes.
- A change broadcasts `ports.updated` (`{"device_id": 3, "ok": true, "collected_at": <the port's>,
  "arp_source": false}`), so open ports views and port modals refetch.

Example item of `GET /api/devices/{id}/ports` (trimmed):

```json
{ "if_index": 4, "name": "GigabitEthernet1/0/4", "state": "up", "is_uplink": false,
  "connected_kind": "phone", "connected_kind_source": "lldp", "connected_kind_override": null,
  "neighbor": { "link_id": 12, "source": "lldp", "kind": "neighbor", "device_id": null, "neighbor_id": 3,
                "name": "SIP-T46U", "port": "WAN", "device_class": null, "status": null,
                "mgmt_address": "10.0.20.31" } }
```

### [premium] Signed-in browsers

The "sessions" list of the My account page: every browser in which the current user is signed in, with a per-row
sign-out. An addition to the account endpoints (no feature toggle).

```ts
type BrowserSession = {
  id: string;                  // opaque public id: NOT the cookie, NOT its `sid` claim, not derivable from either
  created_at: string;          // ISO-8601 UTC: when this session signed in (the cookie's `at`)
  last_seen_at: string | null; // ISO-8601 UTC: last request, accurate to about a minute
  ip: string | null;           // client address of that request (the audit-log rule: TCP peer, or the rightmost
                               // X-Forwarded-For entry when NETMON_TRUST_PROXY=true)
  user_agent: string | null;   // User-Agent header of that request, ≤ 256 characters
  current: boolean;            // true for the browser that made this request
};
```

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/auth/sessions` | viewer | — | `200 {"items": BrowserSession[]}`, newest `last_seen_at` first |
| `DELETE /api/auth/sessions/{id}` | viewer | — | `204`; `404 not_found` (unknown id, an ended session, or another user's session: the same answer) |

- Only the caller's own sessions are listed, and only those that can still be used: same `token_version` (a
  password change, logout everywhere, a role change … end the others), not revoked, within `session_max_age_h` of
  signing in (AD / OIDC: 12 h) and used within the cookie lifetime (12 h). The current session is always listed.
- `DELETE` revokes the session server-side exactly like `POST /api/auth/logout` does for the current one (stored in
  `revoked_sessions`; its WebSockets close with `4401`; the cookie and every renewed copy answer `401`). The other
  sessions stay signed in. Ending the **current** session is allowed and is a logout: the response also clears the
  cookie (Max-Age=0).
- Audit: `auth.logout`, entity = the user, `changes: {"session": [null, "<id>"]}` (`<id>` = the public id).
- **Browser sessions only**, like logout / logout everywhere: a request with `Authorization: Bearer` (API token)
  is answered `403 forbidden` (all of `/api/auth/` is barred for tokens). `DELETE` is a mutating request: a
  cross-origin `Origin` is answered `403 forbidden` (the CSRF rule of every mutating endpoint).
- Sessions signed in before this release are not affected (nobody is signed out by the upgrade): such a session
  appears in the list from its next request on, with its original sign-in time.

### [premium] Home network map

```ts
type HomeMapSettings = {
  mode: "auto" | "backbone";          // default "auto"
  show_internet: boolean;             // default true (backbone mode only)
  backbone_device_ids: number[];      // ordered, ≤ 8, existing devices, no duplicates; default []
  max_groups: number;                 // 1–50, default 12: leaves shown under the last node
};
type MapNodeStatus = "up" | "warning" | "down" | "unreachable" | "paused" | "unknown";
type MapNode = {
  id: string;                         // "internet" | "root" | "d<device id>" | "g<group id>" | "more"
  kind: "internet" | "device" | "group";
  role: "internet" | "firewall" | "core" | "group" | null;
  name: string;
  subtitle: string;                   // device: model, else vendor, else host; group: "14 devices" (user's language)
  status: MapNodeStatus;              // worst status inside (the /api/tree rollup)
  problem: string | null;             // the most severe open problem inside, short (≤ 80 chars), else null
  counts: { devices: number; sensors: number; down: number; warning: number; unreachable: number };
  ref: { type: "device" | "group"; id: number } | null;
  parent_id: string | null };
type MapLink = { from: string; to: string; status: "up" | "down" | "warning" | "unknown" };
type HomeMap = { scope: { group_id: number | null; name: string };
  nodes: MapNode[];                   // parents before children
  links: MapLink[];                   // one per node with a parent: parent → node
  configured: boolean };
```

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/overview/map` | viewer (any signed-in user; same visibility as `/api/tree`) | Query `group_id` (optional) | `200 HomeMap`; `404 not_found` (unknown group) |
| `GET /api/settings/home-map` | viewer | — | `200 HomeMapSettings` |
| `PUT /api/settings/home-map` | admin | subset of `HomeMapSettings` (omitted keys keep their value; unknown keys → 422) | `200 HomeMapSettings`; `422 validation_error` (bad mode, `max_groups` out of range, more than 8 / duplicate / unknown device ids — `loc: ["body", "backbone_device_ids", <position>]`). Audited as `settings.update` (key `home_map`). |

Tree (the user chooses; nothing is guessed):
- **`backbone`** with at least one listed device inside the scope: `[internet]` (when `show_internet`; `kind`/`role`
  `internet`, `status: "unknown"`, `ref: null`) → the listed devices in the listed order (only those inside the
  scope; deleted ones are skipped) → the scope's child groups (top-level groups without `group_id`), then the
  scope group's own devices that are not on the backbone, as leaves under the last backbone device. The first
  backbone device has `role: "firewall"` when its name / vendor / model / suggested template / sysDescr looks like
  a firewall (FortiGate, Palo Alto, OPNsense, pfSense, Check Point, Sophos, WatchGuard, SonicWall, SRX, ASA,
  "firewall"), else `"core"`; the others `"core"`.
- **`auto`** (default), or `backbone` with no listed device in the scope: a virtual root (`id: "root"`, `kind:
  "group"`, `role: null`, name = the scope's name — `""` for the whole network, the client shows its own label —
  `ref` = the scope group or null) → the same leaves. `configured` is `false` when the topology links show one
  device linked into most of the scope's child groups (≥ 2 and ≥ half of them): a backbone exists that the user has
  not chosen; the client offers "choose backbone devices". Otherwise `true`. Backbone mode is always `true`.
- More leaves than `max_groups`: problem leaves (down / warning / unreachable) are kept first, in tree order, up to
  `max_groups − 1`; the rest are summed into one `"more"` node (`name: "+N"`, `kind: "group"`, `role: "group"`,
  `ref: null`).
- Leaf groups: `role: "group"`, `ref: {"type": "group", ...}`; leaf devices: `role: null`.
- `counts`: monitored devices in the node, their sensors, and the devices whose rolled-up status is down / warning /
  unreachable.
- `problem`: among the sensors inside that are `down`, `warning` or `unreachable`, the worst (severity, then
  not acknowledged first, then the oldest status change): `"<device> · <sensor>"` for groups and the root,
  `"<sensor>: <status message>"` for a device.
- Link status (parent → child): `down` when the child is down or unreachable, `warning` when warning, `unknown`
  when unknown, else `up`.
- Cost: the inventory rollup plus two small queries (problem sensors; topology links in auto mode only). No SNMP;
  meant to be polled every ~10 s. No WebSocket message of its own.

Example (`backbone`, `group_id` omitted):

```json
{ "scope": { "group_id": null, "name": "" },
  "nodes": [
    { "id": "internet", "kind": "internet", "role": "internet", "name": "Internet", "subtitle": "", "status": "unknown",
      "problem": null, "counts": { "devices": 0, "sensors": 0, "down": 0, "warning": 0, "unreachable": 0 },
      "ref": null, "parent_id": null },
    { "id": "d1", "kind": "device", "role": "firewall", "name": "fw-1", "subtitle": "FortiGate 60F", "status": "up",
      "problem": null, "counts": { "devices": 1, "sensors": 4, "down": 0, "warning": 0, "unreachable": 0 },
      "ref": { "type": "device", "id": 1 }, "parent_id": "internet" },
    { "id": "d2", "kind": "device", "role": "core", "name": "core-1", "subtitle": "5130 EI", "status": "up",
      "problem": null, "counts": { "devices": 1, "sensors": 9, "down": 0, "warning": 0, "unreachable": 0 },
      "ref": { "type": "device", "id": 2 }, "parent_id": "d1" },
    { "id": "g4", "kind": "group", "role": "group", "name": "Access", "subtitle": "14 devices", "status": "down",
      "problem": "access-3.example.net · Uplink", "counts": { "devices": 14, "sensors": 61, "down": 1, "warning": 0,
      "unreachable": 2 }, "ref": { "type": "group", "id": 4 }, "parent_id": "d2" } ],
  "links": [ { "from": "internet", "to": "d1", "status": "up" }, { "from": "d1", "to": "d2", "status": "up" },
             { "from": "d2", "to": "g4", "status": "down" } ],
  "configured": true }
```

## [severity] Alert severity

Active problems ("alerts") and events carry one of five ordered **severities**, like professional NMS tools.
Table semantics and the resolution rules: [data-model.md § Alert severity](data-model.md#severity-alert-severity).
Feature toggle **`alert_severity`** (Settings → Features, `feature_alert_severity_enabled`, **off by default**).
No device is ever read from or written to by anything in this section.

### [severity] Feature off

While `alert_severity` is OFF **nothing changes**: no severity is resolved or stored, notification messages on
every channel (email, Telegram, Teams, webhook body) are byte-identical to before, notification rules match
exactly as before (their `severities` are not looked at), the order of every list is unchanged, and every existing
response field is unchanged. The **new** fields below are present and `null` (counts objects `null`; `Sensor.severity`
`null`). Exceptions, all additive: stored configuration is returned as stored (`Sensor.severity_down` /
`severity_warning`, `AlertRule.severities`, `EventRule.severity`, the mapping) and can be edited while OFF so
the admin can prepare before turning the feature on; `Event.severity` of events written while the feature was
ON stays (history); the `severity` / `sort=severity` query parameters work on the stored values. The assistant
tools do not offer or return severity while OFF.

Turning it **ON** resolves the active problems once (`Sensor.severity` is set for every sensor that is down /
warning now); the events that opened them stay `null` (no backfill). Turning it **OFF** clears `Sensor.severity`.

### [severity] Types

```ts
type Severity = "critical" | "major" | "minor" | "warning" | "info";  // highest first
type SeverityCounts = { critical: number; major: number; minor: number; warning: number; info: number;
  total: number };                                                     // current problems only

// Keys of the mapping: a problem by status and impact, everything else "info"
type SeverityMappingKey = "down_critical" | "down_warning" | "down_none"
  | "warning_critical" | "warning_warning" | "warning_none" | "info";
type SeverityMapping = Record<SeverityMappingKey, Severity>;
type SeverityMappingSettings = { mapping: SeverityMapping; defaults: SeverityMapping;
  levels: Severity[];                                                  // levels = ["critical", …, "info"]
  severity_in_subject: boolean };                                      // admin option, default false
```

Shipped defaults (`defaults`; every row is editable, `reset` puts these back):

| Key | Meaning | Default |
|---|---|---|
| `down_critical` | sensor **down**, impact `critical` | `critical` |
| `down_warning` | sensor **down**, impact `warning` | `major` |
| `down_none` | sensor **down**, impact `none` | `minor` |
| `warning_critical` | sensor **warning**, impact `critical` | `warning` |
| `warning_warning` | sensor **warning**, impact `warning` | `warning` |
| `warning_none` | sensor **warning**, impact `none` | `warning` |
| `info` | everything informational: recoveries (`up`), `paused`, `unreachable`, `unknown` | `info` |

**Where a severity comes from** (first match wins; only for down / warning — the `info` row is used for every
other status):
1. the sensor's override `severity_down` (status down) / `severity_warning` (status warning);
2. trap / syslog event sensors: the `severity` of the event rule whose condition sets the sensor's status (the worst
   active condition — the same one whose text is the status message); a rule without a severity falls through;
3. the mapping row `<status>_<sensor impact>`.

**Stored, not recomputed.** The severity is resolved when the status change happens and stored with the event
(`Event.severity`) and as the sensor's current problem severity (`Sensor.severity`). Editing the mapping, an override
or the impact later **re-resolves the active problems only** (their `Sensor.severity`, the severity in their
escalation / reminder / recovery notifications); history (`Event.severity`, report runs) never changes. Each
re-resolved problem whose severity changed writes an audit row `sensor.severity` and a WS `sensor.severity`. An event
sensor whose worst condition changes without a status change (another rule matched) also follows (no audit row:
the problem itself changed, not the classification).

### [severity] Type changes (additive)

| Type | New fields |
|---|---|
| `Sensor` | `severity: Severity \| null` — the current problem's severity (`null` when the sensor is not down / warning, or the feature is OFF); `severity_down: Severity \| null`, `severity_warning: Severity \| null` — the overrides (`null` = the event rule / mapping decides) |
| `Event` | `severity: Severity \| null` — stored when written. `status_change` events written while ON always have one (`info` for recoveries and non-problem changes); `notification_sent` events carry the severity of the notification they record; every other kind `null` |
| `AlertRule` | `severities: Severity[]` — the severities the rule applies to, in level order; `[]` = all (the behaviour before) |
| `EventRule` | `severity: Severity \| null` — only for `action` `warning` / `down` (otherwise `422`, `loc: ["body","severity"]`); not to be confused with the syslog severity in `match.severity_max` (0–7) |
| `Incident` (`/api/incidents`, `/api/incidents/{id}`, WS `incident.*`) | `severity: Severity \| null` — the highest `Event.severity` of its members' events; members gain `severity` (their event's) |
| `Dashboard` | `severity_counts: SeverityCounts \| null` (all current problems, acknowledged included), `severity_counts_unacknowledged: SeverityCounts \| null`; both `null` while OFF |
| `KioskView` | `summary.severity_counts: SeverityCounts \| null`; `problems[].severity`, `recent_alerts[].severity`: `Severity \| null` |
| `ReportData.top_alerts[]` | `severity: Severity \| null` — **only while ON** (key absent while OFF): the highest severity of the sensor's problems (status_change events down / warning) in the period. The HTML report shows a "Severity" column when the key is present |

**Orders while ON** (unchanged while OFF): `Dashboard.problem_sensors` highest severity first, then the Phase 1 order;
`KioskView.problems` not-acknowledged first, then highest severity, then the existing order.

### [severity] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/settings/severity-mapping` | viewer | — | `200 SeverityMappingSettings` |
| `PUT /api/settings/severity-mapping` | admin | subset of `SeverityMapping`, plus optional `severity_in_subject: boolean` (omitted keys keep their value; unknown key or level, or a non-boolean option → `422`) | `200 SeverityMappingSettings`. Audited as `settings.update` (`changes["severity_mapping.<key>"] = [old, new]`, `changes["severity_in_subject"] = [old, new]`). While ON a mapping change re-resolves the active problems (audit `sensor.severity`, reason `mapping`). |
| `POST /api/settings/severity-mapping/reset` | admin | — (no body) | `200 SeverityMappingSettings` with `mapping` = `defaults` (`severity_in_subject` is not a mapping row and keeps its value); audit / re-resolution as PUT |
| `POST /api/sensors/bulk-severity` | admin | `{"sensor_ids": int[] (1–1000), "severity_down"?: Severity \| null, "severity_warning"?: Severity \| null}` — an omitted key keeps each sensor's value, `null` clears the override; at least one of the two keys | `200 {"updated": n}` — sensors whose overrides actually changed. Unknown id → `422` (nothing changed); neither key → `422` (`loc: ["body"]`); unknown key → `422`. One `sensor.update` audit row per changed sensor (`changes.severity_down = [old, new]` …); active problems re-resolved (reason `override`). WS `config.changed` (`device`, `updated`) once per affected device. Same shape as `bulk-impact` |
| `POST /api/sensors` | admin | + optional `severity_down`, `severity_warning` (default `null`) | `Sensor` |
| `PATCH /api/sensors/{id}` | admin | + `severity_down`, `severity_warning` (`null` clears; also allowed for event sensors) | `Sensor` (re-resolved). Audit `sensor.update` covers both keys; a change of `impact` / overrides re-resolves an active problem (`sensor.severity`, reason `override` or `impact`). `POST /api/sensors/bulk-impact` also re-resolves (reason `impact`) |
| `POST /api/alert-rules`, `PATCH /api/alert-rules/{id}` | admin | + `severities: Severity[]` (≤ 5; create default `[]`; PATCH replaces the set, `[]` clears) | `AlertRule`; unknown level → `422`. Audited in `alert_rule.create/update` |
| `POST /api/event-rules`, `PATCH /api/event-rules/{id}`, `POST /api/event-rules/test` | admin | + `severity: Severity \| null` | `EventRule`; audited in `event_rule.create/update` |

Viewers read every severity field and the mapping; only admins change the mapping, overrides and rules (the
permission model of sensor edits). The mapping, overrides and rule severities can be edited while the feature is OFF
(no effect until it is ON).

### [severity] Query parameters

| Endpoint | Parameter | Meaning |
|---|---|---|
| `GET /api/events`, `GET /api/sensors/{id}/events` | `severity` | csv of `Severity` (multi-value, e.g. `severity=critical,major`), matches the stored `Event.severity`; an unknown level → `422` (`loc: ["query","severity"]`) |
| same | `sort` | `time` (default: `time DESC, id DESC`) \| `severity` (highest first, `null` last, then `time DESC, id DESC`); other values → `422` |
| `GET /api/sensors` (the problems list: `status=down,warning`) | `severity` | csv of `Severity`, matches `Sensor.severity` (current problems) |
| same | `sort` | `default` (unchanged orders) \| `severity`: highest current severity first (`null` last), then the "worst first" order (status severity desc, `last_status_change_at` asc), device name, sensor name |

Examples: `GET /api/events?kind=status_change&severity=critical,major&sort=severity`,
`GET /api/sensors?status=down,warning&severity=critical&sort=severity&acknowledged=false`.

```json
{ "id": 4711, "time": "2026-11-22T08:15:00Z", "kind": "status_change", "sensor_id": 7, "device_id": 3, "group_id": 1,
  "sensor_name": "Ping", "device_name": "core-sw", "old_status": "up", "new_status": "down",
  "message": "Host unreachable", "in_maintenance": false, "severity": "critical" }
```

```json
GET /api/settings/severity-mapping
{ "mapping":  { "down_critical": "critical", "down_warning": "major", "down_none": "minor",
                "warning_critical": "warning", "warning_warning": "warning", "warning_none": "warning", "info": "info" },
  "defaults": { "down_critical": "critical", "down_warning": "major", "down_none": "minor",
                "warning_critical": "warning", "warning_warning": "warning", "warning_none": "warning", "info": "info" },
  "levels": ["critical", "major", "minor", "warning", "info"] }

PUT /api/settings/severity-mapping   {"down_warning": "critical"}   → 200 SeverityMappingSettings
```

Dashboard fragment (ON):

```json
{ "severity_counts": { "critical": 1, "major": 0, "minor": 2, "warning": 3, "info": 0, "total": 6 },
  "severity_counts_unacknowledged": { "critical": 0, "major": 0, "minor": 2, "warning": 3, "info": 0, "total": 5 } }
```

### [severity] Notification rules and messages

- `AlertRule.severities` (empty = all): a problem opens / changes notification state only for rules whose set is
  empty or contains the severity resolved for that status change. The match is made, like `on_statuses`, when the
  problem opens or changes status; a later re-resolution (mapping / override edit) changes the severity shown in
  the following escalation / reminder / recovery messages but does not open or close notifications of other rules.
  While OFF the set is ignored.
- **Email subject** (admin option `severity_in_subject`, Settings → General → Alert severity, **off by default**):
  while the option AND the feature are ON and the notification has a severity, the subject names it after the
  product tag: `[NetworkMonitor] [Critical] DOWN: core-sw / Ping`, Hebrew `[NetworkMonitor] [קריטית] תקלה: core-sw / Ping`
  (level names as in the Severity row; also escalation / reminder / recovery, which carry the severity of the problem).
  Option off, feature off, a test message or a `null` severity: the subject is byte-identical to before.
- Every channel names the severity while ON (nothing changes while OFF; without the option above the subject line never changes):
  email text / HTML and Telegram: a row **Severity** / **חומרה** after *Status* (`Critical` / `קריטית`, `Major` /
  `חמורה`, `Minor` / `קלה`, `Warning` / `אזהרה`, `Info` / `מידע`); Teams: a fact *Severity* after *Status*.
- **Webhook payload** (also the source of the other channels) gains **one key at the end**, every existing key is
  untouched: `"severity": Severity | null` — `problem` / `escalation` / `reminder`: the problem's current severity;
  `recovery`: the severity of the problem that recovered (its `up` event itself is stored as `info`). `null` only
  for a problem that opened before the feature was turned on and was never re-resolved. The key is **absent**
  while OFF and in the test payload (`"event": "test"`).

```json
{ "event": "sensor.status_changed", "stage": "problem", "after_maintenance": false, "after_flapping": false,
  "problem_since": "2026-11-22T08:15:00Z", "event_id": 4711, "time": "2026-11-22T08:15:00Z",
  "old_status": "up", "new_status": "down", "message": "Host unreachable",
  "sensor": { "id": 7, "name": "Ping", "type": "ping" }, "device": { "id": 3, "name": "core-sw", "host": "10.0.0.2" },
  "group": { "id": 1, "name": "Default" }, "rule": { "id": 2, "name": "All down" },
  "url": "http://netmon.local:8080/sensors/7", "ack_url": null, "severity": "critical" }
```

### [severity] Assistant tools

While ON: `list_problems` and `list_events` offer an optional argument `severities: Severity[]` (filter on the
current problem severity / the stored event severity; `list_problems` then lists the highest severity first) and
return `severity` on every item. While OFF the argument is not offered to the model (ignored if sent) and no item has
a `severity` key — the tool schemas and results are exactly as before.

### [severity] Audit actions (feature `audit`)

- `settings.update` with `severity_mapping.<key>` changes (PUT / reset of the mapping);
- `sensor.update` covers `severity_down`, `severity_warning` (PATCH and bulk);
- `alert_rule.create|update` cover `severities`; `event_rule.create|update` cover `severity`;
- **new** `sensor.severity`: an active problem re-resolved, entity = the sensor (with `device_id`),
  `changes: {"severity": [old, new]}`, `reason`: `mapping` | `override` | `impact`; actor = who made the change.
  The one-time resolution when the feature is turned on writes no `sensor.severity` rows (the `feature.enable` row
  covers it).

### [severity] WebSocket additions

| type | data | When / who |
|---|---|---|
| `sensor.severity` | `{"id": 7, "device_id": 3, "severity": "major"}` | an active problem's severity changed by re-resolution or the feature being turned on; all |
| `event.created` | `Event` now with `severity` | as today. A `status_change` event to down / warning carries the sensor's new `Sensor.severity`; to any other status the sensor's `severity` becomes `null`. `sensor.update` is unchanged (no severity key) |
| `features.changed` | gains `alert_severity` | as 2b-3 |

## [syslog-protection] Syslog flood protection

Traps have "Repetitive traps"; syslog gets the same kind of protection. Order for every parsed, attributed
syslog message: ignore list / unknown-source policy → **event rules and config-backup triggers → SIEM
forwarding** → filter rules → deduplication → per-source rate limit → write. Event rules and SIEM forwarding
therefore still see every message (the trap-collapse principle); the protections only decide what is **stored**.
A message that is not stored but matched an event rule still raises / clears its event condition (the condition's
`last_ref_id` is the row it was folded into, or null).

### Settings keys (`GET/PUT /api/settings`, admin; ON by default — an upgrade changes behaviour)
| Key | Type | Default | Meaning |
|---|---|---|---|
| `syslog_dedup_enabled` | bool | **true** | identical messages (same source IP, program, MSGID, severity and message text) within the window are stored as **one row** (`time` = first seen) with `repeat_count` / `last_seen` |
| `syslog_dedup_window_s` | int 5–3600 | 60 | measured from the first message of the row; the next identical message after it starts a new row |
| `syslog_rate_limit_enabled` | bool | **true** | per-source storage guard |
| `syslog_rate_limit_per_min` | int 10–100 000 | 3000 | new rows per source IP and calendar minute; the excess is dropped (`source_rate_limit`), and a system event "Syslog from X exceeds N rows per minute …" is written at most once an hour per source |

These sit next to the trap keys (`trap_collapse_*`), not in the features list (the trap protection is not a
feature either). Changes are audited as `settings.update`.

### Types
```ts
type SyslogMessage = { /* as [2b-3] */ repeat_count: number;      // 1 = not deduplicated
  last_seen: string | null };                                      // the newest folded message
type SyslogStats = { /* as [2b-3] */ total: number;               // MESSAGES: sum(repeat_count)
  rows: number };                                                  // stored rows (<= total)
// top_sources / top_programs / buckets / by_severity also count messages
type IngestCounters = { /* as [2b-3] */ deduplicated: number;      // folded into an earlier row
  pruned: number;                                                  // removed by "keep newest N"
  dropped: { /* as [2b-3] */ filter_rule: number; source_rate_limit: number } };
type IngestStatus = { /* as [2b-3] */ syslog_protection: {
  dedup_enabled: boolean; dedup_window_s: number; rate_limit_enabled: boolean; rate_limit_per_min: number;
  filter_rules: number;                                            // enabled rules
  rule_hits: Record<string, number>;                               // rule id -> hits since boot
  top_sources: { source_ip: string; filter_rule: number; deduplicated: number; source_rate_limit: number;
    pruned: number; total: number }[];                             // <= 20, since counters_since
  dedup_entries: number; rate_sources: number } };                 // bounded in-memory state
type SyslogFilter = { id: number; name: string; enabled: boolean; position: number;   // 1 = checked first
  sources: string[];                       // CIDRs ("10.0.0.9/32")
  device_ids: number[]; devices: { id: number; name: string }[];
  program: string; program_match: "exact" | "prefix";               // case-insensitive
  msgid: string;                                                   // exact, case-insensitive
  severity_min: number | null;             // this severity and less important (severity >= n)
  message_contains: string;                // substring, case-insensitive
  action: "drop" | "keep"; keep_n: number; // keep: the newest keep_n rows per source IP
  hits: number; last_hit_at: string | null; hits_since: string;   // reset when the conditions change
  created_at: string; updated_at: string };
type SyslogCleanupJob = { rule_id: number; rule_name: string; action: "drop" | "keep"; keep_n: number;
  state: "running" | "done" | "failed" | "cancelled"; expected: number; deleted: number; until: string;
  started_at: string; finished_at: string | null; error: string | null };
type TopTalker = { source_ip: string; device_id: number | null; device_name: string | null; program: string;
  severity: number; rows: number; messages: number; last_seen: string | null };
```
A message matches a rule when it meets **every** condition that is set; the source condition is met by the IP
being in `sources` **or** the attributed device being in `device_ids`. A rule needs at least one condition.
Rules are checked in `position` order; the first **enabled** match decides (`drop`: not stored, counted;
`keep`: stored tagged with the rule, then the rows of that rule and source beyond the newest `keep_n` are deleted
after each write — like `trap_collapse`). At most 200 rules.

### Endpoints (feature `syslog`; 409 `feature_disabled` while off; admin only, a viewer gets 403)
| Method & path | Request | Response |
|---|---|---|
| `GET /api/syslog-filters` | — | `{"items": SyslogFilter[], "cleanup": SyslogCleanupJob \| null}` (the running or last cleanup since start) |
| `POST /api/syslog-filters` | `name` (required) + any of the fields above | `201 SyslogFilter` (appended last); `422` no condition / bad CIDR / unknown device. Audit `syslog_filter.create` |
| `PATCH /api/syslog-filters/{id}` | any fields (`severity_min: null` clears) | `SyslogFilter`; a change of the conditions or the action resets `hits` and un-tags the rows kept under the old definition. Audit `syslog_filter.update` |
| `DELETE /api/syslog-filters/{id}` | — | `204`. Audit `syslog_filter.delete` |
| `PUT /api/syslog-filters/order` | `{"ids": [3, 1, 2]}` (every rule once) | `{"items": SyslogFilter[]}`. Audit `syslog_filter.reorder` |
| `POST /api/syslog-filters/{id}/cleanup-preview` | — | `{"rule_id", "action", "keep_n", "count", "until", "running"}`: the stored rows the rule matches (`drop`) or the rows beyond the newest `keep_n` per source (`keep`), stored up to `until` (now) |
| `POST /api/syslog-filters/{id}/cleanup` | `{"until": "<preview until>", "expected": <preview count>}` | `202 SyslogCleanupJob` (runs in the background); `409 cleanup_running`; `422` `until` in the future. Deletes only rows stored up to `until`, in time slices of one hour and batches of 5000 rows per transaction (no long lock, either DB mode); a `keep` cleanup then tags the rows that stay. Audit `syslog_filter.cleanup` (`rows`, `until`) |
| `GET /api/syslog-filters/cleanup` | — | `{"cleanup": SyslogCleanupJob \| null}` |
| [ops] cancel | `POST /api/operations/{id}/cancel` of its `syslog.cleanup` operation | stops before the next batch; the job ends `cancelled` (rows deleted stay deleted) |
| `GET /api/syslog/top-talkers` (**viewer**) | `hours` 1–168 (24), `limit` 1–100 (20) | `{"since", "hours", "total_rows", "total_messages", "items": TopTalker[]}` — the busiest (source, device, program, severity) by stored rows |

The cleanup is **offered** by the UI after a rule is created or its conditions change (and from the rule's
"Clean up stored" action); it is never automatic.

### WebSocket
| type | data | When / who |
|---|---|---|
| `syslog.repeats` | `{"items": [{"id": 812, "repeat_count": 37, "last_seen": "…"}]}` | the repeat counts written in the last flush (every 2 s); sockets subscribed to topic `syslog` |

## [tree-move] Moving devices and groups

Drag and drop in the device tree, multi-select and "Move to…" all use one endpoint. It does exactly what the single
edits do (`PATCH /api/devices/{id}` with `group_id`, `PATCH /api/groups/{id}` with `parent_id`), for many items at
once and atomically. Always available (no feature toggle).

**`POST /api/tree/move`** (admin; a viewer, or a token whose effective role is viewer, gets `403 forbidden`)

```json
{ "device_ids": [3, 4], "group_ids": [7], "target_group_id": 2 }
```

- `device_ids` (≤ 5000) and `group_ids` (≤ 1000) default to `[]`; at least one id is required. Duplicates are ignored.
- `target_group_id` is **required**; `null` = the top level. Only groups can go to the top level: devices always
  belong to a group (`devices.group_id` is NOT NULL), so `null` with any device id → `422`.
- A moved group takes its whole subtree (subgroups, devices, sensors) with it. Items that are inside a group that
  is moved in the same request, and items that are already in the target, are not changed and are listed under
  `skipped`.
- **All or nothing** — nothing is changed and no audit row is written when any check fails:

| HTTP | code | When |
|---|---|---|
| 422 | `validation_error` | nothing to move; an unknown device / group id (`details`: one `{loc: ["body", "device_ids", i], msg}` per unknown id); unknown `target_group_id`; devices to the top level |
| 400 | `group_cycle` | a group would go into itself or one of its own descendants (`details`: `[{"group_id": 7}]`) |
| 409 | `conflict` | the target already has a subgroup with the same name (case-insensitive), or two moved groups share a name (`details`: `[{"field": "name", "group_id": 7}]`) |
| 400 | `dependency_cycle` | a moved device inherits a dependency that would close a dependency loop (as for the single edits) |

Response `200`:

```json
{ "target_group_id": 2,
  "moved":   { "device_ids": [3, 4], "group_ids": [7] },
  "skipped": { "device_ids": [], "group_ids": [] },
  "warnings": [] }
```

**[infra-S7] `warnings: MoveWarning[]`** (NL-V 5, network lead option b) — on every move path: this response,
`PATCH /api/devices/{id}`, `PATCH /api/groups/{id}` and `POST /api/discovery/scans/{id}/import`; always present,
`[]` when none. A move is **never refused** for it:
`type MoveWarning = { code: "vhost_credential_not_sent"; device_id: number; device: string }` — one per moved device
(or device below a moved group) that has a binding with an `http_get` `vhost` check and whose effective `http_api`
credential would authenticate after the move; that credential is not sent with the vhost request (send-time rule),
the UI says so. Never a secret.

**`POST /api/tree/move/preview`** (admin): a dry run with the same body. It runs the same checks and returns the
same errors, changes nothing and writes no audit row. The UI calls it when the confirmation opens and shows the
result before anything moves (the user may still confirm: it is a warning, not a block).

```json
{ "target_group_id": 2,
  "moved":   { "device_ids": [], "group_ids": [7] },
  "skipped": { "device_ids": [], "group_ids": [] },
  "devices_affected": 14,
  "effects": [
    { "setting": "snmp",
      "before": { "source": "group", "group_id": 5, "group_name": "Core" },
      "after":  { "source": "default", "group_id": null, "group_name": null },
      "devices": [ { "id": 31, "name": "sw-31", "snmp_sensors": 6 } ] },
    { "setting": "ssh",
      "before": { "source": "group", "group_id": 5, "group_name": "Core" },
      "after":  { "source": "none", "group_id": null, "group_name": null },
      "devices": [ { "id": 31, "name": "sw-31" } ] },
    { "setting": "dependency",
      "before": { "source": "group", "group_id": 5, "group_name": "Core", "device_id": 3, "device_name": "core-sw" },
      "after":  { "source": "none", "group_id": null, "group_name": null, "device_id": null, "device_name": null },
      "devices": [ { "id": 31, "name": "sw-31" } ] } ] }
```

- `devices_affected`: the moved devices plus every device inside a moved group (their group chain changes).
- `effects`: for each of those devices, the effective inherited value before and after the move, computed by the
  server with the same rules the poller uses (`Device.effective_snmp_source` / `effective_ssh_source` /
  `effective_dependency`). Only real changes are listed, grouped by `(setting, before, after)`, in the order
  `snmp`, `ssh`, `dependency`. `snmp.source` is `device` | `group` | `default` (the built-in default: v2c, community `public`);
  `ssh.source` is `device` | `group` | `none`; `dependency.source` is `device` | `group` | `none`. A device with its
  own setting never appears for that setting. `snmp_sensors` counts the device's sensors that use SNMP (they may go
  down when the credentials change).

**What a move changes.** Nothing is copied onto the moved items, and settings set on an item itself stay as they
are. Everything a device inherits from its groups is always resolved from its current ancestors, so it follows the
new place at once: SNMP and SSH credentials left on "inherit", a dependency on "inherit" (checked for loops), group
maintenance windows, and the home map's group scope. Sensor intervals, alert rules and topology map positions do not
depend on the group and are unchanged. Permissions are role based (admin / viewer) and do not depend on the group,
so a move changes no one's access.

**Audit** (feature `audit`): one row per moved item, in the same transaction —
`group.move` (entity = the group, `changes: {"parent_id": [old, new], "parent": [old name, new name]}`, `null` =
top level) and `device.move` (entity = the device with `device_id`, `changes: {"group_id": [old, new], "group":
[old name, new name]}`). Items under a moved group are not listed separately (as for `group.update`).

**WebSocket**: `config.changed` `{entity: "group" | "device", id, action: "updated"}` for every moved item, as for
the single edits.

## [profiles] Connection profiles

Release 1.6.0. Table semantics, resolution order and the migration: [data-model.md § Connection profiles](data-model.md#profiles-connection-profiles-release-160).
Work split and open questions: [connection-profiles.md](connection-profiles.md). Always available (no feature
toggle). UI name "Connection profiles" / "פרופילי חיבור".

**Backward compatibility rule.** Every change below is additive. A request that does not use the new fields
behaves exactly as before 1.6.0 (details in [Groups and devices](#profiles-groups-and-devices)); responses only
gain keys.

### [profiles] Permissions
| Who | Sees | Can |
|---|---|---|
| admin (session or admin token) | profiles with their non-secret fields, `*_set` flags, usage | create, edit, delete, test, assign, restore saved manual settings, copy into manual |
| viewer (session or viewer token) | **only the profile id and name**, embedded in `Group` / `Device` (`snmp_profile_name`, `effective_snmp.profile_name`, …). Every `/api/connection-profiles*` endpoint → `403 forbidden` | nothing |

There is no operator role (roles are `admin` and `viewer`); every non-admin follows the viewer rule. Secrets are
write-only for **every** role, admins included ([Secret fields](#secret-fields)). A node in mode `profile` has
`snmp_credentials` / `ssh_credentials` = `null` (also when it keeps dormant manual data, see below), so a
viewer sees no field of the profile's data and nothing of the dormant data (a viewer still sees the non-secret
fields of **manual** credentials, as before).

### [profiles] Errors
| HTTP | code | When |
|---|---|---|
| 409 | `conflict` | a profile of the same kind already has this name, case-insensitive (`details`: `[{"field": "name"}]`) |
| 409 | `profile_in_use` | `DELETE` of a referenced profile (`details`: `[{"groups": 2, "devices": 14, "discovery_profiles": 1}]`) |
| 422 | `profile_kind_mismatch` | a profile of the wrong kind is given (`details`: `[{"loc": ["body", "ssh_profile_id"], "expected": "ssh", "actual": "snmp"}]`) |
| 422 | `validation_error` | unknown profile id (`loc` of the field, `msg` `"unknown profile"`); `snmp_profile_id` together with a non-null `snmp_credentials` (same for ssh); `kind` changed on PATCH; credential validation as for the manual credentials |
| 422 | `invalid_private_key` | SSH profile key cannot be read ([3]) |
| 502 | `snmp_error` / `ssh_error` | a profile test failed (as the device tests; `message` never contains a secret) |

### [profiles] Types
```ts
type CredentialKind = "snmp" | "ssh";                    // future kinds are added here
type CredentialMode = "inherit" | "profile" | "manual";

type ConnectionProfile = {
  id: number; kind: CredentialKind; name: string; description: string;
  credentials: SnmpCredentials | SshCredentials;         // shape of `kind`; secrets null + *_set (write-only),
                                                         // credentials_unreadable as for manual credentials
  usage: { groups: number; devices: number; discovery_profiles: number;   // direct references
           devices_effective: number };                  // devices whose effective credentials come from it
                                                         // (direct or inherited through a group)
  created_at: string; updated_at: string };

type CredentialOrigin = {                                // where the effective value of one kind comes from
  source: "self" | "group" | "default" | "none";         // self = this group/device decides itself;
                                                         // default = built-in SNMP default; none = no SSH credentials
  group_id: number | null; group_name: string | null;    // the ancestor that decides (source = "group")
  mode: "profile" | "manual" | null;                     // how the deciding node defines it (null for default/none)
  profile_id: number | null; profile_name: string | null };  // set when mode = "profile"

type ProfileUsage = {
  groups:  { id: number; name: string; path: string[] }[];         // path = ancestor names, root first
  devices: { id: number; name: string; host: string; group_id: number; group_name: string }[];
  discovery_profiles: { id: number; name: string }[];
  devices_effective: number;
  truncated: boolean };                                  // each list is cut at 1000 entries (counts in ConnectionProfile.usage)

type ProfileTestResult =
  | { ok: true; kind: "snmp"; host: string; ms: number; version: "v1" | "v2c" | "v3";
      sys_name: string | null; sys_descr: string | null; sys_object_id: string | null }   // sys_descr ≤ 300 chars
  | { ok: true; kind: "ssh"; host: string; ms: number;
      steps: { step: "connect" | "host_key" | "auth" | "prompt" | "setup"; ok: boolean; detail: string; ms: number }[];
      driver: string | null };
```

`Group` and `Device` gain (always present):

```ts
  snmp_mode: CredentialMode; snmp_profile_id: number | null; snmp_profile_name: string | null;
  ssh_mode: CredentialMode;  ssh_profile_id: number | null;  ssh_profile_name: string | null;
  snmp_has_saved_manual: boolean; ssh_has_saved_manual: boolean;   // Q2: dormant manual data
  effective_snmp: CredentialOrigin; effective_ssh: CredentialOrigin;
```

- `*_profile_id` / `*_profile_name`: this node's **own** reference (null unless mode = `profile`).
- `snmp_credentials` / `ssh_credentials`: this node's **manual** data, exactly as before; `null` in modes `inherit`
  **and** `profile` (old clients therefore show a profile node as "inherit" — see the compatibility notes).
- `snmp_has_saved_manual` / `ssh_has_saved_manual` (owner decision Q2): `true` only in mode `profile` when the node
  keeps its earlier manual data dormant behind the reference (nothing of it is returned). The UI offers "switch back
  to the saved manual settings" (request `{"K_profile_id": null}`, below). `false` in the other modes.
- `effective_snmp` / `effective_ssh` drive the UI line "Inherited from group *X* · profile *Y*" / "Profile *Y*" /
  "Manual" / "Built-in default (v2c, public)" / "No SSH credentials". For a group, `source: "self"` means the group
  itself decides; the walk starts at the group.
- `Device.effective_snmp_source` / `effective_snmp_group_id` / `effective_ssh_source` / `effective_ssh_group_id`
  keep their meaning (`device` = the device decides itself, manual **or** profile).

### [profiles] Endpoints (admin; a viewer gets `403 forbidden`)
| Method & path | Request | Response |
|---|---|---|
| `GET /api/connection-profiles` | Query `kind` (optional), `q` (case-insensitive literal substring of the name), `page`, `page_size` | Page of `ConnectionProfile`, sorted by `kind, lower(name)` |
| `POST /api/connection-profiles` | `{"kind": "snmp", "name": "Core v3", "description": "", "credentials": {…}}` (`kind`, `name`, `credentials` required) | `201 ConnectionProfile`. `409 conflict`; `422`. Audit `connection_profile.create` |
| `GET /api/connection-profiles/{id}` | — | `ConnectionProfile` |
| `PATCH /api/connection-profiles/{id}` | subset of `name`, `description`, `credentials` (`kind` may be sent only with the current value, else `422`) | `ConnectionProfile`. `credentials` is merged over the stored object with the secret rules of its kind (omitted/null keep, `""` clears, string replaces). Takes effect for every user of the profile at its next use (no restart, no cache to clear — see the edge cases). Audit `connection_profile.update` |
| `DELETE /api/connection-profiles/{id}` | — | `204`; `409 profile_in_use`. Audit `connection_profile.delete` |
| `GET /api/connection-profiles/{id}/usage` | — | `ProfileUsage` ("used by") |
| `POST /api/connection-profiles/{id}/test` | `{"device_id": 3}` **or** `{"host": "10.0.0.5"}`; optional `"credentials": <partial>` (merged over the stored profile, nothing saved — tests unsaved edits); SSH only: optional `"driver": "<id>" \| null` | `200 ProfileTestResult`; `502 snmp_error` / `ssh_error`. Audit `connection_profile.test` |
| `POST /api/connection-profiles/test` | `{"kind": "snmp", "credentials": {…}, "device_id" \| "host": …, "driver"?: …}` — a profile not saved yet | same |
| `POST /api/groups/{id}/credentials/{kind}/copy-from-profile` | `{"profile_id": 5}` or `{}` (= the group's own current profile) | `200 Group` in mode `manual` with a copy of the profile's data (secrets included, re-encrypted for the group); the reference is removed and dormant manual data overwritten. `422` when `{}` and the group is not in mode `profile`; `profile_kind_mismatch`. Audit `group.update` with `reason: "copy_from_profile"` |
| `POST /api/devices/{id}/credentials/{kind}/copy-from-profile` | same | `200 Device`; same rules. Audit `device.update` with `reason: "copy_from_profile"` |

`{kind}` in a path is a registered kind (`snmp`, `ssh`), else `404 not_found`.

**Connection test — read-only probing only.** The system never changes a device's configuration.

- Target: `device_id` (its `host`; `404` unknown) or `host` (one IPv4 / IPv6 address or hostname, the single-host
  rules of [Scan targets](data-model.md#scan-targets); a range or CIDR → `422`). Both or neither → `422`.
- SNMP: one GET of `sysDescr.0`, `sysObjectID.0`, `sysName.0` with the profile's credentials (its port, timeout,
  retries; at most 30 s in total). `502 snmp_error` with the reason (timeout, authentication / decryption error,
  `noSuchName`).
- SSH: steps `connect`, `host_key`, `auth`, then — only when a driver is known (the device's matched driver, or
  `driver`) — `prompt` and `setup` (the driver's session-only paging / privilege commands, e.g. `enable` with the
  profile's enable password). **No backup or other command is sent.** Host key: against a device with a pinned key
  the pin is enforced (a mismatch fails the step `host_key`); otherwise the fingerprint is only reported. A profile
  test **never pins** a key. Allowed whatever the state of the `config_backup` feature. `502 ssh_error` as [3].
- Nothing is stored (no sensor result, no host key, no config version).

### [profiles] Groups and devices
`POST` / `PATCH` of `/api/groups` and `/api/devices` accept, per kind K ∈ {`snmp`, `ssh`}, the existing
`K_credentials` and the new `K_profile_id` (int | null). The resulting mode:

| Request contains | Result |
|---|---|
| neither field | PATCH: unchanged. POST: `inherit` |
| `K_profile_id: <id>` (no `K_credentials`) | `profile` → that profile (must exist: `422 validation_error`; must be of kind K: `422 profile_kind_mismatch`). The node's manual data, if any, is **kept dormant** (`K_has_saved_manual: true`); nothing of it is used while the reference exists |
| `K_profile_id: <id>` and `K_credentials: null` | `profile` as above, and the node's manual / dormant data is **discarded** |
| `K_profile_id: <id>` and a non-null `K_credentials` | `422 validation_error` (contradiction) |
| `K_credentials: {…}` (no `K_profile_id`, or `K_profile_id: null`) | `manual`. From `manual`: merged over the stored manual data, **exactly as before**. From `profile` or `inherit`: a new object (a new v1/v2c SNMP object without `community` gets `"public"`, a v3 one none; secrets not sent are not taken from dormant data). The reference and any dormant data are replaced |
| `K_credentials: null` (no `K_profile_id`, or `K_profile_id: null`) | `inherit`, **exactly as before**: the reference is removed **and** dormant manual data is discarded (the UI confirms when `K_has_saved_manual`) |
| `K_profile_id: null` only | from `profile` with dormant data → `manual` with that data restored ("switch back to the saved manual settings"); from `profile` without dormant data → `inherit`; from `manual` or `inherit` → unchanged (never deletes manual data) |

To keep a profile's secrets while switching to manual, use `copy-from-profile` (the client never has the secrets);
it overwrites dormant data. Every mode switch is audited (change keys below; a discarded or restored secret appears
only as `"***"` in `K_credentials` changes).

**Compatibility notes for existing clients.** A request without the new fields behaves as before on every node;
on a node in mode `profile` it can only do what it could do before: set manual data or inherit (both drop the
reference). A client that always sends `snmp_credentials` (the 1.5 web UI did) turns a profile node into
`inherit` / `manual` when it saves; the 1.6 web UI sends `K_credentials` only when the user changed that kind.
Old clients read a profile node as `snmp_credentials: null` (inherit); new clients read `snmp_mode`.

**Audit** (feature `audit`, same transaction): `group.create|update`, `device.create|update` gain the change keys
`snmp_mode`, `snmp_profile`, `ssh_mode`, `ssh_profile` (`[old, new]`; profiles by **name**, `null` = none). The
discarded or copied manual secrets appear only as `"***"` as before.

### [profiles] Discovery
- `ScanOptions` gains `snmp_profile_ids: number[]` (request and response; default `[]`; 0–8 distinct ids of
  profiles of kind `snmp`; an unknown id → `422 validation_error` at `["body", "options", "snmp_profile_ids", i]`,
  an SSH profile → `422 profile_kind_mismatch`). Profile PATCH of `options` replaces the list when the key is given.
  A saved discovery profile that lists a connection profile makes it "in use".
- Credential order and import rules: [data-model.md § Discovery](data-model.md#profiles-discovery).
- `DiscoveryResult.snmp_credential` gains the value `"profile"` (a profile from `snmp_profile_ids` answered; credential
  0 stays `"group"` even when the group's credentials come from a profile), and `DiscoveryResult` gains
  `snmp_profile_id: number | null` and `snmp_profile_name: string | null` (the profile of the credential that answered,
  also for `"group"`; the name is the current one, `null` when the profile was deleted since).
- Each `ImportItem` gains `save_snmp: boolean | null` (owner decision; optional; omitted / null / `false` = **not
  saved**: nothing is stored on the device, it inherits SNMP from the import group, so an import never overrides
  the group's inheritance unless asked). **Contract change:** earlier releases always stored the credentials that
  answered (2a rules); a client that wants that must now send `true`. `true`: the import rules of
  [data-model.md § Discovery](data-model.md#profiles-discovery) (a profile that answered is linked; typed / group
  credentials as in 2a: inherit or a manual copy). Not saved: **the device may then not answer SNMP** (and the
  template's SNMP sensors are not created at import) when the group's effective credentials differ from the ones
  that answered — `GET …/inheritance` below tells, and the UI shows it per host and before the import.
- Import response `created[]` items gain `snmp_mode: "inherit" | "profile" | "manual" | null` (null when SNMP did not
  answer) and `snmp_profile_id: number | null`.

**SSH login check (owner decision Q3: opt-in, 1.6.0).** Rules, order, host-key behaviour and the operational risk:
[data-model.md § Discovery](data-model.md#profiles-discovery). In short: only found hosts whose candidate port is
open in this scan, one login attempt per candidate, stop at the first success, **log in and disconnect only — no
command is ever sent**, nothing is pinned or stored about the host key. Failed logins can lock accounts or raise
security alerts on devices: the UI shows a warning next to the SSH section.

- `ScanOptions` (request and response) gains:
  ```ts
  ssh_profile_ids: number[];          // default []; 0–3 distinct ids of profiles of kind "ssh"
                                      // (unknown → 422 validation_error at ["body","options","ssh_profile_ids",i];
                                      //  an SNMP profile → 422 profile_kind_mismatch)
  ssh_credentials: SshCredentials | null;   // request: typed credentials for the scan (the [3] SshCredentials
                                      // input; username + password or private key required). Omitted = keep the
                                      // stored value (discovery profile PATCH) / none; null = remove; an object
                                      // replaces (secret rules of [3]: omitted / null keep, "" clears).
                                      // Response: always null (write-only)
  ssh_credentials_set: boolean;       // response only: typed SSH credentials are stored (ignored on input)
  ssh_username: string | null;        // response only: their username (not a secret; ignored on input)
  ```
  SSH is attempted only when `ssh_profile_ids` is not empty or `ssh_credentials` is set; a scan without them
  behaves exactly as before 1.6.0. A saved discovery profile listing an SSH connection profile makes it "in use"
  (`409 profile_in_use` counts it in `discovery_profiles`).
- `DiscoveryResult` gains `ssh_attempted: boolean`, `ssh_ok: boolean`, `ssh_credential: "profile" | "typed" | null`
  (what logged in), `ssh_profile_id: number | null`, `ssh_profile_name: string | null` (current name, null when
  deleted since). Never a secret.
- Each `ImportItem` gains `save_ssh: boolean | null` (optional; omitted / null / `false` = **not saved**, the
  device inherits SSH from the import group; owner decision as for `save_snmp`). Saved (`true`): the profile that logged in is assigned (mode `profile`), or `inherit` when the import group
  already inherits that very profile; typed credentials (or a profile deleted since the scan) are saved as the
  device's **manual** SSH credentials. Not saved / no login → `inherit` (as before). "Select all" is a UI matter: the
  request carries the value per item.
- Import response `created[]` items gain `ssh_mode: "inherit" | "profile" | "manual" | null` (null when no SSH login
  succeeded) and `ssh_profile_id: number | null`.
- Audit: `discovery_scan.ssh` when a scan with SSH starts (`changes`: `ssh_profile_ids` `[null, [ids]]`,
  `ssh_typed` `[null, true|false]`); for each imported device whose SSH settings were saved, `device.update` with
  `ssh_mode` / `ssh_profile` (or `ssh_credentials` `"***"`) and `reason: "discovery_import"`.

#### `GET /api/discovery/scans/{scan_id}/inheritance?group_id=G` [profiles] (admin)
Would a device imported into group `G` **without** saving its credentials (the import default) get the SNMP / SSH
credential that worked in the scan? Computed server-side; never returns a secret. `group_id` is required (an unknown
group → `422 validation_error` at `["query", "group_id"]`; unknown scan → 404). Works while the scan runs (results so
far).
```ts
{
  group_id: number;
  snmp_origin: CredentialOrigin;   // where G's effective SNMP comes from ("self" = set on G itself)
  ssh_origin: CredentialOrigin;    // same for SSH (source "none" when nothing in the chain has SSH)
  items: {                         // only results with a working SNMP credential or SSH login, ordered by ip
    result_id: number;
    snmp: "same" | "differs" | null;   // null: SNMP did not answer
    ssh: "same" | "differs" | null;    // null: no SSH login succeeded
  }[];
}
```
`same`: inheritance from `G` gives the device that very credential — the same connection profile (by id), or the
same resolved credential (SNMP: every field except `timeout_s` / `retries`, port included, as the 2a comparison;
SSH: the decrypted login — username, port, password / key / passphrase, enable password, legacy algorithms).
Nothing needs saving. `differs`: inheritance gives something else (or nothing, or an unreadable profile): without
`save_snmp` / `save_ssh` the device will probably not be reachable with that protocol.

### [profiles] Tree move preview
`effects[].before` / `after` of settings `snmp` and `ssh` gain `profile_id` and `profile_name` (null when the deciding
node is manual, or for `default` / `none`). A move that changes only the profile (both groups decide by different
profiles) is listed as a change.

### [profiles] Audit actions (feature `audit`)
`connection_profile.create`, `connection_profile.update` (`changes` per field; `name` `[old, new]` on a rename;
a changed secret `["***", "***"]`; never a value), `connection_profile.delete`, `connection_profile.test`
(`changes: {"target": [null, "device:3" | "host:10.0.0.5"], "ok": [null, true]}`; for an unsaved profile
`entity_id` is null); group and device changes as above (a node switched to a profile with dormant data shows
`K_mode: ["manual", "profile"]` and no `K_credentials` change; restoring shows `K_mode: ["profile", "manual"]`).
There is no start-up repair (dormant data behind a reference is a normal state since owner decision Q2). Entity type `connection_profile`, entity name = the profile name.

### [profiles] WebSocket
`config.changed` `{"entity": "connection_profile", "id": 5, "action": "created" | "updated" | "deleted"}` to every
socket (it carries no data). The client invalidates the profile queries **and** the group, device and tree
queries (names and origins shown on group / device pages change on a rename or delete). Assigning a profile
broadcasts `config.changed` for that group / device as for any edit.

## [idea-S9] Shared credential accounts

Admin only (viewer / viewer token: `403 forbidden`). One login (`username` + write-only `password`) that
connection profiles of the kinds `winrm`, `ldap`, `psrp` and `db` may sign in with instead of their own. Only
the login is shared: auth method, transport, port, TLS trust, realm / KDC, LDAP hosts and the DB instance stay
per profile, and each profile keeps its own Test (every protocol is tested separately). Writes need at least
one infra area ON (`409 feature_disabled`, `details` = the infra areas); reading and deleting never do.

`CredentialAccount`:

```json
{ "id": 4, "name": "svc-netmon", "description": "AD reader", "username": "svc-netmon@corp.example",
  "password": null, "password_set": true, "credentials_unreadable": false,
  "used_by": [ { "id": 11, "kind": "winrm", "name": "Windows servers" } ],
  "created_at": "…", "updated_at": "…" }
```

| Method | Path | Body / answer |
|---|---|---|
| GET | `/api/credential-accounts` | `{items: CredentialAccount[], total}` (by name) |
| POST | `/api/credential-accounts` | `{name, description?, username, password}` → `201 CredentialAccount`; name unique (case-insensitive) → `409 conflict` |
| GET | `/api/credential-accounts/{id}` | `CredentialAccount` / `404` |
| PATCH | `/api/credential-accounts/{id}` | subset of `{name, description, username, password}`; `password` omitted / null keeps it, `""` → `422` (cannot be cleared) |
| DELETE | `/api/credential-accounts/{id}` | `204`; while a profile uses it → `409 account_in_use`, `details` = `[{id, kind, name}]` |

**A change reaches every profile.** A PATCH that changes the username or password refreshes, in the same
transaction, the sealed copy of the login in every profile that uses the account: each such profile gets its
own `connection_profile.update` audit row (secrets masked), its authentication back-off is cleared and
`config.changed` is sent for it, exactly as after an edit of the profile. Its sessions reopen (the stored data
changed). The same login again changes nothing.

**Profiles.** `credentials.account_id` in `POST` / `PATCH /api/connection-profiles` (kinds `winrm`, `ldap`,
`psrp`, `db`): a number takes that account, `null` detaches it (the profile keeps the login it was given last,
as its own), absent keeps the stored choice. While an account is used, a typed `username` / `password` →
`422` at `credentials.account_id`; so are an unknown account, another kind, a login that is not a password
(`winrm` `certificate` / `service_identity`, `db` `service_identity`, `ldap` `source: login_settings`). The
profile answer carries `account_id` only when it uses one (other profiles: unchanged). A connection test of
unsaved values (`POST /api/connection-profiles/test`, `…/{id}/test` with `credentials`) may name
`account_id`: its login is used as if typed.

**Secrets.** The password is never returned, logged, put in an event, an export or an error; the audit masks
it and the username (`username_enc`) as for the infra kinds. Audit actions: `credential_account.create`,
`credential_account.update`, `credential_account.delete` (entity `credential_account`).

## [idea-S2] Find across the system

`GET /api/search/objects?q=<IP or name>&limit=` (viewer). One Find for the whole system: the devices, the
vCenter inventory (VMs and ESXi hosts), the Windows servers and the AWS inventory that match. Read only: the
stored inventory, never a monitored system. On while any infra area or `aws_inventory` is ON; while all of them
are OFF: `409 feature_disabled` (`details` = those features) and the Find page is exactly as before (MAC / IP
over the port tables, `GET /api/search/mac`).

- `q`: an IP address (IPv4 / IPv6) is matched exactly; anything else is a case-insensitive substring (at
  least 2 characters, at most 256; `%` and `_` are literal). `limit` (default 25) applies to each part, at most
  the setting `infra_view_max_rows` (`422` above it).
- Answer: `{query: {q, ip}, parts: {devices, vsphere?, cloud?}}`, each part `{items, truncated}`:
  - `devices` (always): `{id, name, host, group_name, windows_server, os}` (by `host` for an IP — [1.10.0 fix NET-251] or, for a device monitored by name, the address its ping check last resolved that name to (kept in the ping sensor's state while the host is unchanged; no extra DNS lookups), by name / host
    otherwise). `windows_server` / `os` from `infra_winrm_hosts` while `infra_servers` is ON (false / null
    otherwise).
  - `vsphere` (with `infra_virtualization`): VMs and ESXi hosts not removed: `{id, type: vm|host, name, ip,
    power_state, device_id, source_device_id, source_name}`; an IP matches a VM's `ip` / `ips` or a host's
    `mgmt_ip`.
  - `cloud` (with `aws_inventory`): for an IP the flow views' own lookup (`CloudRef`, the owner behind the ENI,
    plus `resource_pk`, the inventory row to open); for a name the inventory rows not deleted (ENIs excluded:
    they are found by address): `{id, account_id, region, vpc_id, name, type, resource_id, state}`.

UI: Find shows "Across the system" under the search line; a name that is not a MAC searches the system only
(`/find?name=`), an IP searches both. Links: a device page; a promoted VM / host's device page, else the VM list
filtered by name (`/infra/vms?q=`) or the vCenter's page; the cloud map's resource panel
(`/cloud?tab=resources&resource=<id>`).

## [idea-S4] Connection health

`GET /api/connection-health` (viewer). No toggle of its own: on while any infra area or `aws_inventory` is ON
(as Find across the system); all OFF → `409 feature_disabled` (`details` = those features), and the page
`/connection-health` and its menu entry do not exist (the menu, routes and API are exactly as before). Read only: what is already stored about every connection to the outside; nothing is tested or asked
of a monitored system here (each card keeps its own Test).

```json
{ "generated_at": "…",
  "summary": {"ok": 2, "failing": 3, "paused": 1, "disabled": 1, "unknown": 0},
  "aws_connections": [ {"id", "name", "auth_mode", "region", "health",
      "last_test": {"ok", "at", "error_code"} | null,
      "certificate": {"subject", "not_after", "days_left", "expiring"} | null,
      "password_expires_at": null} ],
  "aws_accounts": [ {"id", "account_id", "name", "health", "last_refresh", "error_code",
      "last_test": {"ok", "at"} | null} ],
  "infra": [ {"device_id", "device_name", "host", "source", "health", "state", "last_success_at",
      "last_attempt_at", "error_step", "error_class", "error", "auth_failures", "backoff_until",
      "credential": {"kind": "profile" | "manual", "name"} | null, "password_expires_at": null} ],
  "paused_credentials": [ {"credential": {"kind", "name", "profile_kind"}, "paused_until", "since",
      "failed_targets"} ] }
```

**[1.11 stage G]** The answer also carries `snmp` (always) and `ssh` (while `config_backup` is ON), and `summary`
counts their rows — see § [1.11 stage G] "Connection health for SNMP and SSH".

- `health`: `ok` | `failing` | `paused` | `disabled` | `unknown` (never tested / never run). AWS connection:
  from its last Test (an expired Roles Anywhere certificate is `failing`); inventory account: disabled, the
  last refresh's error code, or a refresh; infrastructure: the collector's state (`ok` → ok, `failed` →
  failing, `backoff` → paused, `disabled` / `blocked` → disabled).
- `aws_accounts` only while `aws_inventory` is ON; `infra` and `paused_credentials` only while an infra area
  is ON. `certificate.expiring` below `aws_cert_expiring_days` (default 30; **[1.10.0]** a setting, was a constant) or
  the connection's own `cert_expiring` warning.
- A password's expiry is not known to NetworkMonitor (`password_expires_at` is always null; the page shows
  "Unknown", never a blank). No secret in any
  field: AWS keeps error codes only; `error` is the collector's stored message (≤ 300 characters, as on the
  device's collection status).

## [idea-S5] Keep a device template in sync

Admin only. No toggle: nothing changes until an admin turns "keep in sync" on for a (device, template), from a
preview; with it OFF (the default; no row) the device is exactly as before. Covers the template's `snmp_table`
entries (disks, power supplies, fans, temperatures, ...): a row that appears later gets its sensor, a row that is
gone stops being a sensor stuck in `down`.

| Method | Path | Body / answer |
|---|---|---|
| GET | `/api/devices/{id}/template-sync` | `{items: [{template_id, name, syncable, enabled, last_sync_at, last_result, ignored, new: [{sensor_id, name}], missing: [{sensor_id, name}]}]}`: the templates the device's sensors came from (`origin = template:<id>`) and those kept in sync |
| POST | `/api/devices/{id}/template-sync/{template_id}/preview` | what a sync would do now: `{present, new: [{name, key}], capped: [{name, key}], missing: [{sensor_id, name}], back: [...], failed_entries, partial_entries, truncated_tables, repointed: [{sensor_id, name, from_oid, to_oid}], stuck: [{sensor_id, name, oid}]}` ([1.10.0] `repointed` added; [1.10 fix] `stuck` added); read-only (SNMP gets / walks only, nothing written). Unknown template `404`; no `snmp_table` entry `422 nothing_to_sync` |
| PUT | `/api/devices/{id}/template-sync/{template_id}` | `{enabled: bool, ignored?: [key, ...]}` → `{template_id, enabled, result}`: ON runs the first sync at once (the preview's changes, no event); OFF stops syncing (nothing deleted or resumed). `ignored`: rows (preview keys) never added |
| POST | `/api/devices/{id}/template-sync/{template_id}/run` | sync now (`409 sync_off` while OFF) → `{added, missing, back, capped, failed_entries, repointed: [{sensor_id, name, from_oid, to_oid}], stuck: [{sensor_id, name, oid}]}` ([1.10.0] `repointed` added; `last_result` gains the count `repointed`; [1.10 fix] `stuck` added, `last_result.stuck` its count); [1.10.0] plus `error: "no_answer"` when no table was read (a failed sync, nothing changed) |
| POST | `/api/devices/{id}/template-sync/{template_id}/acknowledge` | clears the "new" marks → `{acknowledged: n}` |

Rules of a sync (also periodic: every `template_sync_interval_min`, default 60):
- **New** row (never seen by this sync, no sensor, not ignored) → a sensor exactly as the template creates it,
  marked "new" (`sensors.state.template_sync_new`) until acknowledged; at most `template_sync_max_new` per sync
  (default 32, 0 = no limit), the rest listed as `capped` for a later sync.
- **Gone** row → its template sensor is paused with the message "No longer present on the device"
  (`state.template_sync_missing`), never deleted; resumed by the sync when the row is back (only a sensor the
  sync paused). A sensor the user deleted is never re-added.
- A sensor is gone only when its table was walked in full and the walk no longer answers its row at all. A row
  the walk answers but the template does not select now (value 0 with `skip_zero`, dropped by `filters`, past
  `max`) is "present, not selected": never added by the sync, never paused. A table that fails, times out, is
  skipped by a `when` or answers no rows (`failed_entries`), or is cut at `snmp_template_table_max_rows`, marks
  nothing missing. `failed_entries` / `partial_entries` name the table by its walked column (`walk_oid`), so an
  edit of the template's entry list never points them at another table.
- [1.10.0] **A row is identified by its label, not by its SNMP index.** A row's key (`key` in the preview,
  the entries of `ignored` and of the stored known rows) is `["row", walk_oid, percent column | null, label]`
  when its plain label (with the second label column: `"HomeWiFi (na)"` — an SSID appears once per radio band)
  is unique among the rows the walk answered; otherwise (no label, or a label several rows share) it is the
  index key `["snmp_custom", oid, percent_of_oid | null]` as before. When the device renumbers its rows (a row
  inserted or removed in the middle of the table), a template sensor whose stored label (`config.label`) is now
  the unique label of another index is **re-pointed** to it: its `oid` (and `percent_of_oid`) in our database
  only, the device is only read; it keeps its id, name, history and channels (the counter baseline is reset, as a
  PATCH of the oid). A row is new, and a sensor gone, only when the label really appears / disappears (gone by
  label: the label was a known row's, or **[1.10 fix]** the sensor's own stored label, unique among the template's
  sensors of the table, is no row's label in either language (nor one made unique from it, `"Home #2"`) in a walk
  whose value and label columns were read in full; no row has it now, and its old index is gone or holds another
  labelled row, not a longer / shorter form of the label). So a sync turned on after a row was deleted pauses that
  row's sensors and moves the others, as one that was on before. A shared or missing label keeps the index
  behaviour; a re-point onto an index another sensor keeps is
  not done; a label column that answers empty pauses nothing. Re-points are listed in `repointed`, counted in
  the sync's one event ("N followed their renumbered row (names)") and audited. Upgrade: index keys stored by
  an earlier version are mapped once, at the first sync, to the label key of the row at that index (nothing
  added, paused or re-pointed by the mapping itself). Without sync the sensors keep polling their index as
  before (the poller does not resolve labels). **[1.10 fix]** A re-apply of the template uses the same rule
  (data-model § "Idempotency"): a template sensor whose label is now another index's is re-pointed by the apply,
  a duplicate an earlier apply created for a shifted row is removed when nobody changed it, and [1.10 fix] a
  sensor whose row is gone is paused (as above) and resumed when the row is back.
- [1.10 fix] **Stuck sensors.** A sensor whose label is now the unique label of another index that it could not follow
  (another sensor keeps that index, e.g. such a duplicate, or two would move onto it) is listed in `stuck: [{sensor_id,
  name, oid}]` of the preview and of `run` and counted in `last_result.stuck`; the device page says so ("N sensors
  could not follow their row ... Apply the template again: it removes the other sensor if it is a duplicate nobody
  changed. If this stays, delete the other sensor."), never only "0 added, 0 gone". The sync itself never deletes a
  sensor. [1.10 fix] A sensor paused by the sync whose row is back but cannot be followed (stuck) is not resumed on
  its old index (another row's numbers).
- [1.10.0] **A sync with no table read** (the device does not answer SNMP: every table of the template failed or
  timed out) is a **failed sync**: nothing is added, paused or resumed and the known rows are kept;
  `last_result = {at, error: "no_answer", failed_entries}` (no `added` / `missing` counts), the same for "Sync now"
  (`run` answers `{error: "no_answer", added: [], …}`) and the scheduled sync; it runs again at the next interval.
  The device page shows "Last sync … failed; it runs again later" with the cause, never "0 added, 0 gone".
- One `infra_sync` event per sync that changed at least `template_sync_event_min` sensors (default 1; [1.10.0] it names
  the template by its display name, in English as every event), never one
  per sensor (pause / resume write no status-change event of their own); every automatic change is audited
  (`device.template_sync`, actor `system`); turning sync on / off is audited (`device.template_sync_set`).
- Serialized with apply-template and the discovery import on the device (the same per-device lock), for the
  compare-and-write only: the SNMP read runs before the lock and the sensors are re-read under it, so an apply or
  import never waits for a walk.

## [if-noise] Interface sensor event noise

Improvements of existing behaviour (no feature toggle). Data model and algorithm:
[data-model.md § [if-noise]](data-model.md#if-noise-interface-sensor-event-noise); upgrade:
[production.md](production.md#interface-sensor-event-noise--behaviour-change-on-upgrade-170-migration-0020).

**What is (and is not) affected.** Every status change of a polled sensor is still written to `events` at once, in
the same transaction as the sensor, and handed to the alert engine, the dependency cascade, the rollup and the AI
correlation at once. `sensor.update` (current status) is broadcast at once. What the two protections change is
whether the row is **shown** in the event log (`GET /api/events`, a sensor's / device's events, the dashboard's
recent events, the device timeline, the NOC screen) and when its `event.created` is sent. **Alert timing does not
change**: a rule with `delay_s` 0 sends the DOWN as soon as the check fails, also for a change that is later hidden;
a rule's own delay (and the port-flapping hold-down of 2b-3) is what keeps short blips from notifying, as before.

### Settings keys (`GET/PUT /api/settings`, admin; ON by default — an upgrade changes behaviour)
| Key | Type | Default | Meaning |
|---|---|---|---|
| `sensor_event_debounce_enabled` | bool | **true** | a status change is shown only after the next check(s) confirmed it; a change back before that hides both rows |
| `sensor_event_debounce_polls` | int 1–10 | 1 | confirming checks needed; the hold = (polls + ½) × the sensor's interval (a change back within it is a blip; a change no check confirms is shown after the hold + check timeout + 5 s). With 1, one failed check that recovers on the next check leaves no row, and a real change is shown after the next check |
| `sensor_event_debounce_min_s` | int 0–3600 | 0 | the hold is at least this many seconds (0 = only the polls count) |
| `sensor_event_flap_enabled` | bool | **true** | a sensor with ≥ `flap_threshold` changes within `flap_window_min` is flapping: further changes are collapsed into one `sensor_flapping` event until it is quiet for `flap_quiet_min` |
| `flap_threshold` / `flap_window_min` / `flap_quiet_min` | as [2b-3] | 5 / 10 / 15 | **one definition of flapping**, shared with port flapping; now also returned and writable outside the `flapping` feature |
| `important_port_criteria` | `("uplink"\|"lag"\|"trunk"\|"irf"\|"critical_sensor")[]` | `["uplink","lag","trunk","irf"]` (an **upgraded** install: + `"critical_sensor"`) | which port properties make a port important; any subset (also `[]`); returned in canonical order without duplicates; other values → 422 |
| `important_port_description_pattern` | string ≤ 200 | `""` | RE2 regular expression, case-insensitive, on the port description (`ifAlias`); a match makes the port important; `""` = off; backreferences / lookaround → 422 |

Turning `sensor_event_debounce_enabled` OFF shows every row still in its hold at once (`event.created` each);
turning `sensor_event_flap_enabled` OFF closes every open flapping episode (as when it settles). Both OFF: rows are
written and shown exactly as before. Changes are audited as `settings.update`. These are the **global** values: a
sensor, device or group override (next section) wins over them, so a sensor whose override says `on` keeps its held
rows when the global switch is turned OFF.

### Overrides per sensor / device / group (migration `0021`)
Each protection is `inherit` / `on` / `off` per **sensor**, **device** and **group**, and the two debounce values can
be overridden at each level too. The **first level that decides wins**: sensor → its device → the device's group →
the parent groups (nearest first) → the global settings key above. `off` for a sensor means its changes are never
pending / debounced / collapsed even while the global switch is ON; `on` means it is protected even while the global
switch is OFF. Event sensors (trap / syslog / port_flap / config_backup / new_mac) are never affected.

```ts
type EventNoiseOverride = {           // stored on the item itself
  debounce: "inherit" | "on" | "off"; // sensor_event_debounce_enabled
  flap: "inherit" | "on" | "off";     // sensor_event_flap_enabled
  debounce_polls: number | null;      // 1–10, null = inherit (sensor_event_debounce_polls)
  debounce_min_s: number | null };    // 0–3600, null = inherit (sensor_event_debounce_min_s)
type Resolved<T> = { value: T; source: "sensor" | "device" | "group" | "global";
  source_id: number | null;           // the deciding sensor / device / group (null for global)
  source_name: string | null };
type EffectiveEventNoise = { debounce: Resolved<boolean>; flap: Resolved<boolean>;
  debounce_polls: Resolved<number>; debounce_min_s: Resolved<number> };
```
- `Sensor`, `Device`, `Group` gain `event_noise: EventNoiseOverride` (default all `inherit` / null) and
  `effective_event_noise: EffectiveEventNoise | null`. `effective_event_noise` is set by the sensor endpoints
  (`GET /api/sensors`, `GET/POST/PATCH /api/sensors/{id}`, acknowledge), the device endpoints (`GET /api/devices`,
  `GET/POST/PATCH /api/devices/{id}`) and the group endpoints (`GET /api/groups`, `GET/POST/PATCH /api/groups/{id}`);
  it is `null` where a sensor is embedded elsewhere (dashboard, ports, ingest, chat acknowledge).
- **Write**: `event_noise` in `POST`/`PATCH /api/sensors`, `/api/devices`, `/api/groups` — an object with any of the
  four keys; an omitted key keeps the stored value; `debounce` / `flap` null or another value → 422; the values
  outside their range → 422; unknown keys → 422. Event sensors ignore it (as their other polled-only fields). Audited
  in `sensor.update` / `device.update` / `group.update` as `noise_debounce`, `noise_flap`, `noise_debounce_polls`,
  `noise_debounce_min_s`.
- `POST /api/sensors/bulk-event-noise` (admin) — `{"sensor_ids": [..1000], "event_noise": {…at least one key}}`;
  omitted keys keep each sensor's value; event sensors are skipped; unknown ids → 422 (nothing changed). Returns
  `{"updated": n}` (sensors that changed); one `sensor.update` audit row per changed sensor.
- `GET /api/events/noisy-sensors` items gain `event_noise` (the sensor's own) and `effective_event_noise`.
- **Takes effect at once**: every status change resolves the sensor's effective values. A change of an override, of a
  device's group, of a group's parent (also `POST /api/tree/move`) or of the global keys releases at once what a
  protection that is now OFF for a sensor was holding back — its `pending` rows are shown (`event.created` each), its
  open flapping episode is settled — exactly as turning the global switch OFF does. Turning a protection ON never
  hides rows that are already shown. Stored in the database: survives a restart.

### Events
`Event` gains (`GET /api/events`, `GET /api/sensors/{id}/events`, WebSocket):
```ts
type Event = { /* as before */
  kind: /* as before */ | "sensor_flapping";
  noise: "pending" | "debounced" | "flapping" | null;   // null = shown in the event log
  flap_count: number | null;     // sensor_flapping: changes in the episode
  flap_last: string | null;      // sensor_flapping: the last change
  flap_end: string | null };     // sensor_flapping: when it settled (null = still flapping)
```
- `status_change` rows: `noise` `pending` (in its hold, shown when the hold is over), `debounced` (reverted within
  the hold, never shown by default), `flapping` (collapsed into the sensor's `sensor_flapping` row).
- `sensor_flapping` rows (one per episode, `noise` null): `sensor_*` / `device_*` as the sensor, `old_status` null,
  `new_status` = the sensor's latest status, `time` = the change that started the episode, message
  `"<sensor> is flapping (<n> changes, threshold window <w> min), now <status>"`, when settled
  `"<sensor> stopped flapping after <n> changes, now <status>"` (the UI shows its own text from the fields).

Query parameter **`noise`** on `GET /api/events` and `GET /api/sensors/{id}/events`: `hide` (default — rows with
a non-null `noise` are left out, also from `total`), `include` (every row), `only` (only those rows); any other
value → 422.

`GET /api/events/noisy-sensors` (viewer) — `hours` 1–720 (24), `limit` 1–100 (20):
```json
{"hours": 24, "total_changes": 18140, "items": [{"sensor_id": 7, "sensor_name": "GE1/0/12", "sensor_type":
 "snmp_interface", "status": "up", "device_id": 3, "device_name": "sw-floor2", "changes": 412, "shown": 6,
 "hidden": 406, "last_change": "2026-11-24T10:02:00Z", "flapping": true,
 "event_noise": {"debounce": "inherit", "flap": "inherit", "debounce_polls": null, "debounce_min_s": null},
 "effective_event_noise": {"debounce": {"value": true, "source": "global", "source_id": null, "source_name": null},
  "flap": {…}, "debounce_polls": {…}, "debounce_min_s": {…}}}]}
```
The sensors with the most `status_change` rows in the period (shown and hidden), noisiest first; `hidden` counts
`debounced` + `flapping`; `flapping` = an open episode.

### Important ports and per-port importance
`Port` (`GET /api/devices/{id}/ports`, port detail) — `important_reasons` may also hold `"description"` (the
description pattern matches) and `"marked"` (the user marked it important); it lists only the reasons that
**count** under `important_port_criteria`, and `important` = any. New `importance_override: boolean | null`.

`PUT /api/devices/{id}/ports/{if_index}/importance` (admin) — `{"important": true | false | null}`: `true` the port
is always important, `false` never (also not for link-down / flapping alerts, whatever the criteria), `null` back
to the criteria. Stored in `port_importance_overrides`, never sent to the device. Returns the `Port`; `404` unknown
device or port (needs a port inventory row); `422` a missing or non-boolean value. Audit `switch_port.update`
(`changes: {"importance_override": [old, new]}`); WebSocket `ports.updated`. **[1.10 fix]** When the device
renumbers its interfaces, the next port inventory run moves the mark with its port by name, together with the
port's manual / discovered topology link ends, its flap condition and flapping history and its Link-down
conditions (data-model § "Port settings follow a renumbered port"). The port's linked sensor (`Port.sensor_id`)
is the sensor that follows it by name, also before that sensor's next poll.

Where importance is used: the link-down / flapping scope `important` (ingest `PortInfo`), the apply-template
default selection (`interfaces: "important"`) and `/apply-template/interfaces`, and the default impact of a new
interface sensor. `critical_sensor` (ports whose `snmp_interface` sensor has impact `critical`) applies to the
link-down / flapping scope only — it was the pre-upgrade meaning that made every port with a sensor important.

### Apply template: port filter data
`GET /api/devices/{id}/apply-template/interfaces` items gain (from the stored port inventory; `null` when the list
comes from a live SNMP enumeration because the device has no port inventory):
```ts
{ mode: "access" | "trunk" | null; pvid: number | null; untagged_vlans: number[] | null;
  tagged_vlans: number[] | null; has_neighbor: boolean | null }   // an LLDP/CDP neighbour on the port
```
New query parameter `refresh` (bool, default `true`): `false` never starts the bounded port inventory run of a
device without inventory (the dialog's preview count for "Important ports" / "All ports" uses it; "Choose ports"
keeps the 1.3 behaviour). `important` / `reasons` follow the criteria and overrides above. The dialog filters on these client-side (VLAN
include / exclude lists, description include / exclude regular expressions, port mode, has a neighbour) and sends
the resulting ifIndex list as `interfaces` (unchanged request contract). The default choice stays
`"important"`; "All ports" and a manual list remain available.

### WebSocket
| type | data | When / who |
|---|---|---|
| `event.created` | `Event` | a shown row: at once when no protection hides it, else when its hold is over (its `time` is the real change time), a `sensor_flapping` row when an episode starts, a hidden change shown when an episode settles in another status; all |
| `event.updated` | `Event` | a `sensor_flapping` row's count / latest status / end changed; all |
| `sensor.severity` | as [severity] | also sent for a change whose row is hidden (its `event.created` would have carried the severity); all |

## [prefs] Account UI preferences

The view options of the UI are stored **in the account**, so they follow the user between computers and browsers
(before account preferences each browser kept its own in localStorage). Data model:
[data-model.md § [prefs]](data-model.md#prefs-userspreferences); upgrade:
production.md, the "Upgrade and rollback" section of the release that brings `[prefs]`.

**`User.preferences`** — only on the **caller's own** user object: `POST /api/setup`, `POST /api/auth/login`,
the SSO sign-ins (Kerberos / OIDC), `GET` / `PATCH /api/auth/me` and the WebSocket `hello`. An object of the keys
below that the account has set; a key that is absent means "not chosen": the UI uses its default. Only known keys
with valid values are returned. **Never about another user**: `GET /api/users`, `GET` / `POST` / `PATCH
/api/users/{id}` and every other place that serialises a user omit the field (not even the admin's own row in the
users API carries it).

```ts
type User = { /* … */ preferences?: Record<string, unknown> };  // [prefs] own user object only
```

**`PATCH /api/auth/me` `{"preferences": {...}}`** — any role (viewers too) and any source (local, LDAP, OIDC):
it is the caller's own account, as for `language`. Only the caller's own preferences can be changed;
`PATCH /api/users/{id}` ignores `preferences`.

- **Partial, merged key by key** in one statement: keys not in the object keep their value; a key set to `null`
  is removed (back to the UI default; removing an absent key is a no-op). Two tabs changing different keys at
  the same time do not overwrite each other; for the same key the last write wins. A value that is an object
  (`tree.expanded`, `ports.columns`, `table.<id>`) is replaced as a whole, not deep-merged.
- `"preferences": null`, `{}` or no `preferences` = no change. It can be combined with `email` / `language`.
- **Strict validation** against a whitelist with types (one place: `backend/netmon/services/preferences.py`):
  an unknown key or a wrong type → `422 validation_error`, `details[].loc` = `["body", "preferences"]`, and
  **nothing** in the request is applied. After the merge the account may hold at most 30 `table.*` keys and the
  stored object at most 32 KiB (JSON) → else `422 validation_error`, nothing changes.
- **Not audited**: a preference change writes no audit row (it is a view option, and a toggle per row would
  flood the audit log). `email` / `language` changes in the same request are still audited as `user.update`.
- Response: `200 {"user": User}` with the merged `preferences`.

**`PATCH /api/auth/me/preferences` `{"preferences": {...}}`** — **[1.9]** (owner decision 9) the same
preferences as a **JSON merge patch** ([RFC 7386](https://www.rfc-editor.org/rfc/rfc7386)), so a client sends only
what changed. Any role (viewers too), only the caller's own account. This is what the UI uses; `PATCH /api/auth/me`
above keeps working unchanged (a value there still replaces the stored one as a whole).

- Keys not in the object keep their value; a key set to `null` is removed. **An object value merges into the stored
  object field by field** (recursively; a field set to `null` is removed), so two windows changing different
  fields of one key — e.g. `{"notification_log.view": {"sort": {...}}}` and
  `{"notification_log.view": {"hidden": [...]}}`, or two entries of `tree.expanded` — both survive. A scalar or an
  array (e.g. `hidden`, `order`) replaces the stored one as a whole.
- **Validation after the merge**: every key in the patch must be known, and its *merged* value must be valid (so a
  partial object is fine when the stored object supplies the rest; `{"ports.columns": {"shown": [...]}}` on an account
  without `ports.columns` is `422`, since `known` is missing). Then the same family cap and 32 KiB limit as above.
  Any error → `422 validation_error`, `details[].loc` = `["body", "preferences"]`, nothing changes.
- The read–merge–write holds a row lock on the user, so concurrent patches (two tabs, two browsers) never lose
  each other's changes.
- `"preferences": null`, `{}` or no `preferences` = no change. Not audited. Response: `200 {"user": User}` with the
  merged `preferences`.

| Key | Type | UI default (absent) | What |
|---|---|---|---|
| `theme` | `"system"` \| `"light"` \| `"dark"` | `"system"` | colour scheme |
| `topology.neighbors` | boolean | `false` | topology map: show unmanaged neighbours |
| `topology.stale` | boolean | `true` | topology map: show stale links |
| `topology.traffic` | boolean | `false` | topology map: traffic overlay |
| `topology.group` | integer id ≥ 1 | all groups | topology map: group filter. A group that no longer exists shows all groups (no error) and the UI removes the key |
| `logs.live` | boolean | `false` | syslog / traps live tail (shared by both views) |
| `sensor.history_range` | `"1h"` \| `"24h"` \| `"7d"` \| `"30d"` | `"24h"` | sensor page chart range |
| `menu.pinned` | boolean | `false` | ☰ menu docked as a side panel |
| `menu.tab` | `"screens"` \| `"inventory"` | `"screens"` | ☰ menu tab |
| `tree.expanded` | object `{"g<group id>" \| "d<device id>": boolean}`, ≤ 500 entries | groups open, devices closed | inventory tree: opened / closed nodes |
| `ports.columns` | `{"shown": [col], "known": [col]}`, ≤ 40 ids each | the built-in columns | port list: shown columns; `known` = the columns that existed when saved (a newer default column is shown once) |
| `assistant.chat_model` | string, model id (`[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}`) | the main model | assistant chat model; one that is no longer allowed falls back to the main model |
| `notifications.tab` | `"channels"` \| `"rules"` \| `"grouping"` \| `"log"` | `"channels"` | notifications page: the last chosen tab |
| `notification_log.view` | `{"hidden"?: [col] (≤ 40), "sort"?: {"col": col, "dir": "asc" \| "desc"}}` | every column shown, newest first | **[notif-log]** notification send log: hidden columns and sort |
| `table.<table id>` | `{"order"?: [col], "widths"?: {col: integer 24–4000}}`, ≤ 40 ids each; table id `[a-z][a-z0-9-]{0,47}`; ≤ 30 such keys | the table's default | column order and widths of one data table (`sensors`, `events`, `ports`, `config-versions`, `syslog-filters`, …) |

`col` = a column id `[A-Za-z][A-Za-z0-9_.-]{0,47}`.

**UI behaviour.** A change shows at once; quick changes are sent as one `PATCH /api/auth/me/preferences` (one request
in flight at a time) that carries **only what changed** against the account value the window holds: the changed
keys and, of an object value, only the changed fields (a removed field as `null`; a change that ends where the
account already is sends nothing). The response becomes the window's account state; keys changed after the request
was sent keep their local value until their own request answers;
a failed request puts the previous value back, with at most one failure toast per page session. A window that regains focus re-reads
`GET /api/auth/me`, so two browsers converge. Preferences never block rendering: a failed request leaves the
defaults / the last known values. **One-time adoption per browser:** the first time a signed-in user opens a
screen that uses a key in a browser, that browser's earlier localStorage value is copied into the account
**only if the account has no value for that key**. The key is marked as adopted (localStorage
`netmon.prefs.adopted.<user id>`) only once that `PATCH` succeeded, or at once when there is nothing to copy (the
account already has a value, or the browser none); afterwards the browser value is never read again for that user.
If the `PATCH` fails, the browser value stays on screen and the next page load offers it again. **Theme:** the browser also keeps the last known
theme (`netmon.theme`) purely as a render hint, so the first paint and the login page (no account yet) have the
right colours; once signed in the account value wins (the language works the same way with `netmon.lang`).

**Kept per browser** (not preferences): the session cookie; `sessionStorage` `netmon.sso.skip` (no automatic
Kerberos sign-in right after a logout), `netmon.kiosk.token` and `netmon.ack.token` (credentials of the NOC screen
and of an acknowledge link); the theme / language render hints above and the adoption markers.

## [grouping] Per-device alert grouping

Release 1.8.0. When several sensors of one device fail close together, one notification per channel names the
device and lists the sensors, instead of one notification per sensor; and held notifications become visible (why
and until when). Semantics, state machine, timing and the composition with escalation / reminders / acknowledge /
maintenance / dependencies / flapping:
[data-model.md § [grouping]](data-model.md#grouping-per-device-alert-grouping-release-180). Final behaviour,
upgrade behaviour, acceptance tests and message templates: [alert-grouping.md](alert-grouping.md). Nothing in this
section reads from or writes to a monitored device.

### [grouping] On by default, off switches

Grouping is **ON by default, also after an upgrade** (plain settings key `alert_grouping_enabled`, not a 2b-3
feature toggle; `FeatureName` is unchanged). Off switches: the global key (Settings → Alerts → Alert grouping), the
group / device override `off`, a rule's `grouping_mode: "immediate"` (no wait for its first alert), and
`window_s: 0` (no wait at all). For a device whose resolved grouping is off every notification about its sensors is
byte-for-byte as in 1.7.0 (payloads, subjects, bodies, times, `notification_sent` events), except the "(after
flapping)" label that email / Telegram now carry (alert-grouping.md § Labels). All new fields are always present;
`GET /api/device-incidents*` keep returning the stored history whatever the switches say.

### [grouping] Settings keys (`GET/PUT /api/settings`, admin)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `alert_grouping_enabled` | bool | **`true`** | global on / off (devices and groups with an `on` / `off` override decide for themselves) |
| `alert_grouping_min_sensors` | int 2–50 | 3 | N: sensors of one device in a problem within the window that make one combined message |
| `alert_grouping_window_s` | int 0–300 | 30 | W: the collection window, starting when the first sensor's notification is due (after its rule delay); 0 = no wait |
| `alert_grouping_join_max_age_h` | int 0–720 | 24 | A: newly failing sensors join a notified incident silently only until this many hours after it started; 0 = no limit |
| `alert_grouping_mode` | `"wait"` \| `"immediate"` | `"wait"` | mode of rules without their own `grouping_mode` |
| `alert_hold_events_enabled` | bool | **`true`** | write `notification_held` events |

Out-of-range / other values → `422` (`loc: ["body", "<key>"]`). Audited as `settings.update`. A change never touches
an existing incident (N, W and A are snapshotted when an incident opens); switching grouping off releases collecting
incidents at once (their sensors get today's individual messages) and lets notified incidents run to their end.

### [grouping] Types

```ts
type Resolved<T> = { value: T; source: "sensor" | "device" | "group" | "global";   // identical to [if-noise]
  source_id: number | null; source_name: string | null };                         // (one type after the merge)

type AlertGroupingOverride = {        // stored on a Group / Device; every key null / "inherit" = inherit
  grouping: "inherit" | "on" | "off"; // off = never grouped; on = grouped even if an ancestor / global says off
  min_sensors: number | null;         // 2–50
  window_s: number | null;            // 0–300 (0 = no wait)
  join_max_age_h: number | null };    // 0–720 (0 = no limit)
type EffectiveAlertGrouping = {       // source: "device" | "group" | "global" (never "sensor")
  grouping: Resolved<boolean>;
  min_sensors: Resolved<number>;
  window_s: Resolved<number>;
  join_max_age_h: Resolved<number>;
  too_few_sensors: boolean;           // devices only (false on groups): fewer enabled, non-paused sensors than N
  effective: boolean };               // devices: grouping.value && !too_few_sensors; groups: grouping.value

type GroupingMode = "wait" | "immediate";
type DeviceIncidentState = "open" | "growing" | "notified" | "partially_recovered" | "recovered" | "released";
type DeviceIncidentKind = "probably_down" | "multiple_problems";
type DeviceIncidentCloseReason = "recovered" | "below_threshold" | "maintenance" | "no_members" | "grouping_off";

type DeviceIncidentRef = { id: number; state: DeviceIncidentState; kind: DeviceIncidentKind | null;
  member_count: number; failing_count: number };

type DeviceIncident = {
  id: number; device_id: number; device_name: string; group_id: number; group_name: string;
  state: DeviceIncidentState; active: boolean;            // active = open | growing | notified | partially_recovered
  accepting: boolean;                                     // new failures of the device join it
  joins_until: string | null;                             // opened_at + A while accepting and notified (null: no limit / not accepting)
  kind: DeviceIncidentKind | null;                        // wording of the last message (null before the first)
  close_reason: DeviceIncidentCloseReason | null;
  min_sensors: number; window_s: number; join_max_age_h: number;
  opened_at: string; decide_at: string | null;            // decide_at: window end while collecting
  notified_at: string | null; update_sent_at: string | null; partial_sent_at: string | null;
  closed_at: string | null;
  problem_since: string;
  member_count: number;                                   // members listed in messages (immediate, grouped, joined)
  failing_count: number; recovered_count: number;
  acknowledgement: { by: string | null; at: string; comment: string } | null;
  severity: Severity | null;                              // [severity] highest of the failing members; null while OFF
  notified_channel_ids: number[];
  members?: DeviceIncidentMember[];                       // detail endpoint only
  messages?: Event[] };                                   // detail only: events with this incident_id, newest first

type DeviceIncidentMember = {
  sensor_id: number; sensor_name: string; sensor_type: string;
  exists: boolean;                                        // false when the sensor was deleted
  role: "held" | "immediate" | "grouped" | "joined" | "released" | "left";
  status: Status | null;                                  // the sensor's current status (null when deleted)
  problem_status: "down" | "warning";                     // its status in the incident
  joined_at: string; problem_since: string; event_id: number | null;
  recovered_at: string | null;
  handed_over_to: number | null;                          // newer incident its later failure went to (age limit)
  incident_channel_ids: number[];                         // channels whose incident messages named it
  acknowledged: boolean; acked_via_incident: boolean;
  severity: Severity | null };

type HoldReason = "rule_delay" | "dependency" | "grouping_window" | "maintenance" | "flapping"
  | "backup_run";  // [backup-report] held for its configuration backup run's report (until = the run's deadline,
                   // until_exact false; next "send")
// [grouping] a `config_backup` sensor is never held by per-device grouping (no "grouping_window" hold, never
// "join_incident", never an incident member): sent at once, or in its backup run's report ([backup-report])
type PendingNotification = {
  reason: HoldReason;
  since: string;                                          // when this hold began
  until: string | null;                                   // end of this hold; null = unknown (flapping without tracker data,
                                                          //  maintenance occurrence without end)
  until_exact: boolean;                                   // false for flapping (earliest possible end, moves later)
  next: "send" | "grouping_window" | "join_incident";     // what is expected after the hold (estimate)
  expected_send_at: string | null;                        // estimate of the message time; null for join_incident / unknown
  rules: { id: number; name: string }[];                  // rules held for this reason and until
  incident_id: number | null;                             // grouping_window (and join_incident: the incident)
  maintenance_window: { id: number; name: string } | null }; // maintenance only
```

### [grouping] Type changes (additive)

| Type | New fields |
|---|---|
| `Group` | `alert_grouping: AlertGroupingOverride` (default all inherit); `effective_alert_grouping: EffectiveAlertGrouping \| null` (set by the group endpoints) |
| `Device` | the same two fields (set by the device endpoints); `active_device_incident: DeviceIncidentRef \| null` (the device's accepting incident, else its newest active one) |
| `Sensor` | `device_incident_id: number \| null` — the active incident the sensor is a listed member of (UI: "covered by incident #12"; "covered by the incident acknowledgement" when the incident is acknowledged and the sensor's own `acknowledgement` is null); **`pending_notification: PendingNotification \| null`** — every sensor response, sensor lists, the dashboard and tree sensor nodes; `GET /api/sensors/{id}` also **`pending_notifications: (PendingNotification & {rule_id: number; rule_name: string})[]`** (one per held rule row) |
| `AlertRule` | `grouping_mode: GroupingMode \| null` — null = the global `alert_grouping_mode` |
| `Event` | `incident_id: number \| null`; `hold_reason: HoldReason \| null`; `hold_until: string \| null`; `cause_event_id: number \| null`; `kind` gains `"alert_grouped"`, `"notification_held"` |
| `Settings` | the six keys above |
| Tree (`GET /api/tree`) | devices gain `incident: DeviceIncidentRef \| null`; sensors gain `pending_notification` |

`effective_alert_grouping` is set by `GET /api/groups`, `GET/POST/PATCH /api/groups/{id}`, `GET /api/devices`,
`GET/POST/PATCH /api/devices/{id}`; `null` where a device / group is embedded elsewhere.

`pending_notification` example (rule delay, grouping follows):

```json
{ "reason": "rule_delay", "since": "2026-11-25T10:00:00Z", "until": "2026-11-25T10:01:00Z", "until_exact": true,
  "next": "grouping_window", "expected_send_at": "2026-11-25T10:01:30Z",
  "rules": [ { "id": 2, "name": "All down" } ], "incident_id": null, "maintenance_window": null }
```

UI: next to a sensor in a problem with `pending_notification` set, the line "Notification held (rule delay) — will
be sent in 75 s" (countdown from `expected_send_at`; `next = "join_incident"` → "covered by device incident #12, no
separate message"; `until` null → "until the port stops flapping" / "until the maintenance window ends"). Texts:
alert-grouping.md § UI texts.

### [grouping] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/groups`, `PATCH /api/groups/{id}`, `POST /api/devices`, `PATCH /api/devices/{id}` | admin | + `alert_grouping`: object with any of `grouping`, `min_sensors`, `window_s`, `join_max_age_h`; an omitted key keeps the stored value, `null` = inherit | `Group` / `Device`. `grouping` null or another value, values outside their range, unknown keys → `422` (`loc: ["body","alert_grouping","<key>"]`). Audited in `group.update` / `device.update` as `alert_grouping`, `alert_grouping_min_sensors`, `alert_grouping_window_s`, `alert_grouping_join_max_age_h`. Setting `off` (or moving a device / group so that it resolves to `off`, also `POST /api/tree/move`) releases a collecting incident of the affected devices at once. |
| `POST /api/alert-rules`, `PATCH /api/alert-rules/{id}` | admin | + `grouping_mode: "wait" \| "immediate" \| null` (create default `null`) | `AlertRule`; other values → `422`. Audited in `alert_rule.create/update` |
| `GET /api/device-incidents` | viewer | Query: `state` = `active` \| `closed` \| `all` (default `all`), `device_id`, `group_id` (the group and its subgroups), `page`/`page_size` (Pagination); `limit`/`offset` are accepted as well (they win when given) | Page of `DeviceIncident` (no `members` / `messages`), sorted `opened_at DESC, id DESC`. Unknown `state` → `422` |
| `GET /api/device-incidents/{id}` | viewer | — | `DeviceIncident` with `members` (listed members first by `joined_at`, then `held`, `released`, `left`) and `messages`; `404 not_found` |
| `POST /api/device-incidents/{id}/acknowledge` | admin | `{"comment": "Power work in rack 3"}` (optional, ≤ 1000) | `200 DeviceIncident` (detail). `409 incident_closed` when `recovered` / `released`; `409 not_acknowledgeable` when no member is down / warning. Re-ack replaces the comment (members not yet acknowledged are acknowledged too). Writes an `acknowledge` event per newly acknowledged member (`incident_id` set), `sensor.ack` per sensor, audit `device_incident.acknowledge` |
| `DELETE /api/device-incidents/{id}/acknowledge` | admin | — | `200 DeviceIncident`; idempotent (not acknowledged → unchanged). Removes the sensor acknowledgements the incident set (`acked_via_incident`) that are still in place; audit `device_incident.unacknowledge` |

`GET /api/events` accepts `kind=alert_grouped|notification_held`, and new filters `incident_id` (int) and
`hold_reason` (one of `HoldReason`; other → `422`). Examples:

```json
{ "id": 5120, "time": "2026-11-25T10:00:30Z", "kind": "alert_grouped", "sensor_id": 9, "device_id": 3, "group_id": 1,
  "sensor_name": "Port1", "device_name": "core-sw", "old_status": null, "new_status": "down",
  "message": "Grouped into device incident #12: no separate notification (rule \"All down\")",
  "in_maintenance": false, "severity": null, "incident_id": 12, "hold_reason": null, "hold_until": null,
  "cause_event_id": 993 }
{ "id": 5101, "time": "2026-11-25T10:00:08Z", "kind": "notification_held", "sensor_id": 9, "device_id": 3,
  "group_id": 1, "sensor_name": "Port1", "device_name": "core-sw", "old_status": null, "new_status": "down",
  "message": "Notification held: collecting other failing sensors of this device for 30 s (device incident #12), due 12:00:30",
  "in_maintenance": false, "severity": null, "incident_id": 12, "hold_reason": "grouping_window",
  "hold_until": "2026-11-25T10:00:30Z", "cause_event_id": 993 }
```

Example incident list item:

```json
{ "id": 12, "device_id": 3, "device_name": "core-sw", "group_id": 1, "group_name": "Default",
  "state": "notified", "active": true, "accepting": true, "joins_until": "2026-11-26T10:00:00Z",
  "kind": "probably_down", "close_reason": null, "min_sensors": 3, "window_s": 30, "join_max_age_h": 24,
  "opened_at": "2026-11-25T10:00:00Z", "decide_at": null, "notified_at": "2026-11-25T10:00:30Z",
  "update_sent_at": null, "partial_sent_at": null, "closed_at": null,
  "problem_since": "2026-11-25T10:00:00Z", "member_count": 4, "failing_count": 4, "recovered_count": 0,
  "acknowledgement": null, "severity": null, "notified_channel_ids": [1, 4] }
```

### [grouping] Permissions

| Action | viewer | admin |
|---|---|---|
| See incidents (list, detail, members, messages), device banner, tree badge, sensor "covered by incident" | yes | yes |
| See pending notifications (sensor fields, countdown) and `notification_held` / `alert_grouped` events | yes | yes |
| Acknowledge / unacknowledge an incident (UI, `/ack` link page, Telegram button) | no (`403 forbidden`; the UI hides the buttons; Telegram answers "Only administrators can acknowledge"; the `/ack` page shows the incident read-only with `can_acknowledge: false`) | yes |
| Change the six settings keys, group / device overrides, rule `grouping_mode` | no (`403`; forms read-only) | yes |

API tokens follow the 2b-3 rules (allowed on the incident endpoints; refused on `/api/chat-ack/*`). The NOC kiosk
shows nothing new in 1.8.0.

### [grouping] Acknowledge from chat (feature `chat_ack`)

Incident messages (stages `incident_problem`, `incident_summary`, `incident_update`, `incident_escalation`,
`incident_reminder`) carry an **incident token**: the same `a1.` format and vectors ([3] § Ack token vectors), with
`sensor_id = 0` and `event_id = <incident id>` (sensor ids start at 1, so 0 is never a sensor; an older release reads
such a token as an unknown sensor → "stale"). Buttons / links per channel config exactly as [3].

| Endpoint | Change |
|---|---|
| `POST /api/chat-ack/resolve` | Response gains `"kind": "sensor"` for sensor tokens (otherwise unchanged). Incident token: `200 {"kind": "device_incident", "sensor": null, "device_incident": DeviceIncident (detail), "device_name": "core-sw", "problem_since": "…", "event_id": 12, "active": true, "acknowledgement": {…} \| null, "can_acknowledge": true}` (`active` = incident active and a member in a problem; `can_acknowledge` false for viewers); unknown incident → `400 ack_invalid` |
| `POST /api/chat-ack/acknowledge` | Incident token → incident acknowledge (above), `200 DeviceIncident`; `409 ack_stale` when closed or no member is in a problem; already acknowledged → `200` unchanged; audit `device_incident.acknowledge` with `changes.via = [null, "link"]` |
| Telegram button press | Incident token → incident acknowledge with comment "Acknowledged from Telegram", answers as [3] (`stale` / `already` / not admin …); the edited button reads `✓ jdoe 12:03`; audit `chatack.press` with entity `device_incident` |

### [grouping] Notification payload (webhook `device.incident`)

Individual (ungrouped) notifications keep their payload in every channel (`event` `sensor.status_changed` /
`sensor.escalation` / `sensor.reminder`). Incident messages are the new event type **`device.incident`** on the
same payload shape; every existing key is present with the meaning below, and one new key `incident` is added
before `severity` (which stays last and only while `alert_severity` is ON). Webhook receivers that filter on
`event` see the new type; receivers that ignore unknown types miss the grouped messages (alert-grouping.md § Upgrade
behaviour).

```json
{ "event": "device.incident", "stage": "incident_problem", "after_maintenance": false, "after_flapping": false,
  "problem_since": "2026-11-25T10:00:00Z", "event_id": null, "time": "2026-11-25T10:00:30Z",
  "old_status": null, "new_status": "down",
  "message": "Device probably down: 3 sensors in a problem",
  "sensor": null, "device": { "id": 3, "name": "core-sw", "host": "10.0.0.2" }, "group": { "id": 1, "name": "Default" },
  "rule": null, "url": "http://netmon.local:8080/devices/3?incident=12", "ack_url": null,
  "incident": {
    "id": 12, "kind": "probably_down", "previous_kind": null, "state": "notified",
    "opened_at": "2026-11-25T10:00:00Z", "notified_at": "2026-11-25T10:00:30Z",
    "sensor_count": 3, "failing_count": 3, "recovered_count": 0,
    "device_sensor_count": 5, "device_problem_count": 4,
    "sensors": [
      { "id": 7, "name": "Ping", "type": "ping", "status": "down", "problem_status": "down",
        "message": "Host unreachable", "problem_since": "2026-11-25T10:00:00Z", "event_id": 991,
        "recovered_at": null, "already_notified": false, "acknowledged": false },
      { "id": 9, "name": "Port1", "type": "snmp_interface", "status": "down", "problem_status": "down",
        "message": "ifOperStatus down", "problem_since": "2026-11-25T10:00:08Z", "event_id": 993,
        "recovered_at": null, "already_notified": false, "acknowledged": false },
      { "id": 12, "name": "HTTP", "type": "http", "status": "down", "problem_status": "down",
        "message": "Connection refused", "problem_since": "2026-11-25T10:00:15Z", "event_id": 995,
        "recovered_at": null, "already_notified": false, "acknowledged": false } ],
    "sensors_truncated": 0,
    "other_problems": [ { "id": 8, "name": "CPU", "type": "snmp_cpu", "status": "warning" } ],
    "rules": [ { "id": 2, "name": "All down" } ] } }
```

- `sensors`: the members routed to **this channel** (each channel gets its own list), at most 200 (`sensors_truncated`
  = how many more); with `alert_severity` ON each item gains `severity` (last key). `already_notified`: the channel
  received this sensor's individual alert before (summary). `other_problems`: the device's other sensors in a
  problem (down / warning / unreachable) that are not listed (no routed rule, suspended, or notified individually),
  at most 50. `device_sensor_count`: enabled, non-paused sensors of the device; `device_problem_count`: of those,
  down / warning.
- `previous_kind`: `"multiple_problems"` on `incident_update`, otherwise `null`.
- `incident_partial_recovery` and `incident_recovery` payloads carry one more key at the end of `incident`:
  `reachable_again` (boolean): the partial recovery was triggered because the device answers again (trigger A; the
  texts' "The device is reachable again." line). Additive; `false` on the final message.
- `new_status`: the worst `status` of the listed sensors still in a problem (`down` > `warning`); `up` for
  `incident_recovery`. `old_status`, `event_id`, `sensor`, `rule` are `null`. `time`: when the message was built.
  `problem_since`: the incident's. `message` (always English, like event messages): `Device probably down: 3
  sensors in a problem` / `Multiple problems: 3 sensors in a problem` / `Update: device probably down, it no longer
  answers at all: 5 sensors in a problem` / `Partially recovered: 1 of 4 sensors still failing` / `Device
  recovered: 4 sensors`.
- `url`: the device page with the incident (`/devices/{id}?incident={incident_id}`), null without
  `public_base_url`. `ack_url`: [3] rules with the incident token.
- `after_maintenance` / `after_flapping`: true when any listed member was re-armed after maintenance / flapping.

| stage | Sent to | Subject en / he (`kind` = probably_down / multiple_problems) |
|---|---|---|
| `incident_problem` | each channel routed from a member (rule channels), with its members | `[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)` / `[NetworkMonitor] ההתקן כנראה מושבת: core-sw (3 חיישנים)`; `[NetworkMonitor] MULTIPLE PROBLEMS: core-sw (3 sensors)` / `[NetworkMonitor] מספר תקלות: core-sw (3 חיישנים)` |
| `incident_summary` | channels that already received an immediate alert of this incident and have a new member | `[NetworkMonitor] SUMMARY DEVICE PROBABLY DOWN: …` / `[NetworkMonitor] סיכום ההתקן כנראה מושבת: …` |
| `incident_update` | incident channels with a failing member, at most once per incident | `[NetworkMonitor] UPDATE DEVICE PROBABLY DOWN: core-sw (5 sensors)` / `[NetworkMonitor] עדכון ההתקן כנראה מושבת: core-sw (5 חיישנים)` |
| `incident_escalation` | escalation channels of member rules | `[NetworkMonitor] ESCALATION DEVICE PROBABLY DOWN: …` / `[NetworkMonitor] הסלמה ההתקן כנראה מושבת: …` |
| `incident_reminder` | incident channels | `[NetworkMonitor] REMINDER MULTIPLE PROBLEMS: …` / `[NetworkMonitor] תזכורת מספר תקלות: …` |
| `incident_partial_recovery` | members' recovery channels, at most once per incident | `[NetworkMonitor] PARTIALLY RECOVERED: core-sw (1 of 4 sensors still failing)` / `[NetworkMonitor] התאוששות חלקית: core-sw (1 מתוך 4 חיישנים עדיין בתקלה)` |
| `incident_recovery` | members' recovery channels | `[NetworkMonitor] DEVICE RECOVERED: core-sw (4 sensors)` / `[NetworkMonitor] ההתקן חזר לתקינות: core-sw (4 חיישנים)` |

All stages have `event: "device.incident"`. One sensor: `(1 sensor)` / `(חיישן אחד)`. The suffixes "(after
maintenance)" / "(after flapping)" and the `[<Severity>]` prefix (`severity_in_subject`) apply as for individual
messages. Full email / Telegram / Teams bodies: [alert-grouping.md § Message templates](alert-grouping.md#message-templates).

### [grouping] Audit actions (feature `audit`)

`settings.update` (the six keys), `group.update` / `device.update` (`alert_grouping`, `alert_grouping_min_sensors`,
`alert_grouping_window_s`, `alert_grouping_join_max_age_h`), `alert_rule.create|update` (`grouping_mode`), **new**
`device_incident.acknowledge` / `device_incident.unacknowledge` (entity = the incident with `device_id`,
`changes: {"comment": [old, new], "sensor_ids": [null, [7, 9]]}`, `via` for chat).

### [grouping] Errors

| Status | Code | When |
|---|---|---|
| 409 | `incident_closed` | acknowledge / unacknowledge of a `recovered` / `released` incident |
| 409 | `not_acknowledgeable` | incident acknowledge with no member down / warning (existing code) |

### [grouping] WebSocket

| type | data | When / who |
|---|---|---|
| `device_incident.updated` | `DeviceIncident` (no `members` / `messages`) | opened, state change, member joined / left / recovered / handed over, update sent, acknowledged / unacknowledged, closed; all. Clients invalidate the incident queries and the device |
| `sensor.pending` | `{"id": 9, "device_id": 3, "pending_notification": PendingNotification \| null}` | a sensor's hold starts, changes reason or ends (sent, absorbed, acknowledged, recovered); all. Clients patch the sensor in their caches |
| `event.created` | `Event` with `incident_id` / `hold_reason` | `notification_held`, `alert_grouped` and incident `notification_sent` rows, as any event |
| `sensor.ack` | as [2b-1] | once per member acknowledged by an incident acknowledge |

No new message for settings changes (as for every settings key today: the settings page refetches after `PUT`).

## [existing] Existing problems on rule create / enable

Release 1.8.0. Decisions, behaviour, message and UI texts: [alert-existing-problems.md](alert-existing-problems.md).
Tables: [data-model.md § [existing]](data-model.md#existing-existing-problems-on-rule-create--enable-release-180).
When an alert rule is created or a disabled rule is enabled, sensors that are **already** in a status the rule alerts
on would never be notified (rules notify on changes). These endpoints show them and let an admin send one summary
per channel or notify them as new problems. Nothing here changes a rule; the choice is per action. Every endpoint
is **admin** only (`403 forbidden` for viewers; API tokens follow the 2b-3 rules).

### [existing] Types

```ts
type ExistingAction = "summary" | "notify";

interface ExistingProblemsChannelEstimate {
  channel_id: number; name: string; type: NotificationType;
  messages: number;              // sent now by this option to this channel
  incident_messages: number;     // (notify) device incident messages among them
  individual_messages: number;   // (notify) individual sensor messages among them
  silent_joins: number;          // (notify) sensors joining a notified device incident that covers the channel
  already_notified: number;      // (notify) sensors whose current problem this channel already received from
                                 // another rule: the engine sends a problem once per sensor and channel
}

interface ExistingProblemsDevice {
  device_id: number; device_name: string; host: string;
  group_id: number; group_name: string;
  sensor_count: number; down: number; warning: number;
  grouped: boolean;              // (notify) the device would get one incident message
}

interface ExistingProblemsPreview {
  rule_id: number | null;        // null for a draft (create form)
  sensor_count: number;          // existing problems (D1, D2), every count below is a subset
  device_count: number;
  by_status: { down: number; warning: number };
  acknowledged: number;          // (notify) never sent while acknowledged
  in_maintenance: number;        // (notify) sent when the maintenance window ends
  flapping: number;              // (notify) sent when the port stops flapping (feature `flapping`)
  already_handled: number;       // covered sensors with a live alert_state row of the rule (not included)
  devices: Page<ExistingProblemsDevice>;   // problem count desc, device name, id
  flood_threshold: number;       // 20 messages per channel
  summary: { messages: number; channels: ExistingProblemsChannelEstimate[]; listed_devices: number };
  notify: {
    messages: number;            // total sent now over every channel
    max_per_channel: number;
    needs_flood_confirmation: boolean;   // max_per_channel > flood_threshold
    channels: ExistingProblemsChannelEstimate[];
    incidents: number;           // devices that get an incident message
    individual_sensors: number;  // sensors notified individually
    escalation: { after_s: number; messages: number;
                  channels: ExistingProblemsChannelEstimate[] } | null;   // if nobody acknowledges
    repeat_every_s: number | null;
  };
  last_action: ExistingProblemsResult | null;   // the rule's latest recorded action (rule_id set)
}

interface ExistingProblemsResult {
  id: number; request_id: string; rule_id: number | null; rule_name: string;
  action: ExistingAction; state: "running" | "done";
  replayed: boolean;             // this request_id was already executed: nothing was sent again
  created_at: string; finished_at: string | null;
  actor: string;                 // username
  sensor_count: number; device_count: number;
  summary: { channels: { channel_id: number; name: string; type: NotificationType; ok: boolean }[] } | null;
  notify: { rows_created: number; messages: number; channels: ExistingProblemsChannelEstimate[];
            acknowledged: number; in_maintenance: number; flapping: number } | null;
}
```

`messages` of `summary.channels` is 1 for each **enabled** channel of the rule (disabled channels are not listed).
Estimates use the engine's own inputs (resolved grouping per device, N, W, the rule's mode, accepting incidents); they
differ from what is sent only when sensors change status in between.

### [existing] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/alert-rules/existing-problems/preview` | admin | A draft rule: `sensor_id`, `on_statuses`, `severities`, `channel_ids`, `escalation_after_s`, `escalation_channel_ids`, `repeat_every_s`, `grouping_mode` (the `AlertRuleCreate` fields; `name`, `delay_s`, `enabled`, `ai_note` accepted and ignored); query `page`, `page_size` (≤ 100, default 20) | `200 ExistingProblemsPreview` (`rule_id` null, `already_handled` 0, `last_action` null). Same validation as create (`422`). Called by the create form on changes (debounced) |
| `GET /api/alert-rules/{id}/existing-problems` | admin | query `page`, `page_size` | `200 ExistingProblemsPreview` for the stored rule **as if it were enabled** (the enable switch asks before enabling); `404` |
| `POST /api/alert-rules/{id}/existing-problems` | admin | `{"request_id": "<uuid>", "action": "summary" \| "notify", "confirm_flood": false, "expected_messages": 40}` | `200 ExistingProblemsResult` (b: after the sends; c: after the rows are written — the engine sends within its next pass, grouped messages after the window W). `expected_messages` (optional, the `messages` total the user confirmed for that option). With no existing problem left: `200` with `sensor_count: 0`, nothing sent or recorded (`id: 0`). |

Action rules (POST): the rule must be enabled (`409 rule_disabled`); `request_id` must be a UUID (`422`); a
`request_id` already executed returns the stored result with `replayed: true` and sends nothing — also when the rule
was deleted since; a `request_id` of another rule → `409 request_id_conflict`; a running action of the same rule
(any `request_id`, younger than 10 min) → `409 action_in_progress`. `notify` with `max_per_channel` above
`flood_threshold` and `confirm_flood` not true → `409 flood_confirmation_required`; an estimate above
`expected_messages` → `409 preview_changed` (both with `details: [{"messages": n, "max_per_channel": m}]`; the UI
reloads the preview); more than 10 000 existing problems for `notify` → `422 too_many_problems`.

Example preview (production case, abridged):

```json
{ "rule_id": 4, "sensor_count": 758, "device_count": 40, "by_status": { "down": 700, "warning": 58 },
  "acknowledged": 12, "in_maintenance": 30, "flapping": 0, "already_handled": 0,
  "devices": { "items": [ { "device_id": 3, "device_name": "core-sw", "host": "10.0.0.2", "group_id": 1,
      "group_name": "Default", "sensor_count": 52, "down": 52, "warning": 0, "grouped": true } ],
    "total": 40, "page": 1, "page_size": 20 },
  "flood_threshold": 20,
  "summary": { "messages": 2, "listed_devices": 20, "channels": [
      { "channel_id": 1, "name": "Ops mail", "type": "email", "messages": 1, "incident_messages": 0,
        "individual_messages": 0, "silent_joins": 0, "already_notified": 0 },
      { "channel_id": 2, "name": "Ops TG", "type": "telegram", "messages": 1, "incident_messages": 0,
        "individual_messages": 0, "silent_joins": 0, "already_notified": 0 } ] },
  "notify": { "messages": 88, "max_per_channel": 44, "needs_flood_confirmation": true, "incidents": 36,
    "individual_sensors": 8,
    "channels": [ { "channel_id": 1, "name": "Ops mail", "type": "email", "messages": 44, "incident_messages": 36,
        "individual_messages": 8, "silent_joins": 0, "already_notified": 0 },
      { "channel_id": 2, "...": "same" } ],
    "escalation": null, "repeat_every_s": null },
  "last_action": null }
```

### [existing] Notification payload (webhook `rule.existing_problems`)

The summary (b) is one message per enabled rule channel, with the shape of every notification payload plus one key
`existing_problems` (before `severity`, which is never present here):

```json
{ "event": "rule.existing_problems", "stage": "existing_problems_summary", "after_maintenance": false,
  "after_flapping": false, "problem_since": "2026-11-25T09:12:00Z", "event_id": null,
  "time": "2026-11-26T10:00:00Z", "old_status": null, "new_status": "down",
  "message": "758 sensors on 40 devices are already in a problem state (rule \"All\")",
  "sensor": null, "device": null, "group": null, "rule": { "id": 4, "name": "All" },
  "url": "http://netmon.local:8080/?rule=4#nm-problems", "ack_url": null,
  "existing_problems": {
    "sensor_count": 758, "device_count": 40, "down": 700, "warning": 58,
    "acknowledged": 12, "in_maintenance": 30, "requested_by": "admin",
    "devices": [ { "id": 3, "name": "core-sw", "host": "10.0.0.2", "group": { "id": 1, "name": "Default" },
                   "sensor_count": 52, "down": 52, "warning": 0 } ],
    "devices_truncated": 20 } }
```

`devices`: at most 20 (problem count desc, name); `devices_truncated` = how many more. `problem_since`: the earliest
of the listed problems. `new_status`: `down` when any sensor is down, else `warning`. `url`: the dashboard problem
list filtered to the rule (`/?rule={id}#nm-problems`), null without `public_base_url`. Subjects / texts per channel:
alert-existing-problems.md § Message texts. No acknowledge token (nothing to acknowledge).

`GET /api/sensors` gains the filter `alert_rule_id` (int, viewer): only sensors that rule matches **now** (D1 of
alert-existing-problems.md: current status in the rule's problem statuses, scope, severities) — the list behind the
link. Unknown id → empty page.

### [existing] Events, audit, WebSocket

- (b): one `notification_sent` event, device / sensor NULL, message `Sent EXISTING PROBLEMS SUMMARY (rule "All": 758
  sensors on 40 devices) to Ops mail, Ops TG; requested by admin`; a failed channel: one `notification` event
  `Ops TG: <error>` as today.
- (c): one `system` event `Existing problems of rule "All" queued as new problems by admin: 758 sensors on 40 devices`,
  then the engine's usual rows (`notification_held`, `alert_grouped`, `notification_sent`).
- Audit (feature `audit`): **new** action `alert_rule.existing_problems`, entity = the rule, `changes`:
  `{"action": [null, "summary"], "request_id": [null, "…"], "sensor_count": [null, 758], "device_count": [null, 40],
  "channels": [null, ["Ops mail", "Ops TG"]]}` (`notify`: plus `"messages": [null, 88]`).
- WebSocket: `event.created` for those rows; (c) then the engine's `sensor.pending` / `device_incident.updated`.

### [existing] Errors

| Status | Code | When |
|---|---|---|
| 409 | `rule_disabled` | action on a disabled rule |
| 409 | `action_in_progress` | an action of this rule is running |
| 409 | `request_id_conflict` | the `request_id` belongs to another rule |
| 409 | `flood_confirmation_required` | `notify` over the threshold without `confirm_flood` |
| 409 | `preview_changed` | the estimate exceeds `expected_messages` |
| 422 | `too_many_problems` | `notify` with more than 10 000 existing problems |

## [scope] Multi-sensor rule scope

Release 1.8.0. Tables and matching SQL: [data-model.md § [scope]](data-model.md#scope-multi-sensor-rule-scope-release-180).
A rule applies to **all sensors** or to a **chosen set**: specific sensors, and/or a filter by sensor type, group
(any depth below it) and device. Every endpoint below is **admin** only, like rule editing (`403 forbidden` for
viewers; API tokens follow the 2b-3 rules).

### [scope] Types

```ts
type RuleScopeMode = "all" | "selected";

interface RuleScope {
  mode: RuleScopeMode;
  sensor_ids: number[];      // specific sensors
  sensor_types: SensorType[]; // the `type` values of the sensors API (GET /api/sensor-types)
  group_ids: number[];       // a group covers every device below it, at any depth
  device_ids: number[];      // a device covers all its sensors
}

// AlertRule: additive fields (read)
interface AlertRule {
  // ... existing fields ...
  scope: RuleScope;              // always present; lists sorted ascending (types alphabetically)
  scope_empty: boolean;          // mode "selected" and every list empty: the rule matches nothing
                                 // (its sensors / devices / groups were deleted). The UI warns.
  matched_sensor_count: number;  // sensors the scope matches now (every sensor, also paused / disabled ones)
  sensor_id: number | null;      // legacy: N when the scope is exactly {selected, sensor_ids [N]}, else null
  sensor_name: string | null;    // legacy: the name of that sensor, else null
}

interface ScopePreviewSensor {
  sensor_id: number; sensor_name: string; sensor_type: SensorType; status: Status;
  device_id: number; device_name: string; group_id: number; group_name: string;
}

interface ScopePreview {
  matched_sensor_count: number;
  scope_empty: boolean;
  sensors: ScopePreviewSensor[];   // the first `limit` matches: device name, sensor name, sensor id
  truncated: boolean;              // matched_sensor_count > sensors.length
}
```

**Matching.** `mode: "all"`: every sensor (the 1.7.0 global rule). `mode: "selected"`: a sensor matches when

- it is in `sensor_ids`, **or**
- at least one of `sensor_types` / `group_ids` / `device_ids` is non-empty, and
  (`sensor_types` empty or the sensor's type is listed) **and**
  (`group_ids` and `device_ids` both empty, or the sensor's device is in `device_ids`, or the device's group or any of
  its ancestors is in `group_ids`).

So "all `config_backup` sensors" = `{selected, sensor_types: ["config_backup"]}`, "everything in group 3" =
`{selected, group_ids: [3]}`, "backup sensors in group 3" = both lists, "these 12 sensors" = `sensor_ids`, and mixes
work (the explicit sensors are added to what the filter matches). A `selected` scope with every list empty matches
**nothing** — never everything. Membership is evaluated live: a sensor created in a covered group or device, or a
device moved into a covered group, is covered from then on; one moved out is no longer covered.

The scope decides which sensors a rule applies to; every other rule field (statuses, delay, severities, escalation,
reminders, grouping mode, channels) is unchanged and applies per sensor, as for a global rule. A rule matching several
sensors of one device takes part in per-device alert grouping exactly like a global rule.

### [scope] Writing a scope

`POST /api/alert-rules` and `PATCH /api/alert-rules/{id}` accept `scope: RuleScope` (missing lists = `[]`;
duplicates removed). `PATCH` with `scope` replaces the whole scope.

| Input | Meaning |
|---|---|
| `scope` given | it wins; a `sensor_id` in the same body is ignored |
| no `scope`, `sensor_id: N` | `{selected, sensor_ids: [N]}` (1.7.0 clients) |
| no `scope`, `sensor_id: null` or absent (create) | `{all}` |
| PATCH without `scope` and without `sensor_id` | scope unchanged |

Validation (`422 validation_error`, `loc` as shown):

- `mode: "all"` with any non-empty list → `["body","scope"]` "mode all takes no sensors, types, groups or devices"
  (rejected, not ignored).
- `mode: "selected"` with every list empty → `["body","scope"]` "select at least one sensor, sensor type, group or
  device" (create and PATCH; a scope that *became* empty through deletions is kept, see below).
- unknown ids → `["body","scope","sensor_ids" | "group_ids" | "device_ids"]` "unknown sensor id(s): [7, 9]";
  unknown type → `["body","scope","sensor_types"]` "unknown sensor type(s): [...]".
- `PATCH` with `"scope": null` → `["body","scope"]`.
- Size limits: `sensor_ids` ≤ 10 000, `device_ids` ≤ 10 000, `group_ids` ≤ 1 000, `sensor_types` ≤ 50 (`422`).
- `sensor_id: N` of an unknown sensor (legacy input) → `["body","sensor_id"]` "sensor does not exist" (as before).

### [scope] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/alert-rules` | admin | query `sensor_id`: `global` = rules with `mode: "all"`; an integer N = the `selected` rules whose scope matches sensor N now (by id, type, device or group; **changed**: 1.7.0 matched only `sensor_id == N`) | Page of `AlertRule` |
| `POST /api/alert-rules/scope-preview` | admin | `{"scope": RuleScope, "limit": 50}` (`limit` 1-200, default 50) | `200 ScopePreview`. Same validation as a rule write, except that an empty `selected` scope is allowed here (`matched_sensor_count: 0`, `scope_empty: true`), so the form can preview while the user edits |

Example:

```json
POST /api/alert-rules
{ "name": "Backup failed", "on_statuses": ["down","up"], "delay_s": 0, "channel_ids": [1],
  "scope": { "mode": "selected", "sensor_ids": [], "sensor_types": ["config_backup"],
             "group_ids": [3], "device_ids": [] } }
→ 201
{ "id": 9, "name": "Backup failed", "sensor_id": null, "sensor_name": null,
  "scope": { "mode": "selected", "sensor_ids": [], "sensor_types": ["config_backup"],
             "group_ids": [3], "device_ids": [] },
  "scope_empty": false, "matched_sensor_count": 12, "on_statuses": ["down","up"], "...": "..." }

POST /api/alert-rules/scope-preview
{ "scope": { "mode": "selected", "sensor_types": ["config_backup"], "group_ids": [3] } }
→ 200
{ "matched_sensor_count": 12, "scope_empty": false, "truncated": false,
  "sensors": [ { "sensor_id": 41, "sensor_name": "Config backup", "sensor_type": "config_backup",
                 "status": "up", "device_id": 5, "device_name": "access-sw-1", "group_id": 3,
                 "group_name": "Branch A" } ] }
```

### [scope] Deletions

When a sensor, device or group named in a scope is deleted, the reference is removed (the rule's other references
stay). A rule is **never** widened by a deletion: a `selected` rule whose every reference is gone is kept, matches
nothing and reads `scope_empty: true` (it is not deleted). **Changed:** in 1.7.0 deleting the one sensor of a
single-sensor rule deleted the rule. Deleting a sensor that a rule matches through a type / group / device filter
changes nothing on the rule.

### [scope] Existing problems ([existing]) on a scope change

- `POST /api/alert-rules/existing-problems/preview` accepts `scope` (and the legacy `sensor_id`, same rules as a
  rule write; an empty `selected` scope previews 0) and an optional `rule_id`: the stored rule being edited. With
  `rule_id`, the rule's live `alert_state` rows count as `already_handled` (exactly as for the stored rule), so the
  preview of an **edit** shows only sensors the rule does not already handle — in practice the sensors the new scope
  newly covers. `rule_id` of an unknown rule → `404`.
- The edit form of an **enabled** rule whose scope (or legacy `sensor_id`) changes behaves like the create form: it
  previews with `rule_id` + the new scope before saving, and after the `PATCH` the chosen action is executed with
  `POST /api/alert-rules/{id}/existing-problems` (which uses the stored, new scope). Sensors the rule already
  notified keep their state (no second message); sensors that leave the scope are no longer notified (their
  never-notified rows are dropped by the engine, no escalation or reminder follows; a problem already notified still
  gets its recovery message — exactly as in 1.7.0 when a rule's `sensor_id` was changed).
- `GET /api/alert-rules/{id}/existing-problems` and `GET /api/sensors?alert_rule_id=` use the rule's scope.

### [scope] Audit, WebSocket, assistant

- Audit (feature `audit`): `alert_rule.create|update|delete` carry the scope in place of `sensor_id`, flattened
  like every nested audit value: `scope.mode`, `scope.sensor_ids`, `scope.sensor_types`, `scope.group_ids`,
  `scope.device_ids` (e.g. `{"scope.sensor_ids": [[4], []], "scope.device_ids": [[], [2]]}`); a PATCH that leaves
  the scope as it was records nothing for it. A reference removed by a deletion of a sensor / device / group is not audited on the rule (the
  deletion itself is audited).
- WebSocket: unchanged (`config.changed` with `entity: "alert_rule"` on writes).
- Assistant: the rule draft (`propose_alert_rule`) accepts `scope` with the same validation.

## [notif-log] Notification send log

Release 1.8.0. Table, volume rules and decision points:
[data-model.md § [notif-log]](data-model.md#notif-log-notification-send-log-release-180).
One row per **delivery attempt** to one channel (`sent` / `failed`) and per **decision not to send** (`skipped`), so
"the system sent it and it did not arrive" can be told apart from "the system did not send at all". The existing
`notification_sent` / `notification` events are unchanged (the device timeline and the incident detail use them).

**Permissions.** Every endpoint below is **admin** only, exactly like the notification channels page
(`GET /api/notification-channels` is admin): a viewer gets `403 forbidden` (the UI hides the section on 403). API
tokens follow the 2b-3 rules (an admin token may read it). No feature toggle: the log is always on.

### [notif-log] Types

```ts
type NotificationLogOutcome = "sent" | "failed" | "skipped";

type NotificationLogStage =
  // individual sensor notifications of the alert engine
  | "problem" | "recovery" | "escalation" | "reminder"
  // [grouping] device incident messages (one per channel)
  | "incident_problem" | "incident_summary" | "incident_escalation" | "incident_reminder"
  | "incident_update" | "incident_partial_recovery" | "incident_recovery"
  // other senders that go through notification channels
  | "test"               // POST /api/notification-channels/{id}/test
  | "existing_problems"  // [existing] the "send one summary" action
  | "discovery"          // [2a] new hosts found by a discovery profile
  | "report"             // [3] a report delivered to a channel target
  | "digest"             // [3b] the daily syslog digest to a channel target
  | "ai_note"            // [3b] the AI note follow-up to an alert message
  // [backup-report] one message per (rule, channel) for a configuration backup run
  | "backup_run_report" | "backup_run_recovery";

type NotificationLogReason =   // skipped rows only (null on sent / failed)
  | "no_matching_rule"         // no alert rule covers the sensor at all (see "Volume")
  | "rule_disabled"            // a rule covers the sensor but is disabled
  | "status_not_in_rule"       // the rule does not notify this status (on_statuses), also when the status changed
                               // to one the rule does not notify before the send was due
  | "severity_filtered"        // [severity] the rule's `severities` exclude the event's severity
  | "not_in_rule_scope"        // [scope] the rule no longer covers the sensor when the send was due
  | "rule_has_no_channels"     // the rule matched but has no channel for this stage
  | "acknowledged"             // the problem (or the device incident) was acknowledged
  | "maintenance"              // the device is in a maintenance window (re-sent once after it, "after maintenance")
  | "flapping"                 // [2b-3] port flapping hold-down (re-sent once when it settles)
  | "dependency_parent_down"   // [2b-1] the parent device is down: the sensor became `unreachable`, its problem is
                               // never sent
  | "held_by_grouping"         // [grouping] held for the device incident's decision (detail: incident_id, until);
                               // the end is a later row: incident_* sent rows (grouped) or problem rows with
                               // detail.released_from_incident (released), or a skipped row with its reason
  | "joined_incident"          // [grouping] the device incident already told this channel: no separate message
  | "covered_by_incident"      // [grouping] the individual recovery is not sent to this channel: the incident's
                               // recovery message covers it
  | "dedupe_same_channel"      // another rule already sent this problem to this channel (detail: other_rule_id,
                               // other_rule_name)
  | "already_attempted"        // this exact message was already attempted on this channel by this process
                               // (detail.previous_ok); never sent twice
  | "delay_not_elapsed_then_recovered"  // the sensor recovered before the rule's delay was over: neither the
                               // problem nor the recovery is sent
  | "problem_not_notified"     // a recovery that is not sent because its problem was never sent (it was skipped
                               // for one of the reasons above)
  | "channel_disabled"         // the channel is disabled
  | "channel_deleted"          // the channel no longer exists (e.g. an escalation / report / digest target)
  | "in_backup_run_report";    // [backup-report] folded into its backup run's report (detail.run_id, detail.report:
                               // the report's stage); the report is the backup_run_* row of the same rule and channel

type NotificationLogErrorClass =  // failed rows only (null otherwise)
  | "timeout"             // no answer in time (HTTP or SMTP)
  | "dns"                 // the host name does not resolve
  | "tls"                 // TLS handshake / certificate error
  | "connection_refused"  // the target refused the connection (ECONNREFUSED only)
  | "unreachable"         // no route to the host / the network is unreachable (EHOSTUNREACH, ENETUNREACH,
                          // EHOSTDOWN); asyncio's "Connect call failed" text alone decides nothing, its errno does
  | "connection"          // any other network error (reset, proxy, ...)
  | "http_4xx"            // the target answered 4xx (except 401 / 403 / 429)
  | "http_5xx"            // the target answered 5xx
  | "rate_limited"        // HTTP 429 / Telegram "Too Many Requests"
  | "auth"                // HTTP 401 / 403, Telegram "Unauthorized", SMTP authentication failed (535 …)
  | "smtp_rejected"       // the mail server refused the sender, a recipient or the message
  | "egress_blocked"      // [1.4.1] the egress filter blocked the target address
  | "not_configured"      // SMTP server / from address / bot token / Teams URL missing
  | "invalid_config"      // e.g. an invalid webhook URL
  | "other";

interface NotificationLogRef { id: number | null; name: string }          // name: snapshot at the time
interface NotificationLogChannel { id: number | null; name: string; type: "email" | "webhook" | "telegram" | "teams" }

interface NotificationLogEntry {
  id: number;
  time: string;                       // ISO; the decision / attempt time (engine clock)
  outcome: NotificationLogOutcome;
  stage: NotificationLogStage;
  reason: NotificationLogReason | null;
  channel: NotificationLogChannel | null;   // null: a decision that is not about one channel (e.g. no rule)
  rule: NotificationLogRef | null;          // null: incident messages (detail.rules), test, report, ...
  sensor: NotificationLogRef | null;
  device: NotificationLogRef | null;
  old_status: Status | null;
  new_status: Status | null;
  severity: Severity | null;          // [severity] null while the feature is OFF
  duration_ms: number | null;         // sent / failed: how long the attempt took
  transport_status: string | null;    // sent / failed when the target answered: "HTTP 204", "HTTP 500" (webhook,
                                      // Teams), "ok" / "HTTP 401" (Telegram), "250" / "550" (SMTP reply code)
  error_class: NotificationLogErrorClass | null;
  error: string | null;               // failed: short, redacted error text (≤ 300 chars)
  attempt: number;                    // 1 (the engine does not retry a failed send today)
  will_retry: boolean;                // false today (reserved for retries)
  incident_id: number | null;         // [grouping] the device incident, when one is involved
  detail: Record<string, unknown> | null;
}
```

**Snapshots.** `channel`, `rule`, `sensor` and `device` names (and the channel type) are copied into the row when
it is written, so a row keeps them after the channel / rule / sensor / device is deleted or renamed. On read, the
`id` of a reference that **no longer exists** is returned as `null` (the name stays); the filters below still
match the stored id.

**`detail`** (all keys optional; unknown keys may be added later, the UI ignores them):

| Key | On |
|---|---|
| `after_maintenance`, `after_flapping` (bool) | `problem`: the problem re-sent after a maintenance window / flapping |
| `reminder` (int) | `reminder`: its number |
| `incident_id`, `until` (ISO), `window_s` | `held_by_grouping` |
| `released_from_incident` (int), `release_reason` | a `problem` row of a held sensor released by its incident (`below_threshold`, `grouping_off`) |
| `sensor_count`, `sensor_ids` (≤ 50), `rules` (`[{id, name}]`, ≤ 20) | `incident_*` rows |
| `other_rule_id`, `other_rule_name` | `dedupe_same_channel` |
| `window`, `until` | `maintenance` (window name and end, when known) |
| `rule_statuses` / `rule_severities` | `status_not_in_rule` / `severity_filtered` |
| `parent` | `dependency_parent_down` (the parent device's name, when known) |
| `previous_ok` | `already_attempted` |
| `subject` | email sends: the subject line (no body is ever stored) |
| `report_id`, `report_name`, `run_id` | `report` |
| `request_id`, `sensor_count`, `device_count` | `existing_problems` |
| `scan_id`, `host_count` | `discovery` |
| `event_id` | engine rows: the status-change event the decision is about |

**Never stored:** webhook / Teams URLs, bot tokens, header values, SMTP passwords, message bodies. Error texts are
redacted before they are stored: every URL is reduced to `scheme://host/…` (the path and query, which often carry a
token, are dropped), the channel's own secrets (URL, bot token, header values, SMTP password) are replaced by
`<secret removed>`, and the generic secret patterns of the assistant redaction (`key=…`, `token …`, PEM, long
base64) are applied; the text is cut to 300 characters.

### [notif-log] Endpoints (admin)

| Method & path | Request | Response |
|---|---|---|
| `GET /api/notification-log` | query below | Page of `NotificationLogEntry`, newest first (`time` desc, `id` desc) |
| `GET /api/notification-log/summary` | `hours` 1–720 (default 24) | `NotificationLogSummary` |

`GET /api/notification-log` query parameters (all optional, combined with AND):

| Param | Meaning |
|---|---|
| `outcome` | csv of `sent`, `failed`, `skipped` |
| `stage` | csv of `NotificationLogStage` |
| `reason` | csv of `NotificationLogReason` |
| `channel_id`, `rule_id`, `device_id`, `sensor_id`, `incident_id` | integer: rows with that stored id |
| `from`, `to` | ISO timestamps: `time >= from`, `time < to` |
| `q` | text (≤ 200 chars), case-insensitive substring of the channel, rule, sensor or device name, or of the error |
| `page`, `page_size` | standard pagination (page_size 1–1000, default 100) |

An unknown `outcome` / `stage` / `reason` value, a non-integer id, an invalid timestamp or `from` > `to` →
`422 validation_error` (`loc` `["query", <param>]`).

```ts
interface NotificationLogSummary {
  hours: number;
  since: string;                                  // now - hours
  counts: { sent: number; failed: number; skipped: number };
  skipped_by_reason: Partial<Record<NotificationLogReason, number>>;
  channels: {                                     // every existing channel (also with 0 rows), plus deleted
                                                  // channels that have rows in the period; sorted by name
    channel: NotificationLogChannel;
    sent: number; failed: number; skipped: number;
    last_sent_at: string | null;                  // in the period
    last_failure: { time: string; error_class: NotificationLogErrorClass | null; error: string | null } | null;
  }[];
}
```

### [notif-log] Notification channels: last send / last error

`NotificationChannel` (every endpoint that returns one) gains, computed from the log (so within its retention):

```ts
interface NotificationChannel { /* ... existing fields ... */
  last_sent_at: string | null;     // the latest `sent` row of the channel (a successful test counts)
  last_failed_at: string | null;   // the latest `failed` row
  last_error: string | null;       // that row's redacted error text
}
```

`POST /api/notification-channels/{id}/test` writes a row with stage `test` (`sent`, or `failed` with the error class);
the response is unchanged (the `502` error message is the same redacted text as the row's `error`).

### [notif-log] Settings keys (`GET/PUT /api/settings`, admin)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `notification_log_retention_days` | int 1–365 | 30 | rows older than this are deleted by the daily retention job |
| `notification_log_unmatched` | bool | true | write `no_matching_rule` rows (see "Volume"); false = never |

### [notif-log] Volume

- `sent` / `failed`: always, one row per message and channel.
- `skipped`: only where a rule or a channel was a candidate: one row per (rule, sensor) decision — or per (rule,
  sensor, channel) for channel-level reasons — at the point where the engine decides (data-model lists them).
- `no_matching_rule`: only when **no** rule covers the sensor at all (a rule that covers it but does not match
  writes its own reason instead), only for a change **into** `down` / `warning` and for the change back to `up` from
  `down` / `warning`, and only while `notification_log_unmatched` is true. No channel, no rule.
- Rows of the status-change path (`no_matching_rule`, `rule_disabled`, `status_not_in_rule`, `severity_filtered`,
  `dependency_parent_down`, `delay_not_elapsed_then_recovered`, `problem_not_notified`) are collected in memory and
  written in **one** statement with the engine's next pass that writes rows of its own, else at the latest 1 s
  after the first of them (or once 500 are collected): a burst of N status changes writes one insert, not N.
  Rows of a pass are written in that pass's transactions. A process crash can lose at most the rows collected in
  that last second (never a send decision); a failed log write never fails a send.

### [notif-log] WebSocket

| type | data | Who |
|---|---|---|
| `notification_log.created` | `{"count": 3, "outcomes": {"sent": 1, "failed": 1, "skipped": 1}, "channel_ids": [1, 4], "latest": ISO}` | **admins only**; after rows were written (one message per write batch). The open log / summary / channel list refetch |

### [notif-log] Audit

Reading the log is not audited. The settings keys are audited as `settings.update`.

## [backup-report] One report per configuration backup run

Release 1.8.0. Data model and engine rules:
[data-model.md § [backup-report]](data-model.md#backup-report-one-report-per-configuration-backup-run-release-180).

### [backup-report] Settings keys (`GET/PUT /api/settings`, admin; next to the other `config_backup_*` keys)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `config_backup_fail_threshold` | int 1–10 | **1** (**changed**, was 2) | consecutive failed attempts before the `backup_failed` condition (and its alert). An upgraded install that never saved the key now alerts on the first failure |
| `config_backup_run_report` | bool | **true** | the failures (and later the recoveries) of one backup run are sent as **one message per rule and channel** when the run ends; false = one message per device as in 1.7.0. A change applies to runs that start afterwards |

### [backup-report] Behaviour

- A **run** is a scheduled backup pass, or `POST /api/config-backups/run` with two or more devices (response
  unchanged). A single-device backup (`POST /api/devices/{id}/config/backup`) and the syslog / trap triggered
  backups are sent at once, as before.
- When the run ends (every device had its first attempt, or its deadline: data-model "Deadline"), each rule that
  matches the failed devices' `config_backup` sensors sends, per channel, **one** message listing only its devices,
  grouped by reason. A rule / channel with **one** failed device in the run sends the normal single-device message.
  Everything the rules decide still applies per device (enabled, scope, statuses, severities, delay, acknowledge,
  maintenance, flapping, disabled channels, the cross-rule dedupe where the specific rule wins). Recoveries in a later
  run: one "backup is OK again on N devices" message per rule and channel.
- While a run is open the failed devices' sensors show `pending_notification.reason = "backup_run"`.

### [backup-report] Message (webhook body; the input of the email / Telegram / Teams texts)

```json
{ "event": "config_backup.run_report", "stage": "backup_run_report",
  "time": "2026-12-01T03:05:00Z", "old_status": null, "new_status": "warning",
  "message": "Configuration backup failed on 7 of 120 devices",
  "rule": { "id": 3, "name": "Backups" }, "sensor": null, "device": null, "group": null,
  "event_id": null, "problem_since": null, "after_maintenance": false, "after_flapping": false, "ack_url": null,
  "url": "https://nm.example/config-backups?result=failed",
  "run": { "id": 41, "kind": "schedule", "started_at": "...", "ended_at": "...", "attempted": 120, "failed": 7 },
  "count": 7,
  "reasons": [ { "code": "auth_failed", "text": "Authentication failed", "count": 4,
                 "devices": [ { "id": 11, "name": "SW-A1" } ] } ],
  "devices": [ { "id": 11, "name": "SW-A1", "sensor_id": 90, "status": "warning", "reason": "auth_failed",
                 "message": "Authentication failed for user backup" } ],
  "devices_truncated": 0 }
```

- `stage`: `backup_run_report` (failures) or `backup_run_recovery` (`new_status` "up", `reasons` [], every device
  `status` "up", `reason` null, `url` without the filter).
- `new_status`: `down` when a listed device is down (host key changed), else `warning`. `severity` (the worst listed
  one) is present only while the feature `alert_severity` is ON, as in every payload.
- `reasons`: sorted by count (desc), then code; `devices` ≤ 200 per reason; the top-level `devices` ≤ 200 sorted by
  name, `devices_truncated` = the rest.
- Reason codes and texts (en; he in the UI and messages): `auth_failed` "Authentication failed", `connect_timeout`
  "No answer from the device", `connect_refused` "Connection refused", `host_key_changed` "Host key changed",
  `prompt_timeout` "The device stopped answering during the backup", `command_error` "The device rejected a backup
  command", `too_large` "The configuration is too large", `no_credentials` "No SSH credentials", `no_driver` "No
  backup driver for this device type", `internal` "Internal error", `cancelled` "Cancelled", anything else `other`
  "Other error".
- `url`: the Configuration backups page (`/config-backups?result=failed` for failures); null without
  `public_base_url`.

**Texts.** Email subject `[NetworkMonitor] BACKUP FAILED: 7 of 120 devices (rule "Backups")` / `[NetworkMonitor]
BACKUP OK AGAIN: 5 devices (rule "Backups")`; the body (text and HTML) is the headline, one line per reason
`Authentication failed (4): SW-A1, SW-A2, SW-B7, SW-C3` (≤ 20 names, then "and N more"), the rule, the run and the
link. Telegram: the same with ≤ 15 names per reason, cut to 4096 characters. Teams: a card with one fact per reason
(≤ 15 reasons, ≤ 20 names each) and the link, kept under the 24 KB card limit. Language: `default_language` (en / he),
as every alert message.

## [1.8.1] Release 1.8.1 contract (security hardening)

Additive unless marked **changed**. Every protection is on by default and has an off switch (a setting, a request
field, or — where a setting cannot work because nobody is logged in yet — an environment variable). Behaviour
changes and what to check after upgrading: [release-notes-1.8.1-security.md](release-notes-1.8.1-security.md).

### [1.8.1] Errors
| Status | `code` | When |
|---|---|---|
| 400 | `invalid_value` | a request value the database cannot hold (a NUL character in a text, a number out of range, …), and any NUL character (`%00`) in the URL path or query. Before 1.8.1: `500` |
| 403 | `setup_token_invalid` | `POST /api/setup` without the right one-time setup token; `details: [{loc: ["body","setup_token"]}]` |
| 413 | `payload_too_large` | request body above the size limit (`NETMON_MAX_BODY_BYTES`, default 2 MiB); answered before authentication, the body is not read |
| 422 | `secret_required` | a connection test would send a stored secret to a target that does not use it; `details[].loc` names each secret to enter (`["body","credentials","community"]`, `["body","ldap","bind_password"]`, …) |

### [1.8.1] Order of checks — **changed**
- Authentication comes before the feature state: an endpoint of a feature that is OFF answers an anonymous caller
  `401 unauthenticated` (was `409 feature_disabled`); a signed-in caller still gets `409 feature_disabled`. Public
  endpoints (login, setup, health, `GET /api/settings/public`, the SSO sign-in flows, the kiosk view) are unchanged.
- `GET /api/docs` (Swagger UI) and `GET /api/openapi.json` need a login (any role): `401` otherwise. ReDoc is not
  served (`404`).
- No `server` response header. WebSocket frames from the browser are limited to 64 KiB.

### [1.8.1] Request body size
Every request with a body larger than `NETMON_MAX_BODY_BYTES` (bytes; default `2097152`; `0` = no limit) is answered
`413 payload_too_large`. A declared `Content-Length` above the limit is refused before the body is read; a chunked
body is refused as soon as the limit is crossed. An invalid `Content-Length` → `400 bad_request`. No endpoint needs
more (the keytab and certificate uploads keep their own 64 KiB limits).

### [1.8.1] Setup — **changed**
`GET /api/setup/status` → `{ "setup_required": boolean, "setup_token_required": boolean }`.

`POST /api/setup` gains `setup_token: string | null` (≤ 256). While `setup_token_required` is true the token must
match the one-time setup token: the server creates it at startup while no user exists, prints it once in the server
log and stores it in the file `setup-token` in the data directory (owner-only); it is deleted after the setup.
Missing / wrong → `403 setup_token_invalid` (10 wrong tokens per 5 minutes per address → `429 rate_limited`).
Off switch for automated installations: `NETMON_SETUP_TOKEN_REQUIRED=0`; `NETMON_SETUP_TOKEN=<value>` presets a
known token instead (then it is not printed or written). Order: `409 setup_already_done` first, then the token.

### [1.8.1] Auth — **changed**
- `POST /api/auth/change-password` gains `revoke_api_tokens: boolean` (default **true**): the new password also
  revokes every active API token of the user. Audit: one `api_token.revoke` row per token with
  `changes.reason = [null, "password_change"]`; the `user.update` row carries `api_tokens_revoked: [null, n]`.
- `POST /api/auth/logout` with `{ "everywhere": true }` gains `revoke_api_tokens` (default **true**, reason
  `logout_everywhere`; the `auth.logout` row carries `api_tokens_revoked`). A plain logout (this browser) never
  touches API tokens.
- `PATCH /api/users/{id}` with `password` (admin reset) gains `revoke_api_tokens` (default **true**, reason
  `password_reset`).
- `POST /api/auth/login`: per user name, across all addresses: after `login_user_slowdown_after` failed password
  logins for that name in 15 minutes, attempts for it are answered one at a time, each after a delay that doubles
  from 1 s to 10 s. Never a lockout: the right password still signs in, and the answers are identical for an existing
  and an unknown user name. More than 20 waiting attempts for one name → `429 rate_limited` at once (the same body as
  the other throttles). A successful login clears the name's counter.

### [1.8.1] Settings
`GET /api/settings` returns, `PUT /api/settings` accepts (admin):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `login_user_slowdown_after` | int 0–1000 | `5` | failed logins per user name (any address) in 15 min before the slowdown; `0` = off |
| `ingest_unknown_sources` | `"store"` \| `"drop"` | **changed**: `"drop"` for a new installation | syslog / traps from an address that is not a device. An upgraded installation keeps `"store"` (migration 0028). With `"drop"` the messages are not stored, but each sender is recorded (address, first / last seen, number of dropped syslog messages and traps; never the content) and listed by `GET /api/ingest/unknown-sources` with `dropped: true`, so it can be assigned to a device; `GET /api/ingest/status` → `unknown_sources` counts them. Switching to `"store"` keeps the recorded senders listed (until they expire) and stores the next messages; switching to `"drop"` deletes nothing. |
| `ingest_dropped_sources_max` | int 0–10000 | `1000` | **[1.8.1]** at most this many dropped senders are recorded (anyone can send UDP from any spoofed address, so the list is bounded); the least recently seen is removed first; `0` = record none. Entries expire after the longer of `trap_retention_days` / `syslog_retention_days` without a message, and when the address becomes a device source. |
| `egress_allow_loopback` | bool | `false` | now also covers the SMTP server, Active Directory servers, SIEM targets and the Telegram API base (an upgrade whose SMTP / AD / SIEM target is on this server turns it on: migration 0028) |
| `egress_allow_loopback_auto` | `{ "at": string; "targets": { "kind": "smtp" \| "ldap" \| "siem"; "host": string }[] } \| null` | `null` | **read-only** (ignored on PUT; admin-only like every key here): written by migration 0028 in the same step that turns `egress_allow_loopback` on — `at` = the upgrade time (ISO, UTC), one entry per target found on this server, `host` = `host:port` as configured (`[v6]:port`; user info stripped, never a secret). `null` on a new installation and on an upgrade that did not need it; cleared to `null` whenever an admin saves `egress_allow_loopback` (either value). The Security card shows the notice while it is set and the setting is on |

### [ws-burst] Settings
`GET /api/settings` returns, `PUT /api/settings` accepts (admin; out of range → `422 validation_error`). A change
applies at once, also to open sockets. Semantics: [Outbox, coalescing and `resync`](#ws-burst-outbox-coalescing-and-resync).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `ws_queue_max_frames` | int 100–100000 | `10000` | frames that may wait for one WebSocket before the waiting state frames are replaced by one `resync`. Reason: memory per open screen stays bounded whatever the burst (≈ 10 000 × a few hundred bytes per socket by default; 10 000 is the fixed bound 1.8.1 shipped, so an upgrade does not lower it) |
| `ws_send_timeout_s` | int 5–600 | `30` | a send to one socket that makes no progress for this long closes it (1008). Reason: a client that stopped reading (sleeping laptop, dead network) must not hold its outbox forever |

### [1.8.1] Egress filter — **changed**
The filter of [1.4.1] now also applies to the SMTP server, the Active Directory servers, the SIEM / syslog / trap
forwarding targets and the Telegram Bot API base: the name is resolved once, every address is checked and the
connection goes to the checked address (TLS still verifies the configured name). Additionally blocked everywhere:
`0.0.0.0/8`, `fd00:ec2::254`, and IPv6 forms of a blocked IPv4 address (`::ffff:a.b.c.d`, NAT64 `64:ff9b::/96` and
`64:ff9b:1::/48`, 6to4 `2002::/16`, Teredo, `::a.b.c.d`). Private ranges stay allowed; monitoring checks of devices
are not filtered. Failures: SMTP `502 smtp_error`, SIEM test `502 forward_error`, AD test a server row with the
message, Telegram `502 telegram_error`, each with the `Blocked target: …` text; the send log classifies them as
`egress_blocked`.

### [1.8.1] Connection tests with stored secrets — **changed**
- `POST /api/connection-profiles/{id}/test` (every kind): the profile's stored secrets are used only when the target is
  a `device_id` whose device uses the profile for that kind: its effective credentials resolve to this profile, assigned
  to the device itself or inherited through its groups. A device whose own manual credentials or own other profile (or
  a lower group's manual credentials or other profile) take precedence does not use it, even when a higher group
  references the profile (fixed in 1.8.1: before, any reference in the chain qualified). For a typed `host`, or a
  device that does not use the profile, every secret the test would send (SNMP v1/v2c `community`; v3 `v3_auth_key` /
  `v3_priv_key`; SSH `password`, `private_key`, `passphrase`, `enable_password` that are set) must be entered in
  `credentials` in the same request, else `422 secret_required`. Nothing is sent before this check.
  `POST /api/connection-profiles/test` (unsaved profile) is unchanged: it never uses a stored secret.
- `POST /api/ldap/test` and `/api/ldap/test-user`: a test whose `ldap` object changes `servers`, `domain`, `security`
  or `tls_verify` must carry `bind_password`, else `422 secret_required` (`loc: ["body","ldap","bind_password"]`).

### [1.8.1] Webhook channel secrets — **changed**
`config.url` and the values of `config.headers` are write-only, like the Teams URL. Responses:

```ts
type WebhookConfigOut = {
  url: null; url_set: boolean; url_host: string | null;   // host only
  headers: Record<string, null>; headers_set: boolean;    // header names, never values
  verify_tls: boolean; timeout_s: number;
};
```
Requests: `url` omitted / null keeps the stored URL (required when creating); `headers` omitted / null keeps all; a
`headers` object replaces the set of headers, where a `null` value keeps that header's stored value (a new header
needs a value: `422`). `url_set`, `url_host`, `headers_set` are ignored on input.

### [1.8.1] HTTP sensor URL — **changed**
For a non-admin (viewer, or a viewer-role API token) every sensor `config.url` of an `http` sensor is returned with
its secret parts replaced by `***`: the user info (`https://***@host/…`) and the value of any query / fragment
parameter whose name looks like a credential (token, key, secret, pass, auth, sig, session, code, …) or whose value
looks like one (16+ token characters). Admins see the full URL. Status messages and event texts of HTTP checks never
contain these parts (for anyone).

### [1.8.1] Unchanged on purpose
CSRF checks for mutating requests without an `Origin` header (decided: no change).

## [1.8.1] Important port: automatic interface sensor

Fix of 1.7.0 behaviour (owner report): marking a port important did not create its interface sensor (a template
re-apply was needed). Additive; one setting switches it off (then everything below is as in 1.8.0).
Implementation: `netmon.ports.mark_sensor`.

### [1.8.1] Settings
| Key | Type | Default | Meaning |
|---|---|---|---|
| `important_port_auto_sensor` | bool | `true` (also after an upgrade) | the manual mark of a port manages the port's `snmp_interface` sensor (below); `false` = 1.8.0 |

### [1.8.1] What the mark does (switch ON)
Only the **manual** mark acts (`PUT …/importance`); a port important by the criteria alone gets no sensor.

| Change of `importance_override` | Port's interface sensor(s) |
|---|---|
| any → `true` (also `true` again) | none: **created**, impact `critical`; one or more: kept (never a second one), impact raised to `critical` |
| `true` → `false` | **deleted** (every `snmp_interface` sensor of that ifIndex, also one a template created) |
| `true` → `null` (auto) | kept when the criteria make the port important without the mark (counted criteria or `description`), else **deleted** |
| any other (`null` ↔ `false`) | nothing |

- **The created sensor** is the one the device's template defines for interfaces, as a template apply makes it:
  type `snmp_interface`, `config {if_index, if_name}`, the entry's channel overrides, interval (the entry's or
  `default_interval_s`), name = the port name (`switch_ports.name`, else `descr`, else `Interface <n>`), status
  `unknown` (`paused` on a paused device), `origin` `template:<id>`. *The device's template* = the template of the
  device's most recently created sensor with `origin` `template:<id>` that still exists and has an
  `snmp_interfaces` entry. No such template: the `generic_snmp` interface entry, `origin` `auto`. The entry's type /
  name filters, `oper_up_only` and `max` do not apply (the user chose the port explicitly).
- **No SNMP is needed**: the sensor is built from the stored port inventory row. A device that is unreachable at the
  moment still gets the sensor; it reports what it reports (down / error) like any new sensor. A port that is no
  longer in the inventory cannot be marked (`404`, unchanged).
- **First status and alerts** follow the rules for every new sensor (as a template apply): `unknown` until the first
  poll; a port that is down then changes `unknown → down` and alert rules treat it as any such change (per-device
  grouping, maintenance, dependencies and acknowledgements apply as usual).
- **Deletion** uses the manual sensor-delete path (`DELETE /api/sensors/{id}`): history deleted, `sensor.delete`
  audit row, the sensor dropped from its incident, WebSocket `config.changed`; an alert rule that named the sensor
  (scope `selected`) stays and, emptied, matches nothing.
- Serialized per device with template applies and discovery imports (no duplicate under concurrent calls).
- Audit (when the audit feature is ON), actor = the admin who changed the mark: `sensor.create` /
  `sensor.update` (`changes.impact`) / `sensor.delete` with `reason` **`port_marked_important`** (create, raise) or
  **`port_mark_removed`** (delete); the `switch_port.update` row also carries `sensor_created: [null, id]` /
  `sensors_deleted: [[ids], null]`.
- Nothing is ever sent to the device; maintenance windows, dependencies, grouping and config-backup sensors are not
  touched.

### [1.8.1] `PUT /api/devices/{id}/ports/{if_index}/importance` — **changed** (additive)
Request unchanged. Response: the `Port` as before plus `sensor_effect: PortSensorEffect`:
```ts
type PortSensorRef = { sensor_id: number; name: string };
type PortSensorEffect = {
  auto_sensor: boolean;            // the setting; false -> every field below empty / null
  dry_run: boolean;                // true only from /preview
  sensor_created: { sensor_id: number | null;   // null in a preview
                    name: string; impact: "critical"; template_id: string;
                    device_template: boolean } | null;   // false = generic SNMP interface sensor
  impact_raised: (PortSensorRef & { old_impact: "warning" | "none" })[];
  sensor_deleted: PortSensorRef[];
  sensor_kept: PortSensorRef[];    // existing sensors that stay as they are
};
```
The `Port`'s `sensor_id` / `sensor_status` already reflect the change. WebSocket `ports.updated` is also sent when
only the sensor changed; `config.changed` for the sensor (`created` / `deleted`) or the device (impact raised).

### [1.8.1] `POST /api/devices/{id}/ports/{if_index}/importance/preview` — new
Admin. Body as the PUT (`{"important": true | false | null}`). Returns the `PortSensorEffect` the PUT would produce
now (`dry_run: true`); nothing is written. `404` unknown device / port, `422` invalid body, `403` viewer. The Ports tab
builds its confirmation from it ("the sensor *X* and its history will be deleted").

### [1.8.1] Apply template — **changed** (additive)
With `remove_unselected_interfaces`, an interface sensor of a port the user marked important is **not** removed (switch
ON); the result gains `kept_important: {sensor_id, name}[]`. A re-apply never duplicates the mark's sensor (same
identity `snmp_interface` + ifIndex → `exists`) and never changes its impact.

### [1.8.1] Not done
- No bulk marking: the API marks one port per request (the Ports tab has no multi-select). A future bulk endpoint must
  return one combined preview.


## [ops] My operations

Release after 1.8.1 ("My operations" / "הפעולות שלי"). Owner decisions and the code inventory:
[dev/design-my-operations.md](dev/design-my-operations.md) (the decisions at its end are binding; where its body
differs from this section, **this section wins**). Tables, settings with their reasons, state machine:
[data-model.md § [ops]](data-model.md#ops-my-operations). Process model, service API, file storage, ownership
split and test plan: [architecture.md § 18](architecture.md#18-my-operations-ops).

Rows marked **[ops-sched]** belong to the account preference "also show scheduled runs I configured", which the
owner **approved** (scheduled discovery profiles and scheduled reports only, OFF by default). They stay built so that
removing them would remove nothing else (architecture § 18.10 lists exactly what goes).

**What it is.** Every long action a user starts is **one operation** (one row, however many items): a discovery
scan, a backup of 4 000 devices, a bulk delete of 20 000 sensors, an audit export of 3 million rows. The top-bar
button "My operations" shows how many of the caller's operations run; its panel lists the running ones with their
progress and the finished ones with a link to the result. The list lives in the account (server), so it survives a
refresh and is the same on every computer. No feature toggle: always on (owner decision 1). The audit log is
unchanged: operations are not audit records, and every action writes exactly the audit rows it wrote before.

**Who sees what.** A user sees **only their own** operations, whatever the role (owner decision). Another user's
operation id answers **`404 not_found`** on every endpoint, exactly like an id that does not exist, so ids cannot be
probed. There is no endpoint that lists other users' operations (admins have the audit log). An operation started
with an API token belongs to the token's user: it appears in that user's panel and the token can read it.

### [ops] Types

```ts
type OperationState =
  | "queued"       // accepted, waiting for a slot (exports, the config backup queue)
  | "running"
  | "succeeded"    // every item done
  | "partial"      // finished, some items failed (failures_total > 0) and at least one succeeded
  | "failed"       // nothing useful was done, or the action failed as a whole
  | "cancelled"    // the owner cancelled it; what was already done stays done (counters say how much)
  | "interrupted"; // the server stopped or restarted while it ran; what was done stays done

type OperationKind =                      // the registry: § [ops] Kinds
  | "discovery.scan" | "topology.refresh" | "config_backup.run" | "ports.refresh"
  | "report.run" | "report.preview" | "report.resend" | "syslog.cleanup"
  | "assistant.template_walk" | "assistant.digest" | "assistant.incident_summary"
  | "discovery.import" | "sensors.bulk_impact" | "sensors.bulk_severity" | "sensors.bulk_event_noise"
  | "sensors.bulk_delete" | "sensors.create_many" | "event_rules.enable_many" | "tree.move"
  | "template.apply" | "alert_rule.existing_problems"
  | "export.audit_csv" | "export.config_zip" | "export.ports_csv" | "export.assistant_table";

type OperationUnit = "hosts" | "devices" | "sensors" | "items" | "rules" | "rows" | "subtrees";

type OperationErrorCode =
  | "restart"        // interrupted: found unfinished at startup (crash, kill, power loss)
  | "shutdown"       // interrupted: the server was stopped while it ran
  | "feature_off"    // the feature the work needs was turned off while it ran
  | "timeout"        // the subsystem's own time budget (topology refresh budget, assistant export timeout, ...)
  | "cap_reached"    // an AI cap (incident summaries per incident / per day, digest runs per day)
  | "target_gone"    // the target (device, rule, scan, group) was deleted before or while it ran
  | "conflict"       // the state changed under it (tree move: the plan is no longer valid; nothing was applied)
  | "export_space"   // an export limit was reached (exports_max_total_mb / exports_min_free_mb / file size)
  | "subsystem"      // the subsystem reported an error; `error` holds its (sanitized) text
  | "internal";      // unexpected error; details only in the server log

interface OperationTarget {
  type: "device" | "group" | "discovery_profile" | "discovery_scan" | "report" | "report_run" | "syslog_filter"
      | "alert_rule" | "incident" | "message";
  id: number | null;
  name: string | null;           // snapshot at start: the target may be renamed or deleted later
}

interface OperationResult {
  type: "discovery_scan" | "topology" | "config_backups" | "device" | "group" | "report_run" | "syslog_filter"
      | "template_walk" | "digest" | "incident" | "alert_rule";
  id: number | null;             // integer ids
  key: string | null;            // non-integer keys: digest day "2026-12-01"; device tab "ports" / "config" / "sensors"
  available: boolean;            // false: the result no longer exists or the caller may not open it
  reason: "gone" | "forbidden" | null;
}

interface OperationFile {        // export kinds only; null otherwise
  name: string;                  // the download file name (the same name the direct download uses)
  media_type: string;
  size: number | null;           // bytes; null while building
  state: "building" | "ready" | "expired" | "removed";   // removed: by an admin limit change or a missing file
  expires_at: string | null;     // ready: when the file is deleted (exports_retention_hours after it was ready)
}

interface Operation {
  id: number;
  kind: OperationKind;
  origin: "user" | "schedule";   // [ops-sched] "schedule": a scheduled run of something the caller configured
  params: Record<string, string | number | boolean | null>;   // per-kind whitelist (§ Kinds); never a secret
  target: OperationTarget | null;
  state: OperationState;
  progress: { done: number; total: number | null; unit: OperationUnit | null };  // total null = indeterminate
  counters: Record<string, number>;   // per-kind keys (§ Kinds), always integers, absent key = 0
  failures_total: number;        // exact number of failed items, also beyond operations_failure_details_max
  failures_stored: number;       // how many of them have details (GET …/failures); <= failures_total
  results_total: number;         // exact number of per-item results (kinds with results only, else 0)
  results_stored: number;        // how many are stored (GET …/results); <= results_total ("showing N of M")
  warnings: OperationWarning[];  // [ops] x [infra-S7] (1.9.0) non-blocking notices of the finished work; [] when none
  warnings_total: number;        // every warning; at most 200 are listed in `warnings`
  error_code: OperationErrorCode | null;
  error: string | null;          // sanitized, <= 1000 chars, often English device text: show with dir="auto"
  result: OperationResult | null;
  file: OperationFile | null;
  cancellable: boolean;          // the kind can be cancelled, it is queued/running, and the caller may cancel it now
  cancel_requested: boolean;
  rerun: boolean;                // "Run again" is offered (§ Kinds), it is finished, the caller may start the kind now
  created_at: string; started_at: string | null; updated_at: string; finished_at: string | null;
  seen: boolean;                 // finished and marked seen (running: always false)
  dismissed: boolean;            // hidden from the panel (still in the history until retention)
}

// [ops] x [infra-S7] (1.9.0 integration) A notice about work that was DONE (never a failure: the state is not
// changed by it). Written by the kind before it finishes; empty while queued / running. Never a secret.
interface OperationWarning {
  code: "vhost_credential_not_sent";   // the only code today; a client ignores a code it does not know
  message: string | null;        // sanitized English, <= 500 chars, dir="auto"; the UI words known codes itself
  params: Record<string, string | number | boolean | null>;   // per code: vhost_credential_not_sent -> {device_id, device}
}

interface OperationSummary {     // the caller's own operations
  running: number;               // state running
  queued: number;                // state queued
  unseen: number;                // finished, not seen, not dismissed
  unseen_failed: number;         // of those: failed or interrupted
  unseen_partial: number;        // of those: partial
}

interface OperationFailure {
  seq: number;                   // 1.. in the order they happened
  item: { type: string | null; id: number | null; name: string };   // e.g. {"type":"sensor","id":7,"name":"Gi1/0/3"}
  code: string;                  // machine code (the subsystem's error code, e.g. "unknown_template", "batch_failed")
  message: string | null;        // sanitized, <= 500 chars, dir="auto"
}

// Per-item RESULTS (not only failures), for the kinds whose old synchronous response listed items:
// template.apply and discovery.import (§ Item results). Other kinds have none (results_total 0).
interface OperationResultItem {
  seq: number;                   // 1.. in the order written (the order the old response listed them)
  outcome: string;               // per kind (§ Item results)
  item: { type: string | null; id: number | null; name: string };
  code: string | null;           // e.g. a skip reason ("exists", "not_applicable", …)
  message: string | null;        // sanitized, <= 500 chars, dir="auto"
  detail: Record<string, unknown>;   // only the kind's whitelisted keys (§ Item results); never a secret
}
```

`params`, `counters` and `progress.unit` are defined per kind in the registry below; a key not listed there never
appears. **Warnings** ([infra-S7] NL-V 5, the move warnings of api.md § tree-move "[infra-S7] warnings"): `tree.move`
writes one `vhost_credential_not_sent` per moved device (or device below a moved group) whose site-name (vhost)
checks will not send its now-authenticating `http_api` credential, exactly the list `POST /api/tree/move` answers;
`discovery.import` asks the same rule for the devices it created (a new device has no binding, so today: none). The
UI shows them with the move notice's words: one toast when the operation started in that screen finishes, a line in
the dialog that started it, and a line on the panel card and the history detail. `result.available` is computed per response with **one** batched query per `result.type` (never per row).

### [ops] Endpoints

All need a login (any role, `viewer` included) and act on the caller's own rows only. API tokens may use every
endpoint (the kind's own rules below can refuse a token: the assistant kinds need an interactive session, as today).

| Method & path | Request | Response |
|---|---|---|
| `GET /api/operations` | `view=active\|finished` (default `active`), `page`, `page_size` (1–1000, default 100) | page of `Operation` + `"summary": OperationSummary`. `active` = queued + running, newest first (`id` desc). `finished` = finished and **not dismissed**, by `finished_at` desc, `id` desc |
| `GET /api/operations/summary` | | `OperationSummary` |
| `GET /api/operations/history` | `state` csv, `kind` csv, `origin` csv [ops-sched], `from`, `to` (ISO, on `created_at`), `q` (≤ 200 chars: case-insensitive substring of `target.name`), `dismissed=include\|only\|exclude` (default `include`), `page`, `page_size` | page of `Operation`, every own row (also dismissed) newest first (`id` desc). Unknown values / `from` > `to` → `422 validation_error` (`loc ["query", <param>]`) |
| `GET /api/operations/{id}` | | `Operation` |
| `GET /api/operations/{id}/failures` | `page`, `page_size` | page of `OperationFailure` by `seq`; `total` = `failures_stored` (the `Operation` says how many more were counted) |
| `GET /api/operations/{id}/results` | `outcome` csv (the kind's outcomes; unknown → `422`), `page`, `page_size` | page of `OperationResultItem` by `seq`; `total` = stored rows matching the filter. Same owner / 404 rules as `/failures`; a kind without item results → an empty page. Available while running (what is done so far) |
| `POST /api/operations` | `OperationStart` | **202** `{"operation": Operation, "replayed": boolean}` — starts a kind that runs only as an operation (§ Starting) |
| `POST /api/operations/{id}/cancel` | — | **202** `Operation` (`cancel_requested: true`, or already `cancelled`). Again on a cancel already requested: 202, nothing more happens |
| `POST /api/operations/{id}/rerun` | — | **202** `{"operation": Operation}`: a **new** operation with the stored input (§ Run again) |
| `POST /api/operations/seen` | `{"ids": number[]}` (1–1000) **or** `{"finished_before": ISO}` | `{"summary": OperationSummary}`. Marks the caller's finished operations seen (ids that are running, foreign or unknown are ignored) |
| `POST /api/operations/dismiss` | `{"ids": number[]}` (1–1000) **or** `{"finished_before": ISO}` ("Clear finished") | `{"summary": OperationSummary, "dismissed": number}`. Only finished rows; running ones are ignored. A dismissed row is also seen |
| `GET /api/operations/{id}/file` | — | the export file (§ Exports) |
| `GET /api/operations/limits` | — | `OperationLimits` (below), any role: what the UI needs to offer the right choices |
| `POST /api/operations/estimate` | `{"kind": export kind, "params": object}` | `ExportEstimate` (§ Exports) |

Seen / dismiss are UI state: not audited, no `updated_at` change. Neither has a bulk ceiling beyond the 1000 ids of
one request; `finished_before` covers any number in one statement.

```ts
interface OperationLimits {
  sync: {                                  // the synchronous endpoints keep these ceilings (settings)
    sensor_bulk: number;                   // sensor_bulk_sync_max
    tree_move_devices: number;             // tree_move_sync_max_devices
    tree_move_groups: number;              // tree_move_sync_max_groups
    discovery_import: number;              // discovery_import_sync_max_items
  };
  exports: {
    direct_max_rows: { "export.audit_csv": number; "export.assistant_table": number };
    direct_max_devices: { "export.config_zip": number };
    retention_hours: number;               // exports_retention_hours
    usage: { used_mb: number; free_mb: number; max_total_mb: number; min_free_mb: number } | null;  // admins only
  };
}
```

#### [ops] Errors

| Status | `code` | When |
|---|---|---|
| 404 | `not_found` | unknown id, **or another user's id** (every `/api/operations/{id}…` endpoint) |
| 403 | `forbidden` | start / rerun / cancel / file download when the caller's role **now** lacks the kind's permission (§ Kinds), or an API token on a kind that needs a session |
| 409 | `feature_disabled` | start / rerun / file download of a kind whose feature is OFF (`details: [{"feature": …}]`, as every toggle) |
| 409 | `operation_finished` | cancel of a finished operation (`details: [{"state": …}]`) |
| 409 | `not_cancellable` | cancel of a kind that cannot be cancelled, or of a `tree.move` already committing |
| 409 | `not_rerunnable` | rerun of a kind without "Run again", or of one still running |
| 409 | `request_id_conflict` | `POST /api/operations`: the caller already used this `request_id` for another kind or other input (existing code, same meaning) |
| 409 | `operation_not_finished` | file download while the export is queued / running |
| 409 | `too_many_operations` | starting an operation (`POST /api/operations`, "Run again", **and every existing endpoint that creates one**, e.g. `POST /api/discovery/scans`) while the caller already has `operations_active_max_per_user` operations queued or running that they started (`details: [{"max": n, "active": n}]`). Checked before anything starts and before any row is written; scheduled runs ([ops-sched]) are neither counted nor refused; a `request_id` replay is answered as before, never refused. Applies to every role (admins too) and to API tokens (their user's count) |
| 409 | `export_space` | an export cannot start: `exports_max_total_mb` used up or less than `exports_min_free_mb` free (`details: [{"limit": "max_total_mb" \| "min_free_mb", "used_mb": n, "free_mb": n, "limit_mb": n}]`) |
| 410 | `export_expired` | file download after `file.expires_at` (also before the hourly cleanup deleted it) |
| 410 | `export_missing` | file download when the file is not on disk any more (restored database, deleted by hand) |
| 422 | `validation_error` | as everywhere; an unknown `kind` → `loc ["body","kind"]`; bad kind input → `loc ["body","params", …]` |

The kind's own errors of its old synchronous endpoint keep their status and code when they are checked at start
(§ Starting): e.g. `409 scan_running`, `409 rule_disabled`, `409 action_in_progress`, `422 too_many_problems`,
`400 group_cycle`, `409 cleanup_running`.

### [ops] Kinds

One registry (`netmon/operations/registry.py`) is the single definition; the frontend mirrors it in
`frontend/src/lib/operations.ts`. **Permission** is checked with the caller's role at the time of the action (start,
rerun, cancel, download, `result.available`); today every kind needs `admin` except `export.ports_csv` and
[1.10.0 search] `export.flow_records_csv`, `export.flow_conversations_csv` and `export.flow_exposure_csv` (any role).
**Session** = an interactive login is needed (API tokens get 403), as the assistant endpoints require today.
**Own screen** = where the completion toast is not shown (§ UI, architecture § 18.8): a route, or "dialog" (the
dialog that started it, while it is open).

| Kind | Started by | `params` (whitelist) | `target` | Unit / total | `counters` | `result` → route | Cancel | Run again | Permission / feature | Own screen |
|---|---|---|---|---|---|---|---|---|---|---|
| `discovery.scan` | `POST /api/discovery/scans`, `POST /api/discovery/profiles/{id}/run`; [ops-sched] a scheduled profile run | `profile_name` (or null), `hosts` | `discovery_profile` or null | hosts / total hosts | `found`, `new` | `discovery_scan` id → `/discovery/scans/:id` | yes (the scan's cancel) | profile scans only (`POST /api/discovery/profiles/{id}/run`) | admin | `/discovery/scans/:id` |
| `topology.refresh` | `POST /api/topology/refresh` | — | null | devices / SNMP devices to walk (null until known) | `ok`, `failed`, `links` | `topology` → `/topology` | no | yes | admin | `/topology` |
| `config_backup.run` | `POST /api/config-backups/run`, `POST /api/devices/{id}/config/backup` | `device_count` | `device` when 1 device, else null | devices / eligible devices | `ok`, `failed`, `skipped` (not eligible) | 1 device: `device` id key `config` → `/devices/:id?tab=config`; else `config_backups` → `/config-backups` | no | yes | admin, `config_backup` | the result route |
| `ports.refresh` | `POST /api/devices/{id}/ports/refresh` | — | `device` | none (indeterminate) | — | `device` key `ports` → `/devices/:id?tab=ports` | no | yes | admin | the result route |
| `report.run` | `POST /api/reports/{id}/run`; [ops-sched] a scheduled run | `report_name`, `send`, `period_start`, `period_end` | `report` | none | `deliveries_ok`, `deliveries_failed` | `report_run` id → `/reports/runs/:id` | no | yes (same period and `send`) | admin, `reports` | the result route |
| `report.preview` | `POST /api/reports/preview` | `period_start`, `period_end` | null | none | — | `report_run` → `/reports/runs/:id` | no | no | admin, `reports` | the result route |
| `report.resend` | `POST /api/reports/runs/{id}/resend` | `report_name`, `targets` (count) | `report_run` | none | `deliveries_ok`, `deliveries_failed` | `report_run` → `/reports/runs/:id` | no | no | admin, `reports` | the result route |
| `syslog.cleanup` | `POST /api/syslog-filters/{id}/cleanup` | `rule_name`, `action`, `keep_n`, `until` | `syslog_filter` | rows / `expected` (done may pass it: the bar is clamped, the number is exact) | `deleted` | `syslog_filter` id → `/logs?tab=protection` | **yes (new)**: between batches; rows deleted stay deleted | no | admin, `syslog` | `/logs?tab=protection` |
| `assistant.template_walk` | `POST /api/assistant/template-drafts/walks` | `device_name`, `subtrees` (count) | `device` | subtrees / subtrees | `varbinds` | `template_walk` id → `/templates?walk=:id` | yes (the walk's cancel) | no | admin + session, `ai_template_drafts` | `/templates?walk=:id` |
| `assistant.digest` | `POST /api/assistant/digests/{day}/run` | `day`, `send` | null | none | — | `digest` key day → `/assistant/digests/:day` | no | no | admin + session, `ai_syslog_digest` | the result route |
| `assistant.incident_summary` | `POST /api/incidents/{id}/summarize` | — | `incident` | none | — | `incident` id → `/incidents/:id` | no | no | admin + session, `ai_correlation` | the result route |
| `discovery.import` | `POST /api/operations` | `scan_id`, `group_name`, `items` (count) | `discovery_scan` | hosts / items | `created`, `failed`, `not_started` | `group` id → `/groups/:id` | yes: items not started are skipped | no | admin | `/discovery/scans/:id`, dialog |
| `sensors.bulk_impact` | `POST /api/operations` | `impact`, `sensors` (count) | null | sensors / ids | `updated`, `unchanged`, `gone`, `not_started` | null | yes (between batches) | yes | admin | dialog |
| `sensors.bulk_severity` | `POST /api/operations` | `severity_down`, `severity_warning` (only the keys sent; `null` = cleared), `sensors` | null | sensors / ids | as bulk_impact | null | yes | yes | admin | dialog |
| `sensors.bulk_event_noise` | `POST /api/operations` | the `event_noise` keys sent (`debounce`, `flap`, `debounce_polls`, `debounce_min_s`), `sensors` | null | sensors / ids | as bulk_impact + `skipped_passive` | null | yes | yes | admin | dialog |
| `sensors.bulk_delete` | `POST /api/operations` | `sensors` | null | sensors / ids | `deleted`, `gone`, `not_started` | null | yes | yes (deleted ones count as `gone`) | admin | dialog |
| `sensors.create_many` | `POST /api/operations` | `type`, `sensors` (count) | `device` | sensors / items | `created`, `failed`, `not_started` | `device` key `sensors` → `/devices/:id?tab=sensors` | yes | no | admin | dialog |
| `event_rules.enable_many` | `POST /api/operations` | `rules` (count), `enabled` | null | rules / ids | `updated`, `unchanged`, `gone` | null | no | no | admin, `traps` or `syslog` | dialog |
| `tree.move` | `POST /api/operations` | `devices`, `groups` (counts), `target_group_name` | `group` (target) or null (top level) | items / devices + groups | `moved_devices`, `moved_groups`, `skipped` | `group` id → `/groups/:id` (null target: none) | yes until the commit starts | yes | admin | dialog |
| `template.apply` | `POST /api/operations` | `template_id`, `template_name`, `interfaces` (`important`\|`none`\|`all`\|count), `remove` (count) | `device` | none | `created`, `exists`, `skipped`, `removed`, `kept_important` | `device` key `sensors` → `/devices/:id?tab=sensors` | no | yes | admin | dialog |
| `alert_rule.existing_problems` | `POST /api/operations` | `rule_name`, `action` (`summary`\|`notify`) | `alert_rule` | none | `messages_sent`, `messages_failed` (summary) / `notifications` (notify) | `alert_rule` id → `/notifications?tab=rules&rule=:id` | no | no | admin | dialog |
| `export.audit_csv` | `POST /api/operations` | the filter keys sent (`since`, `until`, `actor`, `action`, `entity_type`, `entity_id`, `device_id`, `ip`) | null | rows / matching rows | `rows` | file | yes | yes | admin, `audit` | none |
| `export.config_zip` | `POST /api/operations` | `group_name` (or null = all) | `group` or null | devices / devices with a stored version | `devices` | file | yes | yes | admin, `config_backup` | none |
| `export.ports_csv` | `POST /api/operations` | — | `device` | rows / none | `rows` | file | yes | yes | **any role** | none |
| `export.assistant_table` | `POST /api/operations` | `source` (`data`\|`shown`), `format` (`xlsx`\|`csv`) | `message` | rows / none | `rows`, `capped` (0/1) | file | yes | yes | admin + session, `assistant` | none |
| `export.flow_records_csv` | `POST /api/operations` | `filter`, `since`, `until`, `action`, `symmetric` | null | rows / none | `rows`, `truncated` (0/1) | file | yes (between pages) | no | **any role**, `aws_flow_logs` | none (like `export.audit_csv`: the finish toast with Download also shows on `/flows`) |
| `export.flow_conversations_csv` | `POST /api/operations` | `filter`, `since`, `until`, `exporter_id` | null | rows / none | `rows`, `truncated` (0/1) | file | yes (between pages) | no | **any role**, `flows` + setting `flows_device_search_enabled` | none (the finish toast with Download also shows on `/flows`) |
| `export.flow_exposure_csv` | `POST /api/operations` | `filter`, `since`, `until`, `action` | null | rows / none | `rows`, `truncated` (0/1) | file | yes (between pages) | no | **any role**, `aws_flow_logs` + setting `flows_exposure_enabled` | none (the finish toast with Download also shows on `/flows`) |

The existing endpoints in "Started by" are **unchanged** apart from one additive field: their 202 / 200 body gains
`operation_id: number | null` (null only when the operation record could not be written: the work runs anyway, as
before; architecture § 18.4). Their other frames (`discovery.progress`, `topology.refresh`, `report.run`,
`config_backup.update`, `ports.updated`, `digest.ready`, …) are unchanged, and every screen keeps using them.
`PortsRefreshResponse` gains `operation_id`.

### [ops] Starting a kind that runs only as an operation (`POST /api/operations`)

```ts
interface OperationStart {
  kind: OperationKind;          // the kinds whose "Started by" is POST /api/operations
  request_id: string;           // UUID chosen by the client per user action (idempotency)
  params: object;               // the kind's input, below
}
```

| Kind | `params` (input) | Same checks and errors as |
|---|---|---|
| `discovery.import` | `ImportRequest` (`group_id`, `items`) + `scan_id`; **no item ceiling** | `POST /api/discovery/scans/{id}/import` |
| `sensors.bulk_impact` | `BulkImpactIn` | `POST /api/sensors/bulk-impact` |
| `sensors.bulk_severity` | `BulkSeverityIn` | `POST /api/sensors/bulk-severity` |
| `sensors.bulk_event_noise` | `BulkEventNoiseIn` | `POST /api/sensors/bulk-event-noise` |
| `sensors.bulk_delete` | `BulkDeleteIn` | `POST /api/sensors/bulk-delete` |
| `sensors.create_many` | `{device_id, items: SensorCreate-without-device_id[]}` (1+ items), `type` of every item `snmp_interface` or `snmp_disk` (their configs hold no secret) | `POST /api/sensors` per item |
| `event_rules.enable_many` | `{rule_ids: number[] (1+), enabled: boolean}` | `PATCH /api/event-rules/{id}` `{enabled}` per item |
| `tree.move` | `TreeMoveIn` | `POST /api/tree/move` |
| `template.apply` | `ApplyTemplateRequest` + `device_id` | `POST /api/devices/{id}/apply-template` |
| `alert_rule.existing_problems` | `{rule_id, action, confirm_flood, expected_messages}`; the top-level `request_id` is the action's `request_id` | `POST /api/alert-rules/{id}/existing-problems` |
| `export.audit_csv` | the `GET /api/audit/export.csv` query as an object | that endpoint |
| `export.config_zip` | `{group_id: number \| null}` | `GET /api/config-backups/export.zip` |
| `export.ports_csv` | `{device_id}` | `GET /api/devices/{id}/ports.csv` |
| `export.assistant_table` | `{source: "data", message_id, seq, format}` or `{source: "shown", message_id, index, format}` | the two `GET /api/assistant/…` table endpoints |

Rules for every kind here:

- **Checks first, then the operation.** Everything the old endpoint answers with a 4xx **before doing any work**
  (validation, unknown ids → `422` naming them, unknown template, scan still running, rule disabled, flood
  confirmation, group cycle, feature, role) is checked in this request and answered the same way (`loc` under
  `["body","params", …]`); the operation row is created only after the checks pass. So a request that the old
  endpoint refused never leaves an operation behind.
- **No item ceiling.** The ids / items lists have no maximum here; the request body limit
  (`NETMON_MAX_BODY_BYTES`, default 2 MiB ≈ 250 000 ids) is the only bound, and it is a setting.
- **Idempotency.** `(caller, request_id)` is unique. The same `request_id` again with the same `kind` and `params`
  → `202` with the existing operation and `replayed: true` (nothing new starts, whatever its state). With another
  kind or other params → `409 request_id_conflict`. A `request_id` is remembered as long as its operation row
  (`operations_retention_days`).
- **Audit.** Exactly the rows the old endpoint writes, with the starting user as the actor (the audit context of
  the start request, kept for the whole operation): one `sensor.update` / `sensor.delete` / `sensor.create` /
  `device.move` / `group.move` / `event_rule.update` row per changed item, `discovery.import` once at the end,
  `config.export` / `assistant.export` once when the file is ready. Cancel, seen, dismiss: no audit row.
- **Sizes, transactions, partial failure, cancel** per kind: architecture § 18.6.

#### [ops] The synchronous endpoints stay (backward compatibility)

`POST /api/sensors/bulk-impact|bulk-severity|bulk-event-noise|bulk-delete`, `POST /api/tree/move`,
`POST /api/discovery/scans/{id}/import`, `POST /api/devices/{id}/apply-template`,
`POST /api/alert-rules/{id}/existing-problems` and the per-item `POST /api/sensors` / `PATCH /api/event-rules/{id}`
keep their request, response, transactions and errors **unchanged**. Only their former hard-coded ceilings became
settings (§ [ops] Settings keys), with the old values as defaults, so nothing changes for an API client until an
admin changes a setting. Above the ceiling they answer as before, `422 validation_error` with the same `loc`
(`["body","sensor_ids"]`, `["body","device_ids"]`, `["body","group_ids"]`, `["body","items"]`); the `details` entry
gains `max` (the setting) and `use_kind` (the operation kind that has no ceiling), so a client can switch:

```json
{"error":{"code":"validation_error","message":"At most 1000 sensors per request; use POST /api/operations (kind sensors.bulk_delete) for more",
  "details":[{"loc":["body","sensor_ids"],"msg":"at most 1000 items","max":1000,"use_kind":"sensors.bulk_delete"}]}}
```

The web UI uses the operation kinds for these actions (architecture § 18.8): the dialog shows the live progress and
the result, and "Continue in background" closes it while the work goes on.

### [ops] Item results (`template.apply`, `discovery.import`)

The synchronous responses of these two actions listed every item, and their screens show those lists. The
operation keeps the same lists as **result items** (table `operation_results`), so the dialog, the scan page and the
history detail show exactly what the old screens showed (owner rule: nothing removed silently). Stored up to
`operations_result_details_max` per operation (default 10 000; `results_total` exact; above it the UI says "showing
N of M"). `detail` holds only the keys listed here (registry `result_detail_keys`); the service drops any other key.
Never a credential, community, key or password: for an import only *whether* and *how* a credential was saved
(mode, profile id and name) is stored.

**`template.apply`** — one item per entry of the old `ApplyTemplateResult` lists, written in this order
(`seq`): `created`, `replaced`, `removed`, `kept_important`, `skipped`. The old result is rebuilt as
`{device_id: target.id, template_id: params.template_id, created, skipped, removed, replaced, kept_important}`:

| `outcome` | `item` | `code` | `message` | `detail` keys | old field |
|---|---|---|---|---|---|
| `created` | `{type:"sensor", id: sensor_id, name}` | null | null | `type` (sensor type) | `created[]` `{sensor_id, name, type}` |
| `replaced` | `{type:"sensor", id: sensor_id, name}` | null | null | `type` | `replaced[]` `{sensor_id, name, type}` |
| `removed` | `{type:"sensor", id: sensor_id, name}` | null | null | — | `removed[]` `{sensor_id, name}` |
| `kept_important` | `{type:"sensor", id: sensor_id, name}` | null | null | — | `kept_important[]` `{sensor_id, name}` |
| `skipped` | `{type:"sensor", id: null, name}` | the `SkipReason` (`exists`, `not_applicable`, …) | the skip message (sanitized) | `type` | `skipped[]` `{name, type, reason, message}` |

**`discovery.import`** — one item per imported host (`created`), per refused host (`failed`, which is also a
failure row as before) and per host not started after a cancel (`not_started`). The old `ImportResponse` is rebuilt
as `{created: [...], errors: [...]}` (`not_started` rows are shown as "not imported: cancelled"):

| `outcome` | `item` | `code` | `message` | `detail` keys | old field |
|---|---|---|---|---|---|
| `created` | `{type:"device", id: device_id, name: device_name}` | null | null | `result_id`, `ip`, `template_id`, `sensors_created` (int), `sensors_skipped` (list of `{name, type, reason, message}`, at most 200 entries, message sanitized), `sensors_skipped_total` (int, exact), `snmp_mode`, `snmp_profile_id`, `snmp_profile_name`, `ssh_mode`, `ssh_profile_id`, `ssh_profile_name` (`*_mode`: `CredentialMode` or null; names are profile names, never credential values) | `created[]` (+ the profile names the screen read from the scan results) |
| `failed` | `{type:"discovery_result", id: result_id, name: ip}` | the importer's code (`not_found`, `device_exists`, `internal_error`) | the importer's message | `result_id`, `ip`, `device_id` (the existing device for `device_exists`, else null) | `errors[]` `{result_id, code, message, device_id}` |
| `not_started` | `{type:"discovery_result", id: result_id, name: ip}` | `cancelled` | null | `result_id`, `ip` | — (new: cancel) |

### [ops] Run again (`POST /api/operations/{id}/rerun`)

Offered (`rerun: true`) for the kinds marked "yes", when the operation is finished (any finished state) and the
caller may start the kind now. It starts a **new** operation from the stored input (never shown in the API; see
data-model `operations.input`) through the same start path as the original (same checks, same audit rows, same
errors, e.g. `409 scan_running`). The new operation is independent (its own id, state and counters). Bulk kinds are
idempotent: items already changed count as `unchanged`, deleted ones as `gone`. `discovery.scan` reruns only a
profile scan (an ad-hoc scan's credentials are not kept for a rerun).

### [ops] Exports

Owner decision 2c: the exports become **background exports** with a download link in the panel. The direct
downloads **stay** (the user keeps the choice, owner rule "always give the user all the options"):

| Export | Direct endpoint (unchanged path) | Direct limit (setting) | Above the limit, direct | Background kind |
|---|---|---|---|---|
| Audit log CSV | `GET /api/audit/export.csv` | `audit_export_direct_max_rows` (100 000) | the first N rows and `X-Netmon-Truncated: true` (as before) | `export.audit_csv`: every row |
| Config ZIP | `GET /api/config-backups/export.zip` | `config_export_direct_max_devices` (2 000) | the first N devices and **new** `X-Netmon-Truncated: true` (before: silently cut) | `export.config_zip`: every device |
| Ports CSV | `GET /api/devices/{id}/ports.csv` | none (one device; it never had a limit) | — | `export.ports_csv` |
| Assistant tables | `GET /api/assistant/tables/{message_id}/{seq}`, `GET /api/assistant/messages/{message_id}/tables/{index}` | `assistant_export_direct_max_rows` (5 000) | capped and `X-Netmon-Truncated: true` (as before; the chat already shows it) | `export.assistant_table`: up to `exports_assistant_max_rows` (the tool's result is built in memory), `capped` said in the counters and in the file as today |

`POST /api/operations/estimate` tells the UI before it offers the choice:

```ts
interface ExportEstimate {
  rows: number | null;       // rows (devices for config_zip) the export would hold now; null = cannot be known before it runs (assistant data tables)
  direct_max: number | null; // the direct limit; null = no limit
  direct: boolean;           // the direct download would hold everything (rows !== null && (direct_max === null || rows <= direct_max))
}
```

It runs the same checks as the start (permission, feature, filter validation) and at most one bounded count
(`count(*)` with `LIMIT direct_max + 1`, so a huge table costs no more than the limit).

**Background file.** `GET /api/operations/{id}/file`: owner only (404 otherwise); the kind's permission and feature
are checked again **now** (a user demoted to viewer since gets `403`); `409 operation_not_finished` while it builds;
`410 export_expired` / `410 export_missing`. Response `200`, the file streamed from disk (bounded memory), headers
`Content-Disposition: attachment; filename="<file.name>"` (+ RFC 5987 `filename*` for non-ASCII), `Content-Type:
<file.media_type>`, `Content-Length`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`. A download is
not audited (the export was audited when it was made, like the direct path). A file may be downloaded any number of
times until it expires. The content and file name are exactly what the direct download would give for the same
input (same columns, BOM, formula guard, masking, redaction, sheet direction), only complete.

### [ops] WebSocket

All three go **only to the owner's sockets** (`Hub.send_to_user`), never broadcast.

| type | data | When |
|---|---|---|
| `operation.update` | `{"id": 812, "operation": Operation}` | at start, at every state change (immediately), at `cancel_requested`, and while it runs on progress, at most once per `operations_frame_interval_ms` per operation (the latest values; the last change is always sent within one interval) |
| `operations.summary` | `{"user_id": 5, "summary": OperationSummary}` | after a start, a state change, seen, dismiss (computed at most once per user per `operations_frame_interval_ms`; the latest wins) |
| `operation.removed` | `{"ids": number[] \| null, "finished_before": ISO \| null}` | dismiss / "Clear finished": drop those ids, or every finished operation with `finished_at <= finished_before`, from the panel lists (the history keeps them, `dismissed: true`) |
| `operations.seen` | `{"ids": number[] \| null, "finished_before": ISO \| null}` | seen from any browser of the user: set `seen: true` on those |

- **Coalescing ([ws-burst]).** `COALESCE_KEYS` gains `"operation.update": "id"` and `"operations.summary":
  "user_id"`. Both carry the whole latest state, so a slow socket keeps one waiting frame per operation and one
  summary. The top-level `id` / `user_id` exist so the existing `Frame` code works unchanged. `operation.removed`
  and `operations.seen` are events (never coalesced, never reordered). The summary is its own frame (not a field of
  `operation.update`) because a progress frame replacing a state-change frame in the outbox would otherwise drop the
  summary it carried.
- **Reconnect / `resync`.** The client refetches the operations queries like every live query (they are not in
  `NOT_LIVE`, `frontend/src/lib/liveResync.ts`). Finishes learned from a refetch show no toast (the dot and the
  panel show them).
- Retention deletes send no frame (rows that old are not in any open panel page).

### [ops] Settings keys (`GET/PUT /api/settings`, admin)

Out of range → `422 validation_error`. A change applies at once (the running service, the next request); the old
hard-coded values are the defaults, so an upgrade changes nothing. Reasons and notes: [data-model.md § [ops]
Settings keys](data-model.md#ops-settings-keys).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `operations_retention_days` | int 1–3650 | `30` | finished operations (and their failure details) are deleted after this many days; running ones never |
| `operations_flush_interval_s` | int 1–60 | `2` | live progress is written to the database at this interval (one statement for all operations) |
| `operations_frame_interval_ms` | int 100–10000 | `500` | fastest progress frame per operation, and fastest summary frame per user |
| `operations_failure_details_max` | int 0–1000000 | `1000` | failed items stored with their details per operation; the count stays exact |
| `operations_result_details_max` | int 0–1000000 | `10000` | per-item results stored per operation (§ Item results); `results_total` stays exact and the UI says "showing N of M" |
| `operations_sensor_batch_size` | int 10–10000 | `1000` | sensors per transaction in the bulk sensor kinds |
| `operations_active_max_per_user` | int 0–100000 | `20` | operations one user may have queued + running at once (those they started; scheduled runs not counted); more → `409 too_many_operations`; `0` = no limit |
| `sensor_bulk_sync_max` | int 1–100000 | `1000` | ids per request of the four synchronous bulk sensor endpoints (was fixed 1000) |
| `tree_move_sync_max_devices` | int 1–1000000 | `5000` | devices per `POST /api/tree/move` (was fixed 5000) |
| `tree_move_sync_max_groups` | int 1–1000000 | `1000` | groups per `POST /api/tree/move` (was fixed 1000) |
| `discovery_import_sync_max_items` | int 1–100000 | `256` | items per `POST /api/discovery/scans/{id}/import` (was fixed 256) |
| `discovery_keep_scans` | int 1–100000 | `200` | finished discovery scans kept (was fixed 20; owner decision: 200, so "Open result" links in My operations stay valid for about 30 days of typical scanning; lower it to save space); older ones are deleted after each scan |
| `existing_problems_notify_max` | int 0–1000000 | `10000` | existing problems option "notify" writes at most this many rows, else `422 too_many_problems` (was fixed 10 000); `0` = no limit |
| `audit_export_direct_max_rows` | int 1000–10000000 | `100000` | rows of the direct audit CSV (was fixed 100 000) |
| `config_export_direct_max_devices` | int 1–10000 | `2000` | devices of the direct config ZIP (was fixed 2 000); built in memory, so the max is the measured safe size (data-model.md § [ops] settings); more devices: the background `export.config_zip` |
| `assistant_export_direct_max_rows` | int 100–100000 | `5000` | rows of a direct assistant table file (was fixed 5 000) |
| `exports_assistant_max_rows` | int 1000–10000000 | `100000` | rows of a background assistant data table |
| `exports_assistant_timeout_s` | int 10–3600 | `300` | time for re-running the assistant tool of a background data table (direct: 30 s, unchanged) |
| `exports_retention_hours` | int 1–8760 | `72` | a background export file is deleted this long after it was ready (the operation row stays: "expired") |
| `exports_max_total_mb` | int 10–10000000 | `5120` | all export files together; an export that would pass it fails (`export_space`) and new ones are refused |
| `exports_min_free_mb` | int 0–10000000 | `1024` | free disk space below this stops exports the same way; `0` = no check |
| `exports_concurrency` | int 1–16 | `2` | background exports built at the same time; more wait as `queued` |

### [ops] Account preferences (`PATCH /api/auth/me` `preferences`; [prefs] rules)

| Key | Value | UI default (absent) | Meaning |
|---|---|---|---|
| `operations.toast` | `"all"` \| `"failures"` \| `"off"` | `"all"` | completion toast: every completion; only failed / partial / interrupted; none |
| `operations.toast_own_screen` | boolean | `false` | also show the toast while the operation's own screen (or its dialog) is open |
| `exports.mode` | `"direct"` \| `"background"` | `"direct"` | the preselected choice of the export buttons (direct when the estimate allows it) |
| `operations.scheduled` [ops-sched] | boolean | `false` | also record and show scheduled runs of discovery profiles and reports whose schedule I saved last |

### [ops] Audit
No new audit action. The settings keys are audited as `settings.update`. Operation starts audit what the
action audited before (above); cancel (panel or old endpoint), seen, dismiss and downloads are not audited (the
existing cancel endpoints do not audit today either: `POST /api/discovery/scans/{id}/cancel` writes no row).

---

## [teams-T] Teams

Infrastructure line, slice T. Membership only: a team grants nothing yet; it owns and shares dashboards
([dash-D1]). Tables, what is built now and what waits for scoped permissions, the login refresh:
[data-model.md § [teams-T]](data-model.md#teams-t-teams-membership-only-infrastructure-line-slice-t). Feature
`user_teams` (`feature_user_teams_enabled`), **OFF by default**: every endpoint below except `GET /api/teams/mine` answers
`409 feature_disabled` while OFF (`/mine` answers `200 {"items": []}`, so the dashboard UI needs no special case).

### [teams-T] Types

```ts
type TeamSource = "local" | "ldap" | "oidc";
type Team = {
  id: number; name: string; description: string; source: TeamSource;
  directory_ref: string | null;          // DN (ldap) or claim value (oidc); null for local
  directory_sid: string | null;          // ldap objectSid when known
  directory_missing: boolean;            // binding suspended: group not found / SID changed (re-save to re-bind)
  last_directory_check_at: string | null;
  member_count: number;                  // active users only
  dashboard_count: number;               // [dash-D1] team dashboards (0 while the builder was never used)
  created_at: string; updated_at: string };
type TeamMember = { user_id: number; username: string; display_name: string | null; source: "local" | "ldap" | "oidc";
  is_active: boolean; origin: "manual" | "directory"; synced_at: string | null };
type TeamRef = { id: number; name: string };
```

`outside_visibility` and `allowed_cidrs` (data-model) are not part of the API in this slice.

### [teams-T] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/teams` | admin (feature `user_teams` ON; OFF → `409 feature_disabled`, `details: [{"feature": "user_teams"}]`) | Query `q` (substring of the name, case-insensitive), `source` | `{"items": Team[]}` sorted by `lower(name)` (no paging: teams are few; the list is bounded by what admins create) |
| `POST /api/teams` | admin | `{"name": "Server team", "description": "", "source": "ldap", "directory_ref": "CN=Srv,OU=Groups,DC=example,DC=net"}` | `201 Team`. `409 conflict` (`details: [{"field": "name"}]`); `422` (`directory_ref` missing for ldap / oidc, present for local; > 1024 characters). For `ldap` the DN is resolved once (objectSid read); an unresolvable DN still saves with `directory_missing: true` and a warning in the UI. Audit `team.create` |
| `GET /api/teams/{id}` | admin | — | `Team` |
| `PATCH /api/teams/{id}` | admin | subset of `name`, `description`, `directory_ref` (`source` only with its current value, else `422`) | `Team`. A changed `directory_ref` re-resolves the SID and clears `directory_missing`; saving the unchanged `directory_ref` also re-binds (the "re-save" of a suspended team). Audit `team.update` |
| `DELETE /api/teams/{id}` | admin | Query `dashboards` = `delete` \| `personal` (required when the team owns dashboards) | `204`. With dashboards and no `dashboards` param → `409 team_has_dashboards` (`details: [{"count": 3}]`). `personal`: each dashboard becomes the personal dashboard of its creator (creator deleted or inactive → of the acting admin). Audit `team.delete` (+ `dashboard.transfer` / `dashboard.delete` per dashboard) |
| `GET /api/teams/{id}/members` | admin | — | `{"items": TeamMember[]}` sorted by username |
| `PUT /api/teams/{id}/members` | admin | `{"user_ids": [3, 7]}` — the complete manual list (≤ 10 000 ids) | `{"items": TeamMember[]}`. Directory team → `409 team_directory_managed`; unknown user id → `422` (`loc: ["body","user_ids",i]`). Audit `team.member_add` / `team.member_remove` (one row each, `changes: {"user_ids": [old, new]}`) |
| `POST /api/teams/{id}/directory-test` | admin | `{"username": "jdoe"}` | `200 {"member": true, "user_found": true, "group_found": true, "detail": "nested membership via CN=…"}` — LDAP: the same nested test as at login, with the bind account; OIDC: `422 directory_test_unsupported` (claims exist only in a sign-in). Read-only; nothing stored except `last_directory_check_at` / `directory_missing` of the team |
| `GET /api/teams/mine` | viewer | — | `{"items": TeamRef[]}` — the caller's teams (any origin), sorted by name. Used by the dashboard owner picker |

### [teams-T] Permissions

| Action | viewer | admin |
|---|---|---|
| See the Teams tab, teams, members; create / edit / delete teams; manual members; directory test | no (`403`; tab hidden) | yes |
| See own team names (`/api/teams/mine`) | yes | yes |

API tokens: allowed on `/api/teams*` with the 2b-3 rules (effective role).

### [teams-T] Errors

| Status | Code | When |
|---|---|---|
| 409 | `team_directory_managed` | manual member edit of an `ldap` / `oidc` team |
| 409 | `team_has_dashboards` | team delete without the `dashboards` choice while it owns dashboards |
| 422 | `directory_test_unsupported` | directory test of an `oidc` or `local` team |

### [teams-T] Audit, WebSocket

Audit (feature `audit`): `team.create`, `team.update`, `team.delete`, `team.member_add`, `team.member_remove`,
`team.member_sync` (actor = the signing-in user; `changes: {"added": [team ids], "removed": [team ids]}` or
`{"overage": true}`). Names are scoped-permissions § 8.4's.

WebSocket: `config.changed` gains entity `"team"` (admins only). A user's own membership change is not pushed (the
dashboard list is refetched on focus and on `config.changed` entity `dashboard`).

---

## [dash-D1] Dashboard builder

**Turning the toggles on** (`dashboards`, `user_teams`, and later the `infra_*` toggles): Settings › Features gains a
section **"Dashboards, cloud and server collectors"** with one switch per toggle, OFF by default, written through
`PUT /api/settings` (`feature_<name>_enabled`) and readable by every user in `GET /api/settings/public` `features`
(the backend registry already lists them). The section is rendered by an infrastructure component from its own list
(`INFRA_FEATURE_NAMES`), not by adding to the network line's `FEATURE_NAMES`; the network rows, their order and their
i18n keys do not change. Until the `infra` branch is merged into a release, none of this exists on the network
branches; after the merge the section appears with every switch OFF and nothing else on the Settings page moves.
Tasks D1-B9 / D1-F12 (architecture § IT.4.1).

Infrastructure line, slice D1 (design infra-monitoring.md § 5). Personal, team and shared dashboards over today's
sensors, devices and groups; the built-in read-only **Overview** = today's home page; kiosk rotation; a server-side
WebSocket subscription. Data model and the definition document (every field, validation rule and error code):
[data-model.md § [dash-D1]](data-model.md#dash-d1-dashboard-builder-infrastructure-line-slice-d1). Frontend contract:
architecture.md § IT.2. Feature `dashboards` (`feature_dashboards_enabled`), **OFF by default**: every
`/api/dashboards*` endpoint answers `409 feature_disabled` while OFF.

### [dash-D1] OFF is today

With `dashboards` OFF (default, also after the upgrade) the product behaves exactly as 1.8.0: `/` is today's page
(the unchanged component), `GET /api/dashboard` is byte-identical, kiosks show their fixed widgets, every socket
receives every message. Additive, always-present fields that OFF leaves `null` / empty: `KioskScreen.dashboards`
(`[]`), `KioskScreen.rotation_s` (30), `KioskScreen.display` (`"fit"`), `KioskScreen.viewport` (`null`),
`KioskView.rotation` / `KioskView.dashboard` (`null`), the `subscribed`
message's new keys. How it is proved: the existing suite (backend both modes, E2E 59-noc, home-page and preference
specs) passes unchanged at the new head; a golden test compares `GET /api/dashboard` before and after the refactor
of task D1-B5; `tests/e2e/specs/i01-dash-off.spec.ts` checks `/`, the menu, `/dashboards` (feature-off page) and a
kiosk with rotation rows stored but the feature OFF, in he and en, desktop and phone (architecture § IT.4.1, D1-Q1).

### [dash-D1] Types

```ts
// Mirror of the definition document (data-model § [dash-D1] Definition); the API returns the normalised form.
type L10n = { en: string; he: string };
type DashScope = { group_id: number } | { device_id: number } | { var: string } | { binding_id: number };
type DashBinding =
  | { sensor: { sensor_id: number; channel: string | null } }       // sensor_id 0 = unresolved import reference
  | { series: { sensor_id: number; channel: string }[] }
  | { selector: { of: "sensors" | "devices" | "groups"; scope: DashScope | null; sensor_types: string[];
                  name_regex: string | null; status: Status[]; channel: string | null; template: string | null } }
  | { builtin: { block: BuiltinBlock; scope: { group_id: number } | null } }
  | { view: { template: string; view: string; scope: DashScope } }                            // [infra-F0]
  | { template_sensor: { template: string; sensor: string; channel: string | null; scope: DashScope } };  // [infra-F0]
type WidgetType = "value" | "gauge" | "status_grid" | "status_list" | "table" | "chart" | "top_n" | "text" | "builtin";
type BuiltinBlock = "home_header" | "home_map" | "quick_actions" | "status_counts" | "maintenance_banner"
  | "ai_incidents" | "problems" | "acknowledged" | "unreachable" | "screens_nav" | "recent_events"
  | "group_tiles" | "topology_map";
type DashWidget = { id: string; type: WidgetType; x: number; y: number; w: number; h: number;
  title: string | L10n | null; bind: DashBinding | null; options: Record<string, unknown> };   // options per type: data-model
type DashVariable = { key: string; type: "device" | "group" | "binding"; label: string | L10n;
  default: number | null; filter: Record<string, unknown> };
type DashboardDefinition = { schema: 1; variables: DashVariable[]; widgets: DashWidget[];
  mobile: { order: string[] | null; heights: Record<string, number> } };

type DashboardOwner =
  | { kind: "personal"; user_id: number }            // only ever the caller's own (others' personal dashboards are never returned)
  | { kind: "team"; team_id: number; team_name: string }
  | { kind: "builtin"; key: "overview" };
type DashboardSource =
  | { kind: "template"; template: string; template_version: number; dashboard: string;
      newer_version: number | null }                 // [infra-F0] "the template has a newer dashboard"
  | { kind: "import"; file_name: string; imported_at: string }
  | { kind: "duplicate"; dashboard_id: number; revision: number };
type DashboardRights = { can_edit: boolean; can_delete: boolean; can_share: boolean;   // share = shared_all (admins)
  can_set_team_edit: boolean };                      // team dashboards: creator or admin
type Dashboard = {
  id: number; name: string; owner: DashboardOwner; shared_all: boolean; team_can_edit: boolean;
  revision: number; definition: DashboardDefinition; source: DashboardSource | null; rights: DashboardRights;
  kiosk_screens: { id: number; name: string;        // screens showing it; [] for viewers who cannot edit it
                   display: "fit" | "scroll"; viewport: { w: number; h: number } | null }[];  // [dash-D1] 2026-12-03
  created_by_name: string | null; updated_by_name: string | null; created_at: string; updated_at: string };
type DashboardListItem = Omit<Dashboard, "definition" | "kiosk_screens"> & { widget_count: number;
  on_kiosk: boolean };
type DashboardRevision = { revision: number; name: string; saved_by_name: string | null; saved_at: string;
  widget_count: number; definition?: DashboardDefinition };   // definition only on the single-revision GET
```

### [dash-D1] Endpoints

All need feature `dashboards` ON. "visible" / "edit" / "delete" = the rights of data-model § [dash-D1] Visibility.
A dashboard that does not exist **or is not visible** → `404 not_found` (no existence oracle).

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/dashboards` | viewer | Query `kind` = `all` (default) \| `personal` \| `team` \| `shared` \| `builtin`; `team_id` | `{"items": DashboardListItem[]}`: the Overview first, then personal, team (by team name), shared-with-everyone of others; each by `lower(name)`. Admins: team dashboards of **every** team (admin console), never other users' personal ones. The UI applies `dashboard.order` |
| `POST /api/dashboards` | viewer | `{"name": "Core", "owner": {"kind": "personal"} \| {"kind": "team", "team_id": 4}, "definition": DashboardDefinition?, "team_can_edit": false}` (no definition = empty dashboard) | `201 Dashboard`. Team: caller must be a member (admins: any team) else `403 forbidden`; feature `user_teams` OFF → `409 feature_disabled` (`user_teams`). Limit → `409 dashboard_limit` (`details: [{"setting": "dashboards_max_per_user", "max": 100}]`). `422` per data-model. Audit `dashboard.create` |
| `GET /api/dashboards/{id}` | visible | — | `Dashboard` |
| `PUT /api/dashboards/{id}` | edit | Header **`If-Match: "<revision>"`** (required: `428 precondition_required` without it); body `{"name": "…", "definition": DashboardDefinition}` (both required: a whole-document save) | `200 Dashboard` with `revision` +1 (unchanged when nothing changed; no revision row then). Stale → **`409 dashboard_changed`** `details: [{"current_revision": 9, "updated_by_name": "dana", "updated_at": "…"}]`. Overview → `409 dashboard_builtin`. Not audited (revisions keep the history) |
| `PATCH /api/dashboards/{id}` | see column | `{"shared_all": bool}` (admin only, else `403`); `{"team_can_edit": bool}` (team dashboards; creator or admin, else `403`; personal → `422`); `{"owner": {"kind": "team", "team_id": 4} \| {"kind": "personal"}}` (move: caller may delete it and is a member of the target team / is the creator for personal) | `200 Dashboard` (no revision change, no `If-Match`). Audit `dashboard.share` (`shared_all`), `dashboard.update` (`team_can_edit`, `owner`) |
| `DELETE /api/dashboards/{id}` | delete | Query `confirm_kiosk=true` when it is shown on kiosk screens | `204`. On kiosk screens and no confirm → `409 dashboard_on_kiosk` (`details: [{"screen_id": 2, "name": "NOC left"}]`); the screens continue with the rest of their rotation or fall back to their fixed widgets. Overview → `409 dashboard_builtin`. Audit `dashboard.delete` |
| `POST /api/dashboards/{id}/duplicate` | visible | `{"name": "Copy of Overview"?, "owner": …}` (default personal) | `201 Dashboard` (`source.kind = "duplicate"`; `revision` 1). Limits and team rules as POST. Audit `dashboard.create` (`via: "duplicate"`) |
| `GET /api/dashboards/{id}/revisions` | edit | — | `{"items": DashboardRevision[]}` newest first (without definitions) |
| `GET /api/dashboards/{id}/revisions/{n}` | edit | — | `DashboardRevision` with `definition`; `404` when pruned |
| `POST /api/dashboards/{id}/revisions/{n}/restore` | edit | `If-Match` as PUT | `200 Dashboard` (a new revision with that definition and name). Audit `dashboard.restore` |
| `POST /api/dashboards/{id}/data` | visible | `DashboardDataRequest` (below) | `200 DashboardData` |
| `POST /api/dashboards/data-preview` | viewer | `{"definition": DashboardDefinition, "variables": {…}, "widgets": [ids]?, "pages": {…}?}` | `200 DashboardData` with `dashboard_id: null` — the editor's live preview of unsaved changes; validates like PUT (`422`); never cached |
| `GET /api/dashboards/{id}/export` | visible | — | `200 application/json`, `Content-Disposition: attachment; filename="netmon-dashboard-<slug>.json"`, body `DashboardExport`. (Design § 5.7 said "may edit"; anyone who can see a dashboard can duplicate it and export the copy, so the restriction would protect nothing.) |
| `POST /api/dashboards/import` | viewer | `{"file_name": "x.json", "file": <the parsed JSON object>, "owner": …, "name": string?, "dry_run": true}` → preview; then `{… "dry_run": false, "digest": "<from the preview>", "mapping": {"r1": 812, "r2": null}}` | dry run: `200 DashboardImportPreview`; apply: `201 Dashboard` (`source.kind = "import"`). `409 import_digest_mismatch` when the file differs from the previewed one; `422 import_invalid` (`details` as definition errors, `loc` under `["body","file", …]`); limits as POST. Audit `dashboard.import` |

User and team deletion (**shared contract change** to `DELETE /api/users/{id}`, network-owned code `api/auth.py`):

| Method & path | Change |
|---|---|
| `DELETE /api/users/{id}` | When the user owns personal dashboards: query `dashboards` = `delete` \| `transfer` required (with `transfer`: `to_user_id` or `to_team_id`), else `409 user_has_dashboards` (`details: [{"count": 4}]`). Without dashboards (always the case while the builder was never used): **unchanged**. Transfer to a user → his personal dashboards (his limit is not enforced on transfer); to a team → team dashboards (`created_by` NULL). Audit `dashboard.transfer` per dashboard plus today's `user.delete` |
| (UI note) | The user-delete dialog lists `GET /api/teams` for "give to a team"; a `409 feature_disabled` there means the team option is not offered (delete / give to a user only). `to_team_id` while `user_teams` is OFF → `409 feature_disabled` |
| `DELETE /api/teams/{id}` | [teams-T] above |

### [dash-D1] Batch data

```ts
type DashboardDataRequest = {
  revision?: number;                           // the definition the client renders; stale → computed for the current one,
                                               //   response definition_changed: true (client refetches the definition)
  variables?: Record<string, number>;          // the viewer's values (from dashvars.<id>); missing → the variable's default
  widgets?: string[] | null;                   // null / absent = all widgets; a list = only these (refetch of one widget)
  pages?: Record<string, { cursor?: string | null; sort?: { col: string; dir: "asc" | "desc" } | null; q?: string }>;
};                                             // table paging / sorting / filtering per widget id
type WidgetState = "ok" | "not_found" | "misconfigured" | "unavailable" | "pending" | "error";
type WidgetResult = {
  state: WidgetState;
  reason: string | null;   // not_found: null; misconfigured: "variable_unset" | "channel_not_found" | "channel_not_numeric"
                           //   | "gauge_needs_max" | "selector_empty_channel"; unavailable: "feature_off" | "needs_infra"
                           //   | "not_bound" ([infra-S3]: reason_detail = the companion template id);
                           //   pending: "budget"; error: "too_large" | "internal"
  reason_detail: string | null;                // e.g. the feature name for feature_off
  data: WidgetPayload | null;                  // per type, below; null unless state ok
  deps: { sensor_ids: number[]; device_ids: number[]; binding_ids: number[] };   // what live updates affect it
  truncated: boolean;                          // selector resolved to more than dashboards_max_selector_items
  outside_scope: number };                     // kiosk: items of the selector outside the screen's scope (0 for users)
type DashboardData = {
  dashboard_id: number | null; revision: number | null; definition_changed: boolean; generated_at: string;
  variables: Record<string, { id: number | null; name: string | null; exists: boolean }>;
  widgets: Record<string, WidgetResult>;
  subscribe: { sensor_ids: number[]; device_ids: number[]; binding_ids: number[] };   // union of deps, never cut: a list longer than
                                               //   ws_subscription_max_ids makes the socket overflow to unfiltered (fail-open)
  pending: string[];                           // widget ids not computed within the budget
  retry_after_ms: number | null };             // when pending is non-empty: call again with widgets = pending
```

**Payload per widget type** (`WidgetPayload`):

| Type | `data` |
|---|---|
| `value` | `{ sensor: {id, name, type, device_id, device_name, status, status_message, acknowledged, in_maintenance}, channel: {key, name, unit, value, status, warning_min, warning_max, down_min, down_max}, sparkline: [iso, number \| null][] \| null }` — sparkline: last 1 h, ≤ 60 points (the history endpoint's downsampling) |
| `gauge` | as `value` (no sparkline) plus `{min: number, max: number, bands: {from: number, to: number, status: "warning" \| "down"}[]}` |
| `status_grid` | `{ of, items: {id, name, status, counts: StatusCounts \| null, device_id: number \| null, device_name: string \| null, group_name: string \| null, acknowledged: boolean}[], groups: {key: string, name: string, item_ids: number[]}[] \| null, total: number, shown: number }` |
| `status_list` | `{ of, rows: {id, name, status, message, since: string \| null, acknowledged, device_id, device_name, group_name}[], total, problems }` (problems first: down, unreachable, warning, unknown, paused, up; then longest in state). **[dash-D1] 2026-12-03 (additive):** `options.show: "problems"` keeps only `down` / `unreachable` / `warning` rows (`total` counts them); `problems` = the number of such items in the list's set (after `include_acknowledged`, before `limit`; whatever `show`) — the UI shows it in the title ("Core switches (3)"; a problems-only list without a title is titled "Problems"; zero → the "no problems" state, test id `status-list-no-problems`). `deps` lists **every candidate** item (not only the shown rows), so an item that turns into a problem refetches the list |
| `table` (selector) | `{ columns: string[], rows: {id, name, device_id, device_name, group_name, type, status, value: {channel, value, unit} \| null, since, message, address: string \| null}[], total, page_size, next_cursor: string \| null, prev_cursor: string \| null }` — `address` is the device host (null on kiosks without `show_addresses`); a view table ([infra-F0]) returns `ViewPage` |
| `chart` | `{ range, from, to, series: {sensor_id, sensor_name, device_name, channel, unit, points: [iso, number \| null][], downsampled: boolean}[] }` — ≤ `dashboards_chart_max_points` per series, long ranges from the existing rollups (data-model § history) |
| `top_n` | `{ rows: {sensor_id, sensor_name, device_id, device_name, value, unit, status}[], candidates: number }` |
| `text` | `null` with state `ok` (the client renders `options.markdown`) |
| `builtin` | session, block without scope: `{ client_source: "dashboard" }` — the client renders today's component from today's queries (`GET /api/dashboard` etc.), which keeps parity and today's live patching; block with a `group_id` scope, and every block in the kiosk: the exact per-block payload of § Built-in block payloads below |

Rules:
- **Principal.** Computed with the caller's principal (kiosk: the screen, § Kiosk). Secrets are never part of
  widget data.
- **Budget and size.** Widgets are computed concurrently (bounded by the DB pool) within `dashboards_data_budget_ms`;
  widgets not done are `pending` and listed in `pending` with `retry_after_ms` (500); the client calls again with
  `widgets = pending` (a pending widget keeps computing server-side and lands in the cache). If the response would
  exceed `dashboards_data_max_bytes`, the largest widget results become `error / too_large` until it fits.
- **Cache.** `dashboards_cache_s` seconds per (dashboard id, revision, variables, principal class, pages); principal
  class = `admin` \| `viewer` \| `kiosk:<screen id>` (in D1 admin and viewer data are identical; the key is kept so
  scoped permissions only refines it). `data-preview` is never cached.
- **Variables.** A value that is not an id of the variable's type, or not visible, makes the widgets that use it
  `not_found`; an unset variable → `misconfigured / variable_unset`. `variables` in the response names the resolved
  object (for the picker label).
- **Selectors.** Resolved at read time; `scope` group = the group and all subgroups; `name_regex` through
  `netmon.util.saferegex` (RE2); more than `dashboards_max_selector_items` → the first N by the widget's order and
  `truncated: true` ("showing 2 000 of 7 312").
- **Deleted targets** → `not_found` (the UI: "not found — edit or remove"); never an error page, never a 404 for the
  whole call.
- **Errors of the call itself:** `404` (dashboard), `409 feature_disabled`, `422` (body shape: `variables` values must
  be integers, `widgets` ids ≤ 500, `pages` keys must be widget ids).

**Built-in block payloads (scoped blocks in a session; every block in the kiosk).** `data` is an object holding
**exactly** the listed keys, each with the **same shape and limits as the key of the same name in `GET /api/dashboard`**
(or of `KioskView` / `GET /api/overview/map` where named), computed only over the scope (the group and its subgroups;
kiosk: intersected with the screen's scope). Reading it as a partial `/api/dashboard` object merged over an empty one
(the frontend's implementation) is therefore correct for the first eight blocks.

| `block` | `data` keys |
|---|---|
| `home_header` | `sensor_counts`, `device_counts`, `problem_sensors`, `problem_count` ([1.8.1] the headline shows `problem_count`, the exact number; `problem_sensors` stays capped at 20) |
| `status_counts` | `sensor_counts`, `device_counts`, `group_count` |
| `maintenance_banner` | `maintenance` |
| `problems` | `problem_sensors`, `problem_count` ([1.8.1]), `severity_counts`, `severity_counts_unacknowledged` (both `null` while `alert_severity` is OFF) |
| `acknowledged` | `acknowledged_sensors`, `acknowledged_count` |
| `unreachable` | `unreachable_devices` |
| `recent_events` | `recent_events` |
| `home_map` | `overview_map`: the `GET /api/overview/map` response for the scope group (kiosk only; in a session the block always uses its own query) |
| `group_tiles` | `group_tiles`: `KioskView.group_tiles` items for the **direct child groups** of the scope group (no scope: the top-level groups) |
| `topology_map` | `map`: `KioskView.map` for the devices of the scope |
| `quick_actions`, `screens_nav`, `ai_incidents` | kiosk: state `ok`, `data: null` (rendered as nothing); session: `client_source` (they take no scope) |

`group_tiles` and `topology_map` read from this endpoint **also without a scope** (today's `GET /api/dashboard` has no
such parts), so in a session their `data` is always this payload, never `client_source`.

**Live updates (client contract, architecture § IT.2.4).** After a data call the client subscribes the socket to
`subscribe` (§ WebSocket) and applies: `sensor.update` → `value` / `gauge` (value, status), `chart` (append a point
when within range), `status_grid` / `status_list` / `top_n` / selector `table` (patch the row; a frame with
`status_changed: true` also schedules a refetch of that widget, debounced 5 s); `device.status` / `group.status` →
tiles of `of: devices / groups` (a `status_list` whose rows do not hold the item refetches when the device is in its
`deps`, or — `of: groups`, `show: "problems"` — on any group frame); `config.changed` for a sensor / device / group in a widget's deps → refetch that
widget; `config.changed` entity `dashboard` with this id → refetch the definition; reconnect → refetch all. Socket
down → polling every 60 s with "updated hh:mm:ss" and the stale banner (the kiosk's pattern).

### [dash-D1] Built-in blocks and the Overview (parity with `GET /api/dashboard`)

The Overview is the shipped dashboard (`builtin_key: "overview"`) whose widgets are the `builtin` blocks in today's
arrangement (data-model § [dash-D1] Built-in blocks). Requirements:
- **Parity:** with the feature ON and the Overview as home, `/` shows the same blocks in the same reading order, with
  the same data, links, actions, empty states and live behaviour as today's page with the feature OFF, in he / en, at
  desktop and phone widths. Unscoped blocks read the same endpoints as today (`GET /api/dashboard`,
  `GET /api/overview/map`, the problems / rule-filter sensor queries, the AI incidents query) — the endpoint is
  neither changed nor duplicated. Verified by `i02-dash-overview-parity.spec.ts` (architecture § IT.4.1 D1-Q2).
- `GET /api/dashboard` stays (today's page with the feature OFF, the Overview's unscoped blocks, the reconnect
  refetch). Its response is **unchanged**; task D1-B5 moves its body into `netmon.services.home_dashboard.build(
  session, rt, principal, scope)` so scoped blocks and the kiosk reuse it, with a golden test proving the endpoint's
  output identical (shared contract: the network line keeps owning the endpoint's content; a network change to
  today's page is made in the shared block components and `home_dashboard.build`, and so reaches both).
- The unmodified Overview is rendered with today's page composition and breakpoints, not with the dashboard grid
  (data-model § [dash-D1] "How the Overview renders"), so `/` is pixel-identical with the feature ON and OFF.
- The Overview cannot be edited or deleted; **"Duplicate to edit"** creates a personal (or team) copy whose blocks
  then accept a `group_id` scope.

### [dash-D1] Home dashboard

`/` with the feature ON shows the account preference `dashboard.home` (`"overview"` or an id; data-model §
Preferences). A missing / no-longer-visible dashboard → the Overview and the UI removes the key. The dashboard page
has "Set as my home dashboard"; the switcher lists `GET /api/dashboards` in `dashboard.order`.

### [dash-D1] Import / export

```ts
type DashboardRef =                                    // natural references, never ids, values, secrets or user names
  | { kind: "sensor"; device: { name: string; host: string | null }; sensor: { name: string; type: string } }
  | { kind: "device"; name: string; host: string | null }
  | { kind: "group"; path: string[] }                  // root first
  | { kind: "binding"; template: string; device: { name: string; host: string | null }; instance_key: string };  // [infra-F0]
type DashboardExport = { netmon_dashboard: 1; exported_at: string; product_version: string; name: string;
  definition: DashboardDefinition;                     // every id replaced by {"ref": "r1"} (sensor_id, device_id,
                                                       //   group_id, binding_id, variable default)
  refs: Record<string, DashboardRef> };
type DashboardImportPreview = { name: string; widget_count: number; digest: string;   // SHA-256 of the canonical file
  refs: { ref: string; wanted: DashboardRef; status: "matched" | "ambiguous" | "unresolved";
          match: { id: number; label: string } | null;                 // the proposed target
          candidates: { id: number; label: string }[];                 // ≤ 10, for ambiguous
          used_by: string[];                           // [infra-F0] IT-X13, additive: widget ids, and "var:<key>"
          reason: null | "no_device" | "not_bound" }[];  // [infra-F0] unresolved binding refs only (else null)
  templates: { template: string; name: L10n | null;    // [infra-F0] IT-X13, additive: every template id the file's
               state: "available" | "not_installed" | "feature_off";   //   view / template_sensor / selector.template
               widgets: string[] }[];                  //   / binding-variable filter names; name null when not installed
  warnings: string[];                                  // one line per problem class, counts only (below)
  warnings_l10n: L10n[] | null };                      // [infra-F0] IT-X25, additive: aligned item by item with
                                                       //   `warnings`; null / absent → the client shows `warnings`
```

**[infra-F0] Binding references (task IT-X13; replaces the D1 placeholder that exported every binding id as `0`).**
- **Export:** a `binding_id` (a `{binding_id}` scope or a `binding` variable's `default`) becomes a ref
  `{kind: "binding", template, device: {name, host}, instance_key}` — the template id and the device's natural
  identity, never a database id; `instance_key` is the binding's instance param value (`""` for the default
  instance; params hold no secrets). A binding that no longer exists is exported as `0` (unresolved), as for every
  kind.
- **Import matching:** the device by the device rule above (only devices the caller can see), then the bindings of
  that `template` on the matched device(s) with exactly that `instance_key` (case-sensitive: it is a value, not a
  name). One = `matched`, several (several devices matched) = `ambiguous`, none = `unresolved` with `reason`
  `no_device` (no visible device matched) or `not_bound` (the device exists, the template is not bound there with
  that instance). A binding whose template's feature is OFF still matches (the binding exists); the `templates`
  list says `feature_off`. Label: `<device name> / <template name in the caller's language>` plus ` (<instance_key>)`
  when not empty. A `mapping` id for a binding ref must be a binding of the ref's template whose device the caller
  can see, else `422 validation_error` (`loc: ["body","mapping","<ref>"]`).
- **Visible, per widget, never silent:** every ref lists the widgets and variables that use it (`used_by`), and
  `templates` lists every referenced template with its state and widgets — so a widget scoped to a group or device
  (no binding ref at all) whose template is not installed here is reported too. `warnings` holds one count line per
  problem class ("3 widgets use bindings that could not be matched", "2 widgets use templates not installed here",
  "1 widget needs a feature that is OFF (Settings › Features)"); the D1 text "… not available" is removed. The import
  wizard shows, before apply, each affected widget by title with its problem. After apply nothing is hidden: an
  unresolved binding scope is stored as `0` and the widget renders `not_found` ("not found — edit or remove"); an
  unresolved binding-variable default becomes `null` (`misconfigured / variable_unset` until the viewer picks one);
  a template not installed renders `not_found`; a feature OFF renders `unavailable / feature_off`.
- Importing needs no infra feature ON (the dashboard is stored; its infra widgets render the states above).

- Matching (in this order, case-insensitive names): device by (name, host) → by host → by name; sensor by (name,
  type) on the matched device; group by full path; binding by (template, device, instance_key). Exactly one candidate
  = `matched`; several = `ambiguous` (the user picks); none = `unresolved`.
- Apply uses `mapping` (ref → id, or `null` = leave unresolved); refs not in `mapping` use the proposed `match`.
  Unresolved references are stored as id `0` and render `not_found` ("not found — edit or remove").
- Only objects the caller can see are matched. Exports of the Overview are allowed (blocks only).
- File ≤ `dashboards_definition_max_bytes` × 2; `netmon_dashboard` other than `1` → `422 import_invalid`
  ("unsupported file version").

### [dash-D1] Kiosk screens (shared contract with the [3] NOC kiosk)

Admin management (`/api/kiosk-screens*`, unchanged paths). `KioskScreen` gains:

```ts
  dashboards: { dashboard_id: number; name: string; dwell_s: number | null; exists: true }[];  // rotation, in order
  rotation_s: number;                                  // 10–3600, default 30
  display: "fit" | "scroll";                           // [dash-D1] 2026-12-03, default "fit" (below)
  viewport: { w: number; h: number } | null;           // [dash-D1] 2026-12-03, the size the screen last reported
```

- `POST` / `PATCH /api/kiosk-screens/{id}` accept `dashboards: [{dashboard_id, dwell_s?}]` (replaces the list; ≤
  `kiosk_rotation_max`; each id visible to the acting admin — any team dashboard, shared, the Overview, his own
  personal ones; else `422`) and `rotation_s`. While `dashboards` is OFF these two keys → `409 feature_disabled`
  (other fields as today). Audit `kiosk_screen.update` with change keys `dashboards` (names) and `rotation_s`;
  `kiosk_screen.create` adds `dashboards` (names), `rotation_s` and `display` to its values only when any of them was
  sent (a create without them records exactly the keys it did before).
  **[dash-D1] 2026-12-03:** `display` (`"fit"` \| `"scroll"`, default `"fit"`) is accepted the same way (feature OFF →
  `409 feature_disabled`; another value → `422`); audit change key `display`.
- **Kiosk principal.** A kiosk has no user: every widget is computed with the screen as principal — only objects
  inside `scope_group_id` (NULL = everything); a fixed sensor / device / group outside the scope → `not_found`; a
  selector counts what it leaves out in `outside_scope`; device hosts and view columns flagged `address` are `null`
  unless `show_addresses`; `text` widgets render as plain text (no links); blocks with controls (`quick_actions`,
  `screens_nav`, `ai_incidents`) render nothing; variables use their `default`.
- `GET /api/kiosk/view?step=<n>` (`n` ≥ 0, taken modulo the rotation length; default 0). `KioskView` gains:

```ts
  rotation: { count: number; step: number; dwell_s: number; next_step: number;
              display: "fit" | "scroll" } | null;                                         // null = no rotation rows
  dashboard: { id: number; name: string; revision: number; definition: DashboardDefinition;
               data: DashboardData } | null;                                              // the dashboard of this step
```

  With rotation rows (and the feature ON) the fixed widget keys of `KioskView` are `null`; without, `rotation` and
  `dashboard` are `null` and the rest is exactly as today. The kiosk page fetches step `next_step` about 5 s before
  `dwell_s` ends and switches when it arrives (client-side rotation). A dashboard deleted while shown: the next fetch
  simply has a shorter rotation.
- **Readings confirmed (D1-B7 / D1-B8):** `KioskScreen.dashboards` / `rotation_s` return the stored rows also while
  `dashboards` is OFF (data kept; only writes are refused); a kiosk shows the dashboards its admin chose whatever
  their visibility to users (the admin's choice is the grant; deletion cascades out); a `step` that is not an integer
  is `0`; `group_tiles` with a scope group that has no subgroups shows that group itself (today's kiosk behaviour);
  import: ambiguous refs have `match: null`, a ref missing from `mapping` is stored as `0`, a mapping id that is not
  a visible object of the ref's kind or a key that is not a ref of the file → `422 validation_error`
  (`loc: ["body","mapping","<ref>"]`).
- `/ws/kiosk` still sends only `kiosk.refresh`; it is now also sent (debounced 5 s) when a dashboard in the screen's
  rotation is saved, deleted or re-shared, and when the feature is toggled.

**[dash-D1] A dashboard taller than the screen (owner decision 2026-12-03).** A wall is not scrolled by anyone, so:
- **Screen size.** The kiosk page sends `GET /api/kiosk/view?viewport=<w>x<h>` (CSS pixels of the window) when a
  rotation is shown, after a resize (debounced 2 s) and with every step fetch. The server stores it on the screen
  when it changed (`KioskScreen.viewport`, `Dashboard.kiosk_screens[].viewport`) — only with the feature ON and
  rotation rows; a malformed or out-of-range value (100–20000) is ignored, never an error.
- **Editor warning (always, not dismissible):** for every screen in `Dashboard.kiosk_screens` whose size (reported,
  else 1920×1080 assumed — said in the text) leaves less room than the dashboard needs, the editor shows a warning
  (test ids `dash-kiosk-tall` / `kiosk-tall`, `data-screen-id`, `data-kind` = `fit` \| `scroll` \| `illegible`):
  "scaled to N %", "scrolls slowly … one pass ≈ N s", or — `fit` below the legibility floor **75 %** — "too tall to
  fit legibly … set this screen to slow scroll, or split the dashboard across the rotation". The estimate is the
  layout's height (48 px rows, 16 px gaps; the phone column below 640 px) against the window height less the kiosk
  page around the grid (213 px at ≥ 640 px; 66 px more when the screen's name is too long to share the header row
  with the "updated" time and the clock — the header wraps; a name wider than the row adds a line per row; always
  on a phone); auto-height widgets can only make it taller.
- **`fit` (default):** the kiosk measures the grid and, when it is taller than the space left, scales it by
  `available / height` (laid out wider by the same factor so it still fills the width; origin at the start edge);
  never clipped, also below the floor (the editor has said so).
- **`scroll`:** pause 6 s at the top, scroll down at 30 px/s, pause 6 s at the bottom, back up at 30 px/s, repeat.
  With `prefers-reduced-motion: reduce` it pages instead: pages of the visible height less one grid row (64 px)
  of overlap, 10 s each, then the first again. **Dwell:** a step stays on screen at least one full pass (top pause +
  down + bottom pause; reduced motion: every page once) — the effective dwell is `max(dwell_s, pass)`, the speed never
  changes; the next step is fetched 5 s before that end. With a single dashboard the scroll simply loops.

### [dash-D1] Permissions

| Action | viewer | admin |
|---|---|---|
| Create / edit / delete own personal dashboards; duplicate any visible one; import; export visible ones | yes | yes |
| View team dashboards | of his teams | of every team |
| Create a team dashboard | for a team he belongs to (feature `user_teams` ON) | any team |
| Edit a team dashboard | its creator; other members when `team_can_edit` | yes |
| Delete a team dashboard; set `team_can_edit` | its creator | yes |
| Set "shared with everyone" | no (`403`) | yes |
| Choose kiosk dashboards / rotation | no (`403`, as all kiosk management) | yes |
| View other users' personal dashboards | no | no (counts only, in the user-delete dialog) |
| Edit or delete the Overview | no | no |

API tokens: allowed on `/api/dashboards*` with the effective role (2b-3 rules). The kiosk token gives access only to
`/api/kiosk/view` and `/ws/kiosk`, as today.

### [dash-D1] Errors

| Status | Code | When |
|---|---|---|
| 409 | `dashboard_changed` | `PUT` / restore with a stale `If-Match` (`details`: current revision, by whom, when) |
| 428 | `precondition_required` | `PUT` / restore without `If-Match` |
| 409 | `dashboard_builtin` | edit / delete / restore of the Overview |
| 409 | `dashboard_limit` | personal / team limit reached (`details`: setting and max) |
| 409 | `dashboard_on_kiosk` | delete of a dashboard shown on kiosk screens without `confirm_kiosk=true` |
| 409 | `user_has_dashboards` | user delete without the dashboards choice |
| 409 | `import_digest_mismatch` | import apply with a file other than the previewed one |
| 422 | `import_invalid` | not a dashboard export, unsupported version, invalid definition |
| 422 | `validation_error` | definition errors; `details[].code` = data-model reason codes (additive key) |

### [dash-D1] Audit actions (feature `audit`)

`dashboard.create` (`via`: `new` \| `duplicate` \| `import` \| `template`), `dashboard.delete`, `dashboard.share`
(`shared_all` [old, new]), `dashboard.update` (`team_can_edit`, `owner` only — ordinary saves are not audited:
revisions keep them), `dashboard.restore` (`revision`), `dashboard.import` (file name, counts of matched /
unresolved refs), `dashboard.transfer` (from user / team, to user / team), `kiosk_screen.update` (`dashboards`,
`rotation_s`, `display`; the same keys on `kiosk_screen.create` when sent). Entity = `dashboard` with id and name.

### [dash-D1] WebSocket — **shared contract** (`/ws`, used by every network page)

Server → client additions:

| type | data | When / who |
|---|---|---|
| `config.changed` | entity `"dashboard"`, `{id, action}` | create / save / delete / share / restore / owner change; sent only to sockets of users who can see the dashboard (before and after the change), via `Hub.send_to_users` |
| `subscribed` | `{"topics": [...], "filtered": bool, "sensor_ids": n, "device_ids": n, "binding_ids": n, "overflow": bool}` | reply to subscribe / unsubscribe (the 2b-3 reply plus **additive** keys; `topics` keeps listing only the plain topics `syslog`, `trap`, `filtered`) |

Client → server: the existing `{"type": "subscribe" | "unsubscribe", "topics": [...]}` gains these topics:

| Topic | Meaning |
|---|---|
| `filtered` | the socket opts in to filtering (below). Unsubscribing `filtered` turns filtering off **and clears** the socket's id sets |
| `sensors:<id>[,<id>…]` | add / remove sensor ids (decimal, comma-separated, ≤ 1000 ids per topic string) |
| `devices:<id>[,<id>…]` | add / remove device ids: covers every sensor of those devices |
| `bindings:<id>[,<id>…]` | [infra-F0] add / remove binding ids: `infra.instances` frames |

**Filtering rule** (in `Hub.broadcast`, one place; the four `sensor.update` emitters — `poller/processor.py`,
`services/dependencies.py`, `api/sensors.py`, `ingest/event_sensors.py` — are not touched): a socket **with** `filtered`
receives a `sensor.update` frame only if `data.status_changed` is true, or `data.id ∈ sensors`, or
`data.device_id ∈ devices`. **Correction (QA defect, i02):** the first version also let through every frame carrying
the key `acknowledged`; the poller (`poller/processor.py`) puts that key on **every** frame (1.8.0 behaviour), so
nothing was filtered. The key is no longer a pass condition, and emitters are **not** changed. Acknowledgement state
cannot go stale on a filtered socket, because every acknowledgement change already has its own message, `sensor.ack`
(ack, unack, auto-clear, incident ack; api.md § [2b-1] WebSocket additions), which is **never filtered** and reaches
every socket, and an auto-clear always accompanies a status change (`status_changed: true`, which passes). Clients
must therefore take acknowledgement state from `sensor.ack` and from status-change frames, never from a value frame of
a sensor they did not subscribe (the SPA's `liveCache` already handles `sensor.ack`; `lib/dashLive.ts` must too). Every other message type is unchanged by D1 (status, events,
config, incidents, … stay unfiltered: they are rare, and per-user visibility arrives with scoped permissions through
the same filter). `infra.instances` ([infra-F0]) goes only to sockets that subscribed the binding, filtered or not.

**Limits.** Ids per socket (all families together) ≤ `ws_subscription_max_ids`. A subscribe that would exceed it adds
nothing of that message, sets `overflow: true` and **turns filtering off** for the socket (it then receives every
frame, exactly as an unfiltered socket — fail-open to today's behaviour, so no value is ever missed). The plain topics
of that same message (`syslog`, `trap`) are still applied, its `filtered` is not, and `overflow: true` is set in the
reply to that message only. The server never cuts a list to fit; the client sends the whole `subscribe` list of the
data call and relies on this fail-open. Malformed id
topics are ignored like unknown topics today. Ids need not exist (a deleted sensor simply never matches).

**Backward compatibility.** A socket that never subscribes `filtered` behaves exactly as today, whatever else it
subscribes (`syslog` / `trap` included): every frame, the same `subscribed` reply plus additive keys.

**What the network line must not break** (reviewers of both lines check):
1. `sensor.update` keeps `status_changed` (true exactly when the status changed) and `device_id`; **every
   acknowledgement change keeps being broadcast as `sensor.ack` to all sockets** (the filter relies on it; the
   `acknowledged` key on `sensor.update` may stay as it is but is not a delivery signal). A new emitter goes through
   `Hub.broadcast`.
2. No network page sends `filtered` unless it has subscribed every sensor / device whose values it renders (the SPA's
   `LiveSocket` enforces it: architecture § IT.2.4 — an "all values" claim by any mounted consumer keeps the socket
   unfiltered; the docked inventory tree holds such a claim in D1).
3. Clients tolerate unknown keys in `subscribed` and do not compare its `data` for equality.
4. The reconnect logic re-sends the active topics, including `filtered` and the id topics (as for `syslog` today).
5. **With the [ws-burst] outbox (1.9.0):** the filter decides whether a frame enters a socket's outbox at all; what
   enters is coalesced and bounded like any other frame ([Outbox, coalescing and `resync`](#ws-burst-outbox-coalescing-and-resync)).
   A filtered socket is never closed on overflow either: it gets `resync` and refetches; its subscription (`filtered`,
   ids) is unchanged by a `resync`. `Hub.send_to_users` frames go through the same outbox. The infra finding "a one-tick
   burst above the queue bound closes every socket" no longer applies.

---

## [infra-F0] Infrastructure foundations

Infrastructure line, slice F0: bindings of service templates (`schema: 2`) to devices, instance sets, rollups, views,
node credentials of new kinds, collection status, load status, template import / export with the safety summary.
Data model, file format, safety classes, back-off, degradation and version rules:
[data-model.md § [infra-F0]](data-model.md#infra-f0-infrastructure-foundations-infrastructure-line-slice-f0).
Collector interface and architecture: architecture.md § IT.3. Feature toggles `infra_servers`,
`infra_virtualization`, `infra_storage`, `infra_hardware`, `infra_applications` — **all OFF by default**; a template's
`requires.feature` decides which one gates it. With all five OFF nothing here is visible or active (endpoints below
answer `409 feature_disabled` with every infra feature listed in `details`, schema-2 templates are not listed).

### [infra-F0] Type changes (additive; shared with the network line)

**General rule for every infrastructure-line addition to a network object** (Device, Sensor, SensorType, Group,
Event, Settings, the tree, …; also later slices): the new key is **present only when it carries infrastructure
data** — on infrastructure objects, or when it is not null / not the default — and **absent** otherwise, so every
network object and response stays byte-identical to the network release (the network tests assert exact key sets,
and QA's OFF golden compares whole responses). Clients read an absent key as `null` / default. This deliberately
overrides the general "the API never omits a key" convention for these keys only. New infrastructure objects and new
endpoints follow the normal always-present convention. Already landed exceptions, kept as documented (always
present, additive): `KioskScreen.dashboards` / `rotation_s`, `KioskView.rotation` / `dashboard`, the `subscribed`
reply's new keys, and the admin `Settings` object (`GET` / `PUT /api/settings`): every [teams-T] / [dash-D1] /
[infra-F0] settings key and `settings_automatic` (§ [infra-F0] Settings below) are always present, at their defaults
while the features are OFF (QA's "OFF is today" golden lists each of them in `NEW_SETTINGS`).
**[infra-owner] l10n:** `Event.message_l10n` (row below) follows this rule: it is **absent** on every event the server
has no en / he text for (every network event among them), so network event answers and frames are unchanged.

| Type | Change |
|---|---|
| `Device` | `infra_kind: "server" \| "hypervisor" \| "vm" \| "storage" \| "bmc" \| "service"` — present only when not null; `POST` / `PATCH /api/devices` accept it (admin; `null` clears; other values → `422`); audited in `device.update` |
| `SensorType` (`GET /api/sensor-types`) | binding-only types carry `binding_only: true` and `source: string` (for a type with several sources the **first** in data-model's source table: `app_probe` → `http`, `win_query` → `winrm`); other types carry neither key. Binding-only types are **listed only while at least one `infra_*` area toggle is ON**. The add-sensor UI hides them; rule scope lists them while listed |
| `Sensor` | binding-only sensors carry `binding: {id, template_id, template_name} \| null` (null until F0-07a fills it, and for detached / collection-status sensors) and `stretched_interval_s: number \| null`; other sensors carry neither key |
| Template list items (`GET /api/device-templates`) | schema-1 items unchanged. Schema-2 items: **exactly** the `ServiceTemplateListItem` shape below (a summary; the full normalised template is `GET /api/device-templates/{id}`). Listed only while their `requires.feature` is ON. A schema-2 item carries **no** `entries`, `match`, `priority` or `requires_snmp` (schema-1 keys): a client tells the two apart by `schema === 2`, and "apply template" (`POST /api/devices/{id}/apply-template`) offers schema-1 items only — a service template is bound (`POST /api/devices/{id}/bindings`) |
| `ConnectionProfile.kind` / `CredentialKind` | gains `"http_api"` (a new value, not a new key) |
| `Event` (`GET /api/events`, `GET /api/sensors/{id}/events`, device incident `messages`, home dashboard `recent_events`, WebSocket `event.created` / `event.updated`) | **[infra-owner] l10n (68b24b14):** **`message_l10n: L10n \| null`** — the message in en / he where the server can say it in both languages, built **at read time** from the stored message (`services/serialize.py` `event_out`; the stored `message` stays English, data-model § [infra-F0] Event kinds). **Every infra event kind** (data-model § [infra-F0] Event kinds): `infra_attr_change` (texts `infra/sets/attrs.py` `MESSAGES`: change / repeated / opening; the label and values are data, a tracked attribute's name in Hebrew where known, e.g. the cluster role's `OwnerNode` "the role moved from node X to node Y") and, **[infra-owner] leftovers**, the templates of `infra/event_texts.py`, which the writers also render the stored English from: **`infra_object_change`** (vSphere power with the power-off source, vMotion, connection, maintenance, condition states; the IT-X15 "changing often" / "changed N times" forms; e.g. "VM x: powered off (powered off by u)" / "מכונה וירטואלית x: מצב ההפעלה: כבוי (כובה על ידי u)"), **`infra_sync`** (instance-set sync, ESXi hosts added / over the cap, promotion rules, SQL Server availability groups, new cluster nodes, Exchange / SharePoint member notices), **`infra_collection`** (failed / works again / blocked / paused after authentication failures; a failure whose error text the server did not write itself — a remote or library message — has no text), **`infra_binding_version`** (version change, variants switched, support status; a template name is shown in Hebrew where the template has one) and **`infra_vendor_event`** (the "N more events in this collection" summary only: a vendor's own event text is its record and has no text). Names, users, versions, counts and setting keys are data (the same in both languages); `en` equals `message`. **absent** for every other kind, and for an infra message no template matches (an older wording, a text cut at 4000 characters). The client shows `message_l10n[lang]` when present, else `message`; an absent key reads as `null` (no text of the server's own) |

### [infra-F0] Settings (`GET` / `PUT /api/settings`, admin)

The [infra-F0] keys of data-model § [infra-F0] Settings keys are top-level keys of `Settings`, each carrying its
**effective** value (unchanged by this section). Some keys are **automatic**: their default is computed by the server
(registry `ADAPTIVE` in `services/settings.py`; today `infra_collect_concurrency` and `infra_write_batch_max`). The
effective number alone cannot say whether it is automatic or an admin's value, so `Settings` carries **one** extra
read-only key (task IT-X9):

```ts
settings_automatic: {
  [key: string]: {          // every key registered as automatic, and only those; each is also a top-level key
    value: number;          // the automatic value now (computed at request time: CPUs, DB mode, …)
    active: boolean;        // true = no admin value stored: the top-level key equals `value` and follows the host
  };                        // false = the admin's value is stored: the top-level key is that value
};
```

```json
"infra_collect_concurrency": 16, "infra_write_batch_max": 100,
"settings_automatic": {
  "infra_collect_concurrency": { "value": 16,  "active": true },
  "infra_write_batch_max":     { "value": 500, "active": false } }
```

- **Always present**, also with every infra feature OFF (the automatic keys exist and are automatic then: on a fresh
  or upgraded database every entry has `active: true`). Its key set is exactly the automatic registry; it never
  changes the shape or value of another key. `PUT /api/settings` answers with the same object. QA's OFF golden
  (`backend/tests/test_infra_off.py` `NEW_SETTINGS`) lists it as
  `"settings_automatic": lambda v: set(v) == {"infra_collect_concurrency", "infra_write_batch_max"} and
  all(e["active"] is True and type(e["value"]) is int for e in v.values())` — safe to add before the backend lands
  (the golden checks only keys present); no golden JSON is regenerated (it is not a 1.8.0 key).
- **General:** a later automatic key (any line) is registered in `ADAPTIVE` and appears here with no other API or UI
  change; no per-key special case, no `<key>_automatic` keys.
- **No secret:** entries hold only the computed default of a registered key, never a stored value; a key that is a
  secret or holds one (secretbox-sealed settings, names in the audit `SECRET_NAMES`) can never be registered as
  automatic (asserted by a test).
- **Writes** (the key's own name, never `settings_automatic`, which is read-only and ignored in a `PUT` body like
  every unknown key): `<key>: N` (in range, strict integer) stores N → `active: false`, also when N equals `value`
  (the admin pinned it; it no longer follows the host); `<key>: null` deletes the stored value → `active: true`, the
  top-level key becomes `value`; omitted → unchanged. For keys that are not automatic `null` still means "keep".
  Audit: `settings.update` diffs effective values as for every key, so pinning or un-pinning at the same number writes
  no audit entry (accepted: behaviour is unchanged until the host changes).
- **UI** (Settings › Features › Infrastructure › Limits and tuning, task IT-X10): a key is shown as automatic when it
  is in `settings_automatic` — read from the response, not from a list in the client. `active: true`: the field is
  empty with the placeholder and the line "automatic (N)"; saving without typing sends nothing for it. `active:
  false`: the field holds the admin's value, the help line says "automatic: N", and a "Use automatic" button empties
  the field (saving sends `null`). Emptying the field by hand does the same. A server without `settings_automatic`
  (older build) → the field shows the effective number with no automatic marks.

### [infra-F0] Types

```ts
type InfraKind = "server" | "hypervisor" | "vm" | "storage" | "bmc" | "service";
type SafetyClass = "R1" | "R2" | "X";
type QueryKindInfo = { kind: string; source: string; safety_class: SafetyClass;
  user_authorable: "yes" | "switch" | "reference_only"; installed: boolean;   // collector code / library present
  fields: { name: string; type: string; required: boolean; help: L10n }[] };
type SafetySummary = { template_id: string; schema: 2; version: number; source: "builtin" | "user" | "community";
  overrides_builtin: boolean;
  kinds: { kind: string; safety_class: SafetyClass; queries: number }[];
  reads: { query_id: string; kind: string; what: string }[];      // e.g. "WMI root/cimv2 Win32_Service (Name, State, StartMode)"
  hosts: "bound_device_only";                                     // constant: no kind has a host field
  by_reference: string[];                                         // shipped command / cmdlet ids referenced
  user_sql: number;                                               // sql_query statements (needs infra_user_sql_allowed)
  features_required: string[];                                    // [1.11 stage D] the template's `requires.feature` unless it is a retired area toggle (`infra_servers`, `infra_virtualization`, `infra_storage`, `infra_hardware`, `infra_applications`, `infra_mgmt_cmdlets`: always available), so `[]` for every shipped infrastructure template
  warnings: string[] };
type ServiceTemplateListItem = {                   // GET /api/device-templates, schema-2 items (summary only:
  id: string; schema: 2; version: number; vendor: string | null;   //   size matters on a large library, rule (a))
  name: L10n; description: L10n; verified: boolean; verified_note: string;
  source: "builtin" | "user"; file: string; overrides_builtin: boolean;           // as schema-1 items
  maturity: "shipped" | "community" | "user";        // shipped: templates/library; community: an import whose file
                                                     //   came from templates/community (kept in the user directory
                                                     //   with a marker); user: any other user-directory / imported file
  requires: { source: string; feature: string }; applies_to: { infra_kind: InfraKind[] } | null;
  coverage_date: string | null; supported_versions: string[]; best_effort_below: string | null;
  // [infra-S1] S1 decision 6, additive: supported_versions stays the list of range strings; the phases are here
  support_phases: { range: string; phases: { phase: string; ends: string | null; counted: boolean }[];
                    support_ends: string | null }[];          // [] when the template has none
  coverage_note: L10n | null;
  counts: { params: number; queries: number; sensors: number; instance_sets: number; rollups: number;
            views: number; dashboards: number };
  safety: SafetySummary; bound_count: number; upgrade_available_count: number;
  // [1.11 stage D] old-SPA compatibility, additive: always [] (the list now carries the schema-2 items on every
  // install, and an older SPA's Templates page maps `entries` / `match` of every item); a client tells the two
  // kinds apart by `schema`, never by these
  entries: []; match: [] };
// GET /api/device-templates/{id} for a schema-2 template: the item above plus the full normalised template
// (params with labels, queries with names and variants incl. `when` / `verified` — the version-coverage table —,
// sensors, instance_sets, rollups, views, dashboards, version_probe, priority_class, instance_param).
type TemplateLoadError = { source: string; file: string; template_id: string | null; path: string; message: string };  // as 2b-2

type Binding = {
  id: number; device_id: number; template_id: string; template_name: L10n; template_version: number;
  template_source: "builtin" | "user"; instance_key: string; params: Record<string, unknown>;
  state: "active" | "paused"; feature_on: boolean;
  detected_version: string | null; detected_facts: Record<string, string> | null; detected_at: string | null;
  version_status: "supported" | "best_effort" | "newer" | "unknown" | null;
  queries: { id: string; kind: string; variant: number | null; supported: boolean; verified: boolean;
             last_status: "ok" | "denied" | "not_present" | "unsupported_version" | "timeout" | "error" | null;
             last_message: string | null }[];
  upgrade_available: number | null;          // newer registry version, unless skipped
  sensor_count: number; set_count: number; view_ids: string[];
  first_run: "waiting" | "running" | null;   // [infra-S6] a binding a confirm / promote created: "waiting" while its
                                             //   first version check and collection are queued behind
                                             //   infra_first_run_concurrency, "running" from its version probe until
                                             //   its first collection is asked; null otherwise (in memory: null after a restart)
  created_at: string; updated_at: string };

type BindingPreview = {                      // dry run: every query run once against the device, nothing stored
  template_id: string; template_version: number; params: Record<string, unknown>;
  detected_version: string | null; version_status: Binding["version_status"];
  infra_kind_change: { from: InfraKind | null; to: InfraKind } | null;          // the dialog asks
  queries: { id: string; kind: string; variant: number | null;
             status: "ok" | "denied" | "not_present" | "unsupported_version" | "timeout" | "error";
             message: string | null; right_to_grant: L10n | null; rows: number;   // the query's `grant`, else the kind's built-in en / he text
             message_l10n?: L10n | null }[];   // [win-preview] additive: `message` in en / he when the server wrote it (below)
  sensors: { key: string; name: string; channels: string[] }[];                // scalar + rollup sensors to create
  sets: { set: string; name: L10n; query: string;
          rows: number;                                // rows the set's query returned
          dropped: { duplicate_key: number;            // a row whose key repeats an earlier row (first kept)
                     missing_key: number;              // key or label field empty / absent
                     excluded: number };               // matched the set's exclude rules
          instances: number;                           // = rows − all dropped
          with_sensor: number;                         // matched auto_add, within max: get a sensor
          capped: number;                              // matched auto_add beyond max
          rows_only: number;                           // no auto_add match, or an attributes-only set
          max: number; max_clamped_from: number | null; // the template's max clamped by infra_set_max_instances
          sample: { key: string; label: string; will_monitor: boolean }[] }[]; // ≤ 20 sample rows per set
  // Invariants: instances = with_sensor + capped + rows_only; rows = instances + Σ dropped. The dialog states every
  // non-zero difference ("4 rows → 3 instances: 1 excluded by the template's rules"; "… 2 over the limit of 64").
  views: string[]; dashboards: string[]; collection_status_sensor: boolean;    // a new (device, source) pair
  warnings: string[];
  warnings_l10n: (L10n | null)[] };          // [win-preview] additive: aligned item by item with `warnings` (below)
// [win-preview] l10n of the preview's notes (the owner's Hebrew UI showed "Set services: 37 matching instances above
// the limit of 64 are kept as rows without sensors" in English). `warnings` keeps its English lines (older clients);
// `warnings_l10n[i]` is `{en, he}` of `warnings[i]` when the server wrote that line — every line of
// `bindings/preview.py` (no version probe / version not detected / best effort / newer; a set's clamp to
// infra_set_max_instances and its cap, the set named by its Hebrew name in `he`), of the per-source blocks (vSphere,
// ONTAP, Windows, cluster, SQL Server, Exchange: "… could not be read: <detail>", the privilege-check lines, Azure SQL)
// and the items' notes ("<query>: not encrypted: plain HTTP …") — else `null` (a warning code such as
// `kerberos_short_hostname`, a remote text). Values (versions, counts, setting keys, a remote error text) are data; a
// block's own error text (`about_error` / `org_error` / `seed_error` `message_l10n`) keeps its Hebrew. `en` equals the
// line. `queries[].message_l10n` likewise for the preview's own query texts ("timed out after N s", "not run: the
// preview's 60 s limit was reached", "not supported on <version>", the event-log "cleared or wrapped" note, WinRM's
// "not on this version: <properties>"), else `null` / absent. Built at answer time (`infra/bindings/preview_texts.py`);
// nothing stored. The client shows the `[lang]` text when present, else the English line.
// [win-preview] A `perf_counter` query's timeout (its "timed out after N s") is max(template `timeout_s`, setting
// `infra_winrm_perf_timeout_s`) — a floor, default 60, 10–120 (data-model § [infra-S3] Settings keys); every other
// query keeps its template `timeout_s`. `PUT /api/settings` accepts the key (422 outside
// the range) and `GET /api/settings` returns it, as the other S3 limits.
type UpgradePreview = { binding_id: number; from_version: number; to_version: number; digest: string;
  only_adds: boolean;                       // templates_auto_upgrade applies only these
  queries_changed: { id: string; change: "added" | "removed" | "changed" }[];
  sensors_added: string[]; sensors_unfed: string[];          // unfed: kept and paused, never deleted
  thresholds_changed: { sensor: string; channel: string; from: Record<string, number | null>;
                        to: Record<string, number | null>; user_edited: boolean }[];
  sets_added: string[]; sets_changed: string[]; views_changed: string[]; dashboards_changed: string[];
  params_added: { key: string; label: L10n; help: L10n | null; type: string; required: boolean;
                  default: unknown | null; min: number | null; max: number | null; unit: string | null;
                  values: { value: string; label: L10n }[] | null; needs_value: boolean }[];  // required, no default
  params_removed: { key: string; value: unknown }[];      // the binding's value that will be dropped
  params_changed: { key: string; change: string }[] };    // e.g. a narrower range: the current value is re-validated
// only_adds is false when any params_added item has needs_value (auto-upgrade never applies it)

type InstanceSet = { id: number; binding_id: number; set_key: string; name: L10n; auto_add: "off" | "rules";
  rules: unknown | null; exclude: unknown | null; template_rules: unknown; template_exclude: unknown;
  max_instances: number; missing_policy: "alert" | "warning" | "pause_after_days"; missing_days: number;
  sync_interval_s: number; last_sync_at: string | null; last_sync_result: Record<string, unknown> | null;
  capped: boolean; counts: { present: number; missing: number; monitored: number; ignored: number;
  new: number };                             // [ש5] additive: new = present and first seen by the latest sync
  next_sync_at: string | null };             // [ש5] additive: last_sync_at + sync_interval_s; null = next collection
type Instance = { id: number; key: string; label: string; attributes: Record<string, string | number | boolean>;
  present: boolean; first_seen: string; last_seen: string; missing_since: string | null;
  new: boolean;                              // [ש5] additive: present and first seen by the set's latest sync
  monitor: "auto" | "on" | "off"; sensor_id: number | null; status: Status | null };
type ViewColumn = { field: string; title: L10n; address: boolean;
  unit: string | null;                       // ratified d0cbf51, additive (below)
  map?: Record<string, L10n>; format?: "packed_version" };  // cluster-views, additive (below)
type ViewPage = { binding_id: number | null; template: string; view: string; title: L10n; columns: ViewColumn[];
  rows: { instance_id: number; device_id: number; cells: Record<string, string | number | boolean | null>;
          status: Status | null; since: string | null;
          cell_status: Record<string, "up" | "warning" | "down" | "unknown">;      // IT-X12, additive (below)
          cell_forecast: Record<string, { state: "not_enough_data" | "not_growing" | "too_noisy" | "no_capacity";
                                          days_of_data: number; min_days: number }>; // ontap-views, additive (below)
          present: boolean }[];              // ratified 3f1b0b2, additive (below)
  total: number; capped: boolean;            // capped: more than infra_view_max_rows matched
  next_cursor: string | null; prev_cursor: string | null };
// cell_status (IT-X12): the status of single cells, so a table of volumes can show the one red column. Always
// present ({} when nothing applies). Keys are only `channel.<k>` fields that are columns of the page; the value is
// that channel's own stored status (sensor_channels.status) of the row's instance sensor. A key is present only when
// the row has an instance sensor whose `status` is "up", "warning" or "down" (a paused / unknown / unreachable sensor
// gives no cell statuses: its row status already says why) and the cell is not blanked for the principal (an
// `address` column on a kiosk without show_addresses has neither value nor status). `cells` stay scalars, unchanged;
// the row `status` stays the sensor's status (the worst channel), unchanged. Read in the same statement as the channel
// values (no extra statement per page). Lookup and attribute cells never carry a status. A stored channel status
// outside the four values gives no key (ratified 0dbaa50). `up` cells are sent like the others; whether the UI marks
// them is an owner decision (architecture § IT.4.5) — as built (e5ca5ac) `up` gets no mark.
// unit (ratified, d0cbf51): for a `channel.<k>` column the unit declared on that channel of the view's set's instance
// sensor (`instance_sets[].sensor.channels[].unit`); every other column, and an empty declared unit, → null. Read in
// the view-definition statement (no extra statement). Lets kiosks (which have no template-detail endpoint) show
// "87.5%" like signed-in users; dashboard view tables pass it through, column choice included.
// map / format (additive, cluster-views): present only when the view's column declares them (data-model § `views[]`
// column display); the UI shows `map[<value as JSON text>]` (any other value as it is, without a thousands
// separator) or a `packed_version` integer as "major.minor". The cells stay the raw values.
// cell_forecast (additive, ontap-views): why a `forecast_days` cell (e.g. `channel.days_to_full`) has no value. Always
// present ({} when nothing applies; absent on an older server). A key is present only for a `channel.<k>` column of the
// page whose cell is null, whose row has an instance sensor, and whose channel's last forecast evaluation
// (`sensors.state.infra_forecast_state.<k>`, the same source as `Sensor.forecast`) has a state other than "ok":
// `not_enough_data` (fewer than `min_days` daily points so far: `infra_forecast_min_days`, default 3, of the
// `infra_forecast_window_days` window), `not_growing`, `too_noisy` or `no_capacity`. `days_of_data` / `min_days` as in
// `Sensor.forecast`. A blanked address cell has no key. Read in the page statement (no extra statement). Object views
// send {}; dashboard view tables pass it through, column choice included.
// present (ratified, 3f1b0b2): `infra_instances.present`; false = the instance no longer exists in the monitored
// system and is kept by its set's missing policy — so a row without a sensor can say "no longer exists" (a row with a
// sensor already says it through its status). Read in the page statement.
type CollectionState = { device_id: number; source: string; state: "ok" | "failed" | "backoff" | "disabled";
  last_success_at: string | null; last_attempt_at: string | null; error_step: string | null;
  error_class: string | null; error: string | null; backoff_until: string | null; credential: string | null;
  error_l10n: L10n | null;                   // [infra-F0] IT-X25, additive: {en, he}; null → the client shows `error`
  credential_l10n: L10n | null };            // [infra-F0] IT-X25, additive: {en, he}; null → the client shows `credential`
// error_l10n / credential_l10n (ratified shape; rule "Server-written texts" below): computed at read time (REST and
// the `infra.collection` frame) from the stored facts — step, class, the pause end — by the pure text module
// `infra/texts.py`, so a back-off text names the pause still **remaining** at that moment ("paused 56 min …"; the
// exact end is `backoff_until`, which the UI shows as a local time). `error_l10n.en` may therefore differ from the
// stored `error` (written once, at the failure); clients prefer `error_l10n[lang]`. A message the product did not
// write (a target's own error text passed through) has no translation → `error_l10n: null`. `credential_l10n`: a
// profile's name is the admin's text, identical in both languages; product-written labels ("manual (device)",
// "manual (group X)") are translated. Neither holds a secret or an address.
type InfraLoad = { state: "ok" | "degraded" | "overloaded"; lag_p50_s: number; lag_p95_s: number; lag_max_s: number;
  runs_per_s: number; result_queue: number; result_queue_max: number; rows_per_s: number; write_failures: number;
  stretched_sensors: number; slowest: { sensor_id: number; name: string; device_name: string; lag_s: number }[];
  since: string };
// InfraLoad (ratified, b4e65eb): lag_p50 / p95 / max, runs_per_s and rows_per_s cover the last 5 minutes; `since` =
// start of the current state (server start while ok); `slowest` = at most 10 sensors by EWMA lag, only those with
// EWMA lag ≥ 1 s (a sensor 10 ms late is not "slow"), names joined at read time, deleted sensors skipped. From
// IT-X28 the minute statistics also count runs that are due and not started (data-model § Lag measurement).
type BindingListItem = {                     // [infra-F0] IT-X20: GET /api/bindings
  id: number; device: { id: number; name: string; host: string };
  template_id: string; template_name: L10n; template_version: number; instance_key: string;
  state: "active" | "paused"; feature_on: boolean; version_status: Binding["version_status"];
  label: string };                           // "<device name> / <template name in the caller's language>"
                                             //   + " (<instance_key>)" when not empty — the import matcher's label
type NodeCredentialState = { kind: string; mode: "inherit" | "profile" | "manual";
  profile_id: number | null; profile_name: string | null; has_saved_manual: boolean;
  credentials: Record<string, unknown> | null;   // manual data; secrets null + *_set (write-only, api.md § Secret fields)
  effective: CredentialOrigin };
```

**Server-written texts (normative for every infra slice; IT-X25 is the first application).** Any text the server
writes for a user to read — an error, a reason, a warning line, a label the product composes — is sent as:
- the existing plain field, unchanged (English; kept for older clients, logs, audit values, notifications), **and**
- an additive sibling `<field>_l10n: {en, he} | null` (for a list field `<field>_l10n: L10n[]` aligned item by item
  with it). `null` (or a missing key from an older server) → the client shows the plain field.
Rules: the texts live in one pure module per area (`infra/texts.py` for F0), never inline in a route; both `en` and
`he` are required and non-empty (a test calls every text function and asserts both); variable parts are values only
(names, numbers, source labels, durations formatted per language), never a secret or an address; a text that
depends on time ("paused 56 min") is computed at read time from stored facts, so it is current and a later language
needs no data migration; a text the product did not write (a target's own message passed through) is not
translated → `_l10n: null`. **Texts stored in network-line columns** (`sensors.status_message`, `events.message`,
notification bodies) stay English-only, as the network line's own: changing that is a shared mechanism the network
architect owns (owner decision list, architecture § IT.4.5). WebSocket frames carry the same `_l10n` keys as the
REST shape they mirror.
**Infra sensor messages (ONTAP 9.12.1P5 round, finding 8, 2026-12-07).** `sensors.status_message` stays stored in
English; for an infra sensor (a binding's, a detached one, or a collection-status sensor) `Sensor.status_message_l10n`
(`GET /api/sensors…`, the tree's sensor nodes and the `sensor.update` frame) is read back from it at read time by
`netmon/infra/sensor_texts.py`, as `Event.message_l10n` is: every query-status reason the collector writer stores
("Access denied", "Not present on the target", "Timed out", "Query failed", "not supported on <version>", "No data:
collection failed / the query did not run / the query returned no rows / the instance was not in the last
collection", "Instance no longer present", "Some queries failed: …", and the "New instance, confirming …" prefix).
The target's detail in parentheses stays verbatim in both languages (sanitised as stored, never re-worded); any other
message → `null`. The client uses it only while its `en` equals the message shown.

### [infra-F0] Endpoints

"infra ON" = at least one area toggle ON (else `409 feature_disabled`); for a binding: its template's
`requires.feature` ON (else `409 feature_disabled` naming it).

| Method & path | Role | Request | Response |
|---|---|---|---|
| `GET /api/infra/kinds` | viewer | — | `{"items": QueryKindInfo[]}` |
| `GET /api/infra/load` | admin | — | `InfraLoad` (available whatever the toggles: it measures every sensor's lag) |
| `POST /api/device-templates/import` | admin (cookie session, as user-template save) | `{"file_name": "x.yaml", "content": "<text>", "dry_run": true}` | `200 {"ok": bool, "summary": SafetySummary \| null, "errors": TemplateLoadError[], "digest": "<sha256>", "exists": "none" \| "user" \| "builtin"}` |
| (digest rules) | | | The apply needs `digest` from the dry run: missing or not a 64-character lowercase hex string → `422 validation_error` (`loc: ["body","digest"]`); well-formed but not the SHA-256 of the sent `content` → `409 import_digest_mismatch` (`details: [{"digest": "<the content's digest>"}]`), nothing written |
| (file names) | | | **Windows device names are refused** (native Windows installs cannot create them): an import `file_name` whose id part is, case-insensitively, `con`, `prn`, `aux`, `nul`, `com1`–`com9` or `lpt1`–`lpt9` → `422 validation_error` (`loc: ["body","file_name"]`); a template `vendor` that maps to such a folder name is stored under the folder `custom/` instead (the vendor value in the file is unchanged) |
| same | admin | `{"file_name", "content", "dry_run": false, "digest", "replace": bool}` | `201 {"template": TemplateListItem, "summary": SafetySummary}` — written to the user directory, registry reloaded. `409 import_digest_mismatch`; an existing user file needs `replace: true` (else `409 conflict`); a built-in id is an override and also needs `replace: true` (the summary says `overrides_builtin`). Schema-1 files are accepted too (summary `null`). Audit `template.import` with the summary |
| `GET /api/device-templates/{id}/export` | admin | — | the file as stored (`text/yaml` or `application/json`, attachment); built-in templates: the shipped file |
| `GET /api/device-templates/{id}/dashboards` | viewer (`dashboards` ON) | — | `{"items": [{id, title: L10n, widget_count}]}` |
| `POST /api/device-templates/{id}/dashboards/{dash}/copy` | viewer (`dashboards` ON) | `{"name"?, "owner": …}` (as `POST /api/dashboards`; `shared_all` only by admins afterwards) | `201 Dashboard` with `source.kind = "template"`. Audit `dashboard.create` (`via: "template"`) |
| `GET /api/devices/{id}/bindings` | viewer | — | `{"items": Binding[]}` |
| `GET /api/bindings` | viewer (signed-in users and API tokens; **not** kiosk screens, below); infra ON | Query `template` (template id), `group_id` (the group's subtree), `device_id`, `ids` (comma-separated, ≤ 100), `state` (`active` \| `paused`), `q`, `cursor`, `limit` (1–200, default 50) — task **IT-X20** | `{"items": BindingListItem[], "total": int, "next_cursor": string \| null}` — rules below |
| `POST /api/devices/{id}/bindings` | admin | `{"template_id": "windows_server", "params": {…}, "dry_run": true}` | `200 BindingPreview` (remote reads only; nothing stored; at most 60 s). A source paused by the authentication back-off is **not contacted** (ratified cc8193b, below) |
| same | admin | `{… "dry_run": false, "infra_kind": InfraKind \| null}` (`infra_kind` = the answer to `infra_kind_change`; omitted = unchanged) | `201 Binding`; the first collection and sync run at once (`run_soon`) — unless a burst of first collections is under way, when it is spread within its first interval (IT-X27, data-model § Lag measurement "First-collection spread"). `409 binding_exists` (same device, template, `instance_key`); `422` (`params`: `loc: ["body","params","<key>"]`); schema-1 template → `422 template_not_bindable` (apply it with the existing apply endpoint). Audit `binding.create` |
| `PATCH /api/bindings/{id}` | admin | `{"params"?: {…}, "state"?: "active" \| "paused", "dry_run"?: bool}` | `params` change with `dry_run: true` → `200 BindingPreview`; applied → `200 Binding` (snapshot re-resolved from the **same** template version). Audit `binding.update` |
| `GET /api/bindings/{id}/upgrade` | admin | — | `200 UpgradePreview`; `404 not_found` when no newer version |
| `POST /api/bindings/{id}/upgrade` | admin | `{"to_version": 4, "digest": "…", "take_new_defaults": false, "params": {"<new or changed key>": value}?}` | `200 Binding`. `params` gives values for `params_added` (and replaces values the preview flagged in `params_changed`); a param with `needs_value` and no value, or a value that fails the new definition (also a kept value under a changed definition) → `422 validation_error` (`loc: ["body","params","<key>"]`), nothing applied. Removed params are dropped. `409 upgrade_stale` when the registry changed since the preview. Thresholds the user edited are kept unless `take_new_defaults`. Audit `binding.upgrade` (param keys, never needed for secrets: params hold none) |
| `POST /api/bindings/{id}/upgrade/skip` | admin | `{"version": 4}` | `200 Binding` (badge hidden until a newer version) |
| `DELETE /api/bindings/{id}` | admin | Query **`sensors` = `keep` \| `pause` \| `delete`** (required, else `422`) | `204`; the three choices are defined under **Unbind choices** below. Audit `binding.delete` with the choice and counts |
| `POST /api/bindings/{id}/sync` | admin | — | `202` (sync of every set now). Collects **fresh**: the binding's cached query results are dropped first (only this binding's; ratified 52b0ef0), so a vanished instance is marked by this sync, not up to ½ interval later. Never delayed by the first-collection spread |
| `POST /api/bindings/{id}/probe-version` | admin | — | `200 Binding` after a version probe |
| `GET /api/bindings/{id}/sets` | viewer | — | `{"items": InstanceSet[]}` |
| `PATCH /api/infra/sets/{id}` | admin | subset of `auto_add`, `rules`, `exclude` (null = back to the template's), `max_instances`, `missing_policy`, `missing_days`, `sync_interval_s` | `200 InstanceSet`; the next sync applies it (`POST …/sync` for now). Audit `infra_set.update` |
| `GET /api/infra/sets/{id}/instances` | viewer | Query `present` (`true` \| `false` \| all), `q`, `cursor`, `limit` (≤ 500) | `{"items": Instance[], "next_cursor": …}` sorted by label |
| `POST /api/infra/sets/{id}/instances/{instance_id}/monitor` | admin | `{"monitor": "on" \| "off" \| "auto"}` | `200 Instance` (`on` creates the sensor now, even above `max_instances`; `off` deletes nothing: the sensor, if any, is paused and the row marked "never add") Audit `infra_instance.monitor` |
| `GET /api/bindings/{id}/views/{view}` | viewer | Query `cursor`, `limit` (25–100), `sort`, `dir`, `q`, `scope` = `binding` \| `service` (a service device and its `member_of` members, after S1) | `ViewPage` |
| `GET /api/views` | viewer | Query `template`, `view`, `group_id` (aggregated over every binding of the template in the group subtree), `cursor`, `limit`, `sort`, `dir`, `q` | `ViewPage` (`binding_id: null`) |
| `GET /api/devices/{id}/infra/collection` | viewer | — | `{"items": CollectionState[]}` (`credential` = the credential's name, never a secret) |
| `POST /api/devices/{id}/infra/collection/{source}/retry` | admin | — | `202`; clears the back-off of that (credential, device) pair and of the credential's global pause. Audit `infra_collection.retry` |
| `GET /api/groups/{id}/node-credentials`, `GET /api/devices/{id}/node-credentials` | admin | — | `{"items": NodeCredentialState[]}` — one per registered node-table kind |
| `PUT /api/groups/{id}/node-credentials/{kind}`, `PUT /api/devices/{id}/node-credentials/{kind}` | admin | `{"profile_id"?: int \| null, "credentials"?: {…} \| null}` — **the [profiles] mode table applies unchanged** (`K_profile_id` → `profile_id`, `K_credentials` → `credentials`) | `200 NodeCredentialState`; `422 profile_kind_mismatch`; unknown kind → `404`. Audit `group.update` / `device.update` with keys `<kind>_mode`, `<kind>_profile`, `<kind>_credentials` (secrets as `"***"`) |
| `POST /api/{groups\|devices}/{id}/node-credentials/{kind}/copy-from-profile` | admin | as [profiles] | `200 NodeCredentialState` |
| `POST /api/connection-profiles/{id}/test`, `POST /api/connection-profiles/test` | admin | kind `http_api`: `{"device_id" \| "host", "path"?: "/", "port"?: 1–65535}` — always HTTPS (the test sends the credential, so never plain HTTP); `port` default **443** (correction IT-X16: appliances on other ports are common, e.g. 8443 / 5986); `422` outside the range | `200 {"ok": true, "kind": "http_api", "host", "port", "ms", "steps": [{"step": "connect" \| "tls" \| "auth", "ok", "detail", "ms"}], "http_status": 200, "certificate_sha256": "<hex>" \| null}`; `502 http_error` with the failing step (`details` also carry `certificate_sha256` when a certificate was received). `certificate_sha256` (ratified, F0-08) is the server certificate's public fingerprint, offered for "pin this certificate" — not a secret. **Ratified (IT-X16 0f2b1de, F0-F3 a1ea44d):** the connect step's `detail` names `host:port`; `port` that is not an integer or outside 1–65535 → `422` at `["body","port"]`; `port` on another kind → `422` at `["body","port"]` "port is only valid for http_api profiles"; the `502` `details[0]` is `{step, steps, certificate_sha256}` |

> An upgrade adds channels a template gained and updates the bounds of kept ones; in 1.9 it never deletes a channel the new version dropped (it stays with no value; delete and re-bind to drop it). Channel removal is planned for 1.9.1 (infra-pending-owner § 59; docs/upgrade-notes-1.9-infra.md).

**Unbind choices (normative).** Design § 4.8 said "keep the sensors as manual sensors"; binding-only types cannot be
manual sensors (they have no manual config), so "keep" is made precise as **detached** sensors:
- `keep` — the binding's sensors stay **active as "detached" sensors**: they keep their type, channels, history and
  thresholds, `config.binding_id` is set to NULL and `config.detached_snapshot` holds the query they need, so the
  collector keeps collecting them from that frozen query (they no longer follow template upgrades or set syncs).
  The device keeps its collection status sensor while any detached sensor of that source exists.
- `pause` — as `keep`, and every sensor is paused.
- `delete` — the sensors and their history are deleted (the dialog states the count and that history goes).
- Sets, instances and views of the binding are removed in every case (instance rows are inventory of the binding).

**Readings confirmed (F0-05 / F0-06: 5b465c6, c940b83, 4b408ca).** Sync readings: data-model § `infra_instances`.
- Instances list: default `limit` 100 (max 500); `q` matches label or key (case-insensitive). `monitor: on` on an
  attributes-only set → `409 conflict`. `POST …/sync` only marks the sets due and asks for an immediate collection.
- View cells: `channel.<k>` = the channel's latest value (its status: `cell_status`, IT-X12); `device` = the device
  **name**, never the host; `status` / `since` are `null` for a row without an instance sensor.
- Sorting: one field — the request's `sort`, else the view's first `default_sort`, else `label`; ties by instance id.
  `lookup.*` fields are joined per page and are **not** sortable → `422` (`loc: ["query","sort"]`); an unknown sort
  field or a malformed cursor → `422`; a cursor made for another `sort` / `dir` / `q` → the first page.
- `q` searches label, key, the view's `attr.*` columns and the device name; a column blanked for the principal
  (`address` on a kiosk without `show_addresses`) is neither searchable nor sortable for it.
- `GET /api/views` without `group_id` = every binding of the template **whose device the caller can see** (the same
  visibility as `GET /api/bindings/{id}/views/{view}`, so the aggregate never shows a row the per-binding endpoint
  would not); the view definition is taken from the newest bound template version that holds it (bindings follow
  their snapshot), else from the registry's template (an empty page); unknown group or view → `404`.
- `scope=service`: accepted now; until S1 creates `member_of` relations it means the binding itself (S1 widens it
  with no client change).
- Dashboard widgets over infra (§ [dash-D1] Batch data): computed with the viewer's principal exactly as these
  endpoints (a binding is visible when its device is; kiosk: inside the screen's scope; `address` columns blanked
  without `show_addresses`). `template_sensor` on `value` / `gauge` = the **first** visible sensor of that template
  sensor (or rollup) in the scope, ordered by device name then sensor id — the payload names the sensor and its
  device, so the choice is visible; on `chart` up to `options.top` (else `dashboards_max_chart_series`) of them, with
  `truncated: true` when more matched; `channel: null` = each sensor's primary channel. `status_grid` /
  `status_list` over a view: one item per row **that has an instance sensor** (`of: "sensors"`, `id` = sensor id,
  `name` = instance label); rows without a sensor have no status and are not items (the view table lists them);
  bounded by `dashboards_max_selector_items` and the view cap, `truncated: true` when cut. A view `table` left at the
  selector-table option defaults shows the view's columns and default sort; otherwise `columns` picks view fields and
  `sort.col` is a view field; a stale page sort / cursor → the first page. Template's feature OFF →
  `unavailable / feature_off` (`reason_detail` = the feature).

**`GET /api/bindings` — bindings by template (task IT-X20; for the dashboard binding-variable picker and the import
wizard's binding finder).**
- **Visibility:** only bindings whose device the caller can see (the rule of `GET /api/views`; today every signed-in
  user sees every device, so scoped permissions narrow it with no client change). An id in `ids` that is not visible
  or does not exist is simply absent (never `404`, never a hint that it exists).
- **Kiosk screens** never call it: a kiosk has no user and uses variable defaults (§ [dash-D1] Kiosk principal), so
  there is nothing to pick. It is not a kiosk endpoint: a kiosk screen's credential is refused exactly as on
  `GET /api/devices/{id}/bindings`.
- **Feature:** at least one infra area ON, else `409 feature_disabled` (with every area OFF no infra data is
  listed; owner rule "OFF = exactly today"). Bindings whose template's feature is OFF while another area is ON are
  **listed** with `feature_on: false` — the import matcher matches them too, and the picker shows them disabled with
  the feature's name rather than hiding them.
- **Filters** (all optional, combined with AND): `template` exact id; `group_id` = devices in that group's subtree
  (unknown group → `404`); `device_id`; `ids`; `state`; `q` = case-insensitive substring of the device name, the
  device host or the `instance_key`. Unknown query key → ignored (as every list endpoint); a malformed value →
  `422` at `["query","<key>"]`.
- **Order and paging:** device name (case-insensitive), template id, `instance_key`, id; keyset cursor over that
  key; a cursor made for other filters → the first page. `total` = the count under the filters. A fixed number of
  statements per page whatever the page size (one page query + one count; names joined, never per row).
- **Several instances:** a device with several bindings of one template (different `instance_key`, e.g. SQL named
  instances) yields one item each; `label` tells them apart. The picker therefore always offers an explicit choice.
- No `GET /api/bindings/{id}`: a client that holds binding ids (a variable's value, an import mapping) reads their
  labels with `ids=`, in one call for many.

**Ratified at the F0 completion pass (architect, 2026-12-02).**
- **Preview / version probe and the back-off (cc8193b).** The dry-run preview and every version probe (bind time,
  `probe-version`, the daily probe) authenticate with the device's resolved credential exactly as the collector. A
  (device, source) or credential **paused by the authentication back-off is not contacted**: its queries read
  `status: "denied"` with the paused message as `message` (remaining time), `rows: 0`; nothing is sent to the target;
  a preview or probe **never changes back-off state** (it neither counts failures nor clears a pause). "Retry now"
  (`POST …/infra/collection/{source}/retry`) is the way to try again.
- **Back-off message (QA 0563e9f).** The text states the pause **remaining** when the text is produced ("paused 56
  min to avoid locking the account"; ≥ 1 h as hours with one decimal, ≥ 1 min whole minutes, else seconds), not the
  configured length; the contract example "paused 1 h" is the text at the moment the pause starts. The exact end is
  `backoff_until`; the UI shows "paused until <local time>".
- **Node credentials saved after the node (a1ea44d).** The group / device form saves the node (`POST` / `PATCH`)
  first and then `PUT …/node-credentials/http_api` — two requests. **Accepted** (no transactional endpoint): the
  device / group endpoints are network-line contracts, the credential write has its own audit action and
  validation, and a new device has no id before its `POST`. Condition (task **IT-X19**): when the node saved and the
  credential `PUT` failed, the form says so in plain words ("The device was saved. Its HTTPS API credentials were
  not saved: <reason>") and a second "Save" re-sends **only** what failed — it must never create the node a second
  time (today it does: `frontend/src/components/EntityForms.tsx:318-321` and `:130-133` call `createDevice` /
  `createGroup` again because the hook's `saved` node is not updated after the first `POST`).
- **Dashboard import readings (IT-X13, 4d1e6c4):** `used_by` lists widgets in definition order, then `var:<key>`;
  a widget scoped `{var: k}` uses the refs of variable k's **default**; `templates` also lists the template of a
  binding ref; templates sorted by id, widgets in definition order; warning lines count distinct widgets per class
  (singular "1 widget uses …"); `ambiguous` refs are not "could not be matched" (the user picks one).

### [infra-F0] Errors

| Status | Code | When |
|---|---|---|
| 422 | `binding_only_sensor_type` | creating a sensor of a binding-only type, or changing its `config` / `type` |
| 409 | `binding_exists` | a second binding of the same template and `instance_key` on a device |
| 409 | `unbind_plan_changed` | `DELETE /api/bindings/{id}` of a vCenter / ESXi source or a cluster: the devices it would unlink or delete kept changing while their locks were taken: each time the plan moved (more than 3 device rounds in an attempt, or a device appearing after the binding lock) the attempt rolled back and restarted from scratch, and the restarts ran out (settings `infra_unbind_max_rounds` 3, `infra_unbind_max_restarts` 3, `infra_unbind_backoff_ms` 50 doubled per restart: 4 attempts, 50 / 100 / 200 ms apart by default; architecture § IT.3.14). Nothing was deleted; try again. `details: [{"binding_id", "message_l10n": {en, he}}]` ("The devices of this source changed while it was being removed. Try again." / "ההתקנים של מקור זה השתנו בזמן ההסרה. נסו שוב.") |
| 422 | `template_not_bindable` | binding a schema-1 template |
| 409 | `upgrade_stale` | the template changed between upgrade preview and apply |
| 409 | `import_digest_mismatch` | template import apply with other content than previewed |
| 502 | `http_error` | `http_api` connection test failed (`message`: step and reason, sanitised) |

### [infra-F0] Audit actions (feature `audit`)

`template.import` (file, id, version, `summary` without row data), `binding.create`, `binding.update`,
`binding.upgrade` (from / to version, `take_new_defaults`), `binding.delete` (`sensors` choice, counts),
`infra_set.update`, `infra_instance.monitor`, `infra_collection.retry`, node credentials through `group.update` /
`device.update`; actor `system` for automatic sync additions / pauses (`infra_set.sync`), auto-upgrades
(`binding.upgrade` with `auto: true`) and the credential pause (`infra_credential.pause`, credential name and target
count). Connection tests: `connection_profile.test` as [profiles].

### [infra-F0] WebSocket

| type | data | When / who |
|---|---|---|
| `infra.instances` | `{"binding_id": 7, "set_key": "services", "added": 0, "removed": 1, "changed": 4}` | after a collection / sync changed instance rows; debounced ≥ 5 s per binding; **only sockets subscribed to `bindings:<id>`** |
| `infra.collection` | `CollectionState` (with `error_l10n` / `credential_l10n`, computed when the frame is sent) | a (device, source) changed state; all |
| `infra.load` | `{"state": "degraded", "lag_p95_s": 45.2}` | load state change; admins only. **Ratified (b4e65eb):** the load is measured and `GET /api/infra/load` answers whatever the toggles, but this frame and the `system` event are sent / written **only while at least one infra area is ON** (with every area OFF nothing new appears on sockets or in events) |
| `config.changed` | entities `"binding"`, `"infra_set"`, `"node_credential"` | as today; all (`node_credential`: admins only) |

### [infra-F0] Health details

`GET /api/health/details` gains **`"infra_load": "ok" | "degraded" | "overloaded"`** (task IT-X22) — the monitoring
load state of `GET /api/infra/load`, nothing else (no sensor or device names: the endpoint is open to every role and
to API tokens). The key is **absent while every infra area is OFF**, so the answer is byte-identical to today's then
(owner rule "OFF = exactly today"). Why a key: operators' own checks (`ops/status.sh`, external monitoring of the
monitor, CI) read this endpoint, not the admin-only `GET /api/infra/load`; a degraded collector must be visible to
them without an admin session. `status` is **not** changed by it (`"degraded"` there keeps its meaning: database /
poller trouble). The System health page shows the details from `GET /api/infra/load` (admins).

## [infra-S1] VMware vCenter / ESXi

Infrastructure line, slice S1: the `vsphere` collector, the `vmware_vcenter` / `vmware_esxi_host` templates, the
inventory (`infra_objects`), the VM list, promotion, inventory conditions, host devices, the privilege check and
`dependency_mode = infra`. Data model: [data-model.md § [infra-S1]](data-model.md#infra-s1-vmware-vcenter--esxi-infrastructure-line-slice-s1).
Architecture: architecture.md § IT.6. Builds on § [infra-F0] (bindings, views, node credentials, collection state).

**Feature.** Every endpoint below needs **`infra_virtualization`** ON; OFF → `409 feature_disabled` with `details:
[{"feature": "infra_virtualization"}]` (whatever the other areas). Network endpoints that gain [infra-S1] keys keep
working with the feature OFF and then never show the new keys / values (below). With the feature OFF nothing new is
sent on sockets.

### [infra-S1] Type changes (additive; the [infra-F0] "present only when it carries infrastructure data" rule)

| Type | Change |
|---|---|
| `Device` | `infra_source: {binding_id: number; source_device_id: number; source_name: string; object_id: number; type: "vm" \| "host"; ref: string; exists: boolean; deleted_at: string \| null} ` — present only on a device linked to an inventory object (a promoted VM, a host device); `exists: false` = "source object no longer exists". `infra_warnings: ("excess_privileges_accepted" \| "excess_privileges" \| "privileges_unknown")[]` — present only when not empty (the vCenter device's permanent mark, data-model § `infra_vsphere_sources`) |
| `TreeDevice` (`GET /api/tree`) | `infra_warnings` — the same list as on `Device`, present only when not empty (additive; network-line tree rows unchanged otherwise; lead ruling on S1-F4, 2026-12-03). Not carried in the tree's live-update frames except when the list itself changes (network-line lead condition: no extra frames for a large tree) |
| `Dependency` | `mode` gains `"infra"` (then `device_id` / `sensor_id` / names are `null`). `PUT`/`PATCH` of a device or group dependency with `mode: "infra"` while `infra_virtualization` is OFF → `409 feature_disabled`; with a `device_id` / `sensor_id` → `422` (`loc: ["body","dependency","device_id"]`) |
| `EffectiveDependency` | `source` gains `"infra"` (the parent is the VM's current host; `group_id` set when a group's `infra` mode decided); `sensor_id` / `sensor_name` = the host's dependency sensor (ping, else the binding's availability sensor, else null) |
| `MaintenanceWindow` | `infra_follow: "host"` — present only on a window NetworkMonitor opened for a host in maintenance mode (data-model § Host maintenance mode); such a window is **read-only for edit** (`PATCH` → `409 infra_follow_window`; the UI labels it "Opened by VMware maintenance follow" and offers no edit) and may be **ended early by delete** (confirmation; it is then not re-opened for that maintenance period) — network-line lead condition, 2026-12-03 |
| `ConnectionProfile.kind` / `CredentialKind` | gains `"vsphere"` (a new value) |
| `QueryKindInfo` (`GET /api/infra/kinds`) | the `vsphere` entry; `installed: false` when the `pyvmomi` package cannot be imported (the source then reports "collector not installed", architecture § IT.6.1). The endpoint itself (an [infra-F0] row, first implemented with S1-01): viewer, any infra area ON (else `409 feature_disabled`); harness-only kinds (`synthetic`) are listed only while the load harness is loaded; a kind without declared field help lists `fields: []` (today `http_get`) |
| `BindingPreview` | `vsphere: VspherePreview \| null` — present (non-null) for `vmware_vcenter` and standalone `vmware_esxi_host`; always present as `null` for other schema-2 templates (a new key of an infra type: always-present convention) |
| `Binding` | `via_binding_id: number \| null`, `object_ref: string \| null` (always present, infra type). **S1 decision 6:** `support: {range: string; phase: string \| null; phase_ends: string \| null; support_ends: string \| null; ended: boolean; days_left: number \| null; notice: boolean} \| null` — computed at read time from the snapshot's support phases, `detected_version` and today's date in the installation time zone (`null` without a detected version or without phases for its range); `version_status` in the answer is computed the same way (equal to the stored value after the daily support pass). `BindingPreview` and `BindingListItem` carry the same `support` |
| `Sensor` | `forecast: {channel: string; state: "ok" \| "not_enough_data" \| "not_growing" \| "too_noisy" \| "no_capacity"; days: number \| null; days_of_data: number; window_days: number; text: {en: string; he: string}}` — present only on a sensor with a `forecast_days` channel that has been evaluated (data-model § [infra-S1] Capacity forecast); `days` equals the channel's `last_value` when `state = "ok"`, else `null`. Not carried in `sensor.update` frames (the client refetches on `config.changed` / opening the sensor, as for other detail keys) |
| `ViewPage` | rows of an **object view** (`views[].objects`, architecture § IT.6.5) have `instance_id` = the `infra_objects.id`, `present` = `deleted_at IS NULL`; same shape otherwise |

### [infra-S1] Types

```ts
type PrivilegeReport = {
  state: "not_checked" | "read_only" | "excess" | "unknown";
  method: "has_privilege_on_entities" | "fetch_user_privileges" | "none" | null;
  excess: { privilege: string; entities: string[]; more: number;       // sorted by privilege; entities ≤ 5 names
            privilege_l10n?: L10n | null }[];
      // [infra-owner] l10n (68b24b14): `privilege_l10n` = the entry in en / he, built at read time from the stored
      // English `privilege` (names inside it — group, role, database, permission, path, query — are data, the same in
      // both languages). Present (L10n or null) on the WinRM (S3, with the S4 cluster entry), ONTAP (S2) and SQL
      // Server (S5) reports; null = an entry this build does not recognise (the client shows `privilege`); absent on
      // the vSphere (privilege ids stay codes) and Exchange (cmdlet names) reports. `privilege` and `digest` unchanged
  digest: string | null;                     // SHA-256 of the sorted excess privilege ids; what an acceptance names
  checked_at: string | null;
  blocking: boolean;                         // true = collection is blocked now (excess, not accepted, protection ON)
  message_l10n: L10n };                      // "The account has 14 privileges beyond read: …" / "Privileges could not be read …"
                                             // [infra-owner] l10n: for WinRM / ONTAP / SQL reports `he` lists the
                                             // entries' Hebrew texts (first 5, as `en`)
                                             // [1.9] owner round §4 (d0ef84cf): in the vSphere bind preview only, when
                                             // the preview's inventory read completed and holds 0 hosts AND 0 VMs, a
                                             // hint is appended (en / he): the account sees no hosts and no VMs, check
                                             // that its role is assigned on the vCenter object with "Propagate to
                                             // children". Information only: state, blocking, digest and
                                             // BindingPreview.warnings unchanged; no hint when the inventory was not
                                             // read or anything is visible
type VsphereSource = {
  binding_id: number; device_id: number; device_name: string;
  api_type: "VirtualCenter" | "HostAgent" | null; version: string | null; build: string | null;
  version_status: Binding["version_status"];   // computed at read time with `support` (as every other source)
  support: Binding["support"];               // ESXi finding 5: the vCenter card's support phase
  privileges: PrivilegeReport;
  risk: { accepted: boolean; accepted_at: string | null; accepted_by: string | null;   // username snapshot
          digest: string | null; current: boolean };   // current: the accepted digest equals today's
  hosts: { confirmed: boolean; group_id: number | null; group_name: string | null; auto_add: boolean;
           devices: number; not_added_limit: number; needs_decision: number; removed_with_device: number;
           cap: number };
  counts: { vm: number; template: number; host: number; cluster: number; datastore: number; removed_vm: number;
            removed_template: number; promoted_vm: number };
      // [1.9] owner round §4 (4bddb1a5): a VM template (`attributes.template` = true) is counted in `template`, never
      // in `vm`; a removed one in `removed_template`, never in `removed_vm` (vSphere 205 VMs + 6 templates: `vm` 205,
      // `template` 6). The UI shows the template counts beside the VM count; an older server omits both keys (read 0)
  promote_cap: number;
  stale: boolean;                            // feature OFF, collection not ok, or blocked: the inventory may be old
  last_update_at: string | null;
  collection: CollectionState | null };      // the (device, "vsphere") state, [infra-F0] shape; state may be "blocked";
                                             // null until the first collection (e.g. right after bind)
type HostPreviewItem = { object_id: number; ref: string; name: string; cluster: string | null;
  connection: string | null; mgmt_ip: string | null; version: string | null;
  device_id: number | null;                  // already a host device of this vCenter
  match: { device_id: number; device_name: string; by: "name" | "address" } | null;   // unique match only
  // [S1-14] object_id is 0 in the bind dry run (nothing stored yet; overrides are keyed by ref)
  ambiguous: boolean;                        // more than one device matches: never linked automatically
  proposed: "link" | "create" | "skip" | "existing";
  over_cap: boolean };
type HostPreview = { items: HostPreviewItem[]; total: number; would_create: number; would_link: number;
  over_cap: number; cap: number };
type ConditionInfo = { condition: "power_off_unexpected" | "snapshot_age" | "tools_not_running" | "heartbeat_lost"
                         | "guest_disk_full";
  name: L10n; enabled: boolean; params: Record<string, number | boolean>;
  param_defs: { key: string; type: "integer" | "boolean"; min: number | null; max: number | null; unit: string | null;
                label: L10n }[];
  sensor_id: number | null; objects: { down: number; warning: number } };
type VspherePreview = {                      // in the bind dry run of vmware_vcenter / standalone vmware_esxi_host
  about: { api_type: string; version: string; build: string; product: string } | null;   // null: no login
                                             // (product = vCenter `about.name`); the block's own problems (inventory
                                             // or privileges not read in time) are added to BindingPreview.warnings
  privileges: PrivilegeReport;
  hosts: HostPreview | null;                 // null for a standalone ESXi
  conditions: ConditionInfo[];               // objects = what each condition would flag right now
  tags_available: boolean;
  inventory: { vm: number; template: number; host: number; cluster: number; datastore: number } };
                                             // [1.9] owner round §4: `vm` excludes templates, `template` counts them
type InfraObject = {
  id: number; binding_id: number; source_device_id: number; source_name: string;
  type: "vm" | "host" | "cluster" | "datastore" | "datacenter" | "folder" | "resource_pool";
  ref: string; name: string;
  attributes: Record<string, string | number | boolean | null | string[]>;   // data-model § attributes per type;
                                             // `tags` is a string[] (reading S1-F1)
  host: { ref: string; name: string; device_id: number | null } | null;          // VMs: names joined at read time
  cluster: { ref: string; name: string } | null;
  datastores: { ref: string; name: string }[];   // VMs / hosts: resolved server-side (same join as host / cluster); [] otherwise
  conditions: Record<string, { state: "warning" | "down"; since: string; detail: string; detail_l10n: L10n }>;
      // [infra-owner] l10n (68b24b14): `detail_l10n` is always present; every vSphere condition (power_off_unexpected
      // sources user / user_unnamed / guest / unknown / maintenance, snapshot_age, heartbeat_lost, tools_not_running,
      // guest_disk_full) is stored with its Hebrew text (values — user name, days, tools state, % — are data).
      // A condition stored before then, until it is re-evaluated: `{en: detail, he: detail}`. `detail` = `detail_l10n.en`
  status: "up" | "warning" | "down";         // worst condition state; "up" when none
  device: { id: number; name: string } | null;                      // promoted / host device
  first_seen: string; last_seen: string; deleted_at: string | null };
type ObjectPage = { items: InfraObject[]; total: number; capped: boolean; next_cursor: string | null;
  facets: { power: Record<string, number>; condition: Record<string, number>; promoted: number;
            vm_kind: { vm: number; template: number } } | null;
      // [1.9] owner round §4: `vm_kind` (type `vm`) = VMs and templates, each counted under every other filter
      // (not under `vm_kind` itself); `power` / `condition` / `promoted` are counted under `vm_kind`
  stale: boolean };
type PromoteRequest = { object_ids: number[];                     // 1–100, VMs (and hosts not yet devices)
  group_id: number; templates: string[];                          // ≤ 10 template ids, applied / bound with defaults
  add_ping: boolean; link?: Record<string, number>;               // object id → existing device id to link instead
  dry_run: boolean };
type PromoteResult = {
  created: { object_id: number; device_id: number | null; name: string; templates: { id: string; ok: boolean;
             message: string | null }[];
             match?: { device_id: number; device_name: string; by: "name" | "address" } | null;  // dry run only
             ambiguous?: boolean }[];                             // device_id null in a dry run; match / ambiguous:
             // the same matching rules as HostPreviewItem (lead ruling on S1-F4, 2026-12-03): a unique match is offered
             // as a link suggestion (the client sends it in `link`), an ambiguous one is never linked automatically
  linked: { object_id: number; device_id: number }[];
  skipped: { object_id: number; reason: "already_device" | "vm_template" | "removed" | "not_found" | "not_promotable" }[];
  count_after: number; cap: number };        // VM devices of this vCenter after the request; manual promote is not capped
type PromotionRule = { id: number; binding_id: number; name: string; enabled: boolean;
  match: { folder?: string[]; tag?: string[]; name_regex?: string; power?: ("on" | "off" | "suspended")[] };
  group_id: number | null; group_name: string | null; templates: string[]; add_ping: boolean; sort_order: number;
  definition_digest: string; previewed: boolean;                  // previewed: the stored definition was previewed
  last_run_at: string | null;
  last_result: { matched: number; promoted: number; already: number; capped: number; errors: string[] } | null;
  created_at: string; updated_at: string };
type RulePreview = { digest: string;          // the definition digest to send when enabling
  matched: number; already_devices: number; would_promote: number; over_cap: number; cap: number;
  claimed_by_earlier_rules: number;           // matching VMs an earlier enabled rule takes first
  tags_available: boolean;
  sample: { object_id: number; name: string; folder_path: string | null; power: string }[] };   // ≤ 20
```

### [infra-S1] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/connection-profiles/test`, `POST /api/connection-profiles/{id}/test` | admin | kind `vsphere`: `{"device_id" \| "host", "port"?: 1–65535}` (default: the credential's `port`, else 443) | `200 {"ok": true, "kind": "vsphere", "host", "port", "ms", "steps": [{"step": "connect" \| "tls" \| "auth" \| "about" \| "privileges", "ok", "detail", "ms"}], "about": {…} \| null, "privileges": PrivilegeReport, "certificate_sha256": "<hex>" \| null}`; `502 vsphere_error` with the failing step (`details[0] = {step, steps, certificate_sha256, message_l10n}`, as F0's `http_error`; `message_l10n`: `{en, he}` \| `null` — additive and optional (an older server omits it): a known cause with its fix, else `null`; the UI shows it in the viewer's language, else `message`). An account vCenter authenticates but refuses at Login (`vim.fault.NoPermission`, no permission on the root folder) is step `auth`, error class `access_denied` (not `auth_failed`: no authentication back-off), `message_l10n` = assign the Read-only role on the vCenter object (top of Hosts and Clusters, or Global Permissions) with Propagate to children [a694d2c]. Logs out at the end; stores nothing (a test never pins, never accepts). `ok` is `true` also with `state: "excess"` (the connection works; the report says what blocks) |
| `PUT /api/{groups\|devices}/{id}/node-credentials/vsphere` | admin | [infra-F0] shape | as F0 (kind `vsphere`) |
| `POST /api/devices/{id}/bindings` (`vmware_vcenter`, `dry_run: true`) | admin | as F0 | `200 BindingPreview` with `vsphere: VspherePreview` (one login, the privilege check, one inventory read; nothing stored; ≤ 60 s — on a very large inventory the counts may be `capped` by the deadline, said in `warnings`) |
| same, `dry_run: false` | admin | F0 body + `"vsphere": {"conditions"?: {"<condition>": bool}, "hosts"?: {"group_id": int, "auto_add"?: bool, "overrides"?: {"<object ref>": "link" \| "create" \| "skip"}} \| null, "accept_risk_digest"?: string}` | `201 Binding`. `hosts` omitted / null = host devices **not** created now (confirm later). With `hosts`, the host devices are created right after the binding's **first inventory write** (they need the stored inventory): the choice is stored with the binding (`infra_vsphere_sources.pending_hosts`, survives a restart) and applied as the binding user. `422` under `["body","vsphere",…]`: an unknown condition, `hosts` on a standalone ESXi, an unknown `hosts.group_id`, `vsphere` on another template. `accept_risk_digest` = the preview's `privileges.digest`: records the acceptance with the binding (else an `excess` account is bound **blocked**). A digest that is not today's → `409 privileges_changed` (`details: [{"digest": "<current>"}]`), nothing created. Audit `binding.create` (+ `infra_vsphere.risk_accept`, `infra_vsphere.hosts_confirm` when given; the order of these rows is not part of the contract) |
| `GET /api/infra/vsphere` | viewer | — | `{"items": VsphereSource[]}` (every vCenter / standalone ESXi binding whose device the caller can see — every device today, the product has no per-group visibility; `privileges.excess` only for admins, `[]` for others) |
| `GET /api/infra/vsphere/{binding_id}` | viewer | — | `VsphereSource`; `404` for an invisible or non-vSphere binding |
| `POST /api/infra/vsphere/{binding_id}/privileges/check` | admin | — | `200 VsphereSource` after a fresh check (does not change an acceptance; may block or unblock per the rules) |
| `POST /api/infra/vsphere/{binding_id}/privileges/accept` | admin | `{"digest": "<64 hex>", "confirm": "accept_risk"}` | `200 VsphereSource`; `409 privileges_changed` when `digest` ≠ the current `privileges_digest`; `409 conflict` when the state is not `excess`; `confirm` must be the literal (the UI's explicit "I accept the risk" step; `422` otherwise). Collection starts at once (`run_soon`). Audit `infra_vsphere.risk_accept` with the excess privilege ids |
| `DELETE /api/infra/vsphere/{binding_id}/privileges/accept` | admin | — | `200 VsphereSource` (blocked again at once while the state is `excess` and the protection is ON). Audit `infra_vsphere.risk_withdraw` |
| `GET /api/infra/vsphere/{binding_id}/hosts/preview` | admin | — | `200 HostPreview` from the stored inventory (no remote call) |
| `POST /api/infra/vsphere/{binding_id}/hosts/confirm` | admin | `{"group_id": int, "auto_add": bool, "overrides"?: {"<ref>": "link" \| "create" \| "skip"}}` | `200 {"created": int, "linked": int, "skipped": int, "over_cap": int, "source": VsphereSource}`; unknown group → `422`; a `link` for an ambiguous or missing match → `422` (`loc: ["body","overrides","<ref>"]`). Repeatable: later calls handle hosts that are not devices yet and update `group_id` / `auto_add` (existing host devices are not moved). Audit `infra_vsphere.hosts_confirm` |
| `GET /api/infra/vsphere/{binding_id}/conditions` | viewer | — | `{"items": ConditionInfo[]}` in the order of the type's union above (the data-model CHECK order). A condition switched off **at bind** has no sensor yet (`sensor_id: null`; created when it is switched on); one switched off later keeps its sensor, paused |
| `PUT /api/infra/vsphere/{binding_id}/conditions/{condition}` | admin | `{"enabled"?: bool, "params"?: {…}}` (unknown param / out of range / wrong type → `422` at `["body","params","<key>"]`; `down_days` < `warning_days` (`down_pct` < `warning_pct`) → `422` at the **down** key) | `200 ConditionInfo`; a condition name not in the list → `404`. Audit `infra_condition.update` |
| `GET /api/infra/objects` | viewer | Query below | `ObjectPage` |
| `GET /api/infra/objects/{id}` | viewer | — | `InfraObject` (also a removed one) |
| `POST /api/infra/objects/promote` | admin | `PromoteRequest` | `200 PromoteResult` (dry run: nothing written) / `201 PromoteResult`; objects of several vCenters in one request → `422`. Audit `infra_object.promote` (object refs, names, group, templates, counts) |
| `GET /api/infra/vsphere/{binding_id}/promotion-rules` | viewer | — | `{"items": PromotionRule[]}` (order: `sort_order`, id) |
| `POST /api/infra/vsphere/{binding_id}/promotion-rules` | admin | `{name, match, group_id, templates, add_ping, sort_order}` | `201 PromotionRule` — always stored `enabled: false`. `422` per field (`name_regex` RE2 ≤ 200 → `invalid regex: …`; empty `match` → `a rule needs at least one condition`; unknown template → `unknown template: X`); duplicate name → `409 conflict`. Audit `infra_promotion_rule.create` |
| `POST /api/infra/vsphere/{binding_id}/promotion-rules/preview` | admin | a rule body (unsaved) | `200 RulePreview` (from the stored inventory; no remote call) |
| `POST /api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}/preview` | admin | — | `200 RulePreview` of the stored rule; records `previewed_digest` |
| `PATCH /api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}` | admin | subset of the create body, `enabled`, `preview_digest` | `200 PromotionRule`. Enabling, or changing the definition of an enabled rule, needs `preview_digest` = the new definition's digest from a preview → else `409 preview_required` (nothing changed). Enabling runs the rule at once over all VMs (in the writer, not the request). Audit `infra_promotion_rule.update` |
| `DELETE /api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}` | admin | — | `204`; devices it created are untouched. Audit `infra_promotion_rule.delete` |
| `DELETE /api/bindings/{id}` for a `vmware_vcenter` binding | admin | F0 query `sensors` + **`devices` = `keep` \| `pause` \| `delete`** (required for a vCenter binding that has host or promoted VM devices, else `422`) | `204`. The `sensors` choice applies to the vCenter's and its via-bindings' sensors; `devices` to the host devices it created and the VMs promoted from it (`keep`: **they stay as ordinary devices; they are no longer linked to vCenter** — no `infra_source`, no mark: after the unbind the vCenter is no longer a source (lead ruling on S1-10, 2026-12-03; the dialog and the `422` message say so explicitly); `pause`: also disabled; `delete`: deleted with their history — the dialog states the counts). Linked pre-existing devices are never deleted (only unlinked). Which devices the vCenter created and which it linked is kept on the inventory object (data-model `attributes.device_origin`). Audit `binding.delete` with both choices and counts (`devices_created`, `devices_linked`, `devices_deleted`) |

**`GET /api/infra/objects` — the VM list (design § 6.2; rule (a): server-side filtering and paging).**
- Query: `type` (default `vm`; `host`, `cluster`, `datastore`), `binding_id` or `source_device_id` (one vCenter; else
  every visible vCenter), `q` (case-insensitive substring of name, `ip`, `hostname`, `guest_os`), `power` (comma
  list), `host` (ref), `cluster` (ref), `folder` (path prefix), `tag` (exact name), `condition` (`any` or a condition
  id), `status` (`up` \| `warning` \| `down`), `promoted` (`true` \| `false`), `removed` (`hide` default \|
  `include` \| `only` — renamed from `include_removed`, reading S1-F1: the same tri-state as the `infra.vms.view`
  preference), `sort` (`name` default, `power`, `host`, `cluster`, `guest_os`, `ip`, `cpu_mhz`,
  `mem_mb_used`, `snapshot_oldest_age_d`, `snapshot_count`, `status`, `first_seen`, `deleted_at`), `dir`, `cursor`,
  `limit` (25–500, default 100), `facets` (`true` adds `facets`, counted under every filter except the facet's own),
  **`vm_kind`** (**[1.9] owner round §4**, 4bddb1a5: `vm` default \| `template` \| `all`; type `vm` only — VMs,
  VM templates (`attributes.template` = true) or both. The default `vm` makes the list agree with
  `VsphereSource.counts.vm`. Another value → `422` at `["query","vm_kind"]`; `template` with a `type` other than
  `vm` → `422` at the same loc (`vm` / `all` are accepted and ignored there). Facet `vm_kind: {vm, template}`).
  Object views over `vm` (Virtual machines, Snapshots) list VMs only, never templates.
- Order: the sort field, then `lower(name)`, then id; keyset cursor; a cursor made for other filters / sort → the
  first page; malformed → `422`. `total` counted under the filters, **capped** at `infra_view_max_rows` (`capped:
  true`, `total` = the cap) so a count never scans unbounded; the page itself is never capped.
- A fixed number of statements per page (page, count, facets when asked, one join for host / cluster / device names),
  independent of the page size and of the inventory size (asserted by a test at 50 and 5 000 objects).
- Visibility: objects of bindings whose device the caller can see (F0 rule); `device` only when that device is
  visible. Kiosk screens are refused (as `GET /api/bindings`). `stale: true` while the source is not collecting.
- Snapshot age and other derived values are computed at read time from stored times (current without writes).
- **Typeahead for the host / cluster pickers** (reading S1-F1: no "list 500"): `GET /api/infra/objects?type=host|cluster
  &binding_id=…&q=…&limit=…` — `q` matches the name case-insensitively, **prefix matches first**, then other
  substring matches, each by `lower(name)`; `limit` for `type` `host` / `cluster` / `datastore` is 1 –
  `infra_object_picker_max` (setting, default **50**, range 10–1000, reason: "a picker shows a short list to choose
  from; typing narrows it — a long list would only slow the screen"); a larger `limit` is **clamped** to the
  setting, not refused (the UI cannot read an admin setting; lead ruling on S1-F1b, 2026-12-03); `limit` < 1 → `422`. Removed objects are excluded
  unless `removed` says otherwise; `facets` is ignored. The answer is the ordinary `ObjectPage` (`next_cursor` may be
  used, but pickers type instead of paging). The VM list's `limit` range (25–500) applies to `type=vm` only.

### [infra-S1] Errors

| Status | Code | When |
|---|---|---|
| 409 | `feature_disabled` | `infra_virtualization` OFF (every [infra-S1] endpoint; `mode: infra` in a dependency) |
| 409 | `privileges_changed` | an acceptance names a digest that is not the current excess set |
| 409 | `preview_required` | enabling a promotion rule, or changing an enabled rule's definition, without the matching preview digest |
| 422 | `not_vsphere_binding` | a `{binding_id}` of [infra-S1] paths that is not a `vmware_vcenter` / standalone `vmware_esxi_host` binding |
| 502 | `vsphere_error` | `vsphere` connection test failed (`message`: step and sanitised reason; `details[0].message_l10n` `{en, he}` \| `null`, optional: a known cause with its fix, e.g. NoPermission at Login → step `auth`, class `access_denied`) |

### [infra-S1] Audit actions (feature `audit`)

`infra_vsphere.risk_accept` (binding, device, privilege ids, digest), `infra_vsphere.risk_withdraw`,
`infra_vsphere.hosts_confirm` (group, auto_add, counts, overrides), `infra_condition.update`,
`infra_object.promote` (`rule_id` and actor `system` when a rule did it), `infra_promotion_rule.create` / `update` /
`delete`, `binding.delete` with `devices`; actor `system`: `infra_vsphere.host_add` (host devices added later),
`infra_vsphere.blocked` / `infra_vsphere.unblocked` (a check changed the state; privilege ids), `infra_promotion_rule.disable`
(its group was deleted). Connection tests: `connection_profile.test` as [profiles]. Audit values never hold the
password; usernames of the vSphere account are not logged in audit values either (the credential's name is).

### [infra-S1] WebSocket

| type | data | When / who |
|---|---|---|
| `infra.inventory` | `{"binding_id": 7, "added": 2, "changed": 40, "removed": 1, "conditions_changed": 3}` | after an inventory update batch changed rows; debounced ≥ 5 s per binding; **only sockets subscribed to `bindings:<id>`** (the F0 id topic; the VM list subscribes to the vCenters it shows) |
| `infra.collection` | F0 `CollectionState` (state may be `blocked`, `error_class` `excess_privileges`) | as F0 |
| `config.changed` | entities `"infra_promotion_rule"`, `"infra_vsphere_source"`, `"infra_condition"`; devices created / linked by host confirmation or promotion use the existing `device` entity (one frame per batch, `ids` listed) | admins for rules / sources; devices as today |

### [infra-S1] Settings

The keys of data-model § [infra-S1] Settings keys are top-level `Settings` keys (always present, at their defaults
while the feature is OFF — the F0 rule for the admin `Settings` object); `infra_collect_threads_vsphere` is automatic
and therefore listed in `settings_automatic` (QA's OFF golden: `NEW_SETTINGS` gains the keys and the third automatic
entry).

## [infra-S2] NetApp ONTAP

Infrastructure line, slice S2: the `rest_get` kind, the `storage_api` credential kind, the `netapp_ontap` template,
the ONTAP privilege check and vendor events. Data model: [data-model.md § [infra-S2]](data-model.md#infra-s2-netapp-ontap-infrastructure-line-slice-s2).
Architecture: architecture.md § IT.7. Builds on § [infra-F0] (bindings, views, sets, node credentials, collection
state) and § [infra-S1] (`PrivilegeReport`, warning marks, `Binding.support`, `Sensor.forecast`).

**Feature.** Every endpoint below needs **`infra_storage`** ON; OFF → `409 feature_disabled` with `details:
[{"feature": "infra_storage"}]`. Existing endpoints that gain [infra-S2] values keep working with the feature OFF and
then never show them. With the feature OFF nothing new is sent on sockets. **No endpoint, frame, audit value, export
or log line carries the storage password** (write-only `*_set` flags as F0), nor the `Authorization` header.

### [infra-S2] Type changes (additive)

| Type | Change |
|---|---|
| `ConnectionProfile.kind` / `CredentialKind` | gains `"storage_api"` |
| `QueryKindInfo` (`GET /api/infra/kinds`) | the `rest_get` entry (`source: "storage_api"`, `safety_class: "R1"`, `installed: true`, field help) |
| `Device.infra_warnings`, `TreeDevice.infra_warnings` | the S1 values may now also mark an ONTAP cluster device (same values, same rules) |
| `PrivilegeReport` ([infra-S1]) | `method` gains `"ontap_role"`; new key **`notes: ("broad_read")[]`** — always present (`[]` for vSphere reports): information that never blocks (owner list decision 5) |
| `BindingPreview` | **`storage: StoragePreview \| null`** — non-null for `netapp_ontap`; always present as `null` for other schema-2 templates (the always-present convention of infra types) |
| `ServiceTemplateListItem.support_phases`, `Binding.support.phase` | phase value `"full"` (NetApp's full support; counted) |
| `InstanceSet.last_sync_result` | key `purged: number` — present only for sets with `purge_missing` |
| `Event.kind` | gains `"infra_vendor_event"` (event list filter value; `GET /api/events?kind=infra_vendor_event`). Network consumers handle it generically (network-lead condition, 2026-12-04): the event list, its filter and the device timeline show or skip it like any kind; alert rules act on sensor status changes, never on event rows, so a vendor event reaches notifications through its events sensor (`ems`, S2-06); the SIEM forwarder forwards ingested syslog / trap records only, so events of any kind (this one included) are not forwarded |
| `ViewPage` / `ViewColumn` (S2-15, stretch; architecture § IT.7.12a) | a view with `backed_by` (data-model § [infra-S2] Schema-2 additions) may have columns `backed_by.label`, `backed_by.device` (device **name**, never the host; not blanked on kiosks, as `device`), `backed_by.status`, `backed_by.attr.<a>` (blanked on kiosks when the column is `address`). Each row of such a view gains **`backed_by_ambiguous: boolean`** (present only for views with `backed_by`; `true` = several candidates, the cells show the first by instance id). Candidates are only bindings of the target template whose device the **requesting principal** can see (signed-in user: his visibility; dashboards: the viewer; kiosk: the screen's scope) — a device outside it is never a candidate and never changes a cell or the flag. Target feature OFF or no match → null cells, flag `false`. `sort` on a `backed_by.*` field → `422` (`loc: ["query","sort"]`); `q` does not search them. Same endpoints (`GET /api/bindings/{id}/views/{view}`, `GET /api/views`, dashboard batch data) |

### [infra-S2] Types

```ts
type StorageSource = {
  binding_id: number; device_id: number; device_name: string;
  vendor: "netapp";
  cluster: { name: string | null; uuid: string | null; version: string | null };
  version_status: Binding["version_status"]; support: Binding["support"];
  account: { scope: "cluster" | "svm" | null; svm: string | null };   // never the username or password
  privileges: PrivilegeReport;               // [infra-S1] type; `excess` only for admins, [] for others
  risk: { accepted: boolean; accepted_at: string | null; accepted_by: string | null;
          digest: string | null; current: boolean };
  counts: Record<string, number>;            // per set: nodes, aggregates, volumes, luns, disks, svms, ports, lifs, snapmirror
  capped: SetCap[];                          // sets whose last sync hit a limit ([] when none); reading S2-F3
  stale: boolean;                            // feature OFF, collection not ok, or blocked
  collection: CollectionState };             // the (device, "storage_api") state; may be "blocked"
type StoragePreview = {                      // bind dry run of netapp_ontap
  about: { product: "ONTAP"; version: string; cluster_name: string; cluster_uuid: string } | null;   // null: no login
  about_error: { step: "connect" | "tls" | "auth" | "about"; reason: string | null; message_l10n: L10n } | null;
                                             // why `about` is null — same reasons as the connection test (reading S2-F1)
  account: { scope: "cluster" | "svm" | null; svm: string | null; partial_text: L10n | null };
  privileges: PrivilegeReport;
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean;
                            cap: SetCap | null }> };   // cap non-null exactly when capped (reading S2-F2)
// [infra-S2] reading S2-F2 / S2-F3: which limit was hit and what to raise, so the UI names it.
// Two limits can cap a set; both are reported, the UI shows `limit` (the one that applied) and its remedy.
type SetCap = {
  set: string;                               // template set id, e.g. "volumes"
  set_id: number | null;                     // infra_instance_sets.id (null in a dry run: nothing stored yet)
  limit: "set_max" | "query_rows";
  // set_max: more matching instances than the set's max_instances — rows exist, only sensors are limited
  //          remedy: raise the set's max (PATCH /api/infra/sets/{set_id}, up to `ceiling`), then the setting
  // query_rows: the array answered more rows than infra_query_max_rows — the list itself is incomplete
  matching: number | null;                   // set_max: instances matching the auto-add rules; query_rows: null
  max_instances: number;                     // the set's current max (set_max) / rows read (query_rows)
  ceiling: number;                           // the value of `setting`
  setting: "infra_set_max_instances" | "infra_query_max_rows";   // the admin setting to raise (Settings › Limits)
};
```

### [infra-S2] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/connection-profiles/test`, `POST /api/connection-profiles/{id}/test` | admin | kind `storage_api`: `{"device_id" \| "host", "port"?}` | `200 {"ok": true, "kind": "storage_api", "host", "port", "ms", "steps": [{"step": "connect" \| "tls" \| "auth" \| "about" \| "privileges", "ok", "detail", "ms"}], "about": {product, version, cluster_name, cluster_uuid} \| null, "account": {scope, svm}, "privileges": PrivilegeReport, "certificate_sha256": "<hex>" \| null}`; `502 storage_api_error` with the failing step (`details[0] = {step, steps, certificate_sha256, reason, message_l10n}`). Only GETs are sent; nothing is stored (a test never pins, never accepts). **`reason`** (reading S2-F1; always present, `null` when none applies): `"rest_unavailable"` — TLS and the connection worked but `GET /api/cluster` answered `404` (or a non-JSON body), i.e. the system has no ONTAP REST API (ONTAP below 9.6); `"not_ontap"` — `/api/cluster` answered JSON without `version.full`; `"auth_failed"` (401), `"denied"` (403), `"tls"`, `"unreachable"`, `"timeout"`. **`message_l10n`**: `{en, he}` text for the reason (`rest_unavailable`: "ONTAP REST is available from ONTAP 9.6; this system cannot be read by NetworkMonitor" / "ממשק REST של ONTAP קיים מגרסה 9.6; לא ניתן לקרוא מערכת זו ב-NetworkMonitor"); `message` stays the English text. The bind dry run reports the same case in `StoragePreview.about_error` (`storage.about = null`) and one English line in `BindingPreview.warnings` |
| `POST /api/connection-profiles/{id}/test` — **stored-secret rule for every node-table kind** (`http_api`, `vsphere`, `storage_api`; lead ruling 2026-12-04, the 1.8.1 rule of the network line) | admin | as the kind's row | A saved profile's stored secret goes **only** to a device whose *effective* credential of the kind is this profile (assigned to the device, or inherited through its groups with nothing lower taking precedence). A typed `host`, or a `device_id` that does not use the profile, needs every stored secret the test would send entered again in `credentials` (`vsphere` / `storage_api`: `password`; `http_api`: `password` and / or `token`, those the profile stores; a value or `""` counts as entered): otherwise `422 secret_required`, `message` "Enter the secret again to test the profile against this target (the device does not use this profile \| the target is not a device that uses this profile)", `details = [{"loc": ["body","credentials","<field>"], "msg": "required for this target"}]`. Checked after the feature gate (`409`) and before anything is sent; other unsaved fields do not count. `POST /api/connection-profiles/test` (unsaved values) is unaffected. `port` is valid for `http_api`, `vsphere` and `storage_api` ("port is only valid for http_api, vsphere and storage_api profiles" otherwise). Folds into the network line's `_check_secret_target` at the main → infra merge |
| `PUT /api/{groups\|devices}/{id}/node-credentials/storage_api` | admin | [infra-F0] shape | as F0 (`verify_tls: false` without `pinned_sha256` → `422`) |
| `POST /api/devices/{id}/bindings` (`netapp_ontap`, `dry_run: true`) | admin | as F0 | `200 BindingPreview` with `storage: StoragePreview` (one connection, the privilege check, every query once; nothing stored; ≤ 60 s) |
| same, `dry_run: false` | admin | F0 body + `"storage"?: {"accept_risk_digest"?: string}` — `storage` may be omitted, `null` or `{}` (all three mean "no acceptance"; the UI sends `{}` on every `netapp_ontap` apply, as for S1's `vsphere`). There is **no `confirm` literal in the bind body**: the digest is sent only after the dialog's explicit "I accept the risk" step; the literal `confirm: "accept_risk"` belongs to `POST …/privileges/accept` only (reading S2-F2) | `201 Binding`; the `infra_storage_sources` row is created in the same transaction. Without a matching digest an `excess` account is bound **blocked**; a digest that is not today's → `409 privileges_changed` (`details: [{"digest"}]`), nothing created; `storage` on another template → `422` at `["body","storage"]`. Audit `binding.create` (+ `infra_storage.risk_accept`) |
| `GET /api/infra/storage` | viewer | — | `{"items": StorageSource[]}` (bindings whose device the caller can see) |
| `GET /api/infra/storage/{binding_id}` | viewer | — | `StorageSource`; `404` invisible; `422 not_storage_binding` for another template |
| `POST /api/infra/storage/{binding_id}/privileges/check` | admin | — | `200 StorageSource` after a fresh check |
| `POST /api/infra/storage/{binding_id}/privileges/accept` | admin | `{"digest": "<64 hex>", "confirm": "accept_risk"}` | `200 StorageSource`; `409 privileges_changed`; `409 conflict` when the state is not `excess`; `confirm` literal required (`422`). Collection starts at once. Audit `infra_storage.risk_accept` (entries, digest) |
| `DELETE /api/infra/storage/{binding_id}/privileges/accept` | admin | — | `200 StorageSource` (blocked again at once while `excess` and the protection ON). Audit `infra_storage.risk_withdraw` |

Views, sets, rollups, forecast, dashboards, unbind and upgrade of `netapp_ontap` bindings use the [infra-F0] /
[infra-S1] endpoints unchanged (`GET /api/bindings/{id}/views/{view}`, `GET /api/devices/{id}/infra/sets`, …).

### [infra-S2] Errors

| Status | Code | When |
|---|---|---|
| 409 | `feature_disabled` | `infra_storage` OFF (every [infra-S2] endpoint) |
| 409 | `privileges_changed` | an acceptance names a digest that is not the current excess set ([infra-S1] code, reused) |
| 422 | `secret_required` | a saved node-table profile tested against a target that does not use it without its secret typed again (all node-table kinds; the 1.8.1 shape) |
| 422 | `not_storage_binding` | a `{binding_id}` of [infra-S2] paths that is not a `netapp_ontap` binding |
| 502 | `storage_api_error` | `storage_api` connection test failed (`message`: step and sanitised reason) |

### [infra-S2] Audit actions (feature `audit`)

`infra_storage.risk_accept` (binding, device, excess entries, digest), `infra_storage.risk_withdraw`; actor `system`:
`infra_storage.blocked` / `infra_storage.unblocked` (a check changed the state; entries). Connection tests:
`connection_profile.test` as [profiles]. Audit values never hold the password or the storage account's username (the
credential's name is logged).

### [infra-S2] WebSocket

| type | data | When / who |
|---|---|---|
| `infra.collection` | F0 `CollectionState` (source `storage_api`; state may be `blocked`) | as F0 |
| `config.changed` | `{"entity": "infra_storage_source", "id": <binding id>, "action": "updated"}` — the shared frame shape with a single `id`, **one frame per binding**, exactly as S1's `infra_vsphere_source` (`api/infra_vsphere.py`); reading S2-F3 | admins; after a check changed the state, an accept / withdraw, the bind (`action: "created"`) and the unbind (`"deleted"`) |
| `event.created` (existing) | `Event` of kind `infra_vendor_event` | as every event |

### [infra-S2] Settings

The keys of data-model § [infra-S2] Settings keys are top-level `Settings` keys (always present, at their defaults
while the feature is OFF). None is automatic (`settings_automatic` unchanged); QA's OFF golden `NEW_SETTINGS` gains the
six keys.

## [infra-S3] Windows servers over WinRM

Slice S3: credential kind `winrm`, the WinRM kinds, `windows_server` / `windows_app_generic`, the per-server excess
rights check, the AD computer import. Data model: [data-model.md § [infra-S3]](data-model.md#infra-s3-windows-servers-over-winrm-infrastructure-line-slice-s3).
Architecture: § IT.8. **Feature:** `infra_servers`; OFF → `409 feature_disabled` (`details: [{"feature":
"infra_servers"}]`). No endpoint, frame, audit value, export or log line carries a password, keytab, client key,
Kerberos ticket or `Authorization` header.

### [infra-S3] Type changes (additive)

| Type | Change |
|---|---|
| `ConnectionProfile.kind` / `CredentialKind` | gains `"winrm"`; write-only flags `password_set`, `keytab_set`, `client_key_set`; `keytab_principals: string[]` (names only) |
| `winrm` credential responses (profile and node credential GET / PUT; reading 97c0950, network lead agreed; placement as built in 1349cdc) | the **credential object** gains **`credentials.warnings: ("kdc_required_with_sso")[]`** — inside `credentials`, not top-level (always present for kind `winrm`, `[]` when none): `kdc_required_with_sso` when `auth = "kerberos"`, no `kdc` is set and SSO Kerberos is on (**"on" = SSO's Kerberos acceptor has started and written its `krb5.conf`**, i.e. its state is `ready`; a configured but stopped or failed acceptor does not count) — DNS KDC lookup is off for the whole process then (architecture § IT.8.3); the save still succeeds. The connection test and collection fail at step `auth` with reason `kdc_required_with_sso` in that case |
| `GET /api/infra/kinds` response (reading S3-F1, 374f39a) | gains a top-level **`capabilities`** object, always present while the endpoint answers (`{}` when no capability applies): `{"winrm_service_identity": {"available": boolean, "reason": "not_windows" \| "container" \| "sspi_missing" \| "builtin_account" \| "not_domain_account" \| null, "identity": string \| null}}` — present while `infra_servers` is ON. `available: true` only on the **native Windows install** whose service runs under a **domain account** (a gMSA, `DOMAIN\name$`, or another domain service account) with SSPI usable (pyspnego + sspilib import); `reason` says why not: `not_windows` (Linux / macOS install), `container` (the Docker image), `sspi_missing`, `builtin_account` (LocalSystem / NetworkService / LocalService — SIDs S-1-5-18 / 19 / 20: their network identity is the computer account, which is not offered), `not_domain_account` (a local account). `identity` = the service's account name (`DOMAIN\name$`; not a secret) for admins, `null` for viewers. Evaluated once at start-up (a change of the service account needs a restart, which the text says). The UI offers `auth: "service_identity"` only when `available`; the server still refuses it otherwise with `422 not_available_here` (`message_l10n` carries the reason) **Also (QA finding, IT.8.12):** `"winrm_kerberos": {"available": boolean, "reason": "gssapi_missing" \| "password_extension_missing" \| null}` — false when the Python `gssapi` package (the `kerberos` extra) is absent on Linux / container installs, or lacks the password extension (then keytab Kerberos still works); always true on native Windows (SSPI). The form warns; saving a `kerberos` credential stays allowed; collection then fails `auth` / `not_installed` and the connection test gives reason `kerberos_not_installed` / `password_extension_missing` |
| `QueryKindInfo` | entries `wmi_class`, `perf_counter`, `event_log`, `wmi_method_read` (`user_authorable: "reference_only"`, catalog refs listed), `service_state`, `process`; `installed: false` without `pyspnego` |
| `PrivilegeReport` | `method` gains `"check_access"`; `notes` may hold `"uac_filtered"` |
| `BindingPreview` | **`winrm: WinrmPreview \| null`** — non-null for templates with `requires.source: winrm`; always present (`null`) for other schema-2 templates |
| `Device.infra_warnings`, tree | the S1 marks may mark a Windows server |
| `ServiceTemplateListItem.support_phases` | items may carry `platform: string[]` |
| **`GET /api/events`** (network-line endpoint; **additive**, to be cleared with the network lead; reading S3-F3, c3b826e) | new optional query parameters **`log`** and **`source`**, each **repeatable** (`log=System&log=Application`; ≤ 20 values each, ≤ 256 characters, exact match, case-insensitive). With either present: only rows of kind **`infra_vendor_event`** that have stored fields (data-model § `infra_vendor_event_fields`) match — other kinds and vendor events written before `0037` are excluded, so the filter is never misleading; values of one parameter are OR-ed, the two parameters AND-ed; all other parameters, the sort (`time DESC, id DESC`) and paging are unchanged. **Bounded:** `log` / `source` require `device_id` or `sensor_id` (else `422`, `loc: ["query","log"]` / `["query","source"]`, "needs device_id or sensor_id"); the match uses the side table's `(device_id, channel / source, time)` indexes (one join, no scan of other devices). While `infra_servers` and `infra_storage` are both OFF the parameters are **ignored** (today's behaviour; no `409` on a network endpoint). `Event` gains **`vendor: {channel, source, name, subject, level} \| null`** — present **only** on `infra_vendor_event` rows (null for those written before `0037`), read by one LEFT JOIN on the primary key in the same statement; every other kind's `Event` is byte-identical (golden) |
| `Sensor.binding` (**every** binding sensor, S1 / S2 / S3; reading S3-F3) | gains **`kind: "sensor" \| "instance" \| "rollup"`**, **`sensor_key: string`** (the template's sensor id, set id or rollup id — stable across template versions, F0 upgrade rule; for a `for_each` copy the **base** id, e.g. `counter`), **`instance_key: string \| null`** (instance sensors) and **`item_id: string \| null`** (the `for_each` item id, IT.8.5a). Read from the sensor's `config` at answer time (no database change; S3-11 writes `config.item = {param, id}` on expanded sensors). Additive: existing keys unchanged; still `null` for detached and collection-status sensors. Lets cards and dashboards find "the uptime sensor of the windows_server binding" without matching names |
| `Binding.params` / bind body / `PATCH /api/bindings/{id}` (IT.8.5a) | an `object_list` param's value is an array of objects (`[{"id": "cpu_q", "provider": "PerfOS", …}]`); item errors at `["body","params","<key>",<index>,"<field>"]`; too many items → `422` with `details: [{"loc": ["body","params","<key>"], "cap": n, "setting": "infra_param_list_max_items"}]`. `PATCH` that removes items needs **`removed_items: "keep" \| "pause" \| "delete"`** when any removed item has sensors (else `422` at `["body","removed_items"]`; default offered `pause`); audit `binding.update` lists added / removed item ids. `BindingPreview.queries` lists expanded queries by their ids (`counter__cpu_q`) with `item: {param, id}` |
| Bind body `companions?: [{"template_id", "params"}]` (≤ 4; S3: `http_paths` beside `windows_app_generic`) | accepted with **`dry_run: true` too** (reading S3-F6): `BindingPreview` gains **`companions: (BindingPreview & {template_id: string})[]`** — always present (`[]` without companions), one full preview per companion in request order (its queries with per-item results, sets, sensors, warnings); a companion's validation error → `422` at `["body","companions",i,…]` in the dry run as on apply. Apply: each creates its own binding in the same transaction after its own dry run; one fails → nothing is created; one `binding.create` audit row each. The dry run stores nothing, for the main template or any companion |
| D1 `Scope` | gains `{"device_of": "<binding var>"}`. A companion template that is not bound on that device → **`state: "unavailable"`, `reason: "not_bound"`, `reason_detail: "<template id>"`** — the existing `WidgetState`, with `not_bound` added to the `unavailable` reasons (next to `feature_off`, `needs_infra`); **no new widget state** (reading S3-F6, b16994e). UI text "Not set up on this server" / "לא הוגדר בשרת זה". Never data of another device |
| D1 binding `template_sensor` over **all copies of a `for_each` sensor** (reading S3-11 part 2, 445969e) | `{"template_sensor": {"template", "sensor": "<base id>", "channel": key \| null, "scope": Scope}}` where `<base id>` is a `for_each` sensor of that template means **every copy** of it in the scope (no new key). Allowed on **`status_grid`, `status_list`, `table`, `chart`, and `value` with `options.aggregate`**; a `gauge` (one sensor by nature) or a `value` without `aggregate` → `422` (`dashboard widget X: a for_each sensor needs a list widget or value with aggregate`). **Copies in scope:** binding sensors whose `Sensor.binding.sensor_key` is the base id, of the template's bindings inside the scope, visible to the principal (viewer; kiosk: the screen's scope) — `device_of` restricts to the bindings on that device, so copies of another device never appear in any item, count or aggregate; detached sensors (an item removed with "keep") are not copies. **Items use each widget's existing row type** (reading FE2 e7870ca — no new row type in the shared `WidgetPayload`): `status_grid` `items[]`, `status_list` `rows[]`, selector-`table` `rows[]` and `chart` `series[]` exactly as today (`of: "sensors"`, `id` / `sensor_id` = the copy's sensor id, `name` / `sensor_name` = the copy's sensor name — the template's name with its item placeholders filled, `value: {channel, value, unit}` where the row type has it), plus **one optional key `item_id: string`**, present only on rows that are `for_each` copies. **Order:** **`options.copy_order`** (lead ruling on 8f643fd / 09008ad: a new option, because `chart`'s existing `options.order` means `desc` / `asc` and keeps that meaning everywhere) — valid only on a widget whose binding is a `template_sensor` (else `422` `copy_order needs a template_sensor binding`; unknown value → `422`): `"item"` (default: the order of the items in the binding's list parameter, then device name, then sensor id) or `"status"` (worst first: down, warning, unknown, paused, up; then as `item`). **`table`** over copies: the selector-table payload with `columns: ["name", "status", "value", "since"]` (the channel, else each copy's primary channel), sortable by those. **`chart`:** up to `options.top` (else `dashboards_max_chart_series`) copies in the `copy_order`; the chart's own `options.order` (`desc` / `asc`) is unchanged and still applies where the chart type uses it. A chart over copies also carries **one optional key `data.total`** (the number of copies in scope, so `truncated` can say how many were left out; reading S3-14 65491cc — absent on every other chart). **`value` + `options.aggregate`** ∈ `sum`, `max`, `min`, `count_not_up`: the aggregate over the copies' channel values (`count_not_up` counts copies whose status is not `up`); the widget's status = the worst copy status (an aggregate has no thresholds of its own); payload = the existing `value` payload with `sensor: null`, `sparkline: null`, `channel: {key, name, unit, value: <the aggregate>, status: <worst copy status>, warning_min/max, down_min/max: null}` and **one optional key `aggregate: {op, copies: n, items_without_value: n}`** (present only for this case). **Zero copies:** `state: "ok"`, the payload with empty `items` / `rows` / `series` (or `channel.value: null`) and **`data.empty_reason: "no_items"`** — **inside `data`** (reading FE2 e7870ca; `WidgetResult` itself is unchanged), an optional key present only on payloads of widgets over copies ("No items configured" / "לא הוגדרו פריטים") — not an error, not `unavailable`. **Caps (settings, degradation shown):** list types stop at `dashboards_max_selector_items`, charts at their `top`; `truncated: true` and `total` say how many were left out; no other limit. `deps.sensor_ids` lists the copies shown (live updates); a params change that adds / removes copies sends `config.changed` (binding), and the client refetches |

### [infra-S3] Types

```ts
type WinrmHost = {
  device_id: number; device_name: string;
  os: { caption: string | null; version: string | null; product_type: 1 | 2 | 3 | null };
  // header strip (reading S3-F3): derived at read time from the device's windows_server binding sensors
  // (Sensor.binding.sensor_key "uptime" / "pending_reboot"); null without such a binding or while that sensor
  // is paused / unknown / never collected
  last_boot: string | null;                  // ISO UTC = the uptime sensor's last_check_at − its uptime value (s)
  uptime_s: number | null;                   // now − last_boot, computed at read time
  pending_reboot: { pending: boolean;
                    reasons: ("component_servicing" | "windows_update" | "file_rename_operations")[];
                    checked_at: string } | null;   // from the pending_reboot sensor's channels (1 = that reason)
  version_status: Binding["version_status"]; support: Binding["support"];   // of its windows_server binding, if any
  account_kind: "domain" | "local" | "service" | null;                     // never the username
  privileges: PrivilegeReport;
  risk: { accepted: boolean; accepted_at: string | null; accepted_by: string | null; digest: string | null; current: boolean };
  stale: boolean; collection: CollectionState | null };
type WinrmPreview = {
  about: { caption: string; version: string; product_type: 1 | 2 | 3 } | null;
  about_error: { step: string; reason: string | null; message_l10n: L10n } | null;   // reasons as the connection test
  privileges: PrivilegeReport;
  services: { name: string; display_name: string; start_mode: string; state: string }[] | null;   // windows_app_generic picker; ≤ infra_query_max_rows
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null;
                            status?: QueryStatus }> };   // status: only when the set's query failed (e.g. "denied";
                                                         // owner fix 2026-12-07: never shown as "nothing found")
// Two sources (reading: lead, 2026-12-04). `source` absent = "winrm_credential" (the shape below, unchanged).
type AdImportRequest = AdImportByCredential | AdImportByLoginSettings;
type AdImportByLoginSettings = {
  source: "login_settings";                          // the AD login settings' connection ([2b-3] LDAP settings, key `ldap`):
                                                     // their servers (or DNS SRV of their domain), security, tls_verify,
                                                     // bind_dn + stored bind password, timeout. Nothing of the connection
                                                     // may be given here: dc_host, port, tls, credential, password, ca_pem,
                                                     // verify_tls, pinned_sha256 → 422 at ["body","<field>"]
                                                     // "not allowed with source login_settings"
  base_dn?: string | null;                           // as below; default: the login settings' base_dn, else the RootDSE
  filter: AdImportByCredential["filter"] };
type AdImportByCredential = { source?: "winrm_credential"; dc_host: string; port?: number; tls: "ldaps" | "starttls"; credential: { profile_id: number }
    | { device_id: number };                         // a winrm credential (its UPN is the bind name)
  password?: string;                                 // the stored-secret rule (below): required unless the DC is a
                                                     // device whose effective winrm credential is that credential
  base_dn?: string | null;                           // omitted / null / "" = the domain root: the server reads
                                                     // `defaultNamingContext` from the RootDSE after the bind (reading
                                                     // FE2 0495056); otherwise a DN (RFC 4514 syntax, ≤ 1024) → 422 if malformed
  filter: { server_os_only: boolean; skip_disabled: boolean; stale_days: number | null;
  name_regex: string | null };
  // TLS to the DC (reading FE2 0495056) — exactly the tlspin rules of every credential kind:
  verify_tls?: boolean;                              // default true
  ca_pem?: string | null;                            // the DC's issuing CA (an internal enterprise CA, ≤ 64 KiB PEM);
                                                     // omitted / null → the winrm credential's own `ca_pem` when it has one,
                                                     // else the system trust store. Sent only for this request, never stored
  pinned_sha256?: string | null };                   // 64 lowercase hex; `verify_tls: false` is accepted ONLY with a pin
                                                     // (422 at ["body","verify_tls"] otherwise) — no unverified mode
type AdImportPreview = { items: { guid: string; name: string; dns_host_name: string | null; os: string | null;
    os_version: string | null; dn: string; last_logon: string | null;
    match: { device_id: number; device_name: string; by: "dns" | "name" } | null; ambiguous: boolean;
    proposed: "create" | "link" | "skip" | "existing" }[];
  total: number; capped: boolean; cap: number; setting: "infra_ad_import_max"; skipped: { disabled: number; stale: number; not_server: number } };
```

### [infra-S3] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/connection-profiles/test`, `…/{id}/test` | admin | kind `winrm`: `{"device_id" \| "host", "port"?, "credentials"?}` (stored-secret rule of node-table kinds: `password`, `keytab`, `client_key_pem`) | `200 {"ok", "kind": "winrm", "host", "port", "ms", "steps": [{"step": "resolve" \| "connect" \| "tls" \| "auth" \| "identify" \| "query" \| "privileges", "ok", "detail", "ms"}], "about": {"caption": string \| null, "version": string \| null, "product_type": 1 \| 2 \| 3 \| null} \| null, "privileges": PrivilegeReport, "certificate_sha256"}` — `about` uses the `WinrmPreview.about` names (owner fix 2026-12-07: servers before it sent the WMI names `Caption` / `Version` / `ProductType`; the UI reads both); `product_type` 1 workstation, 2 domain controller, 3 server, `null` when missing or another value (the UI then leaves it out); the `privileges` step's `detail` is the report's `state` (the UI words it and shows `excess` as a warning); a WS-Man fault carrying WS-Man's "WMI access denied" code (0x80338104) is a WMI denial (`wmi_access_denied`, query status `denied`) like WMI's 0x80041003, and a refused `service_state` query's message names the Service Control Manager (guide § 3.1); `502 winrm_error` `details[0] = {step, steps, certificate_sha256, reason, message_l10n}` (reasons: architecture § IT.8.7). Nothing stored |
| `PUT /api/{groups\|devices}/{id}/node-credentials/winrm` | admin | F0 shape | as F0; `422` per data-model § Credential kind |
| `POST /api/devices/{id}/bindings` (`windows_server` / `windows_app_generic`, `dry_run`) | admin | F0 body + `"winrm"?: {"accept_risk_digest"?: string}` (omitted / `null` / `{}` = no acceptance, as S2) | dry run `200 BindingPreview` with `winrm: WinrmPreview`; apply `201 Binding` (`infra_winrm_hosts` row in the same transaction; `409 privileges_changed` for a stale digest) |
| `GET /api/infra/servers` | viewer | `q`, `cursor`, `limit` (1–200), `state` (`blocked` \| `excess` \| `unknown`) | `{"items": WinrmHost[], "next_cursor"}` (visible devices) |
| `GET /api/infra/servers/{device_id}` | viewer | — | `WinrmHost`; `404` invisible or no `winrm` binding |
| `POST /api/infra/servers/{device_id}/privileges/check` | admin | — | `200 WinrmHost`; `502 winrm_error` "Privilege check failed at {step}" with `details[0] = {step, reason, message_l10n}` — `reason` the session's error class, `message_l10n: {en, he}` the step and the cause in words (the IT.8.7 reason's text, else the session's message). The same 502 from the bind's fresh check (`accept_risk_digest`). Both checks run under the installation's WinRM settings (`infra_winrm_https_only`, `infra_ntlm_allowed`), as the preview (owner fix 2026-12-07). The UI shows `message_l10n` of any `502 <source>_error` in the viewer's language |
| `POST /api/infra/servers/{device_id}/privileges/accept` | admin | `{"digest", "confirm": "accept_risk"}` | `200 WinrmHost`; `409 privileges_changed` / `409 conflict`; audit `infra_servers.risk_accept` |
| `DELETE /api/infra/servers/{device_id}/privileges/accept` | admin | — | `200 WinrmHost`; audit `infra_servers.risk_withdraw` |
| `POST /api/infra/servers/privileges/accept-bulk` | admin | `{"items": [{"device_id", "digest"}] (1–500), "confirm": "accept_risk"}` | `200 {"accepted": [device_id], "refused": [{"device_id", "reason": "privileges_changed" \| "not_excess" \| "not_found"}]}` — each item exactly a single acceptance (one audit row each); nothing beyond the list (owner item 9) |
| `GET /api/discovery/ad-import/sources` | admin | — | `200 {"login_settings": {"available": boolean, "reason": "not_configured" \| "password_unreadable" \| null, "domain": string \| null, "servers": string[], "servers_from_dns": boolean, "security": "ldaps" \| "starttls", "tls_verify": boolean}}` — what the wizard shows for "use the AD login settings' connection". `available` = the stored `ldap` settings pass their own save validation (servers or domain, `bind_dn`, a readable stored password) — `feature_ldap_enabled` itself is not required (as `POST /api/ldap/test`); `servers` = the configured list (`[]` with `servers_from_dns: true` when they come from DNS SRV of `domain`). **Never** `bind_dn`, the password or `*_set` flags. Needs `infra_servers` ON (`409` otherwise) |
| *(all three AD import calls, `source: "login_settings"`)* | admin | — | **Stored-secret rule for the login settings:** their stored bind password is sent **only** to their own servers — the configured `servers`, or, when that list is empty, the domain controllers DNS SRV returns for their `domain` at request time (exactly the login code's server choice, `auth/ldap.py`, reused, with its order / failover); never to a typed host (the request cannot carry one). TLS is the settings' own (`security`, `tls_verify`); no pin or CA override in this mode — a certificate failure → `502 ldap_error` step `tls`, reason `login_settings_tls`, "fix the TLS settings of the AD login (Settings › Active Directory)". Every server passes the 1.8.1 egress filter at connect (`connect` / `refused` otherwise). Unavailable settings → `409 login_settings_unavailable` (`details: [{"reason"}]`). Same read-only search, attributes, caps, preview-first and import rules as the credential source. The bind password is never returned, logged or audited; the audit row `infra_servers.ad_import` records `source: "login_settings"` and the server used (host only) |
| *(all three AD import calls)* | admin | — | **Stored-secret rule** (the node-table rule of profile tests, applied to the DC): the credential's stored password is sent only when `dc_host` is a device whose *effective* `winrm` credential is that credential; otherwise `password` must be entered again: `422 secret_required` with `details: [{"loc": ["body","password"], "msg": "…", "message_l10n": {…}}]` — the location of the top-level `password` field of these requests (the profile tests' `["body","credentials","password"]` does not apply here; reading FE2 0495056). The password typed here is used for this request only and never stored or logged. **TLS choices** (all three calls): the DC's enterprise CA (`ca_pem`, or inherited from the winrm credential), the system trust store, or a pinned certificate with `verify_tls: false`; a certificate check failure → `502 ldap_error` step `tls`, reason `tls`, with `certificate_sha256` of the DC's certificate in `details[0]` so the UI can offer the pin (as the connection tests do) and a hint to use the DC's FQDN (the certificate names it) |
| `POST /api/discovery/ad-import/ou-tree` | admin | `AdImportRequest` (either source) without `filter` + `"parent_dn"?` (omitted = the children of the resolved base: `base_dn`, or the domain root) | `200 {"root_dn": "<the resolved base DN, e.g. DC=example,DC=test>", "items": [{dn, name, children: bool}]}` (one level, ≤ `infra_ad_import_page_size`; organizational units and containers only) |
| `POST /api/discovery/ad-import/preview` | admin | `AdImportRequest` | `200 AdImportPreview` (nothing stored); `502 ldap_error` `details[0] = {step: "connect" \| "tls" \| "rootdse" \| "bind" \| "search", reason, message_l10n, certificate_sha256}` (the same `details` for all three calls); plain LDAP → `422`; the answer carries `root_dn` as in the OU tree |
| `POST /api/discovery/ad-import` | admin | `AdImportRequest` + `{"group_id", "templates": [id] (≤ 10), "overrides"?: {"<guid>": "create" \| "link" \| "skip"}}` | `201 {"created", "linked", "skipped", "bindings": {"ok", "failed"}}`; ≤ 100 devices per transaction; audit `infra_servers.ad_import` |

### [infra-S3] Errors

`409 feature_disabled`, `409 privileges_changed` (reused), `409 login_settings_unavailable`, `422 basic_needs_https`, `422 not_available_here`,
`422 not_winrm_device`, `502 winrm_error`, `502 ldap_error`.

### [infra-S3] Audit, WebSocket, settings

Audit: `infra_servers.risk_accept` / `.risk_withdraw` (device, entries, digest; bulk = one row per device),
`infra_servers.blocked` / `.unblocked` (actor `system`), `infra_servers.ad_import` (DC host, base DN, filter, counts —
no credential, no username). WebSocket: `config.changed` `{"entity": "infra_winrm_host", "id": <device id>,
"action"}` (one frame per device, the S1 / S2 shape); devices created by an import use the existing `device` entity.
Settings: data-model § [infra-S3] Settings keys as top-level `Settings` keys; `infra_collect_threads_winrm` in
`settings_automatic`; QA's OFF golden gains the keys.

## [infra-S4] Windows Server Failover Clustering

Slice S4: template `windows_failover_cluster`, the cluster service device read through its member nodes, node ↔
device matching (`member_of`), cluster events from each node. Data model: [data-model.md § [infra-S4]](data-model.md#infra-s4-windows-server-failover-clustering-infrastructure-line-slice-s4);
architecture § IT.9. **Feature:** `infra_servers`; OFF → `409 feature_disabled`. No secret anywhere (the cluster has no
credential of its own; nodes use theirs).

### [infra-S4] Type changes (additive)

| Type | Change |
|---|---|
| `BindingPreview` | **`cluster: ClusterPreview \| null`** — non-null for `windows_failover_cluster`; always present (`null`) for other schema-2 templates |
| `Device` / `TreeDevice` | a node device's `infra_source`-like mark is **not** added; the cluster membership is visible through `GET /api/infra/relations?device_id=` (F0) and the cluster card |
| `Binding.detected_facts` | `Record<string, string \| boolean> \| null` — declared template facts (S4-04, data-model § [infra-S4] Schema-2 additions: `facts`) are booleans, e.g. `{"cluster_member": true}`; probe facts stay strings. A fact is set only by an ok, not-truncated result and never flips to false on an error; absent = never determined |
| `CollectionState` of the cluster device | `via_device_id: number \| null`, `via_device_name: string \| null` — the node that served (present only on cluster devices) |
| `PrivilegeReport.notes` | may hold `cluster_access_unknown`, `cluster_access_via_group_unknown`; an excess entry may be `cluster full access`. **[infra-owner] l10n (68b24b14):** both are information lines that never block (UI texts `infra.s2.priv.note.<code>`, en / he; the WinRM check writes exactly `uac_filtered`, these two, and — owner fix 2026-12-07 — the warnings `services_denied` (the Service Control Manager refuses `Win32_Service`: one probe of `Name, StartMode` in every WinRM check, so the connection test, the bind preview and "check now" say it before collection; setup guide § 3.1) and `services_start_mode_unknown: <service name>` (one per service listed without a start mode, ≤ 100), never blocking, outside the digest; `WinrmHost.privilege_notes` keeps both); the entry's `privilege_l10n` is `{"en": "cluster full access", "he": "גישה מלאה לאשכול"}` |
| Event list | `infra_vendor_event` rows with prefix `Cluster` carry `vendor.subject` = the node name |
| `WinrmHost` (`GET /api/infra/servers`, `/{device_id}`; reading S4-F1, 46ca724) | gains **`cluster_member: {"cluster_device_id": number \| null, "cluster_name": string \| null} \| null`** — `null` = not known to be a cluster node; otherwise: when the device has a `member_of` relation to a `windows_failover_cluster` device (S4) → that device's id and its stored cluster name (`infra_cluster_sources.cluster_name`, else the device name); else, when its `windows_server` binding's S4-04 fact `cluster_member` is true (the `ClusSvc` probe) → both `null` ("in a failover cluster, not set up yet" — the probe reads no cluster name: `MSCluster` needs cluster read access the server binding does not assume). Derived **in the page statement** (LEFT JOINs on the binding's `detected_facts` and the relation; no statement per row). `GET /api/infra/servers` gains the filter **`cluster_member=true \| false`** and the sort **`sort=cluster_member`** (members first, then name) for the seed picker |

### [infra-S4] Types

```ts
type ClusterNodeItem = { name: string; state: "up" | "down" | "paused" | "joining" | "unknown";
  device_id: number | null;                  // already a member device of this cluster
  match: { device_id: number; device_name: string; by: "name" } | null;   // unique match only; by name only (S4-06: MSCluster_Node has no address)
  ambiguous: boolean; proposed: "link" | "create" | "skip" | "existing";
  collecting: boolean | null;                // can serve the cluster's queries now (null in a dry run)
  privilege_state: PrivilegeReport["state"] | null; os_version: string | null };
type ClusterPreview = {
  about: { name: string; fqdn: string | null; functional_level: number | null; quorum_type: string | null;
           os_version: string; node_count: number } | null;
  about_error: { step: string; reason: string | null; message_l10n: L10n } | null;   // S3 reasons + "not_cluster_node"
  // MSCluster_Cluster is denied to a read-only cluster account: then `about` comes from the readable classes —
  // name = the cluster device's, fqdn / functional_level null, quorum_type = the core witness resource's type
  // ("File Share Witness" | "Cloud Witness" | "Disk Witness" | "No witness (node majority)") — the seed is a
  // member when it lists the nodes, and one line in BindingPreview.warnings says so
  seed_device_id: number;
  nodes: ClusterNodeItem[];
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }> };
type ClusterSource = {
  binding_id: number; device_id: number; device_name: string;
  cluster: { name: string | null; fqdn: string | null; functional_level: number | null; quorum_type: string | null };
  version_status: Binding["version_status"]; support: Binding["support"];
  nodes: ClusterNodeItem[];                  // proposed: "existing" | "link" | "create" | "skip" for not-yet-member nodes
  node_order: number[]; collection_device: { id: number; name: string } | null;
  node_failures: { device_id: number; at: string; step: string; class: string }[];
  new_nodes: number; evicted_with_device: number;
  stale: boolean; collection: CollectionState | null };
```

### [infra-S4] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/devices/{id}/bindings` (`windows_failover_cluster`, `dry_run`) | admin | F0 body + **`"cluster": {"seed_device_id": int, "nodes"?: {"group_id": int, "templates"?: [id] (≤ 10), "overrides"?: {"<node name>": "link" \| "create" \| "skip"}} \| null}`** (required for this template; `422` at `["body","cluster"]` otherwise; `cluster` on another template → `422`) | dry run `200 BindingPreview` with `cluster: ClusterPreview` (read through the seed only; nothing stored); a seed that is not a member → `422 seed_not_cluster_node`; apply `201 Binding` — `nodes` given → node devices created / linked after the first collection (`pending_nodes`, survives a restart), else confirm later. Audit `binding.create` (+ `infra_cluster.nodes_confirm`) |
| `GET /api/infra/clusters` | viewer | — | `{"items": ClusterSource[]}` (visible cluster devices) |
| `GET /api/infra/clusters/{binding_id}` | viewer | — | `ClusterSource`; `404` invisible; `422 not_cluster_binding` |
| `GET /api/infra/clusters/{binding_id}/nodes/preview` | admin | — | `200 {"items": ClusterNodeItem[]}` from the stored `nodes` set (no remote call) |
| `POST /api/infra/clusters/{binding_id}/nodes/confirm` | admin | `{"group_id", "templates"?, "overrides"?}` | `200 {"created", "linked", "skipped", "source": ClusterSource}`; ambiguous / missing link target → `422` at `["body","overrides","<name>"]`; repeatable; audit `infra_cluster.nodes_confirm` |
| `POST /api/infra/clusters/{binding_id}/nodes/{device_id}/unlink` | admin | — | `200 ClusterSource` (the `member_of` row deleted; the device untouched); audit `infra_cluster.node_unlink` |
| `PUT /api/infra/clusters/{binding_id}/node-order` | admin | `{"device_ids": [int]}` (a permutation of the member devices; else `422`) | `200 ClusterSource`; audit `infra_cluster.node_order` |
| `DELETE /api/bindings/{id}` (`windows_failover_cluster`) | admin | F0 `sensors` + `devices` = `keep` \| `pause` \| `delete` (only for node devices **this cluster created**; linked ones are only unlinked — S1 rule) | `204` |

### [infra-S4] Errors, audit, WebSocket, settings

Errors: `409 feature_disabled`, `422 not_cluster_binding`, `422 seed_not_cluster_node`. Audit:
`infra_cluster.nodes_confirm`, `.node_unlink`, `.node_order`; actor `system`: `infra_cluster.node_added` (a new node
listed), `infra_cluster.node_evicted`. WebSocket: `config.changed` `{"entity": "infra_cluster_source", "id": <binding
id>, "action"}` (one frame per binding); created / linked node devices use the existing `device` entity. Settings:
`infra_cluster_node_retry_s` (top-level `Settings` key; OFF golden gains it).

## [infra-S5] SQL Server

Slice S5: kind `sql_query`, credential kind `db`, template `mssql_instance`, excess-rights check, AG devices. Data
model: [data-model.md § [infra-S5]](data-model.md#infra-s5-sql-server-infrastructure-line-slice-s5); architecture
§ IT.10 (NL-1…NL-4 normative). **Feature:** `infra_applications`; OFF → `409 feature_disabled`. **NL-3:** no answer,
frame, audit value, export or log carries a password, a connection string, or a statement's text with literals
(statements are named by query id).

### [infra-S5] Type changes (additive)

| Type | Change |
|---|---|
| `ConnectionProfile.kind` / `CredentialKind` | gains `"db"`; `password_set`; `credentials.warnings` may hold `kdc_required_with_sso` (Kerberos, as S3) and `browser_ignored`. **`encrypt`:** the only accepted value is `"mandatory"`; the UI lists `"strict"` **disabled** with the text "not supported by NetworkMonitor yet" / "עדיין לא נתמך ב-NetworkMonitor" and never sends it (the server answers `422 strict_not_supported` if a client does). `auth: "service_identity"` where `capabilities.db_service_identity.available` is false → `422 not_available_here` (`message_l10n` carries the reason) |
| `GET /api/infra/kinds` response | `capabilities` gains **`db_service_identity: {"available": boolean, "reason": string \| null}`** — present while `infra_applications` is ON; **the same shape and the same condition** as `winrm_service_identity` ([infra-S3]: native Windows install, service under a domain account (gMSA), SSPI usable; reasons `not_windows` / `container` / `sspi_missing` / `builtin_account` / `not_domain_account`); evaluated once at start-up |
| `QueryKindInfo` | entry `sql_query` (`safety_class: "R2"`, `user_authorable: "switch"`, `installed: false` without pytds) |
| `PrivilegeReport` | `method` gains `"sql_permissions"`. `notes` may hold `database_unreadable: <db>` (that database's role / permission reads refused), `database_not_checked: <db>` (its name cannot be quoted by our `USE`: not entered), `databases_unreadable` (the database list refused: only the server-level rights checked), `databases_skipped: <count>` (owner item 40, a count only) — **[infra-owner] leftovers:** one note per database, as many as the check met (no cap, by decision: the count is bounded by the instance's number of databases, as the per-database `excess` entries are, so it is not an arbitrary ceiling and needs no setting; the UI shows the first 5 names, then "and N more"); all are **stored** on the source (`SqlSource.privileges.notes`; before, only `broad_read` / `view_state_implied` were kept) and **shown** in the report view (UI texts `infra.s2.priv.note.<code>`, en / he; a note's database names: the first 5, then "and N more", the `entities` limit). Tone: `databases_skipped` is information (the admin's own rule; the instance card shows it as its own line with the setting's link); `database_unreadable`, `database_not_checked` and `databases_unreadable` are **warnings** (the check could not see part of the login's rights, so an excess right may be missing from the report, as with `state: "unknown"`) — never blocking, never in `excess` or the digest and **[infra-owner] l10n (68b24b14) `agent_own_jobs`** (owner item 58, decided ב (b)): the login is a member of a SQL Agent role in `msdb` (`SQLAgentUserRole` / `SQLAgentReaderRole` / `SQLAgentOperatorRole`, read `agent_roles`, architecture § IT.10.7), which also lets it create and run its own Agent jobs. **Information only:** never an `excess` entry, not in the digest, never blocking, never changes `state`; absent when `msdb` is skipped by the item-40 rule or the read is refused. Shown as an information line (not a warning) in the `db` connection test result and the bind dialog's report. `excess[].privilege_l10n` ([infra-S1] Types) for the entries `server role <role>`, `server permission <permission>`, `<db>: role <role>`, `<db>: <permission>` — on `SqlSource` and `SqlPreview` (see the conntest row in § Endpoints for the connection test) |
| `BindingPreview` | **`sql: SqlPreview \| null`** — non-null for `mssql_instance`; always present (`null`) for other schema-2 templates |
| `Channel` (sensor channels in sensor / binding answers) | gains **`effective_thresholds: {"<bound>": {"value": number \| null, "source": "sensor" \| "param" \| "setting", "setting": string, "param": string \| null}}`** (as built, a723971) — present **only** on a channel whose template bound follows a setting (data-model § Schema 2 `sensors[]`; `bounds_from` is the snapshot / normalised key, not an API field); `<bound>` ∈ `warning_min` / `warning_max` / `down_min` / `down_max`; `value` is the effective bound at the last evaluation, `source` where it came from. The channel's own `warning_*` / `down_*` stay as stored (null while following). Rows skipped by `skip_when` carry no value and no cell status |
| `BindingPreview` `counts[<set>]` / `SetCap` | gain **`max_setting: string`** — present only when the set's `max` follows a setting (`max_from`, item 20): the settings key that sets the cap |
| `InstanceSet.last_sync_result` | gains **`limit_setting: string`** — present only when the cap that applied follows a setting; the sync event names it too |
| `ViewPage` | the `mssql_instance` instance view may carry the column **`backed_by.attr.OwnerNode`** (cross-binding matcher `cluster_role` to the S4 cluster's `Network Name` resource; principal visibility as S2-15; null without a cluster or with the cluster feature OFF). The same value is `SqlSource.fci_owner_node` |

### [infra-S5] Types

```ts
type SqlAbout = { product_version: string; product_level: string | null; edition: string; engine_edition: number;
  host_os: "Windows" | "Linux" | null; instance_name: string | null; clustered: boolean; hadr: boolean;
  encryption: "mandatory" | "strict" };
type SqlPreview = {
  about: SqlAbout | null;
  about_error: { step: "resolve" | "connect" | "tls" | "login" | "about"; reason: string | null; message_l10n: L10n } | null;
  topology: "standalone" | "fci" | "ag_replica" | "fci_ag" | null;
  privileges: PrivilegeReport;
  ag_offers: { ag: string; listener: string | null; device_id: number | null }[];
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }> };
type SqlSource = {
  binding_id: number; device_id: number; device_name: string; about: SqlAbout | null;
  version_status: Binding["version_status"]; support: Binding["support"];
  topology: SqlPreview["topology"]; fci_owner_node: string | null;     // from the S4 cluster binding (null without)
  privileges: PrivilegeReport;
  risk: { accepted: boolean; accepted_at: string | null; accepted_by: string | null; digest: string | null; current: boolean };
  ag: { ag: string; device_id: number | null; listener: string | null }[];
  stale: boolean; collection: CollectionState | null };
```

### [infra-S5] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/connection-profiles/test`, `…/{id}/test` | admin | kind `db`: `{"device_id" \| "host", "port"?, "instance"?, "credentials"?}` — **NL-1** stored-secret gate (a typed host, another device or a changed port / instance / Browser / auth / encryption / TLS trust → `422 secret_required`, no connection) | `200 {"ok", "kind": "db", "host", "port", "ms", "steps": [{"step": "resolve" \| "connect" \| "tls" \| "login" \| "about" \| "privileges", "ok", "detail", "ms"}], "about": SqlAbout \| null, "privileges": PrivilegeReport, "certificate_sha256", "address_tried": number}` (**[infra-owner] l10n:** `privileges.notes` carries `agent_own_jobs` when the login is in a SQL Agent role — the UI shows it as an information line, never a block; each `excess[]` entry carries its SQL Server `privilege_l10n`, as in the SQL source and the bind preview — `infra.sql.store.privileges_out`); `502 db_error` `details[0] = {step, steps, certificate_sha256, reason, message_l10n}`; reasons `encryption_required`, `strict_not_supported`, `routing_refused`, `tls`, `login_failed`, `kdc_required_with_sso`, `ntlm_disabled`, `browser_no_answer`, `instance_not_found`, `refused`, `unreachable`, `timeout`, `not_installed`. Nothing stored |
| `PUT /api/{groups\|devices}/{id}/node-credentials/db` | admin | F0 shape | as F0; `422` per data-model |
| `POST /api/devices/{id}/bindings` (`mssql_instance`, `dry_run`) | admin | F0 body (`params.instance`, `params.critical_jobs`, the item-19 params) + `"sql"?: {"accept_risk_digest"?}` | dry run `200 BindingPreview` with `sql: SqlPreview` (nothing stored; NL-1 applies); apply `201 Binding` (`infra_sql_sources` row in the transaction; `409 privileges_changed` for a stale digest) |
| `GET /api/infra/sql` | viewer | `q`, `cursor`, `limit` (1–200), `state` | `{"items": SqlSource[], "next_cursor"}` |
| `GET /api/infra/sql/{binding_id}` | viewer | — | `SqlSource`; `422 not_sql_binding` |
| `POST /api/infra/sql/{binding_id}/privileges/check` / `…/accept` / `DELETE …/accept` | admin | as S2 (`{"digest", "confirm": "accept_risk"}`) | `SqlSource`; audit `infra_sql.risk_accept` / `.risk_withdraw` |
| `POST /api/infra/sql/{binding_id}/ag/{ag}/device` | admin | `{"group_id": int, "host"?: string}` (default host = the listener DNS name) | `201 {"device_id", "linked_replicas": n}`; an existing AG device → `409 conflict`; audit `infra_sql.ag_device_create` (item 22) |

### [infra-S5] Errors, audit, WebSocket, settings

Errors: `409 feature_disabled`, `409 privileges_changed`, `422 secret_required`, `422 ntlm_disabled`,
`422 not_available_here`, `422 strict_not_supported`, `422 not_sql_binding`, `502 db_error`. Audit: `infra_sql.risk_accept`, `.risk_withdraw`,
`.ag_device_create`; actor `system`: `infra_sql.blocked` / `.unblocked`, `infra_sql.ag_device_auto` (item 22 true).
Audit values carry query ids and the login name only (never a statement or password, NL-3). WebSocket: `config.changed`
`{"entity": "infra_sql_source", "id": <binding id>, "action"}`. Settings: architecture § IT.10.11, top-level
`Settings` keys; QA's OFF golden gains them.

## [infra-S6] Exchange Server

Slice S6 (option A: kinds `ldap_read` and `probe`, credential kind `ldap`, templates `exchange_server`,
`exchange_endpoints`, `exchange_org`, organisation members) and S6b (option B: collector `psrp`, kind `mgmt_cmdlet`,
credential kind `psrp`, opt-in, excess check). Data model: [data-model.md § [infra-S6]](data-model.md#infra-s6-exchange-server-infrastructure-line-slice-s6-and-s6b);
architecture § IT.11 (NL-1…NL-4 and the allow-list normative). **Features:** `infra_applications` (all of S6);
`infra_mgmt_cmdlets` in addition for the cmdlet parts. OFF → `409 feature_disabled` with
`details: [{"feature": <the OFF one>}]`. **NL-3:** no answer, frame, audit value, export or log carries a password,
keytab, ticket, LDAP filter values, an SMTP banner / transcript, a command line or CLIXML (cmdlet runs are named by
allow-list ref and parameter count; searches by query id).

### [infra-S6] Type changes (additive)

| Type | Change |
|---|---|
| `ConnectionProfile.kind` / `CredentialKind` | gains `"ldap"` and `"psrp"`; `password_set`, `keytab_set` (`psrp`); `credentials.warnings` may hold `kdc_required_with_sso` (`psrp`) |
| `QueryKindInfo` | entries `ldap_read` (`R1`, `user_authorable: "yes"`), `probe` (`R1`, `"yes"`, source `http`), `mgmt_cmdlet` (`R2`, `"reference_only"`, `installed: false` without psrpcore; [1.11 stage D] always listed: the toggle is removed, a `mgmt_cmdlet` query runs only where the `mgmt_cmdlets` risk is accepted on the sensor (was: listed only while `infra_mgmt_cmdlets` is ON)) |
| `PrivilegeReport` | `method` gains `"exchange_rbac"`; `excess` holds cmdlet names; `notes` may hold `missing: <cmdlet>` |
| `BindingPreview` | **`exchange: ExchangePreview \| null`** — non-null for `exchange_org`; always present (`null`) for other schema-2 templates |
| `ViewPage` | views of `exchange_org` may carry the columns of the matchers `exchange_db_mount` (`mount.*`), `exchange_queue` (`queue.*`), `dag_cluster` (`cluster.*`); principal visibility as S2-15 |
| `Sensor` | a sensor fed by a `mgmt_cmdlet` query while option B is off: `status: "unknown"`, `message_l10n` "Management cmdlets are off" / "פקודות הניהול כבויות" |
| `BindingPreview.warnings` (dry run of `POST /api/devices/{id}/bindings` and `PATCH /api/bindings/{id}`, companions included) and **`201 Binding` of the bind (`POST /api/devices/{id}/bindings`) + `warnings: string[]`** (always present on that answer, `[]` when none) | **Kerberos short host name** (network lead's decision, 2026-12-04): the entry **`"kerberos_short_hostname"`** — the code itself, beside the English lines (`string[]` unchanged; the client shows its own en / he text for it and hides the code) — when the binding uses Kerberos (`winrm` with the effective credential's `auth: "kerberos"`, `db` with `auth: "kerberos"`, any `psrp`) and the host Kerberos names is a **short name** (no dot, not an IP literal): the credential's `spn_host` when set (`winrm` / `db`), else the queried device's host (a cluster's seed node); for `psrp` each member server's host. Never blocking (the bind is created). Kerberos names the host as entered (the product's krb5.conf sets `qualify_shortname = ""` once it carries infra realms), so the KDC must know `HTTP/<short name>` (or `MSSQLSvc/<short name>:<port>`) — normally it knows the FQDN only |
| `psrp_error` / `winrm_error` / `db_error` details, collection messages | **`spn_unknown`** text names the principal krb5 actually asked for, as MIT's "Server … not found in Kerberos database" gives it (realm included, e.g. "the KDC does not know the service principal HTTP/exch01@CORP.EXAMPLE. The KDC knows a server's service principal under its full DNS name (FQDN) only: register the device by its full DNS name (FQDN), e.g. HTTP/<fqdn>" / "ה-KDC אינו מכיר את שם השירות HTTP/exch01@CORP.EXAMPLE. ה-KDC מכיר את שם השירות של שרת לפי שם ה-DNS המלא שלו (FQDN) בלבד: רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN), לדוגמה HTTP/<fqdn>"; the hint's example names the principal's service class, `MSSQLSvc/<fqdn>` for SQL Server; wording as the UI's `krb.fqdnHint`); `HTTP/<host>` (or `MSSQLSvc/<host>:<port>`) only when the text does not say. The static `winrm_error` / `db_error` `spn_unknown` texts carry the same FQDN hint. A short name the client realm's KDC does not know, in a krb5.conf without `default_realm` (MIT: "does not specify default realm"), is `spn_unknown` too (was `auth_failed`). **`502 psrp_error` `details[0].message_l10n.he`** is a Hebrew text (the Kerberos reasons' own, the PSRP texts', else the reason's or the step's with the English detail), no longer the English repeated. **Every Kerberos reason has its own en / he text** — `clock_skew`, `spn_unknown`, `auth_failed`, `kdc_unreachable`, `realm_unknown`, `ip_address_kerberos`, `kdc_required_with_sso`, `kerberos_not_installed`, `password_extension_missing` (`netmon/infra/winrm/kerberos.py` `REASON_TEXTS`); a Kerberos failure keeps its Hebrew through the WS-Man handshake and the credential refusals, so for these reasons `he` is never the step's text with the English detail (DEFECT_KRB_SPN_HE, i35). The `502 psrp_error` reasons therefore include `spn_unknown`, `kdc_unreachable`, `realm_unknown`, `kerberos_not_installed` and `password_extension_missing` besides those listed under Endpoints |
| `db_error` / `winrm_error` details, the failing connection-test step, collection messages | **[infra-owner §8] Kerberos diagnosability (additive).** `502 db_error` / `502 winrm_error` `details[0]` gain **`kerberos: KerberosFailure | null`** — `{"cause": "kdc_unreachable" | "realm_unknown" | "client_unknown" | "preauth_failed" | "password_expired" | "keytab_no_key" | "spn_unknown" | "clock_skew" | "etype_unsupported" | "realm_mapping" | "unclassified", "gss": string | null, "message_l10n": L10n}`, non-null only for a Kerberos (GSS / SSPI) sign-in failure; an older server omits it. `gss` is the Kerberos library's own major / minor text (MIT: e.g. "Major (851968), Minor (100005): Configuration file does not specify default realm"), sanitised: the password and anything that could be ticket / key bytes cut, ≤ 300 characters; principal names and realms are kept (as the login name is kept by NL-3). `message_l10n` is the cause's own text with its fix (en / he; `spn_unknown` / `realm_mapping` name the service principal asked for); the details' top-level `message_l10n` is that text when `kerberos` is non-null. The failing step's `detail` ends with ` (GSS: <gss>)` (≤ 500 characters for such a step) and its `ms` is measured (it was always 0); the failure is logged (logger `netmon.infra.sql` / `netmon.infra.winrm`, sanitised). `reason` keeps its values (`preauth_failed` / `client_unknown` / `etype_unsupported` / `unclassified` stay `login_failed` / `auth_failed`, the back-off class), except: **`realm_mapping`** (MIT "does not specify default realm" for a full DNS name, "Cannot determine realm for host") is reason **`realm_unknown`** (was `auth_failed` / `login_failed`). A SQL Server collection message (`login failed: …`) keeps ` (GSS: <gss>)` too. **SQL Server SPN:** the Kerberos service principal is `MSSQLSvc/<spn host>:<port>@<REALM>` when the SPN host is in the client realm's DNS domain (the user's `@REALM` or the credential's `realm`), else the host-based name `MSSQLSvc@<host>:<port>` (krb5 finds its realm through `[domain_realm]` / referrals, as WinRM's `HTTP@<host>`); before, the realm-less name needed a `default_realm` the product's krb5.conf does not have, so every SQL Server Kerberos sign-in failed with "Kerberos authentication failed" while WinRM with the same user worked |

### [infra-S6] Types

```ts
type ExchangeServerRow = { name: string; dns_name: string | null; version: string | null; roles: string[];
  dag: string | null; device_id: number | null;
  action: "link" | "create" | "skip"; candidates: { device_id: number; name: string }[];  // ambiguous → skip + candidates; no device → skip (create only when the admin chooses it)
  self: boolean;                    // additive (owner finding, duplicate members): device_id is the organisation device itself
  warning_l10n: L10n | null };      // additive: why a `skip` + candidates row was not linked (several devices / another DNS domain)
type ExchangePreview = {
  org: { name: string; guid: string } | null;
  org_error: { step: "resolve" | "connect" | "tls" | "bind" | "read"; reason: string | null; message_l10n: L10n } | null;
  servers: ExchangeServerRow[];
  dags: { name: string; servers: number }[];
  databases: number;
  versions: { version: string; servers: number; version_status: Binding["version_status"]; support: Binding["support"] }[];
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }> };
type ExchangeCmdlets = {
  // [1.11 stage D] removed: feature_on, feature_state, opt_in, opt_in_by, opt_in_at (the toggles and the
  // organisation opt-in are gone; option B is the risk accepted on the PowerShell collection sensor, see
  // "Management cmdlets: risk acceptance"); every answer carrying ExchangeCmdlets follows (privileges check /
  // accept / withdraw, and the ExchangeOrg of PUT …/server-order)
  credential: boolean;                 // a psrp credential resolves for the organisation device
  privileges: PrivilegeReport;
  risk: { accepted: boolean; accepted_at: string | null; accepted_by: string | null; digest: string | null; current: boolean };
  serving_server: { device_id: number; name: string } | null;   // [1.11 stage D] only while the `mgmt_cmdlets` risk is accepted on the device's PowerShell collection sensor (was: the toggles and the opt-in); the first member in the server order not in its retry pause
  server_failures: { device_id: number; name: string; reason: string; at: string }[] };
type ExchangeOrg = {
  binding_id: number; device_id: number; device_name: string;
  org: { name: string; guid: string } | null;
  version_status: Binding["version_status"]; support: Binding["support"];
  versions: ExchangePreview["versions"];
  members: { device_id: number; name: string; removed: boolean; version: string | null;
             self: boolean }[];  // removed: see below; self (additive): the organisation device itself, see "matching"
  member_notices: { server: string; change: "new" | "removed"; at: string }[];               // the open notices
  dags: { name: string; servers: number; cluster_binding_id: number | null }[];
  databases_not_preferred: { database: string; mounted_on: string; preferred: string }[];   // item 26
  certificates_expiring: { device_id: number; port: number; days_left: number; subject_cn: string | null }[];  // item 25, see below
  queues: { device_id: number; total: number; poison: number }[];                                   // item 24, see below
  cmdlets: ExchangeCmdlets;
  stale: boolean; collection: CollectionState | null };
```

**`ExchangeServerRow` matching** (owner finding "Exchange organisation created a duplicate device", additive). Each
server is matched against **every** device, the organisation device included: by DNS name (a device's host or name equal
to the server's DNS name), else by short name (the server's DNS short name or its name against each device host's /
name's part before the first dot), always case-insensitive with a trailing dot ignored; an IP literal has no short name.
No name is resolved (no DNS lookup in the preview): a device known only by an IP address and another name is not found.
One device → `link`; the organisation device itself (bound on one of its own servers) → `link` with `self: true`, and the
members confirm then binds `exchange_server` on it (always, asked or not) and the other asked templates, keeps its
`infra_kind` and creates nothing; it is never accepted as another server's device. **The organisation device is a
member of its own organisation without a `member_of` to itself, derived and not stored** (no column, no migration):
it is one when it carries an `exchange_server` binding **and** matches a server of the organisation's stored `servers`
set (full or short name / DNS name of its host or name, case-insensitive; a row kept as no longer present still counts,
so its server gone shows as `removed` like any member) — so an `exchange_server` bound on it by hand before or without
the confirm counts too, and one on a device that is not a server of this organisation does not. Unbinding its
`exchange_server` or the organisation ends it. As a member it counts everywhere the members do, exactly once:
`ExchangeOrg.members` (with `self: true`), `queues` / `certificates_expiring` (its own `exchange_server` /
`exchange_endpoints` sensors), `PUT …/server-order`, the `psrp` member list of the collection and of
`POST /api/connection-profiles/test` (NL-1; `server_device_id` may then be the organisation device), the Kerberos
short-host warning, and the member notices (a server matching the organisation device is never `new`; its server gone
→ `removed` as for any member). No relation row points from a device to itself, so the tree / groups gain no
self-reference. A new binding of the organisation makes it a member again as soon as its `servers` set holds it. Several devices → `skip` + `candidates` + `warning_l10n`; a single device found by short name only whose own DNS
name is in another domain (`ex1.lab.example` for `ex1.corp.example`; a partial name such as `ex1.corp` agrees) → `skip`
with it as the only candidate + `warning_l10n` — never guessed. **No device → `skip`** (owner decision 2026-12-07,
was `create`: nothing is added unless the admin chooses `create` on that row; `candidates: []`, `warning_l10n: null`;
`UNMATCHED_ACTION` in `backend/netmon/infra/exchange/org.py`, also used by the SharePoint farm's typed names, so an
unmatched `add_by_name` row is `skip` too). The bind dialog / members dialog says so on such a row ("No matching device:
not added unless you choose “Create a device”." / "אין התקן מתאים: לא יתווסף אלא אם תבחרו “יצירת התקן”."); its counts
("Link X · create Y · skip Z") follow the proposal, so an untouched preview shows `create 0`. The bind dialog shows `warning_l10n` on the row in place of the generic "more than one device" text.

**`ExchangeOrg.members` / `member_notices`** (architecture § IT.11.10). After each `exchange_org` collection whose
`servers` read is `ok`, complete and non-empty, once the organisation has members: a server that matches no member
(name / DNS name, full or short, case-insensitive) → a `new` notice; a member that matches no server → a `removed`
notice (`server` = the member device's name). Each change writes one `infra_sync` event on the organisation device
naming the server only (no other server output), announced once: a repeated collection neither duplicates the notice
nor writes another event. A notice leaves `member_notices` when its condition ends (the server became a member / the
member is back); the event stays. Nothing is created, deleted or paused: a removed member keeps its device and
`member_of` row; the admin decides through the members confirm. **`members[].removed` comes from `member_notices`**
(the member's name or short name has an open `removed` notice) — contract correction: `infra_relations` has no
`attributes` column, so the earlier `attributes.removed_at` on the relation is not stored (no DDL on the shared table).

**`ExchangeOrg.queues` / `certificates_expiring`** (owner items 24 / 25; option A, no opt-in needed; read from the
member servers' own sensors, one statement for every member of the page, nothing read from a server). `queues`: one
row per member with values, in the members' order, from its `exchange_server` binding's `queues` sensor: `total` =
delivery + submission + unreachable + poison (all messages queued on the server; the retry-mailbox-delivery and
largest-delivery-queue channels are parts of the delivery queues and are not added again), `poison` = the poison
queue. A member with no counter values falls back to option B's `cmdlet_queues` rows of the organisation when the
opt-in collected them (`MessageCount` summed per server, the `<server>\Poison` queue as `poison`); never both for
one member. `certificates_expiring`: the `days_left` channel of the member's `exchange_endpoints` sensors
`smtp_25` / `smtp_587` / `certificate_443` (`port` 25 / 587 / 443) at or below the item 25 warning — the sensor's
own override, else the binding's `cert_warning_days` when > 0, else `infra_exchange_cert_warning_days` — soonest
first. `subject_cn`: the certificate's CN exactly as the probe reports it (`exchange_endpoints` v2 sets
`cert_smtp_25` / `cert_smtp_587` / `cert_tls_443`); `null` before the first collection, when no TLS ran, when the
certificate has no CN, or on a v1 binding. Nothing else of the certificate is returned.

### [infra-S6] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/connection-profiles/test`, `…/{id}/test` | admin | kind `ldap`: `{"device_id", "credentials"?}` — no typed host (the credential names its DCs) — **NL-1** (a changed hosts / domain / port / security / TLS trust → `422 secret_required`, no connection) | `200 {"ok", "kind": "ldap", "server", "ms", "steps": [{"step": "resolve" \| "connect" \| "tls" \| "bind" \| "read", "ok", "detail", "ms"}], "org": {name, guid} \| null, "certificate_sha256", "address_tried": number}`; `502 ldap_error` `details[0] = {step, steps, certificate_sha256, reason, message_l10n}`; reasons `plain_ldap_refused`, `login_settings_not_configured`, `tls`, `bind_failed`, `no_exchange_org`, `srv_not_found`, `refused`, `unreachable`, `timeout`. Nothing stored |
| same | admin | kind `psrp`: `{"device_id": <organisation device>, "server_device_id"?: <a member>, "credentials"?}` — **NL-1** (a non-member or a changed realm / KDC / transport / port / TLS trust → `422 secret_required`) | `200 {"ok", "kind": "psrp", "server", "ms", "steps": [{"step": "resolve" \| "connect" \| "tls" \| "auth" \| "runspace" \| "commands", "ok", "detail", "ms"}], "privileges": PrivilegeReport, "certificate_sha256", "address_tried"}` (step `commands` detail "only the approved commands" / "more than the approved commands" / "commands could not be listed"); `502 psrp_error` reasons `https_required`, `kdc_required_with_sso`, `clock_skew`, `ip_address_kerberos`, `auth_failed`, `endpoint_not_found`, `runspace_refused`, `tls`, `refused`, `unreachable`, `timeout`, `not_installed`. `409 feature_disabled` (`infra_mgmt_cmdlets`) when the toggle is OFF |
| `PUT /api/{groups\|devices}/{id}/node-credentials/ldap`, `…/psrp` | admin | F0 shape | as F0; `422` per data-model (`plain_ldap_refused`, `https_required`, `login_settings_not_configured`, `secret_required`) |
| `POST /api/devices/{id}/bindings` (`exchange_org`, `dry_run`) | admin | F0 body | dry run `200 BindingPreview` with `exchange: ExchangePreview` (nothing stored; NL-1 applies); apply `201 Binding` (`infra_exchange_orgs` row in the transaction); `409 exchange_org_bound` (`details: [{"device_id"}]`) |
| `POST /api/devices/{id}/bindings` (`exchange_server`) | admin | F0 body (`queue_warning`, `queue_down`, `poison_warning` params; default **0 = follow the setting**, not null: the loader refuses a null integer default) | F0; companion offer `exchange_endpoints` (params `cert_warning_days`, `cert_down_days`) as S3 companions |
| `GET /api/infra/exchange` | viewer | `q`, `cursor`, `limit` (1–200) | `{"items": ExchangeOrg[], "next_cursor"}` |
| `GET /api/infra/exchange/{binding_id}` | viewer | — | `ExchangeOrg`; `422 not_exchange_binding` |
| `GET /api/infra/exchange/{binding_id}/members/preview` | admin | — | `200 {"items": ExchangeServerRow[]}` from the organisation's **stored** `servers` set (the last collection; **[QA8 fix]** before the first collection, the rows the apply read — the apply stores them in the set in its own transaction, so the bind dialog's confirm right after it works), matched to today's devices (DNS name, then short name; ambiguous → `skip` + `candidates`; no device → `skip`, the
unmatched default — a server that appeared after a `new` notice is offered here, never created by the collection);
**no remote call** (an already bound organisation cannot dry-run again: `409 exchange_org_bound`). This is "the current preview" of `…/members`. `404`; `422 not_exchange_binding` |
| `POST /api/infra/exchange/{binding_id}/members` | admin | `{"items": [{"server": name, "action": "link" \| "create" \| "skip", "device_id"?, "group_id"?, "bind": ("exchange_server" \| "exchange_endpoints")[]}]}` (≤ 100); `action` is required per item (no server-side default: a device is created only for an explicit `create`, which is never the preview's proposal for an unmatched server); a `create` item's device goes to its `group_id`, **omitted = the organisation device's group** (never any other group) | `200 {"linked", "created", "bound", "skipped"}` (sending the preview's own proposal back: `created: 0`); `422` an item not in the current preview (`GET …/members/preview`: the stored set) (`unknown_server`); a `create` item's group (given or default) that does not exist → `422 validation_error` at `["body","items",i,"group_id"]` (nothing written); audit `infra_exchange.members` (counts). **[QA8 fix]** each binding it creates gets its instance sets (as `POST …/bindings`) and, after the commit, its version probe at once and then its first collection (`run_soon`), at most `infra_first_run_concurrency` at a time (the others show `Binding.first_run: "waiting"`) — the same for the S3 AD import, the S4 nodes confirm and the S7 members confirm |
| `PUT /api/infra/exchange/{binding_id}/server-order` | admin | `{"device_ids": number[]}` (members only) | `ExchangeOrg`; audit `infra_exchange.server_order` (`server_order` before / after: device ids) |
| `PUT /api/infra/exchange/{binding_id}/cmdlets` | admin | `{"enabled": true, "confirm": "enable_cmdlets"}` \| `{"enabled": false}` | `ExchangeCmdlets`; enabling: `409 feature_disabled` (`infra_mgmt_cmdlets`), `422 no_psrp_credential`, `422 confirm_required`; runs the privilege check first (an excess with the protection ON → enabled but `privileges.state = "blocked"`); audit `infra_exchange.cmdlets_on` / `.cmdlets_off` |
| `POST /api/infra/exchange/{binding_id}/privileges/check` / `…/accept` / `DELETE …/accept` | admin | as S2 (`{"digest", "confirm": "accept_risk"}`) | `ExchangeCmdlets`; `409 privileges_changed`; audit `infra_exchange.risk_accept` / `.risk_withdraw` |

### [infra-S6] Errors, audit, WebSocket, settings

Errors: `409 feature_disabled`, `409 privileges_changed`, `409 exchange_org_bound`, `422 secret_required`,
`422 plain_ldap_refused`, `422 https_required`, `422 login_settings_not_configured`, `422 no_psrp_credential`,
`422 confirm_required`, `422 unknown_server`, `422 not_exchange_binding`, `502 ldap_error`, `502 psrp_error`. Audit:
`infra_exchange.members`, `.server_order`, `.cmdlets_on`, `.cmdlets_off`, `.risk_accept`, `.risk_withdraw`; actor `system`:
`infra_exchange.blocked` / `.unblocked`. Audit values carry ids, counts, cmdlet names and allow-list refs only (NL-3).
WebSocket: `config.changed` `{"entity": "infra_exchange_org", "id": <binding id>, "action"}`. Settings: architecture
§ IT.11.13, top-level `Settings` keys; QA's OFF golden gains them.

**Feature dependency `infra_mgmt_cmdlets` → `infra_applications`** (network lead's condition on 58d6ccb):
- `PUT /api/settings` turning `feature_infra_mgmt_cmdlets_enabled` ON while `infra_applications` is (or turns) OFF →
  `422 feature_dependency` (`details: [{"feature": "infra_mgmt_cmdlets", "requires": "infra_applications"}]`),
  nothing applied. Turning `infra_applications` OFF while the cmdlets stay stored ON is allowed: option B is then
  **inactive** (no PSRP connection; its sensors `unknown` "Management cmdlets are off") until the area is ON again.
- `ExchangeCmdlets.feature_state` (Types above) shows it; `PUT /api/settings` and the features read are unchanged (the
  UI derives the rest from the stored values).
  **Reachability (architect review, 2026-12-04):** `ExchangeCmdlets` is only returned by [infra-S6] endpoints, and
  every one of them answers `409 feature_disabled` (`infra_applications`) while the area is OFF — exactly the state
  that `inactive` names. So through these endpoints a client sees `"on"` or `"off"`, and `"inactive"` only in an
  answer computed in the same request that raced a settings change. The **Features page** is where "inactive" is
  shown, derived from the stored toggles (`feature_infra_mgmt_cmdlets_enabled` ON and
  `feature_infra_applications_enabled` OFF) as stated above; the organisation card never needs that state. The type
  keeps the value (additive, harmless); a client must not rely on receiving it here.
- Audit: the `feature.enable` / `feature.disable` row of `infra_applications` carries
  `"reactivated": [null, ["infra_mgmt_cmdlets"]]` / `"inactive": [null, ["infra_mgmt_cmdlets"]]` when the cmdlets
  are stored ON.

## [infra-S7] SharePoint Server

Slice S7: templates `sharepoint_server` (WinRM) and `sharepoint_farm` (HTTP, service device), farm members, web
applications through the published address and on each member, content databases as a read-time foreign view over the
S5 `mssql_instance` rows. Data model: [data-model.md § [infra-S7]](data-model.md#infra-s7-sharepoint-server-infrastructure-line-slice-s7);
architecture § IT.12 (NL-1…NL-4 normative). **Feature:** `infra_applications` (no new toggle); OFF → `409
feature_disabled` (`details: [{"feature": "infra_applications"}]`). **No SQL** is sent by S7 and the SharePoint
databases are never read. **NL-3:** no answer, frame, audit value, export or log carries a password, the registry
`dsn` value, a response body, or a response header outside the allow-list; requests are named by query id, vhost and
path.

### [infra-S7] Type changes (additive)

| Type | Change |
|---|---|
| `QueryKindInfo` | `http_get` fields gain `vhost` and `extract[].header` (allow-listed names in `fields_schema`); `probe` `tls_cert` gains `vhost`. No new kind |
| `BindingPreview` | **`sharepoint: SharePointPreview \| null`** — non-null for `sharepoint_farm`; always present (`null`) for other schema-2 templates |
| `BindingPreview.queries[]` | an `each_member` query lists one result per member (`member: string`) and, when the cap applied, `capped: {setting: "infra_each_member_requests_max", checked: n, skipped: n}` |
| `Param` (template detail, bind dialog) | `type` gains **`"binding_list"`** with `template: string` and `max_items`; value `number[]` (binding ids). Bind / params change: `422` at `["body","params","<key>",<index>]` "binding N is not a <template> binding" (also for an id not visible to the caller — never a hint that it exists) |
| `ViewPage` | a **foreign** view (`view.foreign: {template, set, bindings: "members" \| "param"}`) returns the target set's rows over the chosen bindings, filtered by `row_filter`, with the reader's visibility; gains **`hidden_rows: number`** (rows of bindings the reader may not see; count only, never names; present only on foreign views), **`feature_off: string \| null`** (lead's decision 2026-12-04, reversible: the target template's feature when it is OFF — then no rows and no read of the target's rows; null otherwise; present only on foreign views) and `cell_status` on `cell_bounds` columns. `sort` / `q` as any view over the target's fields |
| `Sensor` / query results | `http_get` rows with `vhost` gain `tls_ok` (0 / 1) and `tls_error` (`chain` \| `name` \| `expired` \| `pin` \| null) |
| `Channel.effective_thresholds` | `source` gains **`"item"`** (a bound `{setting, item}` whose list item set its own value) |

### [infra-S7] Types

```ts
type SharePointServerRow = { device_id: number | null; name: string; farm_id: string | null;
  version: string | null; server_role: string | null;
  action: "link" | "create" | "skip"; source: "farm_id" | "by_name";
  candidates: { device_id: number; name: string }[] };          // ambiguous → skip + candidates; a typed name with no device → skip (the Exchange unmatched default; create only when chosen)
type SharePointMemberRow = { device_id: number; name: string; server_role: string | null;
  version: string | null };                                      // [1.11 stage D] a confirmed member (GET …/members/preview `members`)
type SharePointPreview = {
  seed: { device_id: number; name: string } | null;
  farm_id: string | null;                       // null: not readable → membership by hand only
  farm_id_note: "unreadable" | "not_present" | null;
  seed_error: { step: "resolve" | "connect" | "tls" | "auth" | "read"; reason: string | null; message_l10n: L10n } | null;
  servers: SharePointServerRow[];
  version: { build: string | null; product: "se" | "2019" | "2016" | null;
             version_status: Binding["version_status"]; support: Binding["support"] };
  sql_instances: { binding_id: number; label: string; content_dbs: number }[];   // with the pattern applied
  web_apps: { id: string; host: string; checks: number;                        // requests per pass
              member_checks: number }[];   // the member part (what infra_each_member_requests_max limits); members = the rows proposed link / create, so an unmatched typed name (skip by default) is not counted
  counts: Record<string, { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }> };
type SharePointWebApp = { id: string; host: string; path: string; status: SensorStatus | null; ms: number | null;
  health_score: number | null; sp_version: string | null; tls_ok: boolean | null;
  members_failing: string[];                    // member names, reader-visible only
  cert_days_left: number | null };
type SharePointFarm = {
  binding_id: number; device_id: number; device_name: string; farm_id: string | null;
  version: SharePointPreview["version"];
  build_released: string | null;                // "2026-11" from builds.py (SE only)
  build_older_than_12_months: boolean | null;   // owner item 37: shown only
  builds: { build: string; servers: number }[]; mixed_builds: boolean;   // owner item 38: shown only
  members: { device_id: number; name: string; server_role: string | null; version: string | null;
             removed: boolean; collection: CollectionState | null }[];
  member_notices: { server: string; device_id: number | null; change: "new" | "removed"; at: string }[];
  web_apps: SharePointWebApp[];
  sql_instances: { binding_id: number; label: string | null; missing: boolean }[];
  content_dbs: { count: number; hidden: number; over_warning: number; over_down: number;
                 largest: { name: string; size_mb: number } | null };
  problems: { services_stopped: number; app_pools_not_running: number; web_apps_down: number;
              member_checks_failing: number;
              certs_expiring: number;    // web-application certificates whose stored days_left is within
                                         //   infra_sharepoint_cert_warning_days (owner item 32) and not past
                                         //   (0 < days_left <= setting), whatever the sensor's status
              certs_invalid: number };   // [infra-S7] additive (DEFECT_S7_CERTS_EXPIRING): certificates failing as
                                         //   certificates: wrong name (name_ok 0), untrusted chain (chain_ok 0) or
                                         //   expired (days_left <= 0); one may be in both counts
  member_checks_capped: { checked: number; skipped: number } | null;
  stale: boolean; collection: CollectionState | null };
```

All counts and lists are computed per request with the reader's visibility (S2-15 ruling (a)); `hidden` counts rows
of devices the reader may not see, never names.

### [infra-S7] Endpoints

| Method & path | Role | Request | Response |
|---|---|---|---|
| `POST /api/devices/{id}/bindings` (`sharepoint_farm`, `dry_run`) | admin | F0 body (`params.web_apps`, `params.sql_instances`, `params.content_db_pattern`) + `"sharepoint": {"seed_device_id": number, "add_by_name"?: string[] (≤ 50 DNS names), "probe"?: boolean}` | dry run `200 BindingPreview` with `sharepoint: SharePointPreview` — the seed's `farm_id` from its stored `sharepoint_server` row, else one live `registry.sharepoint_setup` read through the **seed's** `winrm` credential (**NL-1**: `resolve_device`; nothing typed); no web-application request is sent by a dry run unless `sharepoint.probe: true` (then each `web_app` query once, NL-2; otherwise those queries read "not run by a dry run"); nothing stored. Apply `201 Binding` (`infra_sharepoint_farms` row in the transaction). `422 seed_not_sharepoint_server` (the seed has no `sharepoint_server` binding and the live read found no `16.0` key); `409 sharepoint_farm_bound` (`details: [{"device_id"}]`) |
| `POST /api/devices/{id}/bindings` (`sharepoint_server`) | admin | F0 body | F0 |
| `GET /api/infra/sharepoint` | viewer | `q`, `cursor`, `limit` (1–200) | `{"items": SharePointFarm[], "next_cursor"}` |
| `GET /api/infra/sharepoint/{binding_id}` | viewer | — | `SharePointFarm`; `404`; `422 not_sharepoint_binding` |
| `GET /api/infra/sharepoint/{binding_id}/members/preview` | admin | `add_by_name`? (repeatable query key, ≤ 50) | `200 {"items": SharePointServerRow[], "members": SharePointMemberRow[]}`: `items` from the **stored** `setup` rows of `sharepoint_server` bindings (same `farm_id`) that are **not members yet**, matched to today's devices (a typed name with no device → `skip`, the S6 unmatched default); **[1.11 stage D]** `members`: the farm's confirmed members (its `member_of` rows, by name), each with the role / version of its stored `setup` row (`null` without one) — what the link set-up lists with "Remove from the farm"; **no remote call**; `404`; `422 not_sharepoint_binding` |
| `POST /api/infra/sharepoint/{binding_id}/members` | admin | `{"items": [{"server": name, "action": "link" \| "create" \| "skip", "device_id"?, "group_id"?, "bind": ("windows_server" \| "sharepoint_server")[]}], "add_by_name"?: string[] (≤ 50, the typed names of the preview)}` (≤ 100 items); a `create` item's device goes to its `group_id`, **omitted = the farm device's group** (never any other group; lead's decision 2 below) | `200 {"linked", "created", "bound", "skipped"}`; `422 unknown_server` (not in the current preview); a `create` item's group (given or default) that does not exist → `422 validation_error` at `["body","items",i,"group_id"]` (nothing written); audit `infra_sharepoint.members` (counts) |
| `DELETE /api/infra/sharepoint/{binding_id}/members/{device_id}` | admin | — | `204`; removes the `member_of` row only (never the device); audit `infra_sharepoint.member_remove` |

Web applications and SQL instances are **binding params** (`web_apps`, `sql_instances`): changed through the F0 params
change (`PATCH /api/bindings/{id}` with `params`, removed items → the S3-12 `removed_items` choice). No dedicated
endpoint.

**Lead's decisions (2026-12-04, reversible; FE3 builds S7-F1 to them):**
1. `SharePointPreview.web_apps[].checks` = every request for that application per pass: the farm address (`via_farm`)
   + one per member (`via_members`) + the certificate check (`cert`). The runtime cap
   `infra_each_member_requests_max` limits the **member** requests of one farm pass (Σ over applications of their
   per-member requests, item-major in list order; architecture § IT.12.7): the rest are not checked and the query's
   message names the setting (S7-06, as built).
2. Members confirm: a created device goes to the item's `group_id` when given, else the farm device's group (as S6);
   never any other group. A group that does not exist → `422 validation_error` at the item's `group_id`.
3. Members `bind` on a `link` to a device that already has the asked `windows_server` / `sharepoint_server` binding:
   that binding is skipped silently (not counted in `bound`), never `409`.
4. `SharePointPreview.sql_instances[].content_dbs` is authoritative (server-side RE2 of `content_db_pattern` over the
   stored S5 `databases` rows); a count the UI computes live is approximate.
5. Seed choice: `GET /api/bindings?template=sharepoint_server`, plus `/api/infra/servers` while `infra_servers` is ON.
   A seed without a stored farm identity gets one live `registry.sharepoint_setup` read at preview time (NL-1 / NL-2).
   The `sharepoint` body (`seed_device_id`, `add_by_name` ≤ 50 DNS names) is sent on both the dry run and the apply.

### [infra-S7] Errors, audit, WebSocket, settings

Errors: `409 feature_disabled`, `409 sharepoint_farm_bound`, `422 seed_not_sharepoint_server`,
`422 not_sharepoint_binding`, `422 unknown_server`, `422 secret_required` (seed read, NL-1), the loader's `422`s for
`vhost` / `header` / `binding_list` (data-model § [infra-S7] Schema-2 additions). Audit: `infra_sharepoint.members`,
`.member_remove`; actor `system`: `infra_sharepoint.member_auto` (owner item 35 true). Audit values carry ids, counts
and server names only (NL-3). Events: `infra_sync` for member notices (new server of the farm / no longer in the farm);
vendor events prefix `SharePoint`. WebSocket: `config.changed` `{"entity": "infra_sharepoint_farm", "id": <binding id>,
"action"}`. Settings: architecture § IT.12.12, top-level `Settings` keys; QA's OFF golden gains them.


## [infra-S8] Custom script sensor

Slice S8: script files an OS administrator places in the runner's directory, approved by hash, run by a separate
runner identity as `custom_script` sensors. Data model: data-model.md § [infra-S8]; architecture § IT.13 (D11 table,
runner protocol, isolation, NL-1…NL-10 normative). **Feature:** `custom_scripts` (OFF; requires `audit`); OFF → `409
feature_disabled` (`details: [{"feature": "custom_scripts"}]`) on every endpoint below except `GET
/api/custom-scripts/runner`. **Role:** every endpoint needs a **system administrator** (`403` otherwise), including
reads. **No endpoint accepts script text or a file upload.** **NL-3 / NL-7:** no answer, frame, audit value, event,
export or log carries a secret value; secret arguments are write-only (`{"set": true}` on read). **Egress:** a script
can reach any host the runner's network allows; no response or UI text calls anything here "egress protection for
scripts". Lines marked **[needs NL approval]** change a shared type or endpoint.

### [infra-S8] Type changes (additive)

| Type | Change |
|---|---|
| `Sensor` | **`custom_script: {script_id: number, path: string, state: ScriptFileState, badge: true} \| null`** — present (non-null) on `custom_script` sensors only; other sensors' objects are byte-identical to today **[needs NL approval]** |
| `SensorType` (`GET /api/sensor-types`) | item `custom_script` with `source: "script"`, `managed_by: "custom_scripts"`, listed only while the feature is ON **[needs NL approval]** |
| `POST /api/sensors`, `POST /api/sensors/test`, `PATCH /api/sensors/{id}` | `type: custom_script` / a change of a script sensor's `config` or `type` → `422 custom_script_sensor_type` ("Script sensors are created on the Custom scripts page"); other `PATCH` fields as any sensor, `interval_s` below the floor → `422 interval_below_floor` **[needs NL approval]** |
| `Channel.effective_thresholds.source` | gains **`"script"`** (a default taken from the script's simple warn / crit range) |
| `Event.kind` | gains **`custom_script_runner`** (no device; data-model § [infra-S8]) **[needs NL approval]** |
| Notifications | alert texts of script sensors start with `[custom script] ` while `custom_scripts_badge_in_notifications` is ON **[needs NL approval]** |
| Report / CSV exports of sensors | column `custom_script` (`yes` / empty) **[needs NL approval]** |
| `Settings` | the keys of architecture § IT.13.11 (top-level); `feature_custom_scripts_enabled` |

### [infra-S8] Types

```ts
type ScriptFileState = "unapproved" | "pending_second" | "approved" | "changed" | "missing" | "not_runnable" | "revoked";
type ScriptRunnerState = {
  state: "feature_off" | "inactive" | "not_installed" | "not_reachable" | "protocol_mismatch" | "not_isolated" | "ok";
  platform: "linux" | "windows" | "docker" | null;
  start_hint: L10n;                         // the start command for the detected platform (owner item 41)
  version: string | null; protocol: number | null;
  identity: { name: string } | null;        // the runner's account name only (no uid / sid in the API)
  checks: { separate_identity: boolean; data_dir_unreadable: boolean; scripts_dir_not_writable_by_runner: boolean;
            scripts_dir_not_writable_by_app: boolean; scripts_dir_present: boolean; runner_env_clean: boolean;
            sealed_copy_available: boolean; peer_ok: boolean } | null;
  modes: { exec: "sealed_copy" | "open_fd"; kill: "cgroup" | "subreaper" | "job_object";
           processes: "cgroup" | "rlimit" | "job_object"; memory: "cgroup" | "rlimit_data" | "job_object" } | null;
                                            // shown on the runner card, never silent (S8-D1)
  failed_check: string | null;              // the first failing check (NL-5)
  scripts_dir: string | null;               // display only; read from the runner, never settable
  checked_at: string | null;
  queue: { running: number; concurrency: number; skipped_last_hour: number } };
type ScriptFile = {
  id: number; path: string; state: ScriptFileState; state_detail: string | null; kind: "exec" | "py" | "ps1" | null;
  seen: { sha256: string | null; size: number | null; at: string | null };
  approved: { sha256: string; size: number; by: string | null; at: string; secret_mode: "none" | "env" | "stdin";
              note: string } | null;
  first_approved_by: string | null;         // while pending_second
  sensors: number };                        // script sensors using it
type ScriptArg = { name: string; type: "text" | "number" | "placeholder" | "secret";
  value: string | number | null | { set: boolean };   // secret: { set } on read; a string on write (write-only)
  pass: "argv" | "env" | "stdin" };
type ScriptSensor = Sensor & { custom_script: NonNullable<Sensor["custom_script"]> } & {
  config: { script_id: number; args: ScriptArg[]; profile_id: number | null; timeout_s: number | null;
            on_failure: "default" | "unknown" | "down"; format: "auto" | "nagios" | "json" };
  effective_interval_s: number; effective_timeout_s: number;
  notes: L10n[] };                          // floor raised, timeout clamped, skipped runs, channel cap, cut output
type ScriptLastRun = {
  at: string | null; sha256: string | null; exit_code: number | null; signal: number | null; timed_out: boolean;
  killed_reason: "timeout" | "cpu" | "memory" | "processes" | "supervisor_lost" | "runner_restarted" | null;
  duration_ms: number | null; leftover_killed: number; orphans_killed: number;
  supervisor_signal: number | null;         // the signal that ended a lost supervisor ("stopped unexpectedly (signal N)")
  failure: { code: "exit_code" | "signal" | "unparseable" | "no_output" | "timeout" | "killed" | "supervisor_lost"
                 | "runner_restarted";
             detail: string | null } | null;   // unparseable details: "binary", "too_deep", "not_json", "not_object",
                                               // "status_missing", "status_invalid", "message_invalid",
                                               // "channels_invalid", "channel_*" (architecture § IT.13.7)
  notes: L10n[];                            // every sweep / kill / cut note, with counts and the run id
  format_used: "nagios" | "json" | null; status: SensorStatus; message: string;
  long_text: string | null;                 // masked; admin only (owner item 49); never stderr
  stdout_truncated: boolean; perf_skipped: number; channels_over_cap: number; skipped_runs: number;
  survivors: number };                      // processes left after the kill sweep's deadline (note on the sensor)
type ScriptThresholds = { warning_min: number | null; warning_max: number | null;
  down_min: number | null; down_max: number | null };          // the sensor_channels columns (S8-01 Q1)
type ScriptTestResult = ScriptLastRun & { channels: { key: string; label: string; value: number | null; unit: string;
  unit_known: boolean;                      // false: the script's unit kept as written ("unit not recognised")
  default_thresholds: ScriptThresholds | null;   // from warn / crit per architecture § IT.13.7; null: none mapped
  ranges: { warn: string | null; crit: string | null } }[] };   // the script's range text as written
type ScriptProfileGrant = { profile_id: number; name: string; kind: string; granted_by: string | null;
  granted_at: string; sensors: number };
```

### [infra-S8] Endpoints

| Method & path | Request | Response |
|---|---|---|
| `GET /api/custom-scripts/runner` | `?check=true` forces a new `hello` (ON only) | `200 ScriptRunnerState`; answers while OFF with `state: "feature_off"` (and while inactive with `state: "inactive"`) without contacting the runner |
| `GET /api/custom-scripts/files` | `state?`, `q?`, `cursor`, `limit` (1–500) | `200 {"items": ScriptFile[], "next_cursor", "more_not_listed": n}` (`more_not_listed` from the runner's cap, `custom_scripts_max_files`) |
| `POST /api/custom-scripts/files/rescan` | — | `202`; one `list` now (else every `custom_scripts_scan_interval_s`) |
| `GET /api/custom-scripts/files/{id}/content` | — | `200 {"text", "truncated", "binary"}` only while `custom_scripts_show_content` is ON (owner item 51) → else `403 script_content_hidden`; never stored; audit `custom_scripts.file_view` (path, sha256) |
| `POST /api/custom-scripts/files/{id}/approve` | `{"sha256": "<the hash the admin saw>", "secret_mode": "none" \| "env" \| "stdin", "note"?: string}` | `200 ScriptFile` (`approved`, or `pending_second` with `custom_scripts_two_admin_approval` ON); `409 script_hash_mismatch` (`details: [{"current_sha256"}]`) when the file changed after it was shown; `409 script_not_runnable` (`details: [{"state_detail"}]`); `409 script_runner_unavailable` |
| `POST /api/custom-scripts/files/{id}/confirm` | `{"sha256"}` | second admin (owner item 52): `200 ScriptFile` `approved`; `409 second_admin_required` (same user as the first); `409 script_hash_mismatch` |
| `POST /api/custom-scripts/files/{id}/revoke` | — | `200 ScriptFile` `revoked`; its sensors go `unknown` "script approval withdrawn" at the next run; response `affected_sensors` |
| `DELETE /api/custom-scripts/files/{id}` | — | `204`; `409 script_in_use` (sensors use it) or the row is `approved` / `pending_second` |
| `GET /api/custom-scripts/grants` | — | `200 {"items": ScriptProfileGrant[]}` |
| `PUT /api/custom-scripts/grants/{profile_id}` | — | `200 ScriptProfileGrant`; `404` unknown profile |
| `DELETE /api/custom-scripts/grants/{profile_id}` | — | `200 {"affected_sensors": [{id, name}]}` (the admin's choice; those sensors go `unknown` "profile no longer granted") |
| `GET /api/custom-scripts/sensors` | `device_id?`, `script_id?`, `cursor`, `limit` (1–500) | `200 {"items": ScriptSensor[], "next_cursor"}` |
| `POST /api/custom-scripts/sensors` | `{"device_id", "name", "script_id", "args": ScriptArg[] (secret values as strings), "profile_id"?, "interval_s", "timeout_s"?, "on_failure"?, "format"?}` | `201 ScriptSensor`; errors below |
| `GET /api/custom-scripts/sensors/{id}` | — | `200 ScriptSensor`; `404`; `422 not_custom_script_sensor` |
| `PATCH /api/custom-scripts/sensors/{id}` | any `POST` field; a secret arg with `value` absent or `{"set": true}` keeps the stored value, a string replaces it, `null` deletes it (then `422 secret_value_required` if still declared) | `200 ScriptSensor` |
| `DELETE /api/custom-scripts/sensors/{id}` | — | `204`; deletes its secrets (cascade); channels and history as any sensor delete |
| `POST /api/custom-scripts/sensors/test` | the `POST` body without `name` / `interval_s`; optional `"sensor_id"` to test a saved sensor **with its stored secrets** | `200 ScriptTestResult`; for an unsaved body every secret must be typed — a `profile_id`, or a secret arg as `{"set": true}`, → `422 secret_required` (NL-1); nothing stored; audit `custom_scripts.test_run` |
| `POST /api/custom-scripts/sensors/{id}/run` | — | `202`; one run now, through the same queue and limits; `409 sensor_paused` |
| `GET /api/custom-scripts/sensors/{id}/last-run` | — | `200 ScriptLastRun` |

**Errors on sensor save / test:** `422 script_not_approved` (`details: [{"state"}]`), `422 secret_in_argv` (at
`["body","args",<i>,"pass"]`), `422 script_takes_no_secrets` (secret arg or profile while the approval's
`secret_mode` is `none`), `422 secret_value_required`, `422 profile_not_granted`, `422 interval_below_floor`
(`details: [{"setting": "custom_scripts_min_interval_s", "value"}]`), `422 timeout_above_max` (`details:
[{"setting": "custom_scripts_timeout_max_s", "value"}]`), `422 too_many_args` (`custom_scripts_max_args`),
`422 invalid_arg_name`, `422 duplicate_arg_name`, `422 unknown_placeholder`, `409 script_runner_unavailable`
(`details: [{"state", "check"}]`), `409 feature_disabled`. `.ps1` files while `custom_scripts_windows_powershell` is
OFF are `not_runnable` (`unsupported_type`), so `script_not_approved` / `script_not_runnable` covers them.

### [infra-S8] Errors, audit, WebSocket, settings

Errors: the table above plus `422 custom_script_sensor_type` (shared sensor endpoints), `409 script_hash_mismatch`,
`409 script_not_runnable`, `409 second_admin_required`, `409 script_in_use`, `403 script_content_hidden`,
`422 settings_conflict` (`custom_scripts_timeout_s` > `custom_scripts_timeout_max_s`), `422 feature_dependency`
(`details: [{"feature": "custom_scripts", "requires": "audit"}]`). The dependency follows the `infra_mgmt_cmdlets`
pattern (architecture § IT.13, NL-11): `audit` OFF while `custom_scripts` stays ON → **inactive** (confirm on the
Features page; label "Inactive — requires the audit log"; sensors `unknown` "Custom scripts inactive: the audit log
is off (custom scripts require it)"); audit rows of the `audit` toggle carry `"inactive"` / `"reactivated"`:
`[null, ["custom_scripts"]]`; `GET /api/custom-scripts/runner` answers `state: "inactive"` then. Audit: architecture § IT.13.10 (`custom_scripts.*`); values hold paths, hashes, sizes, modes,
argument lists with `***` for secrets, profile names — never a secret, never script content. Events:
`custom_script_runner` (no device) on runner verdict changes; script sensors' status changes as any sensor (message
names the cause and the setting). WebSocket: `sensor.update` as any sensor; `config.changed` `{"entity":
"custom_script_file", "id", "action": "state" | "approve" | "confirm" | "revoke" | "delete"}` and `{"entity":
"custom_script_grant", "id": <profile_id>, "action"}`; `event.created` for `custom_script_runner`. Settings:
architecture § IT.13.11, top-level `Settings` keys; QA's OFF golden gains them.
## [next] Configurable ceilings

Owner rule: any size, no hard-coded ceilings. A limit that can cut user data is a setting whose default is the old
constant (behaviour unchanged), and reaching it is **visible**: a WARNING log line every time, and one `system` event
per server process for each (setting, value, device, table), e.g. *"SNMP table 1.3.6.1.2.1.2.2.1.2 on core-sw has
more than 1000 rows; only the first 1000 were read. Raise the setting snmp_template_table_max_rows to read all of
them."* (`device_id` / `device_name` set). The full inventory and the limits not yet converted:
[docs/dev/ceilings-inventory.md](dev/ceilings-inventory.md).

### Settings keys (`GET/PUT /api/settings`, admin)

All of them: int 1–10 000 000 (`422` outside; the upper bound only stops a typo from asking a device for an unbounded
walk inside one run's time budget). Read at the start of each run: a change applies to the next apply / refresh /
inventory run, no restart.

| Key | Default | Meaning and why it exists |
|---|---|---|
| `snmp_template_table_max_rows` | 1000 | Rows read per SNMP table column when a device template is applied (`snmp_table` entries with their label / scale columns, ENTITY-MIB stack units). Bounds the walk within the apply time budget. A column with more rows is listed in `ApplyTemplateResult.truncated_tables`; sensors for its rows past the limit are not considered. |
| `snmp_topology_max_rows` | 5000 | Rows read per table by a topology refresh (LLDP local ports / remote table / management addresses, CDP cache, ifName, ifDescr). Bounds one device's walks inside the per-device budget. Past the limit, links and port names of the remaining rows are missing for that refresh. |
| `snmp_port_table_max_rows` | 5000 | Rows read per interface / VLAN / PoE / LAG / ifStack column by the port inventory. Past the limit the remaining ports are missing from that run. (The FDB / ARP walks keep their 20 000 cap; reaching it already marks the source `error` and keeps the previous data.) |

**Configuration export (`GET /api/config-backups/export.zip`).** Its device cap is the [ops] setting
`config_export_direct_max_devices` (int 1–10 000, default 2000, § [ops] settings: the ZIP is built in memory; the max is
the measured safe size, above it the background `export.config_zip` streams to disk). It is reported the same way as
the ceilings above: past the limit the remaining devices are not in the archive, and the export says so:
`X-Netmon-Truncated: true`, a `NETMON-EXPORT-INCOMPLETE.txt` file in the archive ("contains N of M devices", and the
setting to raise), `devices_total` in the `config.export` audit entry and a `system` event *"Configuration export
(all groups) has more than 2000 devices; only the first 2000 were included. Raise the setting
config_export_direct_max_devices to include all of them."* (`group <id>` for a group export). The `export.config_zip`
estimate (`direct_max`) and `GET /api/operations/limits` (`exports.direct_max_devices`) report the same value.
**[1.9.0]** The network line's own key for this cap, `config_export_max_devices`, was folded into
`config_export_direct_max_devices` (owner decision) and is no longer a setting: `GET /api/settings` does not return
it, a `PUT` of it is ignored like any unknown key, and a row of it stored by an earlier build is ignored.

### Apply template — **changed** (additive)

`ApplyTemplateResult` gains `truncated_tables: {oid: string; max_rows: number}[]` — always present, `[]` unless a
table column had more rows than `snmp_template_table_max_rows`. Clients should show a warning when it is non-empty.

## [1.10.0] Phase 4, part 1: shared AWS connections

> [1.11 stage I] Moved: `/api/aws/connections*` and `/api/aws/external-id` are `/api/cloud/connections*` and `/api/cloud/external-id`; the test and the policies are `POST /api/cloud/test` / `POST /api/cloud/policy` (§ "[1.11 stage I] Shared cloud layer"). Bodies and answers below are unchanged.
<a id="aws-connections-1-10"></a>

Ported from the phase-4 contract of branch `phase4-0a` (PR #37, api.md "[4] Phase 4 contract"), trimmed to the
connections and the assistant's AWS access; the flow-log sections come with part 2. Everything below is the
phase4-0a text except where marked **[1.10.0]**; the full list of changes is architecture § 15.1.20. Connections are
configuration, not a feature: no toggle, always available, admin and session only (`/api/aws/*` is barred for API
tokens).

### [4] Errors (connections part)
| HTTP | code | When / `message` |
|---|---|---|
| 422 | `test_required` | `PATCH` of a credential field (anything but `name`) of a connection an ON configure-first consumer uses, or `POST …/default` while the assistant (ON) uses the default implicitly, without a valid `aws_connection` `test_id` (`details: [{"connection_id", "used_by": ["assistant"]}]`, **[1.10.0]** + `"reason": "implicit_default"` on the default switch). The 3b code `assistant_test_required` stays for the assistant. |
| 422 | `credentials_required_for_endpoint_change` | **[1.10.0]** 1.9's rule on the connections and the assistant's endpoints (below, *Endpoint change re-entry*); `details: [{"loc": ["body", "<input>"], "msg"}]` with `<input>` ∈ `secret_access_key`, `session_token`, `certificate`, `csr` (`from_connection_id` on a certificate copy); field names only, never values; `certificate` is satisfied by `certificate_private_key` (the stored uploaded certificate's key, compared, never stored) |
| 502 | `aws_assume_role_denied` | STS refused a hop; `details: [{"hop": 1, "from_arn": "…", "role_arn": "…", "action": "sts:SetSourceIdentity" \| "sts:TagSession" \| "sts:AssumeRole" \| null}]`; in a Test the step carries the `hints` |
| 502 | `aws_assume_role_invalid` | STS rejected the request (role ARN, region disabled, duration) |
| 422 | `key_mismatch` | (3b code) certificate upload in CSR mode that does not match the pending CSR's key; `details: [{"csr_subject", "csr_created_at", "cert_subject"}]` |
| 409 | `aws_connection_unconfigured` | A consumer's connection is missing or incomplete |
| 500 | `aws_write_refused` | **[1.10.0]** the transport's read-only allowlist refused a request (architecture § 15.1.18); nothing was sent |
| 502 | `aws_throttled`, `aws_network`, `aws_auth_failed`, `aws_token_expired`, `aws_clock_skew` | as 3b, for any AWS service |

```ts
type TestResult = { ok: boolean; test_id: string | null; expires_at: string | null; steps: TestStep[];
  warnings: string[]; error: { code: string; message: string } | null };
```

### [4] Shared AWS connections (admin, session only; always available — it is configuration)
Implementation spec: [architecture § 15.1](architecture.md#spec-4-0a) (1.10.0: [§ 19](architecture.md#aws-1-10)). API tokens get `403` on `/api/aws/*` (as on
`/api/assistant*`).
```ts
type AwsAccess = { mode: "direct" | "assume_role" | "ra_role"; role_arn: string | null; external_id: string | null };
type AwsEndpointOverride = { service: "sts" | "rolesanywhere" /* later PRs add services */; region: string; url: string };
type AwsCertInfo = /* 3b CertInfo */ { subject: string; issuer: string; serial_hex: string; not_before: string;
  not_after: string; sha256: string; key_type: string; key_bits: number; chain: object[]; source: "uploaded" | "files";
  uploaded_at: string | null; key_unreadable: boolean;
  /* [4] */ subject_cn: string | null; issuer_cn: string | null; source_identity: string; warnings: string[] };
type AwsCsrInfo = { subject: string; created_at: string; pem: string; key_unreadable: boolean };
type AwsChainHop = { hop: 0 | 1; kind: "roles_anywhere" | "access_key" | "default_chain" | "assume_role" | "ra_role";
  arn: string | null; account: string | null; expires_at: string | null; last_refresh: string | null };
type AwsConnection = { id: number; name: string; is_default: boolean;
  auth_mode: "roles_anywhere" | "access_key" | "default_chain"; region: string;
  proxy_mode: "env" | "direct" | "custom"; proxy_url: string | null; endpoint_overrides: AwsEndpointOverride[];
  /* mode fields, 3b secret rules */ access_key_id: string | null; secret_access_key: null; secret_access_key_set: boolean;
  secret_access_key_unreadable: boolean; session_token: null; session_token_set: boolean;
  session_token_unreadable: boolean; access_key_created_at: string | null;
  ra_region: string | null; ra_trust_anchor_arn: string | null; ra_profile_arn: string | null;
  ra_role_arn: string | null; ra_session_seconds: number;
  certificate: AwsCertInfo | null; certificate_host_files: boolean; csr: AwsCsrInfo | null;
  /* [1.10.0] read-only: where the stored certificate's key came from ("upload": uploaded with the certificate or copied
     from such a connection; "csr": created on the server for a Generate CSR, never left it); null = no stored
     certificate or an older row (unknown) */
  certificate_key_source: "upload" | "csr" | null;
  used_by: { kind: "assistant" /* later: "aws_account" | "flowlog_source" | "s3_backup" | "ha_dns" */;
             id: number | null; name: string; access_mode: AwsAccess["mode"] }[];
  chains: { consumer: string; hops: AwsChainHop[]; state: "ok" | "error" | "idle"; error_code: string | null }[];
  last_test: { ok: boolean; at: string; by: string; error_code: string | null; account: string | null; arn: string | null } | null;
  warnings: string[]; /* 4-0a: + "endpoint_unresolved" */ unresolved_hosts: string[];
  created_at: string; updated_at: string };
type AwsConnectionIn = Partial<Pick<AwsConnection, "name" | "auth_mode" | "region" | "proxy_mode" | "proxy_url"
  | "endpoint_overrides" | "access_key_id" | "access_key_created_at" | "ra_region" | "ra_trust_anchor_arn"
  | "ra_profile_arn" | "ra_role_arn" | "ra_session_seconds">> & {
  secret_access_key?: string | null;   // null keep, "" clear, string replace (3b rule)
  session_token?: string | null };
type Hint = { code: string; text: string; values: Record<string, string> };
type TestStep = { step: string; hop: 0 | 1 | null; ok: boolean; detail: string; ms: number; error_code: string | null;
  hints: Hint[];
  detail_l10n?: { en: string; he: string } };  // [1.11 cloud fixes] E: additive, successful steps the server words
```
Hint codes: `ra_trust_policy`, `ra_subject_cn`, `ra_issuer_cn`, `ra_profile_role`, `ra_untrusted_cert`,
`ra_disabled`, `ra_revoked`, `set_source_identity`, `tag_session`, `caller_policy`, `trust_policy`, `external_id`,
`scp`, `sts_region`, `role_arn_invalid`, `max_session`, `vpc_endpoint_or_proxy`, `cn_not_source_identity_safe`,
[1.10.0, additive] the network-cause hints `tls_corporate_ca`, `dns_resolve`, `network_timeout` (before
`vpc_endpoint_or_proxy` on an `aws_network` step of STS / Roles Anywhere / S3 / EC2 / CloudWatch Logs; the cause is
also in the step's `detail`; architecture § 15.1.7 "Network causes"),
and (4-0a implementation, additive) `model_access` on the assistant's `converse` step (texts and values:
architecture § 15.1.7; implementation notes § 15.1.16). `TestResult` of these endpoints also carries
`identity` / `hop_identity` (`{account, arn, user_id}` or null).

| Method & path | Request | Response / errors |
|---|---|---|
| `GET /api/aws/connections` | — | `AwsConnection[]` (default first, then by name) |
| `POST /api/aws/connections` | `AwsConnectionIn` with `name`, `auth_mode`, `region` required | `201 AwsConnection` (the first connection gets `is_default: true`); `422 validation_error` with `loc` per field (netguard message for URLs — a host resolving to a blocked address; a host that does not resolve now is accepted with the warning `endpoint_unresolved`; "the ARN appears twice — paste it once"); `409 conflict` duplicate name; audited `aws_connection.create` |
| `GET /api/aws/connections/{id}` | — | `AwsConnection`; `404` |
| `PATCH /api/aws/connections/{id}` | `AwsConnectionIn` + optional `test_id` | `AwsConnection`; `422 test_required` (`details: [{"connection_id", "used_by": ["assistant"]}]`) when a credential field (anything but `name`) changes while an ON configure-first consumer uses the connection and `test_id` is not a valid `aws_connection` test of the new values; audited `aws_connection.update` (changed field names; secrets as `*_set`) |
| `DELETE /api/aws/connections/{id}` | — | `204`; `409 conflict` with `details: [{"used_by": [...]}]` while used, or `[{"reason": "default"}]` while it is the default and another connection exists; audited |
| `POST /api/aws/connections/{id}/default` | optional `{"test_id", "secret_access_key", "session_token", "certificate_private_key"}` (the last three: confirmation only, § re-entry) | `AwsConnection[]`; `422 test_required` ("The assistant uses the default AWS connection: run a successful Test of this connection first", `details: [{"connection_id", "used_by": ["assistant"], "reason": "implicit_default"}]`) while an ON consumer uses the default implicitly (`connection_id: null`) and `test_id` is not a valid `aws_connection` test of this connection's values; audited `aws_connection.set_default` |
| `POST /api/aws/connections/test` | `{"connection_id": 3 \| null, "connection": AwsConnectionIn \| null, "access": AwsAccess \| null}` — `connection_id: null` + `connection` = an unsaved form; both = a saved connection with unsaved edits; `access` adds the hop | `200 TestResult` (also when `ok` is false): steps `config`, `credentials`, `identity`, [`hop`, `hop_identity`]; without `access`, one hop per distinct access of the connection's current consumers. `test_id` (kind `aws_connection`) on success; `429 rate_limited` (10 per admin per 10 min, shared with the 3b tests); audited `aws_connection.test` |
| `POST /api/aws/connections/{id}/policies` [1.10.0: was `GET` with a query] | `{"role_arn": str \| null, "external_id": str \| null}` (optional body: the hop to render; the ExternalId never travels in a URL; `GET` → `405`) | `{"base_trust_policy": object \| null, "hop_caller_policy": object \| null, "hop_trust_policy": object \| null, "notes": string[]}` — JSON rendered from the stored values: `aws:SourceArn` = the trust anchor ARN (once), `aws:PrincipalTag/x509Subject/CN` = the certificate's CN, `aws:PrincipalTag/x509Issuer/CN` = its issuer CN, hop trust policy with principal = `ra_role_arn` (or the key's user ARN from the last test), `sts:ExternalId`, `aws:SourceIdentity` = the certificate's source identity; null parts when values are missing (`notes` says which) |
| `POST /api/aws/connections/{id}/cert` | `multipart`: `file` (PEM, DER, PKCS#12, PKCS#7 `.p7b`; ≤ 64 KiB), optional `key`, `password` | `AwsCertInfo`; while a CSR is pending and no key is uploaded, the CSR's key is used; `422 invalid_certificate`, `invalid_private_key`, `key_mismatch` (`details: [{"csr_subject", "csr_created_at", "cert_subject"}]` in CSR mode); `409 conflict` with host files; audited `aws_connection.cert_upload` |
| `DELETE /api/aws/connections/{id}/cert` | — | `204`; `409 conflict` while an ON consumer uses this `roles_anywhere` connection; audited |
| `POST /api/aws/connections/{id}/cert/csr` | `{"common_name", "key_type": "rsa" \| "ec", "key_size": null, "organization": null, "organizational_unit": null}` | `AwsCsrInfo` + `warnings` (`cn_not_source_identity_safe`); audited `aws_connection.csr_create` |
| `GET /api/aws/connections/{id}/cert/csr` | — | `application/pkcs10` download (`netmonitor-<connection name slug>.csr`); `404` |
| `DELETE /api/aws/connections/{id}/cert/csr` | — | `204`; audited |
| `POST /api/aws/connections/{id}/cert/copy` | `{"from_connection_id": 1}` | `AwsConnection` (certificate, chain and key decrypted with the source AAD, encrypted with the target's); `422` when the source has no certificate or an unreadable key; audited `aws_connection.cert_copy` |
| `POST /api/aws/external-id` | — | `{"external_id": "<32 characters [A-Za-z0-9]>"}` (nothing stored) |

**Assistant endpoints (changed by 4-0a):**
- `GET /api/assistant/settings` — the authentication fields of 1.4.x are **removed** (`auth_mode`, `access_key_id`,
  `secret_access_key*`, `session_token*`, `access_key_created_at`, `ra_*`, `proxy_mode`, `proxy_url`,
  `certificate`, `certificate_host_files`, `csr`); added `connection_id: number | null`, `access: AwsAccess`,
  `connection: {id, name, auth_mode, is_default, account, arn, state} | null` (read-only). `warnings` keeps the
  Bedrock warnings; certificate / key warnings move to the connection.
- `PUT /api/assistant/settings` — accepts `connection_id` and `access` (validated as "Consumer access"); changing
  either while the assistant is ON needs a `test_id` (`422 assistant_test_required`, unchanged code). A removed field
  in the body → `422 validation_error`, `loc: ["body", "<field>"]`, message "moved to Settings → AWS".
- `POST /api/assistant/test` — body `{"settings": partial}` may carry `connection_id` / `access`; the result's steps
  are `config`, `credentials`, `identity`, [`hop`, `hop_identity`], `endpoint`, `converse` (each with `hop` and
  `hints`); `via`, `endpoint_host`, `address_class` as 3b.
- `/api/assistant/cert*` — **removed** (use `/api/aws/connections/{id}/cert*`).
- `GET /api/assistant/status` gains `aws: {"connection_id", "connection_name", "access_mode", "hops": AwsChainHop[],
  "last_error": {"code", "message", "at"} | null}`.
- `POST /api/assistant/models`, `/api/assistant/knowledge*` use the assistant's chain; shapes unchanged.
- **[1.10.0]** `PUT /api/assistant/settings`, `POST /api/assistant/test`, `POST /api/assistant/models` also accept
  `secret_access_key` / `session_token` as **confirmation inputs** (never stored, never echoed; no longer "moved to
  Settings → AWS"); the moved fields are `auth_mode`, `access_key_id`, `access_key_created_at`, `ra_region`,
  `ra_endpoint_url`, `ra_trust_anchor_arn`, `ra_profile_arn`, `ra_role_arn`, `ra_session_seconds`, `proxy_mode`,
  `proxy_url`.

**Assistant settings shape after 1.10.0** (`GET`/`PUT /api/assistant/settings`; the frontend's *AWS access* block):
`connection_id: number | null` (null = the default connection), `access: {mode: "direct" | "assume_role" |
"ra_role", role_arn: string | null, external_id: string | null}`, `connection: {id, name, auth_mode, is_default,
account, arn, state} | null` (read-only), plus the unchanged Bedrock fields `region`, `model_id`, `model_id_light`,
`endpoint_url`, `control_endpoint_url`, `prompt_caching`, the data-sharing options, `prices`, `chat_models`,
`last_test`, `warnings`, `enabled`, `state`.

### [1.10.0] Endpoint change re-entry
1.9's rule (`422 credentials_required_for_endpoint_change`) on the shared connections (architecture § 15.1.17):

| Request | When | What to enter in the same request |
|---|---|---|
| `PATCH /api/aws/connections/{id}`; `POST /api/aws/connections/test` with `connection_id` + `connection` | an endpoint override or the custom proxy URL is added or changed (case and trailing slash ignored; removal free), or the auth mode switches back onto stored material while an endpoint (the connection's or its consumer's) is configured | `secret_access_key` (and `session_token` when stored: the value, or `""` to clear); `certificate`: `certificate_private_key` (in the PATCH body / in the draft `connection` of the test), or delete, save, upload again; `csr`: delete, save, generate again |
| `PUT /api/assistant/settings`, `POST /api/assistant/test`, `POST /api/assistant/models` | `endpoint_url` / `control_endpoint_url` added or changed, or `connection_id` moves the assistant onto other material (another secret / key) while it has endpoints | the connection's `secret_access_key` (and `session_token`) — **must equal** the stored value; `certificate`: `certificate_private_key` — **must be** the stored key (or delete it on *Settings → AWS*, save, upload again); `csr`: delete it, save, generate again |
| `PUT /api/assistant/knowledge`, `POST /api/assistant/knowledge/test` | the KB `endpoint_url` added or changed | as the row above (1.9 behaviour) |
| `POST /api/aws/connections/{id}/default` | the assistant uses the default implicitly, has endpoints, and this connection's material differs | as the row above, in the body |
| `POST /api/aws/connections/{id}/cert/copy` | the target or its consumer uses an endpoint / proxy the source was not saved with | refused (`from_connection_id`): upload the certificate instead |

**Proof of possession of an uploaded certificate (owner decision, 1.10.0).** Wherever `certificate` is listed, the
request may carry `certificate_private_key`: the private key of the stored uploaded certificate (`ra_key_enc`) as PEM
(PKCS#8, or PKCS#1 / SEC1; whitespace and line endings ignored; at most 16384 characters). The server parses it and
compares the key material (canonical PKCS#8 DER, constant time) with the stored key; an encrypted, unreadable or
other key is no match (`422 credentials_required_for_endpoint_change`, `certificate`, same message). The key is a
confirmation input only: never stored (the connection row and its ciphertext are unchanged), logged, returned,
audited or put in events or error details (field names only). It replaces delete-and-upload-again, so e.g. an ON
assistant with its own Bedrock endpoint moves onto a Roles Anywhere connection in one step (Test and Save each carry
the key). A pending CSR (`ra_csr_key_enc`) and a certificate issued for one keep the old rule: their key was created
on the server and never left it, so nobody can prove possession — delete, save, generate a new CSR (or upload a
certificate with its key). The connection records the key's origin (`settings.ra_key_source`, shown read-only as
`certificate_key_source`): for `"csr"` the `certificate` detail `msg` says the key never left the server and asks
for delete, save, a new CSR (no key offer; a key sent anyway never matches); for `"upload"` and for `null` (older
rows, unknown) it offers the private key as above. Host certificate files (`NETMON_AWS_RA_*_FILE`) are not stored
material.

`default_chain` is never blocked; audited with hosts only: `aws_connection.endpoint_override_change` (override / proxy
change, switch into `default_chain` with endpoints), `aws_connection.endpoint_probe` (a Test with overrides), and
1.9's `assistant.endpoint_override_change` / `assistant.endpoint_probe` for the assistant's own endpoints.

### [4] Audit actions (connections part)
`aws_connection.create|update|delete|set_default|test|cert_upload|cert_delete|cert_copy|csr_create|csr_delete`
(details: name, mode, role ARNs, changed field names — never ExternalId values or secrets; secrets as `*_set`),
**[1.10.0]** `aws_connection.endpoint_override_change`, `aws_connection.endpoint_probe` (hosts only, reason
`default_chain_endpoint_override`). The assistant's settings rows show `access.external_id_set`, never the value.

### [4] Assistant AWS tool
`list_aws_connections` **[1.10.0]** (row in the [3b] tools table): read-only, admins only.

## [1.10.0] Phase 4, part 2: VPC Flow Logs (feature `aws_flow_logs`)

> [1.11 stage I] The feature is `cloud_traffic`; `/api/aws/flowlogs/*` is `/api/cloud/traffic/*`, the test and the policies are `POST /api/cloud/test` / `POST /api/cloud/policy` (§ "[1.11 stage I] Shared cloud layer"). Bodies and answers below are unchanged.
<a id="aws-flowlogs-1-10"></a>

Design: [architecture § 15.2](architecture.md#aws-flowlogs-1-10). Data model:
[data-model.md § 1.10.0 part 2](data-model.md#aws-flowlogs-1-10). Ported from the phase-4 contract ("[4] VPC Flow
Logs"), trimmed and changed as architecture § 15.2.17 lists (paths: `/api/aws/flowlogs/*` for configuration, the
existing `/api/flows/*` with `scope=cloud` for data, instead of `/api/cloud/flowlogs/*` and `/api/cloud/traffic/*`).

**Feature gate.** `feature_aws_flow_logs_enabled` (default **false**, `PUT /api/settings`, broadcast
`features.changed`, readable in `GET /api/settings/public` `features`). While OFF every endpoint of this section and
every `scope=cloud` request answers `409 feature_disabled` (`details: [{"feature": "aws_flow_logs"}]`), and nothing
calls AWS. The `/api/flows/*` read endpoints are served when `flows` **or** `aws_flow_logs` is ON; `scope=device`
needs `flows`, `scope=cloud` needs `aws_flow_logs`.

**Permissions.** Configuration (`/api/aws/flowlogs/*`): **admin, session only** (API tokens get `403`, as all of
`/api/aws/*`). Reads (`/api/flows/*`, `/api/flows/cloud/*`): **viewer** (tokens allowed, as phase 3); viewers never
see bucket, prefix, log group, connection or access fields (only source id, name, destination, health).

### [4] Errors (flow-log part)
| HTTP | code | When |
|---|---|---|
| 409 | `feature_disabled` | `aws_flow_logs` OFF (or `flows` OFF for `scope=device`) |
| 422 | `validation_error` | field rules of data-model `aws_flowlog_sources` (`loc` per field); cloud filters with `scope=device`; `lookback_h` > `flow_minute_retention_hours − 2` (message names both values) |
| 422 | `test_required` | create / PATCH that leaves the source `enabled` with a new `source_hash` (or enables it) without a valid `aws_flowlog_source` `test_id` of those values, while `aws_flowlogs_require_test` is true; `details: [{"source_id": 3 \| null, "reason": "enable" \| "changed"}]` |
| 409 | `conflict` | duplicate name; more than `aws_flowlogs_max_sources`; `PATCH` / `DELETE` of a cloud exporter on `/api/flows/exporters/{id}` ("managed by VPC flow-log sources") |
| 409 | `aws_connection_unconfigured` | the source's connection is missing or incomplete (Test step `config`, Discover) |
| 429 | `rate_limited` | Test, Discover, Policies: 10 per admin per 10 min, shared with the AWS connection tests |
| 500 | `aws_write_refused` | the flow-log client's operation allowlist refused a request (never sent) |
| 502 | `aws_s3_access_denied` | S3 `AccessDenied` on ListObjectsV2 / GetObject (hints `s3_list_permission` / `s3_get_permission` / `s3_bucket_policy`) |
| 502 | `aws_s3_owner_mismatch` | 403 caused by `x-amz-expected-bucket-owner` (hint `s3_expected_owner`) |
| 502 | `aws_s3_no_such_bucket` | `NoSuchBucket` |
| 502 | `aws_s3_wrong_region` | 301 `PermanentRedirect` / `AuthorizationHeaderMalformed` (`details: [{"bucket_region": "eu-central-1"}]` from `x-amz-bucket-region`) |
| 502 | `aws_kms_denied` | GetObject refused for the bucket's KMS key (hint `s3_kms_decrypt`) |
| 502 | `aws_logs_access_denied` | `AccessDeniedException` on FilterLogEvents |
| 502 | `aws_logs_not_found` | `ResourceNotFoundException` (log group) |
| 502 | `aws_ec2_access_denied` | DescribeFlowLogs denied — in a Test a **warning**, in Discover the answer's `error` |
| 502 | `aws_response_too_large` | an AWS page over `aws_flowlogs_max_page_mb` |
| 502 | `flowlog_format_unusable` | the field list lacks `srcaddr`, `dstaddr`, `bytes`, `packets` or both of `start` / `end` |
| 502 | `flowlog_no_data` | Test: nothing under `<prefix>AWSLogs/` / no event in the last hour |
| 502 | `cwl_slice_too_large` | a 10-second slice still needs more than `aws_flowlogs_cwl_max_pages` pages |
| 502 | `aws_throttled`, `aws_network`, `aws_auth_failed`, `aws_token_expired`, `aws_clock_skew`, `aws_assume_role_denied`, `aws_assume_role_invalid` | as § [4] connections |

AWS error **messages** are never returned, stored or logged (codes only; Test hints carry our own text with values).

**[backend 1.10.0] implementation notes (additive to the shapes below):** `FlowLogStats.counters` also carries
`invalid_id` (ids in records that do not match their pattern, architecture § 15.2.14); `FlowLogSource.last_test`
also carries `account` and `arn` (the reading identity of that Test, used to render the bucket policy); a Test's
`error.message` is our own step detail, never AWS's text; `POST /api/aws/flowlogs/discover` answers `409
aws_connection_unconfigured` for a missing / incomplete connection and `422 validation_error` for an invalid region
or access; the `/api/flows/*` gate: `scope=device` (default) needs `flows` (the 409 body is unchanged:
`details: [{"feature": "flows"}]`), `scope=cloud`, `kind=aws_*` and `/api/flows/cloud/*` need `aws_flow_logs`.
In a Test these codes appear as `steps[].error_code` of a `200` answer.

### [4] Shapes
```ts
type FlowLogDestination = "s3" | "cwl";
type FlowLogHealth = "ok" | "warning" | "error" | "disabled";
type FlowLogDetected = {
  layout?: "plain" | "hive"; hourly?: boolean; accounts?: string[]; regions?: string[];
  flow_logs?: { id: string; resource_id: string; level: "vpc" | "subnet" | "eni"; log_format: string;
                destination: string }[];
  fields?: string[]; field_source?: "header" | "describe" | "admin" | "default";
  describe?: "ok" | "denied" | "error"; at?: string };
type FlowLogStats = {
  since: string | null;
  counters: { objects: number; events: number; records: number; bytes: number; skipped_old: number;
    unsupported_format: number; foreign_keys: number; failed_objects: number; too_large: number;
    changed_after_read: number; parse_errors: number; nodata: number; skipdata: number; action_unknown: number;
    direction_unknown: number; twin_skipped: number; too_old: number; conv_too_old: number; deferred_pages: number;
    deferred_partitions: number; deferred_polls: number; late_recovered: number; throttled: number;
    tail_overflow: number; eni_limit: number; vpc_limit: number; aggregation_overflow: number; db_error: number };
  last_poll: { at: string; ms: number; objects: number; events: number; records: number; ok: boolean } | null;
  lag_s: number | null; newest_object_at: string | null; delay_p99_s: number | null; delay_max_s: number | null;
  last_ok: string | null; last_error: { code: string; at: string } | null };
type FlowLogSource = {
  id: number; name: string; enabled: boolean; destination: FlowLogDestination;
  connection_id: number | null;                       // null = the default connection
  connection: { id: number; name: string; is_default: boolean } | null;   // read-only, resolved
  access: AwsAccess;                                  // § [4] connections
  region: string;
  bucket: string | null; bucket_owner: string | null; prefix: string;     // s3
  layout: "auto" | "plain" | "hive"; hourly: boolean | null;
  log_accounts: string[]; log_regions: string[]; flow_log_ids: string[];
  log_group: string | null; stream_prefix: string | null;                // cwl
  fields: string[] | null; kms_key_arn: string | null;
  lookback_h: number; max_records_per_poll: number;
  cwl_overlap_s: number; cwl_safety_s: number; cwl_tail_s: number; cwl_slice_s: number;
  detected: FlowLogDetected; health: FlowLogHealth; health_reasons: string[]; stats: FlowLogStats;
  // health_reasons: data-model `aws_flowlog_sources.health_reasons` (e.g. "late_risk", "limit:<setting>",
  // "failed_objects:aws_kms_denied" — objects not read and why; cleared once a retry reads them)
  last_test: { ok: boolean; at: string; by: string; error_code: string | null } | null;
  created_at: string; updated_at: string };
type FlowLogSourceIn = Partial<Omit<FlowLogSource, "id" | "connection" | "detected" | "health" | "health_reasons"
  | "stats" | "last_test" | "created_at" | "updated_at">> & { test_id?: string | null };
  // `fields` also accepts one string: "${version} ${account-id} …" or "version account-id …" (split server-side)
type FlowLogTestResult = TestResult & {         // § [4] connections TestResult; steps: architecture § 15.2.12
  identity: { account: string; arn: string } | null; hop_identity: { account: string; arn: string } | null;
  detected: FlowLogDetected & {
    newest_object_key_time: string | null; newest_record_end: string | null;
    sample: { lines: number; records: number; parse_errors: number; nodata: number; skipdata: number;
              accept: number; reject: number; enis: string[]; vpcs: string[]; subnets: string[] } | null } };
type FlowLogDiscovered = {
  flow_log_id: string; resource_id: string;
  level: "vpc" | "subnet" | "eni" | "tgw" | "tgw_attachment" | "other";
  destination_type: "s3" | "cwl" | "firehose"; destination: string;   // "bucket/prefix" or the log group name
  log_format: string; fields: string[]; max_aggregation_s: number | null;
  file_format: "plain-text" | "parquet" | null; hive: boolean | null; hourly: boolean | null;
  status: string; traffic_type: "ACCEPT" | "REJECT" | "ALL" | null;
  supported: boolean; reason: null | "transit_gateway" | "parquet" | "firehose";
  source_id: number | null;                     // an existing source already reads this destination
  prefill: FlowLogSourceIn | null };            // null when !supported
type CloudFlowScope = { scope: "cloud"; action?: "accept" | "reject" | "all"; account_id?: string; region?: string;
  vpc_id?: string; subnet_id?: string; eni_id?: string; source_id?: number };
type FlowNames = "inventory" | "ids" | "partial";
type FlowDegraded = { source_id: number; source_name: string; code: string;   // a counter name or a health reason
  count: number | null; since: string | null; setting: string | null };       // `setting`: the limit to raise
```

### [4] Sources (admin, session only)
| Method & path | Request | Response |
|---|---|---|
| `GET /api/aws/flowlogs/sources` | — | `{"items": FlowLogSource[]}` (by name) |
| `POST /api/aws/flowlogs/sources` | `FlowLogSourceIn` with `name`, `destination`, `region` and the destination's required fields | `201 FlowLogSource`; `422 validation_error`, `422 test_required`, `409 conflict`; audited `aws_flowlog_source.create` |
| `GET /api/aws/flowlogs/sources/{id}` | — | `FlowLogSource`; `404` |
| `PATCH /api/aws/flowlogs/sources/{id}` | `FlowLogSourceIn` | `FlowLogSource`; same errors; changing `log_group` / `stream_prefix` resets the CWL cursor (first poll from `now − lookback_h`); changing `bucket` / `prefix` / `bucket_owner` deletes the register rows (the new location is read from the lookback); audited `aws_flowlog_source.update` (changed field names; `access.external_id_set`) / `.enable` / `.disable` |
| `DELETE /api/aws/flowlogs/sources/{id}` | — | `204`; register, tail and cursor deleted; **stored flow data is kept** (it expires with the flow retention; unresolved exporters show "(deleted source)"); audited `aws_flowlog_source.delete` |
| `POST /api/aws/flowlogs/sources/{id}/poll` | — | `202 {"queued": true}` or `202 {"queued": false, "reason": "running" \| "disabled"}`; audited `aws_flowlog_source.poll_now` |
| `POST /api/aws/flowlogs/test` | `{"source_id": 3 \| null, "source": FlowLogSourceIn \| null}` — `source_id: null` + `source` = an unsaved form; both = a saved source with unsaved edits | `200 FlowLogTestResult` (also when `ok` is false); `test_id` (kind `aws_flowlog_source`, bound to the `source_hash`, valid 15 min) on success; `429`; audited `aws_flowlog_source.test` (id or name, ok, failing step, error code) |
| `POST /api/aws/flowlogs/discover` | `{"connection_id": 1 \| null, "access": AwsAccess \| null, "region": "eu-west-1", "destination": "s3" \| "cwl" \| null}` (POST: the ExternalId never travels in a URL) | `200 {"items": FlowLogDiscovered[], "truncated": false, "error": {"code": "aws_ec2_access_denied", "message": "…"} \| null}` — live `DescribeFlowLogs` (page cap `aws_flowlogs_max_list_pages`; `truncated` when reached); a credential failure → the code as in a Test (`502`); audited `aws_flowlog_source.discover` (connection id, region, count) |
| `POST /api/aws/flowlogs/policies` | `{"source_id": 3 \| null, "source": FlowLogSourceIn \| null}` | `{"reader_policy": object, "bucket_policy": object \| null, "hop_caller_policy": object \| null, "hop_trust_policy": object \| null, "notes": string[]}` (architecture § 15.2.13; `notes` say which parts are optional or missing, e.g. "bucket_policy: the bucket owner equals the reader's account" or "run the Test first to know the reader's role ARN") |

Example `POST /api/aws/flowlogs/sources` (S3):
```json
{"name": "central-logs", "enabled": true, "destination": "s3", "connection_id": null,
 "access": {"mode": "assume_role", "role_arn": "arn:aws:iam::123456789010:role/netmon-flowlogs-reader",
            "external_id": "Zq81kP0wNw2s7XbD4mVc9LrT6aYe3HfG"},
 "region": "eu-west-1", "bucket": "example-flow-logs", "bucket_owner": "123456789010", "prefix": "central/",
 "layout": "auto", "hourly": null, "log_accounts": [], "log_regions": ["eu-west-1"], "flow_log_ids": [],
 "lookback_h": 6, "test_id": "t_5f0c…"}
```
Example CloudWatch Logs `FlowLogSourceIn`: `{"name": "prod-cwl", "destination": "cwl", "region": "eu-west-1",
"log_group": "/aws/vpc/flowlogs", "stream_prefix": null, "fields": "${version} ${vpc-id} ${subnet-id} ${interface-id}
${account-id} ${srcaddr} ${dstaddr} ${srcport} ${dstport} ${protocol} ${packets} ${bytes} ${start} ${end} ${action}
${log-status} ${flow-direction}", "enabled": false}`.

Example Test step (failed list):
```json
{"step": "list", "hop": 1, "ok": false, "ms": 182, "error_code": "aws_s3_access_denied",
 "detail": "ListObjectsV2 example-flow-logs/central/AWSLogs/ was refused",
 "hints": [{"code": "s3_list_permission",
            "text": "Allow s3:ListBucket on arn:aws:s3:::example-flow-logs with the condition s3:prefix = central/AWSLogs/* for arn:aws:iam::123456789010:role/netmon-flowlogs-reader.",
            "values": {"bucket": "example-flow-logs", "prefix": "central/AWSLogs/*",
                       "role_arn": "arn:aws:iam::123456789010:role/netmon-flowlogs-reader"}}]}
```
Hint codes (texts: architecture § 15.2.12; values never secret): `describe_flow_logs_optional`, `s3_list_permission`,
`s3_bucket_policy`, `s3_expected_owner`, `s3_bucket_region`, `s3_bucket_name`, `s3_no_objects`,
`s3_prefix_has_awslogs`, `s3_get_permission`, `s3_kms_decrypt`, `s3_not_gzip`, `logs_permission`, `logs_group_name`,
`logs_cross_account`, `logs_empty_window`, `format_mismatch`, `format_unusable`, `format_fields`, `format_vpc_id`,
`parquet_unsupported`, `data_old`, `clock_skew` (**[backend 1.10.0]** CWL: the server clock differs from AWS's `Date` by more than `cwl_safety_s / 2`; step `filter` fails with `aws_clock_skew`, and a poll fails before reading with health `error` / reason `aws_clock_skew`, cursor unchanged), and the connection hints of § [4] connections for the chain steps.

**Connections (changed, additive):** `AwsConnection.used_by[].kind` gains `"flowlog_source"` (`id`, `name`,
`access_mode`); `DELETE /api/aws/connections/{id}` → `409 conflict` while a source uses it (explicitly or as the
default); an **enabled** source is an ON consumer for `PATCH …/{id}` / `POST …/default` `test_required`
(`details[0].used_by` lists `"flowlog_source"`, plus `"source_ids": [3]`); `POST /api/aws/connections/test` without
`access` also runs one hop per distinct access of the enabled sources. `AwsEndpointOverride.service` gains `"s3"`,
`"logs"`, `"ec2"`.

### [4] Flows API: cloud scope (viewer)
**Existing endpoints, additive parameters** (`GET /api/flows/top/talkers`, `/top/applications`,
`/top/conversations`, `/series`, `/interfaces`):

| Parameter | Values | Meaning |
|---|---|---|
| `scope` | `device` (default) \| `cloud` | `device` = phase 3, unchanged responses; `cloud` = VPC flow logs only (never mixed) |
| `action` | `accept` (default) \| `reject` \| `all` | cloud only |
| `account_id`, `region`, `vpc_id`, `subnet_id`, `eni_id`, `source_id` | ids | cloud only; combinable (AND). `subnet_id` / `eni_id` switch tops to the conversation table (range ≤ 24 h for conversations as phase 3) |
| `group` | `ip` (default) \| `cidr` \| `eni` \| `subnet` \| `vpc` | talkers, cloud only |
| `exporter_id`, `if_index` | | still accepted; a cloud exporter id is allowed with `scope=cloud` (its `action` wins) |

Cloud responses add, on `FlowTop` / `FlowSeries`: `scope: "cloud"`, `approximate: boolean`, `names: FlowNames`,
`degraded: FlowDegraded[]` (the counters of the sources in scope that touch the range); on `FlowTopItem`:
`eni_id`, `vpc_id`, `subnet_id`, `name` (lookup name or null), `group_kind` (`ip` | `cidr` | `named_cidr` | `eni` |
`subnet` | `vpc` | `internet` | `outside`), conversations `in_eni`, `out_eni` (null for if_index 0); on
`FlowSeries.interface` for an ENI: `{exporter_id, if_index, name, eni_id, speed_bps: null}` and series
`direction` `in` = "sent by the ENI", `out` = "received by the ENI".

`GET /api/flows/exporters` gains `?kind=device|aws_vpc|aws_unresolved` (default `device`). With `kind=aws_vpc` /
`aws_unresolved` (needs `aws_flow_logs`) each `FlowExporter` also carries `kind`, `ext_key`, `cloud_key`, `action`,
`account_id`, `region`, `vpc_id`, `source_id`, `name` (lookup name or null) and `address: null`. **[backend
1.10.0]** the default `kind=device` listing is byte-identical to 1.10.0 part 1 (no new keys: the binding rule
"device scope unchanged" wins over adding the fields there). `PATCH` / `DELETE` of a cloud exporter → `409
conflict`.

**New endpoints:**

| Method & path | Request | Response |
|---|---|---|
| `GET /api/flows/cloud/status` | Query `since`, `until` (optional; for `degraded`) | `{"names": FlowNames, "records_per_s": 1200.5, "budget_per_s": 20000, "sources": [{"id", "name", "destination", "enabled", "health", "health_reasons", "lag_s", "last_poll", "last_ok", "newest_object_at", "records_last_poll", "last_error": {"code", "at"} \| null}], "degraded": FlowDegraded[]}` |
| `GET /api/flows/cloud/entities` | `kind=account\|region\|vpc\|subnet\|eni\|source`, optional `account_id`, `region`, `vpc_id`, `subnet_id`, `q` (id / name substring), `limit` (1–500, default 100) | `{"items": [{"kind", "id", "name": string \| null, "account_id", "region", "vpc_id", "subnet_id", "last_seen", "deleted": boolean, "unresolved": boolean, "source_id": number \| null}], "names": FlowNames}` — entities that have flow data (from `flow_exporters` / `aws_flow_interfaces`). `kind=vpc` also lists each source's "VPC unknown" exporters: `id: "unresolved:<source id>"`, `unresolved: true`, `source_id`, `name: "VPC unknown (source <name>)"` (`deleted: true` when the source is gone); that id is accepted as the `vpc_id` filter everywhere |
| `GET /api/flows/cloud/breakdown` | `by=vpc\|subnet\|eni\|account\|region\|action\|source`, `since`, `until`, the cloud filters, `limit` (1–200, default 20) | `{"since", "until", "source": "minute" \| "hour", "by", "total_bytes", "items": [{"key", "label", "name", "accept_bytes", "reject_bytes", "sent_bytes": number \| null, "received_bytes": number \| null, "packets", "flows", "share", "unresolved": boolean, "source_id": number \| null}], "other": {"accept_bytes", "reject_bytes"}, "scope": "cloud", "approximate", "names", "degraded"}` (`sent` / `received` for `subnet` / `eni` only). Needs `aws_flow_logs` only; `scope` is not required; `action` defaults to `all` here (each row splits accepted / rejected bytes). With `by=vpc` a source's "VPC unknown" row has `key: "unresolved:<source id>"`, `unresolved: true`, `source_id`, `label` = `name` = "VPC unknown (source <name>)"; with `by=source`, `source_id` is the row's source, and only the **unresolved** ("VPC unknown") exporters are attributed per source: a VPC exporter is shared by every source whose records went to that VPC, so its bytes appear in `by=vpc` / `account` / `region` / `action` but in no `by=source` row (`total_bytes` of `by=source` is the unresolved traffic only; the `source_id` *filter* instead selects the source's unresolved exporters **and** the VPCs its records went to) |

Example `GET /api/flows/top/talkers?scope=cloud&vpc_id=vpc-0a1b2c3d4e5f67890&action=reject&group=ip&side=src&limit=2`:
```json
{"since": "2026-12-09T02:00:00Z", "until": "2026-12-09T03:00:00Z", "source": "minute", "scope": "cloud",
 "total_bytes": 180, "other_bytes": 0, "approximate": false, "names": "ids", "degraded": [],
 "items": [
  {"key": "10.0.1.10", "label": "10.0.1.10", "ip": "10.0.1.10", "hostname": null, "device_id": null,
   "eni_id": "eni-0aaaaaaaaaaaaaaaa", "vpc_id": "vpc-0a1b2c3d4e5f67890", "subnet_id": null, "name": null,
   "group_kind": "ip", "bytes": 120, "packets": 2, "flows": 1, "share": 0.667},
  {"key": "198.51.100.7", "label": "198.51.100.7", "ip": "198.51.100.7", "hostname": null, "device_id": null,
   "eni_id": null, "vpc_id": null, "subnet_id": null, "name": null, "group_kind": "ip",
   "bytes": 60, "packets": 1, "flows": 1, "share": 0.333}]}
```

### [4] Settings and preferences
`GET/PUT /api/settings` gain the `aws_flowlogs_*` keys of data-model § "Flow-log settings keys" (admin; `422` outside
the range; `aws_flowlogs_cidr_blocks` validated as CIDRs, names 1–64 characters, no duplicate CIDR).
[prefs] `preferences.flows_cloud = {"scope": "device" | "cloud", "action": "accept" | "reject" | "all", "group":
"ip" | "cidr" | "eni" | "subnet" | "vpc", "breakdown_by": "vpc" | "subnet" | "eni" | "account" | "action"}` (merge
patch through `PATCH /api/auth/me/preferences`).

### [4] Audit actions (flow-log part)
`aws_flowlog_source.create|update|enable|disable|delete|test|discover|poll_now` — details: source id and name,
destination, region, bucket, prefix, log group, connection id, `access.mode`, `access.role_arn`,
`access.external_id_set`, changed field names, Test result (ok, failing step, error code). Never an ExternalId
value, a credential, an AWS error message or record content. Settings changes are audited by the existing
`settings.update` action (key names).

## [update-check] New-version check (1.10.0, owner item 8)
<a id="update-check"></a>

Architecture: [§ 20](architecture.md#update-check); keys and stored state:
[data-model § [update-check]](data-model.md#update-check). OFF by default: while OFF the server makes **no outbound
request of any kind** for it (no name lookup, nothing scheduled), and every existing response is unchanged except the
three additive settings keys below.

### Settings (`GET/PUT /api/settings`, admin)
Additive keys: `update_check_enabled` (boolean, default `false`), `update_check_interval_h` (integer 24–720, default
24), `update_check_url` (string ≤ 512, default
`https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest`); **[1.10.0]** former constants:
`update_check_notes_max_chars` (500–100 000, default 4000: release-notes characters kept for the banner, cut notes
are marked `notes_truncated`), `update_check_timeout_s` (5–300, default 20) and `update_check_connect_timeout_s`
(1–120, default 10) (a server behind a slow proxy needs longer). `422` for a number or an interval outside the
range, or a URL that is not `https://`, has no host, carries a user name / password or a `#fragment`, or holds spaces /
control characters. Saving starts (ON) or cancels (OFF) the check at once; no restart. Audited by the existing
`settings.update` action (key names). `GET /api/settings/public` is unchanged.

### `GET /api/update-check` (admin; `403` for viewers)
Reads only what is stored; it never makes the server reach out.

```json
{"enabled": true, "interval_h": 24, "url": "https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest",
 "current_version": "1.10.0", "status": "ok",
 "last_check_at": "2026-12-10T10:00:00+00:00", "last_success_at": "2026-12-10T10:00:01+00:00",
 "next_check_at": "2026-12-11T10:00:00+00:00",
 "cause": null, "http_status": null, "detail": null,
 "latest": {"version": "1.11.0", "tag": "v1.11.0", "name": "NetworkMonitor 1.11.0",
            "url": "https://github.com/shacharyekutiel/networkmonitor/releases/tag/v1.11.0",
            "published_at": "2026-12-01T10:00:00Z", "notes": "## Changes\n- ...", "notes_truncated": false,
            "security": false, "prerelease": false},
 "update_available": true, "dismissed_version": null, "show_banner": true}
```

- `status`: `off` (the toggle is OFF; `latest`, `cause`, `next_check_at` are null and `show_banner` is false),
  `never` (ON, no attempt yet: due now), `checking` (an attempt started less than 2 minutes ago), `ok`, `failed`.
- `cause` (when `failed`): `blocked` (egress filter), `dns`, `tls_untrusted`, `tls`, `proxy`, `refused`, `timeout`,
  `connect`, `http` (`http_status` holds the status; redirects are not followed, so a 3xx is `http` too),
  `invalid_response` (not JSON, not an object, no version `tag_name`, larger than 1 MiB), `interrupted` (the server
  stopped during an attempt). `detail`: the technical text (host names only, never a full URL), ≤ 300 characters.
- `latest`: the last successful answer. `notes` is plain text (≤ 4000 characters, `notes_truncated`); the UI shows it
  as text, never as HTML. `url` is the release-notes page when the answer names an `https://` one, else null.
  `security`: the release metadata says it includes a security fix (the title names "security", a heading of the notes
  does — "Security" / "אבטחה" — or the notes name a CVE id).
- `update_available`: ON, and `latest.version` is newer than `current_version` (compared on the server; a pre-release
  or draft never counts). `dismissed_version`: the caller's account preference `update.dismissed`.
  `show_banner` = `update_available` and `latest.version` ≠ `dismissed_version`.

### Hint on the caller's own user: `user.update_check`
The caller's own `User` (`me_out`: login, setup, SSO, `GET` / `PATCH /api/auth/me`, the WebSocket `hello`) carries
`"update_check": true` **only** when the caller is an admin and the check is ON in the server. While OFF the key is
absent, so every response is exactly as before. The shell requests `GET /api/update-check` only when it is true; with
the check OFF the browser makes no request for it at all. The users API (`user_out`) never carries it.

### Account preference `update.dismissed`
A release version (`^\d{1,6}\.\d{1,6}\.\d{1,6}$`), set through `PATCH /api/auth/me/preferences` when an admin
dismisses the banner; the banner shows again for any other (later) version. Other values: `422`.

### What a check sends
Exactly one `GET <update_check_url>` with the headers `Accept: application/json`, `Accept-Encoding: gzip, deflate`,
`User-Agent: netmon-update-check` (plus the transport's `Host` and `Connection`). No query string is added, no body, no
cookie, no `Authorization`, no instance id, installed version or host name. Redirects are not followed. No event,
alert, notification or audit row is written for a check or its failure.

## [1.10.0] Connection-failure causes (owner item 3)

Every connection failure the API shows a user carries its **plain cause** and the matching **"What to
check" hints**, additively (no existing member, value or code changes). The classifier is
`netmon/util/netcause.py` (vendor-neutral; the AWS `errors.network_cause` / `scrub_urls` /
`NETWORK_CAUSES` are re-exports of it, with the AWS classes unchanged).

**Causes** (`cause`): `tls_untrusted`, `tls_expired`, `tls_name`, `tls`, `proxy`, `dns`, `refused`,
`timeout`, `connect`. A failure that is not a connection failure (authentication, an HTTP status, an
egress-policy block, a certificate-pin mismatch, a missing collector) has none (`null` / absent).

**Hints** (`hints`): `[{code, text, values}]` — the AWS Test hint shape. One per cause: `net_tls_ca`
(the corporate / own root CA in `deploy/certs`, read from `/etc/netmon/certs`, or
`NETMON_EXTRA_CA_FILE`, then restart; or the connection's own CA / pin), `net_tls_expired`,
`net_tls_name`, `net_tls`, `net_proxy`, `net_dns`, `net_refused`, `net_timeout`, `net_connect`.
`text` is the English fallback (the client shows `netcause.hint.<code>` in en / he); `values` holds
`host` (a host name only — never a URL, user info, path or query string) and `port` when known.

Where (all additive):

| Place | New members |
|---|---|
| Error envelope of a failed Test (`502` of `POST /api/connection-profiles[/{id}]/test` — every kind —, `POST /api/notification-channels/{id}/test`, `POST /api/settings/smtp/test`) | `error.cause`, `error.hints` (only when the failure is a connection failure) |
| A failed Test's `details[0].steps[]` (and a 200 answer's `steps[]`) | the **first** failed step: `cause`, `hints` (steps that did not run: nothing) |
| `POST /api/ldap/test` | `servers[].cause` / `servers[].hints` (a failed server), `cause` / `hints` (while no server answered; else `null` / `[]`) |
| `POST /api/ldap/test-user` | `steps[]` (first failed step) `cause` / `hints`; `cause` / `hints` (`null` / `[]`) |
| `POST /api/sensors/test`, `POST /api/sensors/{id}/run` (`CheckResult`) | `cause` (`null`), `hints` (`[]`) |
| `GET /api/sensors/{id}` (`Sensor`, the detail endpoint only) | `status_cause`, `status_hints` — **only** while the sensor is not up and its stored message is a connection failure (lists, the dashboard and every other sensor object are unchanged) |
| `CollectionState` (`GET /api/devices/{id}/infra/collection`, `infra.collection` frame) | `cause` (`null`), `hints` (`[]`) |
| `POST /api/assistant/test` | the failed `endpoint` step's `hints` (was `[]`): the AWS cause hint (`tls_corporate_ca` / `dns_resolve` / `network_timeout`), else the `net_*` one |

**Sensor status messages are unchanged.** The stored `status_message` (and so every alert, notification,
webhook payload, event, export and report that carries it) is byte-identical to 1.9: no cause is appended.
The cause is classified from that unchanged text at read time and appears only in API fields —
`status_cause` / `status_hints` of `GET /api/sensors/{id}` and `cause` / `hints` of `CheckResult` — and in
the UI.

## [1.10.0 search] VPC Flow Logs: record store, search, requests vs replies

> [1.11 stage I] The search endpoints `/api/flows/cloud/{filter,records,records.csv,suggest,records/status}` are `/api/flows/search/{same}?source=cloud` (§ "[1.11 stage I] Shared cloud layer"); `rr`, `exposure` and the other views keep their paths.
<a id="aws-flow-search-1-10"></a>

Design: [architecture § 15.2.21–15.2.33](architecture.md#aws-flow-search-1-10). Data model:
[data-model.md § 1.10.0 search](data-model.md#aws-flow-search-1-10). Same gate as § 1.10.0 part 2: every endpoint and
parameter below needs `aws_flow_logs` (else `409 feature_disabled`); reads are **viewer** (API tokens allowed, as
`/api/flows/*`), configuration is admin + session (`/api/aws/flowlogs/*`). Nothing here calls AWS except the source
Test (unchanged path). Viewers never see bucket, prefix, log group, connection or access fields: records and CSV carry
the flow-log **source name** only.

### [search] Errors
| HTTP | code | When |
|---|---|---|
| 422 | `filter_invalid` | the `filter` expression does not parse, names a field outside the list, has a bad value, an unknown / ambiguous name, or passes a filter limit; `details: FilterError[]` (positions in Unicode code points; at most `aws_flowlogs_filter_errors_max`, default 20 — **[1.10.0]** when there were more, the error object carries the additive `details_total: number`, the count of all errors; absent otherwise) |
| 422 | `validation_error` | `since` / `until` missing where required, `since >= until`, `limit` out of range, a cursor of another query (`loc ["query","cursor"]`), `filter` together with `account_id` / `region` / `vpc_id` / `subnet_id` / `eni_id` / `source_id` (`loc ["query","filter"]`), `bucket_s` not a positive multiple of 60 |
| 503 | `search_timeout` | a records query ran longer than `aws_flowlogs_search_timeout_ms`; `details: [{"timeout_ms": 15000, "setting": "aws_flowlogs_search_timeout_ms"}]`; message "Narrow the time range or the filter, or raise aws_flowlogs_search_timeout_ms." |
| 503 | `search_busy` | `aws_flowlogs_search_concurrency` queries already running and none finished within the timeout; `details: [{"setting": "aws_flowlogs_search_concurrency"}]` |

### [search] Shapes
```ts
type FilterField = "src_ip" | "dst_ip" | "ip" | "src_port" | "dst_port" | "port" | "protocol" | "action"
  | "direction" | "flow_direction" | "tcp_flags" | "instance" | "eni" | "subnet" | "vpc" | "account" | "region"
  | "source";
type NamedRef = { kind: "instance" | "eni" | "subnet" | "vpc" | "account" | "region" | "source"; id: string;
  name: string | null; account_id: string | null; region: string | null; vpc_id: string | null;
  subnet_id: string | null; detail: string | null };          // detail e.g. "10.0.1.10 · subnet web-a · eu-west-1"
type FilterError = {
  code: "syntax" | "unknown_field" | "bad_value" | "unknown_name" | "ambiguous_name" | "too_many_matches"
      | "lookup_timeout" | "too_long" | "too_many_terms" | "too_deep" | "too_many_values"
      | "field_unavailable";       // [1.10.0 search, on-prem] a field the scope does not keep (device scope)
  message: string;                 // English; the UI shows awsFlow.filter.err.<code> with the fields below
  start: number; end: number;      // [start, end) in Unicode code points of `filter`
  field: FilterField | null; expected: string[] | null; suggestion: string | null;
  candidates: NamedRef[] | null;   // ambiguous_name (≤ aws_flowlogs_filter_candidates_max, default 10)
  candidates_total?: number;       // [1.10.0] additive: how many matched, present only when `candidates` lists fewer
  hint: "inventory" | null;        // unknown_name while the inventory lookup is unavailable
  setting: string | null };        // the limit to raise (too_* codes, too_many_matches)
type FilterTerm = { start: number; end: number; simple: boolean; negated: boolean;
  field: FilterField | null; op: "=" | "in" | null; values: string[]; labels: (string | null)[] };   // labels: names of resolved ids
type FilterInfo = {
  expr: string; normalized: string;          // canonical spelling (canonical field names, single spaces)
  empty: boolean;
  conjuncts: FilterTerm[];                   // the top-level AND list (chips = simple ones)
  coarse: { account_id?: string; region?: string; vpc_id?: string; subnet_id?: string; eni_id?: string;
            source_id?: number; action?: "accept" | "reject" } | null;   // non-null → served from the summaries
  rr: { eligible: boolean; kind: "port" | "conversation" | null; port: number | null; protocol: number | null;
        reason: "not_narrow" | "scope" | null };   // "scope": the device scope (no requests vs replies)
  warnings: { code: "no_data" | "field_absent"; field: FilterField; start: number; end: number; message: string }[];
  resolved: { start: number; end: number; field: FilterField; value: string; ids: string[]; label: string | null }[] };
type FlowRecordsSource = { id: number; name: string; raw_store: boolean;
  records_from: string | null;    // max(first record stored, now − retention); null: never stored
  deleted: boolean };
type FlowRecordsMeta = {
  records_since: string;        // the effective start: max(since, now − retention)
  clipped: boolean;             // the request started before the retention
  retention_h: number; sources: FlowRecordsSource[] };   // the sources the scope can reach
type FlowRecord = {
  id: string; start: string; end: string;
  source_id: number; source_name: string | null;          // null: deleted source
  account_id: string | null; region: string | null; vpc_id: string | null; subnet_id: string | null;
  eni_id: string | null; instance_id: string | null;
  eni_name: string | null; instance_name: string | null; subnet_name: string | null; vpc_name: string | null;
  src_ip: string | null; src_port: number; src_name: string | null;
  dst_ip: string | null; dst_port: number; dst_name: string | null;
  protocol: number; protocol_name: string | null;          // "tcp", "udp", … or null
  action: "accept" | "reject" | null; direction: "in" | "out" | null;
  flow_direction: "ingress" | "egress" | null;
  tcp_flags: number | null; tcp_flag_names: ("fin" | "syn" | "rst" | "syn-ack")[];
  pkt_src_ip: string | null; pkt_dst_ip: string | null;
  packets: number; bytes: number; log_status: "ok" | "nodata" | "skipdata"; counted: boolean };
type FlowRecordPage = FlowRecordsMeta & {
  since: string; until: string; order: "desc" | "asc"; items: FlowRecord[];
  next_cursor: string | null; has_more: boolean;
  filter: FilterInfo; names: FlowNames; degraded: FlowDegraded[] };
type RrState = "ok" | "red" | "idle" | "missing" | "pending";
type RrPoint = { t: string;                      // bucket start
  req_packets: number; rep_packets: number; answered_packets: number; ratio: number | null;
  req_rejected_packets: number; rep_rejected_packets: number; conversations: number;
  syn: number | null; syn_ack: number | null; syn_unanswered: number | null;
  state: RrState; missing: "nodata" | "skipdata" | null };
type RrSpan = { start: string; end: string; state: "red"; req_packets: number; rep_packets: number;
  answered_packets: number; ratio: number; pct: number;           // pct = floor(ratio × 100)
  // [C, additive] the records query that opens the span: GET /api/flows/cloud/records with these
  records: { filter: string; since: string; until: string; symmetric: true; action: "all" } };
type RrSeries = FlowRecordsMeta & {
  since: string; until: string; bucket_s: number; window_s: 60 | 600;
  orientation: "in" | "out"; orientation_source: "filter_port" | "lower_port" | "request";
  service: { port: number | null; protocol: number | null };
  threshold_pct: number; min_requests: number; tcp_flags: boolean;
  pending_from: string | null;                    // buckets from here on are "pending"
  points: RrPoint[]; spans: RrSpan[];
  filter: FilterInfo; names: FlowNames; degraded: FlowDegraded[] };
type FlowSuggestItem = { field: FilterField; value: string;   // what the chip / expression gets (an id for named kinds)
  label: string;                                               // what the list shows ("web-1", "10.0.1.10 (web-1)", "443 (https)")
  kind: NamedRef["kind"] | "ip" | "port" | "enum"; id: string | null; detail: string | null;
  match: "name" | "id" | "value" };
type FlowSuggest = { field: FilterField | "any" | "fields"; items: FlowSuggestItem[]; truncated: boolean;
  names: FlowNames };
type FlowLogRawUsage = {                     // FlowLogSource.raw (admin) and the records status (viewer, no bucket)
  day: string | null; stored_today: number; dropped_today: number; stored_total: number; dropped_total: number;
  too_old_total: number; errors_total: number; first_stored_at: string | null; last_stored_at: string | null;
  approx_bytes: number | null; budget: number;                    // aws_flowlogs_raw_max_records_day (0 = unlimited)
  over_budget: boolean };                                         // dropped_today > 0 (today's counters are 0 on a new UTC day)
type FlowRecordsStatus = {
  mode: "hypertable" | "partitioned" | "table" | null;          // null: bootstrap did not run (database error)
  retention_h: number; compress_after_h: number | null;          // null outside TimescaleDB
  compression: boolean | null; table_bytes: number | null; uncompressed_bytes: number | null;
  measured_row_bytes: number | null; oldest_record_at: string | null; boundary: string;   // now − retention
  sources: (FlowRecordsSource & { usage: FlowLogRawUsage })[] };
type FlowLogVolumeEstimate = {                // FlowLogTestResult.detected.estimate
  records_per_day: number; basis: "s3_sample" | "cwl_window"; approximate: true; partial: boolean;
  lower_bound: boolean; measured: { partition?: string; objects_per_hour?: number; records_per_object?: number;
                                    window_s?: number; events?: number };
  row_bytes: { plain: number; timescale: number }; retention_h: number;
  storage_bytes: { plain: number; plain_max: number; timescale: number };   // plain_max: before a day partition drops
  mode: "hypertable" | "partitioned" | "table" | null;
  budget: number; over_budget_per_day: number };           // records a day the current budget would not store
```

### [search] Endpoints
| Method & path | Request | Response |
|---|---|---|
| `GET /api/flows/cloud/filter` | `filter` (≤ `aws_flowlogs_filter_max_chars`) | `FilterInfo`; `422 filter_invalid`. Parses and resolves names; runs no records query |
| `GET /api/flows/cloud/records` | `filter` (may be empty), `since`, `until` (**both required**), `action` (`all` default here · `accept` · `reject`), `symmetric` (`false` default: `true` = the filter or its mirror, requests and replies), `order` (`desc` · `asc`), `limit` (1–`aws_flowlogs_search_page_max`, default 100), `cursor` | `FlowRecordPage`; `422`, `503` |
| `GET /api/flows/cloud/records.csv` | as records without `order` (always `asc`), `limit`, `cursor` | `200 text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="flow-records-<since>-<until>.csv"`; ≤ `aws_flowlogs_export_direct_max_rows` rows, beyond → the first N and `X-Netmon-Truncated: true`; audited `flow_records.export` (`direct`) |
| `GET /api/flows/cloud/rr` | `filter` (must be `rr.eligible`, else `422 validation_error` `loc ["query","filter"]` "narrow the filter to one port or one conversation"), `since`, `until` (required), `bucket_s` (optional), `orientation` (`auto` default · `in` · `out`) | `RrSeries`; `503` |
| `GET /api/flows/cloud/suggest` | `field` (`any` default, `fields`, or a `FilterField`), `q` (≤ 128, prefix; may be empty), `limit` (1–`aws_flowlogs_lookup_max`, default 20; the key defaults to 100; above it `422` naming the key) | `FlowSuggest` (under `aws_flowlogs_suggest_timeout_ms`; a timeout → what the inventory gave, `truncated: true`) |
| `GET /api/flows/cloud/records/status` | — | `FlowRecordsStatus` |

**Existing endpoints, additive parameter `filter`** (`scope=cloud`): `GET /api/flows/top/talkers`,
`/top/applications`, `/top/conversations`, `/series`, and `GET /api/flows/cloud/breakdown`. Without `filter` (or
with an empty one) the answers are byte-identical to § 1.10.0 part 2. With `filter`:
- `FilterInfo.coarse` non-null → served from the summaries with those parameters (same rules and ranges as today),
  plus `"filter": FilterInfo`;
- otherwise served from the records: same shape with `source: "records"`, plus `FlowRecordsMeta` fields and
  `"filter": FilterInfo`; the range is clipped to the retention; `other_bytes` exact; talkers / applications /
  conversations / breakdown count `counted` records (each flow once per VPC); the series: `in` = sent by the ENI
  (egress + unknown direction), `out` = received by the ENI (ingress); `bucket_s ≥ 600` when the records use
  10-minute windows.

**Operations (additive):** kind `export.flow_records_csv` — `POST /api/operations` `{"kind":
"export.flow_records_csv", "params": {"filter", "since", "until", "action", "symmetric"}}`; `POST
/api/operations/estimate` → `ExportEstimate` (`rows` = a count bounded by `direct_max + 1` under the search timeout;
`null` on a timeout); `OperationLimits.exports.direct_max_rows` gains `"export.flow_records_csv"`. Same file, columns
and name as the direct CSV, complete up to `aws_flowlogs_export_max_rows` (beyond: `counters.truncated = true` and the
file's last line says so). Permission any role; feature `aws_flow_logs`.

**Sources (admin, additive):** `FlowLogSource` gains `raw_store: boolean` and `raw: FlowLogRawUsage`;
`FlowLogSourceIn.raw_store` (no Test needed: not part of `source_hash`); audited `aws_flowlog_source.raw_store_on` /
`.raw_store_off`. `FlowLogStats.counters` is unchanged; `health_reasons` may hold `limit:aws_flowlogs_raw_max_records_day`
and `raw_store_error`. `FlowLogTestResult.detected.estimate: FlowLogVolumeEstimate | null` (null when the Test did not
reach `parse`). `GET /api/flows/cloud/status` `sources[]` gains `raw_store` (viewer).

**Settings:** the `aws_flowlogs_raw_*`, `…_search_*`, `…_filter_*`, `…_suggest_*`, `…_rr_*`, `…_export_*`,
`…_test_estimate_pages` keys and **[1.10.0]** `aws_flowlogs_filter_errors_max` (1–1000, default 20),
`aws_flowlogs_filter_candidates_max` (1–1000, default 10), `aws_flowlogs_lookup_max` (1–10 000, default 100) of data-model § [search] Settings keys (admin, `422` outside the range).
**Preferences:** `flows_saved_filters: {name, expr, scope?}[]` (≤ 25; data-model; `scope` added by the on-prem
search below). **Audit:** `aws_flowlog_source.raw_store_on|
raw_store_off`, `flow_records.export`.

**URL of the Flows page** (frontend contract, shareable): `/flows?scope=cloud&q=<filter>&range=15m|1h|6h|24h|7d|31d|custom&since=<ISO>&until=<ISO>&action=accept|reject|all&sym=1&rr=in|out&tab=top`
(every parameter optional; `since` / `until` only with `range=custom`).

Example `GET /api/flows/cloud/filter?filter=instance%20%3D%20web-1%20AND%20prt%20%3D%201` →
`422 {"code": "filter_invalid", "message": "Unknown field 'prt'", "details": [{"code": "unknown_field", "message":
"Unknown field 'prt' (did you mean 'port'?)", "start": 21, "end": 24, "field": null, "expected": null, "suggestion":
"port", "candidates": null, "hint": null, "setting": null}]}`.

Example `GET /api/flows/cloud/records?filter=port%20%3D%203343%20AND%20instance%20%3D%20sql-node-2&since=2026-12-10T14:10:00Z&until=2026-12-10T14:11:00Z&symmetric=true&limit=2`:
```json
{"since": "2026-12-10T14:10:00Z", "until": "2026-12-10T14:11:00Z", "records_since": "2026-12-10T14:10:00Z",
 "clipped": false, "retention_h": 72, "order": "desc", "has_more": false, "next_cursor": null, "names": "inventory",
 "degraded": [],
 "sources": [{"id": 3, "name": "central-logs", "raw_store": true, "records_from": "2026-12-08T09:12:00Z", "deleted": false}],
 "filter": {"expr": "port = 3343 AND instance = sql-node-2", "normalized": "port = 3343 AND instance = sql-node-2",
   "empty": false, "coarse": null,
   "conjuncts": [{"start": 0, "end": 11, "simple": true, "negated": false, "field": "port", "op": "=", "values": ["3343"], "labels": [null]},
                 {"start": 16, "end": 37, "simple": true, "negated": false, "field": "instance", "op": "=", "values": ["sql-node-2"], "labels": ["sql-node-2"]}],
   "rr": {"eligible": true, "kind": "port", "port": 3343, "protocol": null, "reason": null},
   "warnings": [], "resolved": [{"start": 27, "end": 37, "field": "instance", "value": "sql-node-2", "ids": ["i-0123456789abcdef0"], "label": "sql-node-2"}]},
 "items": [
  {"id": "48211907", "start": "2026-12-10T14:10:00Z", "end": "2026-12-10T14:11:00Z", "source_id": 3,
   "source_name": "central-logs", "account_id": "123456789010", "region": "eu-west-1",
   "vpc_id": "vpc-0a1b2c3d4e5f67890", "subnet_id": "subnet-0123456789abcdef0", "eni_id": "eni-0aaaaaaaaaaaaaaaa",
   "instance_id": "i-0123456789abcdef0", "eni_name": null, "instance_name": "sql-node-2", "subnet_name": "db-a",
   "vpc_name": "prod", "src_ip": "10.0.2.40", "src_port": 3343, "src_name": "sql-node-2", "dst_ip": "10.20.0.5",
   "dst_port": 3343, "dst_name": null, "protocol": 17, "protocol_name": "udp", "action": "accept",
   "direction": "out", "flow_direction": "egress", "tcp_flags": null, "tcp_flag_names": [], "pkt_src_ip": "10.0.2.40",
   "pkt_dst_ip": "10.20.0.5", "packets": 37, "bytes": 3108, "log_status": "ok", "counted": true},
  {"id": "48211906", "start": "2026-12-10T14:10:00Z", "end": "2026-12-10T14:11:00Z", "source_id": 3,
   "source_name": "central-logs", "account_id": "123456789010", "region": "eu-west-1",
   "vpc_id": "vpc-0a1b2c3d4e5f67890", "subnet_id": "subnet-0123456789abcdef0", "eni_id": "eni-0aaaaaaaaaaaaaaaa",
   "instance_id": "i-0123456789abcdef0", "eni_name": null, "instance_name": "sql-node-2", "subnet_name": "db-a",
   "vpc_name": "prod", "src_ip": "10.20.0.5", "src_port": 3343, "src_name": null, "dst_ip": "10.0.2.40",
   "dst_port": 3343, "dst_name": "sql-node-2", "protocol": 17, "protocol_name": "udp", "action": "accept",
   "direction": "in", "flow_direction": "ingress", "tcp_flags": null, "tcp_flag_names": [], "pkt_src_ip": "10.20.0.5",
   "pkt_dst_ip": "10.0.2.40", "packets": 60, "bytes": 5040, "log_status": "ok", "counted": true}]}
```

Example `GET /api/flows/cloud/rr?filter=port%20%3D%203343%20AND%20instance%20%3D%20sql-node-2&since=2026-12-09T15:00:00Z&until=2026-12-10T15:00:00Z`
(abridged: two of 1440 points):
```json
{"since": "2026-12-09T15:00:00Z", "until": "2026-12-10T15:00:00Z", "records_since": "2026-12-09T15:00:00Z",
 "clipped": false, "retention_h": 72, "bucket_s": 60, "window_s": 60, "orientation": "in",
 "orientation_source": "filter_port", "service": {"port": 3343, "protocol": 17}, "threshold_pct": 80,
 "min_requests": 10, "tcp_flags": false, "pending_from": "2026-12-10T14:52:00Z",
 "points": [
  {"t": "2026-12-10T14:09:00Z", "req_packets": 60, "rep_packets": 60, "answered_packets": 60, "ratio": 1.0,
   "req_rejected_packets": 0, "rep_rejected_packets": 0, "conversations": 1, "syn": null, "syn_ack": null,
   "syn_unanswered": null, "state": "ok", "missing": null},
  {"t": "2026-12-10T14:10:00Z", "req_packets": 60, "rep_packets": 37, "answered_packets": 37, "ratio": 0.617,
   "req_rejected_packets": 0, "rep_rejected_packets": 0, "conversations": 1, "syn": null, "syn_ack": null,
   "syn_unanswered": null, "state": "red", "missing": null}],
 "spans": [{"start": "2026-12-10T14:10:00Z", "end": "2026-12-10T14:25:00Z", "state": "red", "req_packets": 900,
            "rep_packets": 560, "answered_packets": 560, "ratio": 0.622, "pct": 62,
            "records": {"filter": "port = 3343 AND instance = sql-node-2", "since": "2026-12-10T14:10:00Z",
                        "until": "2026-12-10T14:25:00Z", "symmetric": true, "action": "all"}}],
 "sources": [{"id": 3, "name": "central-logs", "raw_store": true, "records_from": "2026-12-08T09:12:00Z", "deleted": false}],
 "filter": {"…": "as above"}, "names": "inventory", "degraded": []}
```

Example `GET /api/flows/cloud/suggest?q=web` →
```json
{"field": "any", "truncated": false, "names": "inventory", "items": [
 {"field": "instance", "value": "i-0aaaaaaaaaaaaaaa1", "label": "web-1", "kind": "instance", "id": "i-0aaaaaaaaaaaaaaa1", "detail": "10.0.1.10 · subnet web-a · eu-west-1", "match": "name"},
 {"field": "instance", "value": "i-0aaaaaaaaaaaaaaa2", "label": "web-2", "kind": "instance", "id": "i-0aaaaaaaaaaaaaaa2", "detail": "10.0.1.11 · subnet web-a · eu-west-1", "match": "name"},
 {"field": "subnet", "value": "subnet-0123456789abcdef1", "label": "web-a", "kind": "subnet", "id": "subnet-0123456789abcdef1", "detail": "10.0.1.0/24 · vpc prod", "match": "name"}]}
```
A chosen item becomes the chip `instance = i-0aaaaaaaaaaaaaaa1` shown as "web-1" (ids are unambiguous; the typed text
`instance = web-1` works as well).

## [1.10.0 search] On-prem flows (device scope): search over the conversation summaries

> [1.11 stage I] `/api/flows/device/*` is `/api/flows/search/*?source=device`; with `flow_records_enabled` ON the records come from the raw records (§ "[1.11 stage I] Shared cloud layer").
<a id="device-flow-search-1-10"></a>

Design: [architecture § 15.2.34](architecture.md#device-flow-search-1-10). Data model:
[data-model.md § 1.10.0 search, on-prem](data-model.md#device-flow-search-1-10). The device scope (NetFlow v5 / v9,
IPFIX, sFlow; feature **`flows`**, else `409 feature_disabled`) gets — **only while the setting
`flows_device_search_enabled` is ON (default OFF)** — the search of § 1.10.0 search: the same language,
`FilterError` / `FilterInfo` shapes, guard (`503 search_timeout` / `search_busy`, the `aws_flowlogs_search_*` settings)
and URL, over the data the collector already keeps — the per-minute conversation summaries `flow_conv_1m` (top
`flow_top_conversations` per exporter and minute plus one "other" row; the client port stored as 0; kept
`flow_raw_retention_hours`). Reads are **viewer** (API tokens allowed). Everything is **additive**: with no `filter`,
or an empty / blank one, every device-scope answer is byte for byte the answer without it.

**While `flows_device_search_enabled` is OFF (the default) the device scope is exactly 1.9:** `filter` (an empty one
too) on `/api/flows/top/*`, `/series` and `/interfaces` → `422 validation_error` `loc ["query","filter"]` "cloud filters
need scope=cloud"; every `/api/flows/device/*` endpoint and the kind `export.flow_conversations_csv` →
`409 feature_disabled` with `details: [{"feature": "flows", "setting": "flows_device_search_enabled"}]` (message "The
search for on-prem flows is turned off (flows_device_search_enabled)"); `GET /api/settings/public` unchanged — it
gains `"flows_device_search": true` only while the toggle is ON (and `flows` is ON). Everything below describes the
toggle ON.

**Device fields** (aliases in parentheses; keywords, operators, quoting, ranges, CIDR and limits as the AWS scope):

| Field | Values | Matches |
|---|---|---|
| `src_ip` (`srcaddr`), `dst_ip` (`dstaddr`), `ip` | IPv4 / IPv6 address or CIDR | the conversation's addresses |
| `src_port` (`srcport`), `dst_port` (`dstport`), `port` | 0–65535 or `a-b` | the kept port: the service port (the client side is 0) |
| `protocol` | number or `tcp`, `udp`, `icmp`, … (the AWS table) | the IP protocol |
| `exporter` (`device`) | an exporter address (exact) or a device name (exact case first, else case-insensitive) | the exporters of that address / device |
| `in_if` (`input`, `ingress_if`), `out_if` (`output`, `egress_if`), `interface` (`if`: either) | an ifIndex number, or an ifName / ifAlias of an exporter's device (`switch_ports.name` / `alias`, else the `snmp_interface` sensor's `if_name`; exact case first) | `(exporter, ifIndex)` pairs; a name on several devices matches each (add `exporter = …`) |

`tcp_flags`, `direction`, `flow_direction`, `action` and the AWS fields (`instance`, `eni`, `subnet`, `vpc`, `account`,
`region`, `source` and their aliases) → `422 filter_invalid` with `code: "field_unavailable"` (the message says why:
not kept by the summaries / an AWS field). Name errors: `unknown_name` (no device / address / interface),
`ambiguous_name` (device names differing only in case; `candidates[]` = `{kind: "exporter", id: <address>, name}`),
`too_many_matches` (`aws_flowlogs_filter_max_expansion`). A device without exporter / an address without data →
`warnings[]` `no_data` (matches nothing). `FilterInfo.coarse` = `{"exporter_id": n}` when the filter is exactly one
`exporter = …` naming one exporter, else `null` (`{}` for the empty filter); `FilterInfo.rr` =
`{"eligible": false, …, "reason": "scope"}`.

### [on-prem search] Existing endpoints, changed (additive)
`GET /api/flows/top/talkers`, `/top/applications`, `/top/conversations`, `/series` with `scope=device` (the default)
accept **`filter`** while the toggle is ON (OFF, and before: `422 validation_error` "cloud filters need scope=cloud"):
- missing, `""` or blank → today's answer, byte for byte;
- coarse (`exporter = X`, one exporter, and no `exporter_id` / `device_id` parameter) → today's answer with
  `exporter_id` = that exporter, plus `filter: FilterInfo` (all of today's ranges and rollups);
- otherwise → from the conversation summaries: the range rules of the endpoint as today (31 days; conversations 24 h),
  then clipped to `[now − flow_raw_retention_hours, until)`; the request's `exporter_id` / `device_id` are ANDed with
  the expression; the answer keeps today's shape with `source: "conversations"` plus
  `records_since` (ISO, the clipped start), `clipped` (bool), `retention_h`, `top_conversations` (the setting),
  `unsearched_bytes` (the "other" rows' bytes of the window: no filter can reach them) and `filter: FilterInfo`.
  Sums: talkers / applications / conversations as today's interface-level answers (`src_port + dst_port` is the
  application port; `side=both` counts each conversation as source and destination); `other_bytes` = filtered
  total − shown items. Series: `split=none` only (else `422`, `loc ["query","split"]`), one series
  `{"key": "total", "label": "total", "direction": <direction or "in">}` on today's buckets of the requested range.
- `if_index` together with a non-empty `filter` → `422 validation_error` `loc ["query","filter"]` (use
  `in_if` / `out_if` / `interface`). `/api/flows/interfaces` still refuses `filter` (`422`).

### [on-prem search] New endpoints (viewer; feature `flows`)
| Endpoint | Parameters | Answer |
|---|---|---|
| `GET /api/flows/device/filter` | `filter` | `FilterInfo` or `422 filter_invalid` (no flow query) |
| `GET /api/flows/device/records` | `filter`, `since`, `until` **required**, `exporter_id`, `device_id`, `order` (`desc` / `asc`), `limit` (1–`aws_flowlogs_search_page_max`, default 100), `cursor` (≤ 512) | `DeviceFlowRecordPage` |
| `GET /api/flows/device/records.csv` | as records without `order` / `limit` / `cursor` (oldest first) | `200 text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="flow-conversations-<since>-<until>.csv"` (UTC `YYYYMMDDTHHMMZ`); ≤ `aws_flowlogs_export_direct_max_rows` rows, beyond → the first N and `X-Netmon-Truncated: true`; audited `flow_conversations.export` (`direct`) |
| `GET /api/flows/device/suggest` | `field` = `any` (default) \| `fields` \| `src_ip` \| `dst_ip` \| `ip` \| `src_port` \| `dst_port` \| `port` \| `protocol` \| `exporter` \| `in_if` \| `out_if` \| `interface`; `q` (≤ 128); `limit` 1–`aws_flowlogs_lookup_max` (default 100; above it `422` naming the key) | `FlowSuggest` (`names: "inventory"`): `any` → exporters (device names / addresses) and interface names; `interface` / `in_if` / `out_if` / `any` offer exactly the names a filter accepts (ifName and ifAlias of `switch_ports`, and the `snmp_interface` sensors' `if_name`; one source shared with name resolution), each name once; addresses / ports → the busiest of the conversations in the last `aws_flowlogs_suggest_window_min` (under the suggest timeout; `truncated: true` on a timeout) |
| `GET /api/flows/device/records/status` | — | `{retention_h, boundary, top_conversations, rollup}` |

```ts
type DeviceFlowRecord = {            // one exporter, one minute, one conversation of the summaries
  id: string; time: string;          // the minute (UTC)
  exporter_id: number; exporter_address: string | null; device_id: number | null; device_name: string | null;
  in_if: number; in_if_name: string; out_if: number; out_if_name: string;   // names: inventory, else "ifIndex N"
  src_ip: string; src_name: string | null; src_port: number;                // *_name: reverse-DNS cache only
  dst_ip: string; dst_name: string | null; dst_port: number;                // the non-service port is 0
  protocol: number; protocol_name: string | null; service: string | null;   // service: the flows service map
  packets: number; bytes: number; flows: number };
type DeviceFlowRecordPage = { since: string; until: string; records_since: string; clipped: boolean;
  retention_h: number; top_conversations: number; unsearched_bytes: number; source: "conversations";
  order: "desc" | "asc"; items: DeviceFlowRecord[]; next_cursor: string | null; has_more: boolean;
  filter: FilterInfo };
```
Keyset paging on the row key `(time, exporter_id, in_if, out_if, src_ip, dst_ip, protocol, src_port, dst_port)`; the
cursor is opaque (base64url JSON `{k, o, h}`, `h` = SHA-256 prefix of the canonical filter, range, exporters, order); a
cursor of another query → `422 validation_error` `loc ["query","cursor"]`. No total count. CSV columns: `time,
exporter, device, in_if, in_if_name, out_if, out_if_name, src_ip, src_name, src_port, dst_ip, dst_name, dst_port,
protocol, service, packets, bytes, flows` (BOM, formula guard and quoting of the existing exports).

**Background export:** operation kind **`export.flow_conversations_csv`** (any role, feature `flows`, slot `exports`;
params whitelist `filter`, `since`, `until`, `exporter_id`; counters `rows`, `truncated`; ≤
`aws_flowlogs_export_max_rows`, the last line `# truncated: more than N rows (aws_flowlogs_export_max_rows)` when cut;
the same bytes and name as the direct file; estimate `{rows, direct_max, direct}`). `GET /api/operations/limits`
`exports.direct_max_rows` gains `"export.flow_conversations_csv"` (= `aws_flowlogs_export_direct_max_rows`).
**Audit:** `flow_conversations.export` (filter text, since, until, exporter_id, rows, `direct` | `background`,
truncated; never content).

**Settings:** one new key, `flows_device_search_enabled` (bool, default `false`; `GET/PUT /api/settings`, admin;
read per request). No new limit: the device search uses the search settings of § 1.10.0 search (`aws_flowlogs_search_timeout_ms`,
`…_suggest_timeout_ms`, `…_search_concurrency` — one shared limit for both scopes —, `…_search_page_max`,
`…_filter_max_*`, `…_suggest_window_min`, `…_export_direct_max_rows`, `…_export_max_rows`) and the flow settings
`flow_raw_retention_hours` (how far back a filter answers) and `flow_top_conversations` (what it can find).

**Preferences:** `flows_saved_filters[]` entries take an optional `"scope": "device" | "cloud"` (absent = `cloud`, so
every list saved before stays valid); names are unique case-insensitively **within a scope**; one list of ≤ 25.

**URL of the Flows page:** the device scope uses the same parameters (`q`, `range`, `since`, `until`, `tab`; no
`scope` or `scope=device`): `/flows?q=exporter%20%3D%20core-sw%20AND%20port%20%3D%20443&range=6h`. The range of the
device scope is in the URL too (presets + Custom), in both tabs.

## [1.10.0 search] Internet exposure (Flows › AWS)
<a id="aws-flow-exposure-1-10"></a>

Design: [architecture § 15.2.36](architecture.md#aws-flow-exposure-1-10). Data model:
[data-model.md § 1.10.0 search, exposure](data-model.md#aws-flow-exposure-1-10). Viewer (API tokens allowed, as
`/api/flows/*`). **Gate:** `aws_flow_logs` (else the router's `409 feature_disabled`) **and** the setting
`flows_exposure_enabled` (default OFF): while it is OFF both endpoints and the kind `export.flow_exposure_csv` answer
`409 feature_disabled` with `details: [{"feature": "aws_flow_logs", "setting": "flows_exposure_enabled"}]` (message
"The Internet exposure view is turned off (flows_exposure_enabled)"), and `GET /api/settings/public` is unchanged —
it carries `flows_exposure: true` only while the setting and `aws_flow_logs` are ON. Nothing here calls AWS: the
answers read the local record store (`aws_flow_records`) inside its retention, through the search guard (READ ONLY,
`aws_flowlogs_search_timeout_ms`, the shared `aws_flowlogs_search_concurrency`: `503 search_timeout` /
`search_busy` as § [search] Errors). No bucket, prefix, log group, ARN or connection field anywhere; the flow-log
source by name (`sources`).

### [exposure] Shapes
```ts
type ExposureSource = { ip: string; packets: number; bytes: number;
  action_mix: "accept" | "reject" | "mixed" | "none" };     // the actions of this source's records
type ExposureItem = {
  target: { eni: string; instance_id: string | null;
            name: string | null;            // inventory name (instance, else ENI): UNTRUSTED text
            subnet_id: string | null; vpc_id: string | null };
  protocol: number; protocol_name: string | null; port: number;    // the destination port
  sensitive: boolean;                 // TCP / UDP / SCTP and port in aws_flowlogs_exposure_sensitive_ports
  public_sources: number;             // distinct public source addresses
  records: number; packets: number; bytes: number;                  // every matched record (the round trip)
  accept: { packets: number; bytes: number }; reject: { packets: number; bytes: number };
  first_seen: string; last_seen: string;                            // min(start), max(end) of the records
  top_sources: ExposureSource[];      // ≤ aws_flowlogs_exposure_top_sources, most packets first (then bytes, address)
  more_sources: number;               // public_sources − top_sources.length (never cut silently)
  search_q: string | null;            // the row as a search filter (below)
  search_q_reason: string | null };   // null, "eni_id" (not id-shaped) or the FilterError code it would hit (e.g. "too_long")
type Exposure = FlowRecordsMeta & {   // records_since, clipped, retention_h, sources: as the records search
  since: string; until: string; action: "all" | "accept" | "reject";
  reason: "no_records_stored" | null; // no source stores records (or stored some inside the retention): items []
  items: ExposureItem[];              // sensitive first, then public_sources desc, then bytes desc
  truncated: boolean; row_cap: number; row_cap_setting: "aws_flowlogs_search_page_max";
  top_sources_n: number; sensitive_ports: number[];
  filter: FilterInfo;                 // of the optional `filter`
  names: FlowNames; untrusted_fields: ["items.target.name"]; degraded: FlowDegraded[] };
```

### [exposure] Endpoints
| Method & path | Request | Response |
|---|---|---|
| `GET /api/flows/cloud/exposure` | `since`, `until` (ISO; default the last hour; `since < until`; ≤ 31 days; never floored), `action` (`all` default · `accept` · `reject`), `filter` (optional extra narrowing in the search language; `422 filter_invalid` with positions in that text) | `Exposure`; `409`, `422`, `503` |
| `GET /api/flows/cloud/exposure.csv` | as above | `200 text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="flow-exposure-<since>-<until>.csv"` (UTC `YYYYMMDDTHHMMZ`), BOM, formula guard; the rows in the answer's order (columns: data-model § [exposure]); ≤ `aws_flowlogs_export_direct_max_rows`, beyond → the first N and `X-Netmon-Truncated: true`; audited `flow_exposure.export` (`direct`) |

**Inbound, public, per row.** A record counts when it is a data record (`log_status = 0`) inside
`[max(since, now − aws_flowlogs_raw_retention_hours), until)` by `start`, its direction is `in` (ingress at the
capturing ENI: AWS's `flow-direction` when present, else the destination is the ENI's address — the record store's
rule, also used by requests vs replies) and its source is public: not RFC 1918, not CGNAT `100.64.0.0/10`, not
link-local (`169.254.0.0/16`, `fe80::/10`), not loopback, not multicast, not unspecified, not IPv6 ULA `fc00::/7`,
and not inside the customer's named blocks `aws_flowlogs_cidr_blocks`. Rows per (ENI, protocol, destination port).

**`search_q`** — the row's records as a filter of the search language, e.g.
`eni = eni-0aaaaaaaaaaaaaaaa AND protocol = tcp AND dst_port = 3389 AND direction = in AND NOT src_ip IN
(10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, fc00::/7, 169.254.0.0/16, 127.0.0.0/8, 224.0.0.0/4,
0.0.0.0, fe80::/10, ::1, ff00::/8, ::)` (more `NOT src_ip IN (…)` groups when the ranges pass
`aws_flowlogs_filter_max_in_values`; then the customer's blocks; `AND action = ACCEPT|REJECT` for that `action`;
`AND (<filter>)` with the normalized extra filter). The answer itself is computed from exactly this expression, so
`GET /api/flows/cloud/records?filter=<search_q>&since=<since>&until=<until>&action=all` (every page) returns exactly
`records` records whose packets / bytes sum to the row's `packets` / `bytes` (and per action to `accept` /
`reject`). `search_q` is `null` when it would not open in the search (`search_q_reason`: the ENI id is not id-shaped,
or the text passes a filter limit such as `aws_flowlogs_filter_max_chars`).

**Operations (additive):** kind `export.flow_exposure_csv` — `POST /api/operations` `{"kind":
"export.flow_exposure_csv", "params": {"filter", "since", "until", "action"}}` (`since` / `until` required strings);
`POST /api/operations/estimate` → `ExportEstimate` (`rows` = the exposure rows counted up to `direct_max + 1` under the
search timeout; `null` on a timeout); `OperationLimits.exports.direct_max_rows` gains `"export.flow_exposure_csv"`.
Same file, columns, order and name as the direct CSV (the same bytes), complete up to `aws_flowlogs_export_max_rows`
(beyond: `counters.truncated = 1` and the file's last line says so), page by page through the guard, cancel between
pages. Permission any role; feature `aws_flow_logs`; the setting checked at start (`409` as above).

**Settings (admin, `GET/PUT /api/settings`):** `flows_exposure_enabled` (bool, `false`),
`aws_flowlogs_exposure_sensitive_ports` (int[] of 1–65535, ≤ 1024, no repeats; default in data-model),
`aws_flowlogs_exposure_top_sources` (1–50, default 5); `422` otherwise. **Audit:** `flow_exposure.export`.

### [1.11 exposure rollup] Blocked scans as one row
<a id="aws-flow-exposure-rollup-1-11"></a>

Settings (admin, `GET/PUT /api/settings`; data-model § [1.11 exposure rollup]):
`cloud_traffic_exposure_reject_rollup` (bool, default `false`) and `cloud_traffic_exposure_rollup_min_ports`
(2–65535, default 10); `422` otherwise. **While the toggle is OFF the answer, the CSV and the estimate are today's,
byte for byte** (no `rollup`, no `reject_rollup`, the same header). While it is ON:

- The per-port groups are computed as before. For each (ENI, protocol) with protocol TCP / UDP / SCTP, the ports
  where **every** matched record is a REJECT and the port is **not** sensitive are "rejected-only"; when there are at
  least `cloud_traffic_exposure_rollup_min_ports` of them they become **one row** (else they stay rows per port).
  Ports with any ACCEPT record and sensitive ports always keep a row of their own. The `action` choice and `filter`
  apply first (e.g. with `action=reject` every non-sensitive port is rejected-only).
- The merged row is an `ExposureItem` with `port` = the lowest merged port, `sensitive: false`, the sums of
  `records` / `packets` / `bytes` (all in `reject`; `accept` is 0), `public_sources` = the distinct public sources
  across the merged ports (counted over the records, not added up), `first_seen` / `last_seen` over them, and its
  top sources across them. Order and keyset as before (the lowest port of a merge has no row of its own).
- Every item gains `rollup: null | {port_from: number; port_to: number; ports: number}` (the range and how many
  ports it merges); `Exposure` gains `reject_rollup: {min_ports, setting: "cloud_traffic_exposure_reject_rollup",
  min_ports_setting: "cloud_traffic_exposure_rollup_min_ports"}`.
- The merged row's `search_q`: `eni = … AND protocol = … AND dst_port = <from>-<to> AND NOT dst_port IN (<the ports
  of that range that kept rows of their own, consecutive ones as a-b ranges>) AND <base> [AND (<filter>)]` — the
  records search with the same range returns exactly its records; `null` with the reason when it passes a filter
  limit (as for any row).
- CSV (direct and `export.flow_exposure_csv`, same bytes): the header gains a last column `rollup_ports`; a merged
  row's `port` is `<from>-<to>` and `rollup_ports` its port count (empty on the other rows). The estimate counts the
  merged rows.

**URL of the Flows page:** `tab=exposure` (cloud scope, only while the setting is ON; otherwise the Top tab) with the
page's `range` / `since` / `until`. "Open in search" sets `q=<search_q>`, `action=all`, `range=custom` with the
answer's `since` / `until`, and the Top tab.

Example `GET /api/flows/cloud/exposure?since=2026-12-11T09:00:00Z&until=2026-12-11T10:00:00Z` (abridged: one row):
```json
{"since": "2026-12-11T09:00:00Z", "until": "2026-12-11T10:00:00Z", "records_since": "2026-12-11T09:00:00Z",
 "clipped": false, "retention_h": 72, "action": "all", "reason": null, "truncated": false, "row_cap": 1000,
 "row_cap_setting": "aws_flowlogs_search_page_max", "top_sources_n": 5,
 "sensitive_ports": [22, 23, 135, 139, 445, 1433, 1521, 2375, 3306, 3389, 5432, 5900, 5985, 5986, 6379, 9200, 11211, 27017],
 "sources": [{"id": 3, "name": "central-logs", "raw_store": true, "records_from": "2026-12-08T09:12:00Z", "deleted": false}],
 "items": [{"target": {"eni": "eni-0aaaaaaaaaaaaaaaa", "instance_id": "i-0123456789abcdef0", "name": "rdp-host",
             "subnet_id": "subnet-0123456789abcdef0", "vpc_id": "vpc-0a1b2c3d4e5f67890"},
            "protocol": 6, "protocol_name": "tcp", "port": 3389, "sensitive": true, "public_sources": 3,
            "records": 30, "packets": 60, "bytes": 3600, "accept": {"packets": 30, "bytes": 1800},
            "reject": {"packets": 30, "bytes": 1800}, "first_seen": "2026-12-11T09:50:00Z",
            "last_seen": "2026-12-11T09:59:59Z",
            "top_sources": [{"ip": "192.0.2.30", "packets": 20, "bytes": 1200, "action_mix": "mixed"},
                            {"ip": "198.51.100.20", "packets": 20, "bytes": 1200, "action_mix": "reject"},
                            {"ip": "203.0.113.10", "packets": 20, "bytes": 1200, "action_mix": "accept"}],
            "more_sources": 0,
            "search_q": "eni = eni-0aaaaaaaaaaaaaaaa AND protocol = tcp AND dst_port = 3389 AND direction = in AND NOT src_ip IN (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, fc00::/7, 169.254.0.0/16, 127.0.0.0/8, 224.0.0.0/4, 0.0.0.0, fe80::/10, ::1, ff00::/8, ::)",
            "search_q_reason": null}],
 "filter": {"expr": "", "normalized": "", "empty": true, "…": "FilterInfo"}, "names": "inventory",
 "untrusted_fields": ["items.target.name"], "degraded": []}
```

## [1.10.0] Poll robustness
<a id="poll-robustness-1-10"></a>

Owner item ש7. Implementation: [architecture § 20](architecture.md#poll-robustness-1-10); settings:
[data-model § [1.10.0] Poll robustness](data-model.md#poll-robustness-settings). Everything here is **additive**:
with the protections at their defaults a healthy system answers exactly as before (the 1.8.0 goldens hold). No
migration.

### Settings keys (`GET/PUT /api/settings`, admin)

Applied at once after a `PUT` (no restart). `422 validation_error` outside the ranges.

| Key | Type / range | Default | Meaning and why it exists |
|---|---|---|---|
| `poll_write_timeouts_enabled` | bool | `true` | A check's database write gives up instead of waiting without end on a lock another transaction holds; the sensor is released and the give-up counted (protection, ON). `false` = the write waits as before. |
| `poll_write_lock_timeout_ms` | int 100–600 000 | 5000 | Longest a check's write waits for a row lock (a write normally takes milliseconds). |
| `poll_write_statement_timeout_s` | int 1–3600 | 30 | Longest one statement of a check's write may run, the lock wait included. |
| `poll_stuck_watch_enabled` | bool | `true` | Log a warning once when a check runs much longer than its timeout, and list it in `InfraLoad.stuck_runs` (protection, ON). |
| `poll_stuck_margin_s` | int 0–86 400 | 60 | Time beyond a check's own timeout before its run counts as not finishing. |
| `sensor_stuck_intervals` | int 0 or 2–1000 | 3 | A sensor not checked for this many of its intervals shows as stuck (`Sensor.stuck`); 0 = never; 1 → `422`. |
| `poll_write_failure_event_every_s` | int 60–86 400 | 3600 | **[1.10.0]** (was a constant) At most one "could not be saved" event per sensor per this many seconds, so a lock that comes and goes does not flood the event log; every give-up is still counted and shown. |

### [1.10.0] Former constants made settings (`GET/PUT /api/settings`, admin)

Each was a constant in the 1.10.0 code; the default **is** that constant (no behaviour change until an admin changes
it). `422 validation_error` outside the range. Applied without a restart (data-model
[§ Former constants made settings](data-model.md#settings-110-former-constants)). A list cut by one of them says so.

| Key | Type / range | Default | Meaning and why it exists |
|---|---|---|---|
| `assistant_flow_rows_max` | int 1–1000 | 25 | Rows of one assistant flow answer; a tool `limit` above it is **cut** to it (not refused) and the answer is `truncated` with `data.limit {asked, used, setting}`; each row is sent to the model (tokens). |
| `assistant_flow_windows_max` | int 1–1000 | 25 | Windows per list of `flow_requests_replies` (`*_total` complete). |
| `assistant_flow_filter_errors_max` | int 1–100 | 10 | Errors listed by `flow_filter_check` (`errors_total` always given). |
| `assistant_flow_candidates_max` | int 1–100 | 10 | Candidates per ambiguous name in `flow_filter_check` (`candidates_total`). |
| `assistant_flow_resolved_items_max` | int 1–1000 | 20 | Values / labels / ids per term or name in `flow_filter_check` (`values_total`, `labels_total`, `ids_total`). |
| `aws_cert_expiring_days` | int 1–365 | 30 | Days before a Roles Anywhere certificate's end it is shown as expiring (`cert_expiring`, connection health, daily system event). |
| `aws_http_connect_timeout_s` | int 1–120 | 10 | Connect (and pool) timeout toward AWS endpoints; a server behind a slow proxy or VPC endpoint needs longer. |
| `aws_http_timeout_s` | int 5–900 | 90 | One non-streamed AWS request (STS, EC2, S3 lists, Bedrock Converse); same reason. |
| `aws_stream_first_event_timeout_s` | int 5–900 | 60 | First part of a streamed assistant answer; same reason. |
| `aws_stream_idle_timeout_s` | int 5–900 | 30 | Silence inside a stream or an S3 flow-log download; same reason. |
| `aws_metadata_timeout_s` | int 1–30 | 2 | Instance / container credential endpoint (default chain). |

Flow-log keys of the same batch (`aws_flowlogs_filter_errors_max`, `aws_flowlogs_filter_candidates_max`,
`aws_flowlogs_lookup_max`): § [search]; update-check keys: § [update-check] Settings.

### `Sensor` — **changed** (additive)

```ts
type Sensor = Sensor & {
  stuck?: true;          // present only while the sensor is stuck; absent otherwise (never `false`)
  stuck_since?: string;  // with `stuck`: max(last_check_at, the poller's start) + N × interval_s
};
```

Every endpoint that returns `Sensor` objects (sensor detail / list / create / patch, the dashboard's problem lists,
ports, chat-ack, ingest) carries the keys while the sensor is stuck. **Stuck** = not checked within
`sensor_stuck_intervals` × `interval_s` while this server's poller has been running at least that long. Never stuck:
the setting 0, a paused sensor or one of a disabled device, a passive or binding-only type, a sensor never checked
yet (*pending*). `status` and every other key are unchanged; it is not an alert type, writes no event and has no
WebSocket frame of its own: a `sensor.update` frame (a fresh check) means the sensor is no longer stuck, and clients
drop the keys from their copy. Clients show a glyph plus the word (en *Stuck*, he *תקוע*) next to the status, never
colour alone, with the plain-language explanation (en *"not checked as scheduled since {time}. The status shown may
be out of date."*, he *"לא נבדק כמתוכנן מאז {time}. ייתכן שהסטטוס המוצג אינו עדכני."*).

### `InfraLoad` — **changed** (additive; `GET /api/infra/load`, admin)

```ts
type InfraLoad = InfraLoad & {
  // network checks running longer than their check timeout + poll_stuck_margin_s, oldest first; names joined at
  // read time, deleted sensors skipped; [] while poll_stuck_watch_enabled is false. Next to the IT-X28 waiting runs.
  stuck_runs: { sensor_id: number; name: string; device_name: string; running_s: number; limit_s: number }[];
  // check results not saved because the write gave up (since the server started; `recent`: the last 5 minutes,
  // the window of the lag figures); last_at null before the first one
  poll_write_timeouts: { recent: number; total: number; lock: number; statement: number; last_at: string | null };
};
```

The monitoring-load banner (admins, while an infrastructure area is ON) also shows while `stuck_runs` is non-empty or
`poll_write_timeouts.recent` > 0, with the stuck checks on request.

### Lost check results are visible (follow-up)

A result write that gave up loses that check's result. Besides the WARNING log line and the counters:

- **Event log** (every feature set, no toggle): one `system` event at the start of a give-up episode (no give-up
  since the sensor's last saved result), at most one per sensor per `poll_write_failure_event_every_s` (default an hour; **[1.10.0]** a setting:
  a lock that comes and goes would otherwise flood the log; every give-up is still logged and counted):
  *"The result of a check of Ping on core-sw could not be saved: the database was busy (lock wait over 5000 ms). The
  sensor will run again at its next time."* (statement timeout: *"… busy (a write took over 30 s) …"*).
  `sensor_name` / `device_name` are set; `sensor_id` / `device_id` / `group_id` are set when the row's foreign keys
  can be checked within the same timeouts, and are null when the lock that blocked the check also blocks them. A
  `system` event is never an alert or a notification.
- **`GET /api/sensors/{id}` only** (additive, like `stuck`): `last_write_failed_at?: string` — the sensor's most
  recent give-up in this server process, present while it is newer than `last_check_at` and the protection is ON;
  absent otherwise (lists, the dashboard and every other `Sensor` response never carry it). A `sensor.update` frame
  means a result was saved: clients drop the key. The sensor page shows *"Last result not saved"* / *"התוצאה
  האחרונה לא נשמרה"* with a glyph, next to the stuck marker.

With `poll_write_timeouts_enabled` false no write gives up: no event and no field.

### `POST /api/sensors/{id}/run` — **changed**

`503 check_not_saved` when the result write gave up (`details: [{"reason": "lock_timeout" | "statement_timeout"}]`);
nothing of the check is stored. The WARNING log line names the sensor id, the timeout and its setting — never SQL,
values or secrets.

## [1.11 stage A] Upgrade report

### `GET /api/upgrade-report` — **new** (admin, read-only)

The report of the upgrade to 1.11 (migration 0050). `404` when no report exists (a fresh install, or nothing to report). Viewer `403`, anonymous `401`, other methods `405`.

| Field | Content |
|---|---|
| `links_created` | `{count, device_templates, service_templates, items}`: the template links the upgrade created (names and ids only) |
| `standalone` | `{count, items}`: template sensors left standalone, each with its `reason` (no identity, template missing, duplicate item, detached binding) |
| `paused_links` | links that are paused, or `feature_off:<area>` |
| `protection_exceptions` | always empty until stage D |
| `discovery` | `{rules, objects, sync_not_mapped}`: counts |

Names and ids only; no configuration values or secrets. One `system` event (counts only) is written when there is something to report. [1.11 F] The UI shows the report on the admin page `/upgrade-report` (en / he; "No upgrade report" on `404`), linked from that event.
| `device_kinds` | [1.11 stage B] `{ambiguous: {count, items}}`: devices whose two 1.10 fields contradicted each other; migration 0051 set their kind to `unknown`. Each item is `{device_id, device_name, infra_kind, device_class}` |

## [1.11 stage B] Sensor per service, one binding

Every endpoint in this section is **new** and additive. No existing endpoint, response or behaviour changes: the `Device` object does **not** gain `kind`, and `apply-template`, `bindings`, `DELETE /api/bindings/{id}` and `POST /api/sensors` are unchanged. Schema-2 (service) templates and links follow the area toggles exactly as the 1.10 binding routes do. A schema-2 link whose area is OFF is hidden from these reads, and an action on it gets `409 feature_disabled`. With every area OFF, only device templates (schema 1) appear. Anonymous callers get `401`, and a viewer gets `403` on the admin endpoints. No response carries a credential, a community or a secret.

### Device kind

`Kind` is one of: `router`, `switch`, `access_point`, `firewall`, `printer`, `nas`, `server`, `workstation`, `hypervisor`, `vm`, `storage`, `bmc`, `service`, `unknown`.

`DeviceKind` = `{device_id, kind, source, detected, infra_kind, device_class, kinds}`:

- `source` is one of:
  - `discovery`: derived from what identification found.
  - `infra`: set by a 1.10 write of `infra_kind`.
  - `manual`: chosen on this endpoint. A manual kind wins: re-identification keeps it.
- `detected` is what discovery last found (`null` if never identified). The frontend can show it next to a manual kind.
- `infra_kind` and `device_class` are the two 1.10 fields, read-only here.
- `kinds` is the list above, in that order.

| Method, path | Auth | Body / query | Response |
|---|---|---|---|
| `GET /api/devices/{id}/kind` | viewer | – | `200 DeviceKind`, or `404` |
| `PUT /api/devices/{id}/kind` | admin | `{kind: Kind \| null}` (extra keys → `422`) | `200 DeviceKind` |

`PUT` with a kind sets `source = manual` and **dual-writes** both 1.10 fields, so every 1.10 path and a downgrade see the same kind:

| kind | `infra_kind` | identity `device_class` |
|---|---|---|
| router, switch, access_point, printer, nas, server, workstation | `null`, except `server` → `server` | the kind |
| firewall | `null` | `router` |
| hypervisor | `hypervisor` | `server` |
| vm | `vm` | `server` |
| storage | `storage` | `nas` |
| bmc | `bmc` | `unknown` |
| service | `service` | `unknown` |
| unknown | `null` | `unknown` |

The identity's class is written only when the device has an identity. `PUT {kind: null}` hands the kind back to discovery: it is derived again from the fields as they are now. The change is audited as `device.update` (`changes.kind`). A later 1.10 `PATCH /api/devices/{id}` of `infra_kind` still works and becomes the kind (`source = infra`); the latest choice wins.

### Templates by kind

`GET /api/devices/{id}/templates?all=false` (viewer) returns `{device_id, kind, kind_source, items: TemplateChoice[]}`.

- By default, only the templates that fit the kind are returned. `all=true` returns every template that 1.10 would list, with `fits: false` on the ones that do not fit.
- Items are ordered: recommended first, then the rest that fit, then the others.
- Schema-2 items appear only where `GET /api/device-templates` lists them today (the same gate).

`TemplateChoice` fields:

| Field | Content |
|---|---|
| `id`, `schema` (1 or 2), `name` `{en, he}`, `description`, `vendor`, `version`, `source` | the template |
| `fits` | the template fits the kind |
| `recommended` | schema 1: the best match by the 1.10 match rules. Schema 2: the template's `applies_to` names the kind |
| `why` | reason codes, in this order: `best_match`, `kind`, `vendor`, `vendor_oid`, `system_description`, `open_ports`, `snmp`, `generic`, `any_kind`. Empty when it does not fit |
| `requires` | `{snmp, source, feature}` |
| `applies_to` | schema 2: `infra_kind` list, or `null` |
| `links` | `[{link_id, instance_key, state}]`: the template's existing links on this device |
| `link` | the part of the link request to fill in: `"apply"` (schema 1) or `"bind"` (schema 2) |
| `params_required` | schema 2: the keys of the required parameters |

### Link a template (either schema)

`POST /api/devices/{id}/template-links` (admin). Body: `{template_id, apply?, bind?}`.

- **Schema 1**: `apply` is the body of `POST /api/devices/{id}/apply-template` without `template_id`. Response: `201 {schema: 1, link_id, result}`, where `result` is that endpoint's response. Linking an already-linked template again reuses the link.
- **Schema 2**: `bind` is the body of `POST /api/devices/{id}/bindings` without `template_id`. Response: `201 {schema: 2, link_id, result}`, where `result` is the `Binding`. With `bind.dry_run: true` the response is `200 {schema: 2, link_id: null, dry_run: true, result}` (the preview).

Errors:

- An unknown template, or the wrong part for its schema (`bind` on a schema-1 template, or `apply` on a schema-2 one): `422`.
- A validation error inside a part: its `loc` starts with `["body", "apply" | "bind", …]`.
- Other errors are those of the underlying endpoint, unchanged: `409 feature_disabled`, `409 binding_exists`, and so on.

### Templates tab

`GET /api/devices/{id}/template-links` (viewer) returns `{device_id, items: Link[], standalone_sensors, hidden_links}`.

- `hidden_links` counts schema-2 links whose area is OFF. They are not listed.
- `standalone_sensors` is the number of the device's sensors that are in no link.

`Link` = `{link_id, schema, template_id, template_name, template_available, template_version, latest_version, instance_key, state, feature, parent_link_id, sensors: LinkSensor[], counts: {sensors, linked, overridden, not_linked}}`.

`LinkSensor` = `{id, name, type, enabled, status, item_key, from_template, overridden, thresholds_overridden}`:

- `from_template` is one of:
  - `linked`: follows the template.
  - `overridden`: a user changed a field the template sets. `overridden` lists those fields (`name`, `interval_s`, `config`, `impact`), and `thresholds_overridden` lists the channels whose thresholds no longer follow the template.
  - `not_linked`: schema 2, a sensor that is a member through a set rather than a template item.
- A `PATCH /api/sensors/{id}` of a linked sensor records the fields it changed as overridden. Nothing else about that endpoint changes.

### Unlink: preview, then apply with the preview's token

`GET /api/template-links/{link_id}/unlink?choice=keep|pause|remove` (admin) returns `200 UnlinkPreview`. A missing link gives `404`. A schema-2 link whose area is OFF gives `409 feature_disabled`.

`UnlinkPreview` = `{link_id, schema, template_id, template_name, device_id, device_name, choice, sensors: [{id, name, type, enabled, action}], status_sensors: [...], counts: {standalone, standalone_paused, delete}, history, keep_in_sync_turned_off, devices_kept, token}`.

- **Every sensor of the link is listed**, with its `action`:
  - `keep` → `standalone`: the sensor stays and keeps its configuration, but no longer follows the template.
  - `pause` → `standalone_paused`: as `keep`, and the sensor is also disabled (status `paused`).
  - `remove` → `delete`.
- `status_sensors` (schema 2, `remove` only): the link's status sensors, which are also deleted.
- `history`: `kept` for keep/pause. For remove it is `kept_until_retention`: the measurements stay until the history retention removes them.
- `keep_in_sync_turned_off`: schema 1. The device's keep-in-sync for this template was ON and will be turned OFF.
- `devices_kept`: schema 2 (vCenter, ESXi and cluster templates). The devices the link created stay.
- `token`: 64 hex characters, a hash of exactly this plan.

`POST /api/template-links/{link_id}/unlink` (admin), body `{choice, token}`, returns `200 {link_id, choice, counts}` (`counts` as in the preview).

- **The token is required.** If the link or its sensors changed since the preview, or the choice differs, the token no longer matches and the response is `409 preview_changed`. Nothing is changed; preview again.
- A missing link (already unlinked) gives `404`.
- **One event per unlink**, of kind `system`, on the device: "Template {name} unlinked from {device}: {n} sensors kept as standalone sensors | … ({k} paused) | deleted (their history is kept until the history retention)."
- The change is audited as `template_link.delete` for schema 1, and `binding.delete` for schema 2 (as 1.10).
- Known limitation: for a schema-2 link the token is checked before the 1.10 unbind takes its own locks. A concurrent change in that short window is applied by the unbind as 1.10 does.

### "Add sensor" by kind

`GET /api/devices/{id}/sensor-catalog?all=false` (admin) returns `{device_id, kind, types, instance_sets}`.

- `types`: `[{type, requires_snmp, passive, fits, discovery, exists}]`. These are the sensor types that fit the kind, or with `all=true` every type that `POST /api/sensors` accepts now (a feature-owned type only while its feature is ON; binding-only types never).
  - `discovery`: the candidates source for that type (`snmp_interfaces` or `snmp_storage`), or `null`.
  - `exists`: an event sensor that the device already has (one per device).
- `instance_sets`: only while an infrastructure area is ON, and only for visible links. Each is `{set_id, link_id, template_id, set_key, name, auto_add, last_sync_at}`.

`GET /api/devices/{id}/sensor-catalog/candidates?source=snmp_interfaces|snmp_storage|instance_set&set_id=` (admin) returns `{device_id, source, type, set_id?, link_id?, items}`.

- Read-only toward the device:
  - `snmp_interfaces` and `snmp_storage` are an SNMP walk with the device's effective credentials, through the same readers as the 1.10 enumerations. A failure gives `502 snmp_error`.
  - `instance_set` (`set_id` required, otherwise `422`) lists the instances that the set's last sync found. A set of another device gives `404`. Its area OFF gives `409 feature_disabled`.
- Each item is `{key, label, details, existing_sensor_id, create}`. `create` says how to create it, using only existing paths:
  - `{via: "sensor", sensor: <body for POST /api/sensors>}`
  - `{via: "instance", set_id, instance_id}`: monitor it with the existing instance endpoint.

## [1.11 stage C] Discovery rules

One API for the three kinds of discovery rule a template link can have. Every endpoint here is **new** and additive. No existing endpoint, response or behaviour changes: `/api/devices/{id}/template-sync*` ([idea-S5]) and the instance-set routes (`/api/bindings/{id}/sets`, `/api/bindings/{id}/sync`, `/api/infra/sets/*`) answer exactly as in 1.10, and always agree with these (each write here goes through the 1.10 service or route of its kind). Anonymous callers get `401`; a viewer gets `403` on the admin endpoints. No response carries a credential, a community or a secret.

| `kind` | What it finds | Its sensors | Where it comes from |
|---|---|---|---|
| `snmp_table` | the rows of a device template's `snmp_table` entries | `snmp_custom`, one per row | the 1.10 keep-in-sync of the (device, template): one rule per pair ever turned on, or created here |
| `snmp_interfaces` | the device's interfaces (ifTable) chosen by the template's `snmp_interfaces` entries | `snmp_interface`, one per interface | **new**: only created here, OFF until turned on |
| `instance_set` | the instances of a service template's instance set | the set's instance sensor | every 1.10 instance set (one rule per set), kept in step by the server |

The rules that hold for every kind:

- **Nothing starts by itself.** An SNMP rule reads nothing until it is ON (`auto_add: "rules"`). Turning one ON runs its first sync at once (as the 1.10 keep-in-sync PUT does).
- **Gone = paused + kept**, by default. An object no longer found is `present: false` with `missing_since`; its sensor is paused ("No longer present on the device" for SNMP rules, the set's `missing_policy` for instance sets) and kept. It is resumed when the object is back (only a sensor the sync paused). With `keep_days` `0` (the default) it is kept forever and **never deleted** by a sync.
- **Optional removal (`keep_days` N, design D3/H3).** An explicit per-rule opt-in, for every kind: N from 1 to the setting `discovery_keep_days_max` (default 365). A sync of the rule removes each object that is gone since more than N days **and** that this sync confirmed gone (SNMP rules: its table / the interface table was walked in full without it; a failed, partial or truncated read removes nothing): the object is deleted, and so is our sensor of it (the link's sensor; for a table row the template's sensor; for an instance the instance sensor), through the one sensor-delete path (audited `sensor.delete`, actor `system`, reason `discovery_keep_days`). The sensor's **history is kept** (it ages out with the normal history retention). Never removed: an object with the user's explicit "never" choice (`monitor` `ignored` / `off`); anything of a rule that is OFF (`auto_add: "off"`). Changing N removes nothing by itself: the rule's next sync applies it (`counts.due_for_removal` and the preview's `due_for_removal` say how many it will remove). A removed object that comes back later is a new object (the rule's auto-add decides). Each sync that removed something writes **one** `infra_sync` event (en / he, `message_l10n`): "Template {name} on {device}: removed after {N} days gone: {count} (sensors deleted: {k}; their history is kept)" (interfaces: "Interfaces of template {name} …", instance sets: "Instance set {set} …"), and its sync's audit row lists them (`removed`). Instance sets: the collector's set sync (1.10) still marks instances gone; the removal is done by the keep-in-sync runner (every minute) in its own transaction, deleting the 1.10 instance row (the mirror removes the object). Nothing is ever written to a device.
- **Flood protection.** A read that fails, times out or answers nothing is a failed sync (`last_result.error = "no_answer"`): nothing is added, paused or resumed.
- **One event per sync** (`infra_sync`) when it changed at least the setting's number of sensors, never one per object; automatic changes are audited with actor `system`.
- Instance-set rules follow the area toggles exactly as the 1.10 set routes: while the link's area is OFF the rule is not listed (counted in `hidden_rules`) and every endpoint on it gives `409 feature_disabled`.

### `Rule`

| Field | Content |
|---|---|
| `rule_id`, `link_id`, `schema` (1 or 2), `device_id`, `template_id`, `template_name` `{en, he}` | the rule and its link |
| `kind`, `item_key` | see the table above; `item_key` is `snmp_table` / `snmp_interfaces`, or the set's key |
| `name` `{en, he}` | "Tables" / "Interfaces", or the set's name |
| `on` | SNMP rules: `auto_add == "rules"`. Instance sets: always `true` (synced at every collection) |
| `auto_add` | `off` \| `rules` |
| `rules`, `exclude` | instance sets: the user's rules (null = the template's); SNMP rules: null |
| `max_objects`, `missing_policy`, `missing_days`, `sync_interval_s` | instance sets: the set's values (`max_objects` = `max_instances`). SNMP rules: `max_objects` null, `missing_policy` `pause`, `sync_interval_s` null = the setting `template_sync_interval_min` |
| `keep_days` | `0` (keep forever, the default) or N (1 – `discovery_keep_days_max`): gone objects are removed by the sync after N days (see above). A 1.11 field of the rule: no 1.10 row or route has it |
| `last_sync_at`, `last_result`, `capped` | the last sync. `last_result` is the 1.10 result object of the kind (SNMP: `{at, added, missing, back, capped, present, …}` or `{at, error}`; an interface rule's first sync adds `baseline: true`; instance sets: their `last_sync_result`) |
| `legacy` | `template_sync`, `instance_set`, or `null` (a rule that exists only in 1.11) |
| `set_id` | instance sets: the 1.10 set id (for the 1.10 routes); else `null` |
| `editable` | the fields `PATCH` accepts for this kind |
| `monitor_choices` | the `monitor` values the object endpoint accepts for this kind |
| `counts` | `{objects, present, gone, monitored, ignored, due_for_removal}`: `monitored` = objects with an enabled sensor, `ignored` = `ignored` or `off`, `due_for_removal` = gone objects past `keep_days` that the rule's next sync removes if they are still gone then (`0` with `keep_days` `0` or the rule OFF) |

### `DiscoveredObject`

`{id, key, label, attributes, present, first_seen, last_seen, missing_since, monitor, sensor_id, sensor_status, sensor_enabled}`

- `key`: SNMP rules: the sensor's item key, e.g. `["snmp_interface",3]`, `["snmp_custom","1.3.6.1.4.1.9.9.13.1.3.1.3.2",null]`. Instance sets: the instance key.
- `monitor`: `auto` (the rule decides), `on`, `off` (instance sets: never add / paused), `ignored` (SNMP rules: never added).
- `attributes`: instance sets: the instance's attributes; interfaces: `{descr, type}`; tables: `{}`.
- `last_seen`: SNMP rules: the last sync that found it. Instance sets: the last change of the instance (the per-collection refresh of `last_seen` alone is not copied; the 1.10 instance list has the live value).
- `sensor_status`, `sensor_enabled`: of `sensor_id`, or `null`.

### Endpoints

| Method, path | Auth | Body / query | Response |
|---|---|---|---|
| `GET /api/devices/{id}/discovery-rules` | viewer | – | `200 {device_id, rules: Rule[], hidden_rules, available: [{link_id, template_id, template_name, kind, name}]}`; `404` |
| `POST /api/devices/{id}/discovery-rules` | admin | `{link_id, kind: "snmp_table" \| "snmp_interfaces"}` | `201 Rule` (OFF) |
| `GET /api/discovery-rules/{id}` | viewer | – | `200 Rule`; `404`; `409 feature_disabled` |
| `PATCH /api/discovery-rules/{id}` | admin | the rule's `editable` fields | `200 {rule: Rule, result}` |
| `POST /api/discovery-rules/{id}/preview` | admin | – | `200` what a sync would do now (SNMP rules) |
| `POST /api/discovery-rules/{id}/run` | admin | – | `200` the sync's result (SNMP rules); `202 {rule_id, queued: true}` (instance sets) |
| `GET /api/discovery-rules/{id}/objects` | viewer | `state=all\|present\|gone`, `q` (label or key, ≤ 200), `cursor`, `limit` (1–500, default 100) | `200 {rule_id, items: DiscoveredObject[], next_cursor}` ordered by label |
| `POST /api/discovery-rules/{id}/objects/{object_id}/monitor` | admin | `{monitor}` (one of the rule's `monitor_choices`) | `200 DiscoveredObject` |
| `GET /api/settings/discovery-rules` | admin | – | `200 {items: [{key, value, default, min, max, reason, applies_to}]}` |

**`available`** lists, per device-template link, the SNMP rule kinds its template offers (`snmp_table` entries / `snmp_interfaces` entries) that the link does not have yet. Service-template links get their rules from their instance sets (never created here).

**Create** (`POST`): `404` when the link is not the device's; `422` for a service-template link or a kind the template does not offer (`nothing_to_discover`); `409 rule_exists`. An `snmp_table` rule is the 1.10 keep-in-sync turned OFF (`PUT …/template-sync/{template_id} {enabled: false}` writes the same). Audited `discovery_rule.create`.

**PATCH**, per kind (any other field: `422`; `null` where not allowed: `422`):

- `snmp_table`: `auto_add` (ON runs the first sync of the 1.10 keep-in-sync and returns its result in `result`; OFF stops syncing, nothing is resumed or deleted), `keep_days`.
- `snmp_interfaces`: `auto_add` (ON runs the first sync: a **baseline**, see below), `sync_interval_s` (600–86400), `keep_days`.
- `instance_set`: `auto_add`, `rules`, `exclude`, `max_objects`, `missing_policy` (`alert` \| `warning` \| `pause_after_days`), `missing_days`, `sync_interval_s`: the 1.10 `PATCH /api/infra/sets/{set_id}` with its validation and errors (e.g. `422 set_max_follows_setting`), audited `infra_set.update`; and `keep_days` (the rule's own field, not the set's).

`keep_days`: an integer `0` – `discovery_keep_days_max` (the setting, default 365); anything else is `422 validation_error` with `details[0] = {loc: ["body","keep_days"], msg, message_l10n: {en, he}, min: 0, max, setting: "discovery_keep_days_max"}` (a non-integer, e.g. `"3"` or `true`: `422` too). Storing it removes nothing: the next sync applies it. Lowering the setting does not change the rules that have a larger value (it bounds the next PATCH). `missing_policy` / `missing_days` of an instance set stay the 1.10 concept (what the sensor of a gone instance shows, and `pause_after_days` pausing it): a set's `keep_days` is independent of them, and a set with `keep_days` `0` behaves exactly as in 1.10.

The other changes (`keep_days` included) are audited `discovery_rule.update`.

**Preview**: `snmp_table`: the 1.10 keep-in-sync preview (`{rule_id, kind, device_id, template_id, present, new, capped, missing, back, failed_entries, partial_entries, truncated_tables}`) and `due_for_removal` (the objects this sync would remove for `keep_days`; the 1.10 preview endpoint itself is unchanged). `snmp_interfaces`: `{rule_id, kind, first, present, new: [{name, key}], capped, missing: [{sensor_id, name}], back, moved, due_for_removal}` or `{…, error: "no_answer", due_for_removal: 0}`; `first: true` means the next sync is the baseline (nothing is added). Instance sets: `422 no_preview` (their `counts.due_for_removal` says it).

**Run**: an SNMP rule that is OFF: `409 sync_off`. `snmp_table`: the 1.10 run's result; with `keep_days` > 0 also `removed: [{key, name, sensor_id}]` (`sensor_id` the deleted sensor, or `null`). `snmp_interfaces`: `{rule_id, kind, added: [{sensor_id, name}], missing: [{sensor_id}], back: [{sensor_id}], capped: [{name, key}], moved, removed: [{key, name, sensor_id}], present}` or `{…, error: "no_answer"}`. `last_result.removed` (a count) is present when the rule has `keep_days` > 0. Instance sets: the 1.10 "sync now".

**Monitor**:

- `snmp_table`: `ignored` adds the key to the keep-in-sync's `ignored` list (never added), `auto` removes it. Audited `discovery_object.monitor`.
- `snmp_interfaces`: `ignored`, `auto`, and `on`: the interface's sensor is created now exactly as the template creates it (linked, marked "new"), unless the device already has one for that interface.
- `instance_set`: `auto` \| `on` \| `off`: the 1.10 `POST /api/infra/sets/{set_id}/instances/{instance_id}/monitor` (`409` for a set without instance sensors), audited `infra_instance.monitor`.

### Interface rules (`snmp_interfaces`)

- Read-only: the SNMP walks of the 1.10 interface enumeration with the device's effective credentials.
- **The first sync is a baseline**: every interface present now is recorded, none is added (the interfaces chosen at apply stay the choice).
- A later sync adds a sensor for an interface **first seen** by it, chosen by one of the template's `snmp_interfaces` entries (type and name filters, `oper_up_only`), not ignored, and without a sensor of that interface on the device. At most `template_sync_max_new` per sync, and never more interface sensors on the link than the largest `max` of the entries; the rest are `capped` and added by a later sync when there is room. An interface recorded once is never added by itself later (an admin uses `monitor: on`).
- A linked interface sensor whose ifIndex the walk no longer answers is paused ("No longer present on the device"), resumed when back.
- **Renumbered** (e.g. after a reboot): an interface whose name (ifName, else ifDescr) is unchanged but now answered at another ifIndex is the same interface: its object takes the new key and its linked sensor is re-pointed (our `config.if_index` / `item_key` only, nothing is written to the device; the counters start a new baseline), stays enabled, neither gone nor new; listed as `moved: [{sensor_id, name, from, to}]` in the preview and the run result (`last_result.moved` = count) and in the sync's event ("{n} renumbered by the device (same sensor, new ifIndex)"). Only when unambiguous (the name carried by one object and resolved by the poller's rule, `services.if_identity`: the port at the object's ifIndex keeps the name when its ifName or ifDescr equals it, else the one interface answering it by ifName, else by ifDescr; the new ifIndex free after the moves; a swap is two moves); otherwise ifIndex identity, and a name changed at the same ifIndex is the same interface. **[1.11 x 1.10 fix]** A sensor the poller, the port inventory run or a template apply already re-pointed to its renumbered port (data-model § `snmp_interface`, swaps included) is not listed as `moved`: only its object takes the new key; a gone object never takes such a sensor with it on removal (`keep_days`).
- Scheduled by the keep-in-sync runner: due after `sync_interval_s`, else `template_sync_interval_min`. Event text: "Interfaces of template {name} on {device}: {n} added, {k} no longer present (paused), {m} present again". Audited `discovery_rule.sync`.

### The settings group

`GET /api/settings/discovery-rules` lists the settings that bound discovery, in this order, each with `applies_to` (rule kinds): `template_sync_interval_min`, `template_sync_max_new`, `template_sync_event_min`, `snmp_template_table_max_rows` (`snmp_table`, `snmp_interfaces` for the first three; `snmp_table` for the fourth), `infra_set_max_instances`, `infra_instance_event_threshold`, `infra_query_max_rows`, `infra_inventory_removed_retention_days` (`instance_set`), `discovery_keep_days_max` (all three kinds), [1.11 NET-259] `template_row_follow_s`, `template_row_follow_concurrency` (`snmp_table`). All but the last three are the 1.10 keys with their 1.10 meaning, edited with `PUT /api/settings`. **One settings key is added** (owner decision H3, "every bound is a setting"): `discovery_keep_days_max` (integer, default 365, 1 – 3650), the largest `keep_days` a rule may have; it is a key of `GET /api/settings` / `PUT /api/settings` like the others. **[1.11 NET-259] Two more** (a protection, ON by default; data-model.md § "[1.11 NET-259] A table sensor finds its row by name when polled"): `template_row_follow_s` (integer seconds, default 120, 0 – 86400; 0 = off, the 1.10 behaviour), the least time between two reads of one table column of a device to find moved rows; `template_row_follow_concurrency` (default 2, 1 – 64), how many such reads run at once. `min` / `max` are `null` for a key without a fixed range.

## [1.11 stage D] Fewer toggles, only what the device needs

Owner decisions of 2026-12-27: H1 (the SQL Server, Exchange and SharePoint cards and pages are removed; their 7 templates stay ordinary linked templates and their collection is unchanged), H2 (protections 13 → 8), H6 (dashboards and teams stay two separate toggles, `dashboards` and `user_teams`; not merged, so nothing starts by itself). Design: docs/design-1.11.md §3 rules 4–5, §5, §7 row D. Data: data-model.md § [1.11 stage D]. No response carries a credential or a secret.

### What is removed

- **The five area toggles and the management-cmdlets toggle**: `feature_infra_servers_enabled`, `feature_infra_virtualization_enabled`, `feature_infra_storage_enabled`, `feature_infra_hardware_enabled`, `feature_infra_applications_enabled`, `feature_infra_mgmt_cmdlets_enabled` are no longer keys of `GET /api/settings`, no longer in `GET /api/settings/public` `features`, and `PUT /api/settings` ignores them as any unknown key. No endpoint answers `409 feature_disabled` with one of them any more: the infra routes, the schema-2 templates in `GET /api/device-templates`, the credential kinds (`winrm`, `storage_api`, `vsphere`, `db`, `ldap`, `psrp`), `dependency.mode = "infra"`, the `log` / `source` filters of `GET /api/events`, `GET /api/infra/kinds` and the instance-set discovery rules are always available. `dashboards`, `user_teams`, `aws_inventory` and `aws_flow_logs` are unchanged.
- **The 7 per-area protection keys** (`infra_vsphere_block_excess_privileges`, `infra_storage_block_excess_privileges`, `infra_winrm_block_excess_privileges`, `infra_sql_block_excess_privileges`, `infra_mgmt_cmdlets_block_excess`, `infra_winrm_https_only`, `infra_exchange_psrp_https_only`) are no longer keys of `GET /api/settings` (ignored by `PUT`). They are replaced by two keys (below).
- **H1 routes** (`404`): the card and page reads `GET /api/infra/sql`, `GET /api/infra/sql/{binding_id}`, `GET /api/infra/exchange`, `GET /api/infra/exchange/{binding_id}`, `GET /api/infra/sharepoint`, `GET /api/infra/sharepoint/{binding_id}`, and the Exchange opt-in `PUT /api/infra/exchange/{binding_id}/cmdlets` (replaced by the risk acceptance below). **Kept** (they set up or unblock collection; without them a new organisation or farm would get no members, an instance blocked for excess privileges could not be resumed): `POST /api/infra/{sql|exchange}/{binding_id}/privileges/check`, `POST` / `DELETE …/privileges/accept`, `POST /api/infra/sql/{binding_id}/ag/{ag}/device`, `GET /api/infra/exchange/{binding_id}/members/preview`, `POST …/members`, `PUT …/server-order` (its answer is still the 1.10 `ExchangeOrg` object, except that its `cmdlets` no longer carries `feature_on` / `feature_state` / `opt_in` / `opt_in_by` / `opt_in_at`; the SharePoint members preview also answers `members`, the confirmed ones), `GET /api/infra/sharepoint/{binding_id}/members/preview`, `POST …/members`, `DELETE …/members/{device_id}`. The frontend shows these actions on the link (Templates tab) instead of the removed cards. The collection settings of the three applications (`infra_sql_*`, `infra_exchange_*`, `infra_sharepoint_*`, `infra_ldap_*`, `infra_psrp_*`) stay keys of `GET /api/settings`; the frontend no longer shows their sections.
- **Infrastructure in use** replaces "an area is ON" where a network-only install must see exactly 1.10 (no area toggle could keep it so any more). It is true while the collector's plan has a device (a schema-2 link or a detached sensor, in memory) — or, where the request reads the database anyway, while a schema-2 link exists:
  - `GET /api/sensor-types` lists the binding-only types only while in use (else exactly the 1.10 network types);
  - `GET /api/search/objects` answers `409 feature_disabled` (`details: [{"feature": "aws_inventory"}]`) while not in use and `aws_inventory` is OFF (the Find page keeps its MAC / IP search);
  - `GET /api/connection-health` likewise (`409` while not in use and `aws_inventory` OFF), and its `infra` / `paused_credentials` parts only while in use;
  - `GET /api/events` `log` / `source` filters and `Event.vendor` only while in use (from memory: no extra statement; otherwise the parameters are ignored with `filters_ignored`, today's statements and answer);
  - `GET /api/tree` `infra_warnings` only while in use (from memory: a network-only tree is byte-identical, no extra statement);
  - the load monitor's events, `infra.load` frames and the `infra_load` key of `GET /api/health/details` only while in use.
- Refusal texts that named a merged key now name the merged key: `422 https_required` (`details[].setting: "infra_encrypted_transport_only"`), the WinRM `http_not_allowed` text and the PowerShell connection test step.

**"26 → 10 toggles"**: what an admin switches on or off is now the 8 protections below plus `aws_inventory` and `aws_flow_logs` (two toggles for the cloud line until stage I, H13). The product-feature toggles of `GET /api/settings/public` (`noc`, `audit`, `dashboards`, `user_teams`, …) are unchanged and not part of this count; per H6, `dashboards` and `user_teams` stay two toggles.

### Protections (8)

| # | Key | Default | Merged from |
|---|---|---|---|
| 1 | `infra_user_sql_allowed` | OFF | – |
| 2 | `templates_auto_upgrade` | OFF | – |
| 3 | `infra_auth_backoff_enabled` | ON | – |
| 4 | `infra_unknown_on_collection_failure` | ON | – |
| 5 | `infra_maintenance_follows_host` | ON | – |
| 6 | `infra_block_excess_privileges` **new key** | ON | vSphere, storage, WinRM, SQL Server, Exchange cmdlets (areas `vsphere`, `storage`, `winrm`, `sql`, `exchange_cmdlets`) |
| 7 | `infra_encrypted_transport_only` **new key** | ON | WinRM HTTPS only, Exchange PowerShell HTTPS only (areas `winrm`, `exchange_psrp`) |
| 8 | `infra_ntlm_allowed` | OFF | – |

Both new keys are booleans of `GET` / `PUT /api/settings` (strict bool). For an area, the merged protection is ON when the merged key is ON **and** the area has no exception. An **exception** exists only where a 1.10 install had turned that area's protection off: the upgrade keeps that area's 1.10 behaviour (nothing stops or starts). An exception can only be ended, never created.

#### `GET /api/infra/protections` — **new** (admin)

`200 {items: [{key, value, default, merged_from: [old key], areas: [area], exceptions: [{area, from_key, since}]}]}` in the order of the table. `merged_from` / `areas` are empty for the kept keys. Viewer `403`.

#### `DELETE /api/infra/protections/{key}/exceptions/{area}` — **new** (admin)

Ends one exception: the merged value applies to the area from now on (the collector applies it at once). `200 {items}` (as the GET); `404` when there is no such exception. Audited `protection_exception.delete` (entity `setting` `{key}`, changes `{area, from_key}`); one `system` event.

### Exchange management cmdlets: a risk accepted on a sensor

In 1.10 option B needed the area toggle, the global `infra_mgmt_cmdlets` toggle and the organisation's opt-in on the Exchange card. Now it is one decision on the sensor where the risk is taken: the device's **PowerShell collection** sensor (the collection-status sensor `{binding_id: null, query: "collector.status", source: "psrp"}`) of a device with an `exchange_org` link. While accepted, the organisation's cmdlet queries run (still behind the privilege check and `infra_block_excess_privileges`, area `exchange_cmdlets`); otherwise their sensors read "Management cmdlets are off" as in 1.10. The upgrade accepted it (`origin: "upgrade"`) exactly where option B ran in 1.10.

#### `GET /api/sensors/{id}/risk-acceptance` — **new** (viewer)

`200 RiskAcceptance` `{sensor_id, risk: "mgmt_cmdlets", applies, accepted, origin: "upgrade" | "user" | null, accepted_at, accepted_by}` (`accepted_by` a user name or null). `applies` is false for any other sensor. `404` unknown sensor.

#### `PUT /api/sensors/{id}/risk-acceptance` — **new** (admin)

Body `{accepted: true, confirm: "accept_risk"}` or `{accepted: false}`. `200 RiskAcceptance`. `422 confirm_required` (accept without the confirm), `422 risk_not_applicable` (not the PowerShell collection sensor of a device with an `exchange_org` link), `422` validation. Audited `sensor.risk_accept` / `sensor.risk_withdraw` (only when something changed); the collector re-reads the link's plan.

### `GET /api/devices/{id}/sections` — **new** (viewer)

What the device page shows: a tab or a row only when the device has matching data, server cards by link (not by kind), and what the upgrade paused.

```
{device_id,
 tabs: {ports, logs, config, templates, discovery, views, winlogs},   // booleans
 cards: [{card, link_id, template_id, state, paused_reason}],
 holds: [{kind: "binding" | "sensor", id, reason: "area_switch_removed", message_l10n: {en, he}, since}],
 risk_acceptances: [RiskAcceptance + {sensor_name}]}
```

- `tabs`: `ports` the device has switch ports; `logs` syslog messages or traps; `config` a config backup version; `templates` any template link; `discovery` a discovery rule on one of its links; `views` a schema-2 link whose template has views; `winlogs` a WinRM host row (Windows event logs). The sensors, events and timeline tabs are always shown.
- `cards`: one per schema-2 link with a server card: `windows_server` → `windows`, `windows_failover_cluster` → `failover_cluster`, `vmware_vcenter` / `vmware_esxi_host` → `vmware`, `netapp_ontap` → `ontap`. SQL Server, Exchange and SharePoint links have no card (H1): their sensors are on the generic device page.
- `holds`: links the upgrade paused that are still paused, and detached sensors it disabled that are still disabled. `404` unknown device.

### Links the upgrade paused

`TemplateBinding` (the binding objects of `/api/devices/{id}/bindings`, `/api/bindings`) gains **`paused_reason`**: `"area_switch_removed"` for a link the upgrade paused because its area switch was removed (it collected nothing in 1.10), else `null`. Its sensors read `unknown` "Paused: the area switch was removed in 1.11. Resume to collect". Any state change by an admin (`PATCH /api/bindings/{id} {state}`) ends the hold; the audit row of that change carries `paused_reason: ["area_switch_removed", null]`. A detached sensor the upgrade disabled is resumed by enabling it.

### Upgrade report

`GET /api/upgrade-report` gains `area_holds` `{count, items}` (each `{kind: "link", link_id, device_id, device_name, template_id, area}` or `{kind: "sensor", sensor_id, sensor_name, device_id, device_name}`) and `cmdlets_accepted` `{count, items: [{device_id, sensor_id}]}`; `protection_exceptions` now lists `{key, area, from_key}`.

## [1.11 stage G] More unification

Design: docs/design-1.11.md §7 row G and §11. No migration, no data change: every part is a read path or UI over
the existing tables; nothing stops or starts on upgrade and every credential keeps working unchanged. No answer
carries a credential value: secrets stay write-only (`null` + `*_set`), as before.

### Connection health for SNMP and SSH

`GET /api/connection-health` (unchanged gate: viewer; `409 feature_disabled` while infrastructure is not in use and
`aws_inventory` is OFF) gains two parts, read from stored data only — nothing is sent to a device:

```json
"snmp": [ {"device_id", "device_name", "host", "health", "sensors", "last_check_at", "up_since", "error",
           "credential": {"kind": "profile" | "device" | "group" | "default", "name", "group_name"}} ],
"ssh":  [ {"device_id", "device_name", "host", "health", "last_attempt_at",
           "last_result": "ok" | "unchanged" | "failed" | "cancelled" | null, "error_code", "error",
           "last_success_at", "consecutive_failures",
           "credential": {"kind": "profile" | "device" | "group" | "none", "name", "group_name"}} ]
```

- `snmp`: one row per device with at least one SNMP sensor (`snmp_system`, `snmp_cpu`, `snmp_memory`,
  `snmp_interface`, `snmp_custom`, `snmp_disk`, `snmp_walk_count`), by device name. `health`: the device's
  `snmp_system` sensor decides when it has one (`up` / `warning` → `ok`, `down` → `failing`, `unknown` /
  `unreachable` → `unknown`) — a down interface is not a failed connection; otherwise `ok` when any SNMP sensor is
  up or warning, `failing` when they are down, else `unknown`. A disabled device, or only paused / disabled SNMP
  sensors → `disabled`. `last_check_at` the newest check; `up_since` (only while `ok`) the oldest status change of an
  answering sensor; `error` (only while `failing`) the stored status message of a down SNMP sensor (`snmp_system`
  first), at most 300 characters.
- `ssh`: one row per `config_backup_status` row (a device the backup has handled), only while `config_backup` is
  ON. `health`: a disabled device or `config_backup: off` → `disabled`; never attempted → `unknown`; `ok` /
  `unchanged` → `ok`; `failed` → `failing`; `cancelled` → `unknown`. `error_code` (`backup_error`, e.g.
  `auth_failed`) and `error` (the stored message, never a secret, ≤ 300) only while `failing`.
- `credential` is the credential in effect **by name only** (from the [profiles] resolution, as `CredentialOrigin`):
  a profile (`name`), the device's own (`device`), a group's own (`group`, `group_name`), SNMP's built-in default
  (`default`) or no SSH credential (`none`). Never a community, key, username or password.
- `summary` counts the `snmp` and `ssh` rows with the other parts.


### LDAP connections in one list (AD computer import)

`POST /api/discovery/ad-import/ou-tree`, `POST /api/discovery/ad-import/preview` and `POST /api/discovery/ad-import`
accept a third connection source:

```json
{"source": "ldap_profile", "credential": {"profile_id": 21}, "base_dn": "OU=Servers,DC=example,DC=test", "filter": {...}}
```

- The connection is the `ldap` connection profile `profile_id` (Settings › Connection profiles, kind LDAP): its
  servers (`hosts`, or the DNS SRV result of `domain`), `port`, `security`, CA / pin and account. Its stored password
  is sent **only** to those servers (the collector's LDAP session: `infra/ldap/session.py`), so no stored-secret rule
  (`secret_required`) applies and no password is ever typed for it.
- No other connection field is accepted: `dc_host`, `port`, `tls`, `password`, `ca_pem`, `verify_tls`,
  `pinned_sha256` → `422` naming that field (as with `login_settings`). `credential` must be exactly
  `{profile_id}` (`422` otherwise); a missing profile or one of another kind → `404`; a stored secret that
  cannot be decrypted → `422`.
- A profile with `source: "login_settings"` (the 1.10 "use the AD login settings" profile) reads through the
  sign-in directory's connection, exactly as `source: "login_settings"`.
- Errors are those of the other sources (`502` with `details[0].step` = `dns` / `connect` / `tls` / `bind` /
  `search`, a certificate fingerprint where the TLS step offers one). The import's audit entry records
  `source: "ldap_profile"` and the host only, never the bind identity.

`GET /api/discovery/ad-import/sources` gains:

```json
"ldap_profiles": [{"id": 21, "name": "Example directory", "source": "credential", "hosts": ["dc01.example.test"], "domain": null, "security": "ldaps"}]
```

every `ldap` profile, ordered by name; **never** the username, the password or a `*_set` flag. An older client
ignores the key.

**Deprecated:** `source: "winrm_credential"` (a domain controller typed in the wizard with a WinRM credential). It
keeps working unchanged in 1.11 (and is still the default when `source` is omitted); the wizard offers it last as
"Other". The removal, if any, is a later decision.

### Credentials in one list (Settings › Connection profiles)

No API change. The Settings tab lists, in one table: the connection profiles (`GET /api/connection-profiles`), the
shared logins (`GET /api/credential-accounts`, kind "Shared login" in the UI) and, while the LDAP kind is offered
and Active Directory sign-in is configured, the sign-in directory as a read-only row (from `GET /api/settings`
`ldap.servers` / `ldap.domain`; edited only in Settings › Active Directory). Shared logins are still created,
edited and deleted through `/api/credential-accounts` (unchanged contract: write-only password, `password_set`
only, `409 account_in_use`). The "LDAP (Exchange)" kind is labelled "LDAP": one kind for every LDAP directory.

### The device form by kind (UI only)

No API change. While infrastructure is in use the device form offers the infrastructure credential sections
for the kind chosen in its Kind field (`frontend/src/lib/credentialKinds.ts`): none = a network device → HTTPS
API; server / vm → WinRM, SQL Server, LDAP, PowerShell, HTTPS API; hypervisor → vSphere, HTTPS API; storage →
storage API, HTTPS API; bmc → HTTPS API; service → all. A section whose credential is set on the device
(`GET /api/devices/{id}/node-credentials`, `mode` other than `inherit`) is always shown; "Show all connection
types" shows the rest. SNMP and SSH stay on every kind; the group form shows every section. A hidden section
sends nothing (an untouched section never does).

## [1.11 stage I] Shared cloud layer

Design: docs/design-1.11.md §10 and §12, owner decisions H10–H13. Migration 0055 (data-model § "[1.11 stage I]
Shared cloud layer"). One provider-neutral layer with AWS as its first provider. Every body, answer shape, error,
role and session rule of the 1.10 AWS endpoints is unchanged unless a line below says otherwise.

### Paths (H10: `/api/aws/*` is removed, no redirect)

`/api/aws/*` no longer exists: every path under it answers `404` (or `405` for a method the new tree does not have)
and never a redirect. An API token still gets `403` there, as in 1.10. Clients move to:

| 1.10 | 1.11 |
|---|---|
| `GET` / `POST /api/aws/connections` | `GET` / `POST /api/cloud/connections` |
| `GET` / `PATCH` / `DELETE /api/aws/connections/{id}` | `/api/cloud/connections/{id}` |
| `POST /api/aws/connections/{id}/default` | `POST /api/cloud/connections/{id}/default` |
| `POST` / `DELETE /api/aws/connections/{id}/cert` | `/api/cloud/connections/{id}/cert` |
| `POST` / `GET` / `DELETE /api/aws/connections/{id}/cert/csr` | `/api/cloud/connections/{id}/cert/csr` |
| `POST /api/aws/connections/{id}/cert/copy` | `POST /api/cloud/connections/{id}/cert/copy` |
| `POST /api/aws/external-id` | `POST /api/cloud/external-id` |
| `POST /api/aws/connections/test` | `POST /api/cloud/test` with `"target": "connection"` |
| `POST /api/aws/connections/{id}/policies` | `POST /api/cloud/policy` with `"for": "connection", "connection_id": {id}` |
| `GET` / `POST /api/aws/flowlogs/sources` | `GET` / `POST /api/cloud/traffic/sources` |
| `GET` / `PATCH` / `DELETE /api/aws/flowlogs/sources/{id}` | `/api/cloud/traffic/sources/{id}` |
| `POST /api/aws/flowlogs/sources/{id}/poll` | `POST /api/cloud/traffic/sources/{id}/poll` |
| `POST /api/aws/flowlogs/discover` | `POST /api/cloud/traffic/discover` |
| `POST /api/aws/flowlogs/test` | `POST /api/cloud/test` with `"target": "traffic_source"` |
| `POST /api/aws/flowlogs/policies` | `POST /api/cloud/policy` with `"for": "traffic_source"` |
| `GET /api/flows/cloud/{filter,records,records.csv,suggest,records/status}` | `GET /api/flows/search/{same}?source=cloud` |
| `GET /api/flows/device/{filter,records,records.csv,suggest,records/status}` | `GET /api/flows/search/{same}?source=device` |

Unchanged paths: the inventory (`/api/cloud/accounts*`, `refresh`, `status`, `resources*`, `graph`, `changes`,
`ip/{ip}`, `lookup`, `GET /api/cloud/policy`) and the other cloud flow views (`/api/flows/cloud/status`,
`breakdown`, `entities`, `rr`, `exposure`, `exposure.csv`). The connections, external id, traffic sources and the
one test are session only: `/api/cloud/connections`, `/api/cloud/external-id`, `/api/cloud/traffic/` and
`/api/cloud/test` are barred to API tokens (`403`), like `/api/aws/` in 1.10. Audit entity names stay as in 1.10
(`aws_connection`, `aws_flowlog_source`, `aws_account`) so an audit search keeps finding old and new entries.

### Features (H13)

The two cloud toggles are `cloud_inventory` (setting `feature_cloud_inventory_enabled`, 1.10 `aws_inventory`) and
`cloud_traffic` (`feature_cloud_traffic_enabled`, 1.10 `aws_flow_logs`). Their values are carried by 0055. A `409
feature_disabled` names the new key (`details[0].feature`). `GET /api/settings/public` `features` and
`PUT /api/settings` use the new keys; `PUT /api/settings` ignores a key it does not know (as for every setting), so
an old client that sends `feature_aws_*_enabled` gets `200` and changes nothing.

### One test: `POST /api/cloud/test`

Admin, session only. The body is the 1.10 body of the chosen target plus `target`:

| `target` | Body (1.10 contract) | Gate | Answer |
|---|---|---|---|
| `account` (default when omitted) | the 1.10 `POST /api/cloud/test` body | `cloud_inventory` | the 1.10 account test result |
| `connection` | the 1.10 `POST /api/aws/connections/test` body (`connection_id` and / or `connection`, `access`, re-entry confirmation) | none (configuration) | the 1.10 connection test result (`test_id`, steps, hints) |
| `traffic_source` | the 1.10 `POST /api/aws/flowlogs/test` body (`source_id` and / or `source`) | `cloud_traffic` | the 1.10 source test result (`test_id`, steps, estimate) |

Errors: a body that is not JSON → `400 bad_request`; not an object → `422`; an unknown `target` → `422` with
`loc: ["body", "target"]`; a field error of the target's body → `422` with `loc` under `body`, exactly as in 1.10;
`429 rate_limited` as in 1.10. The step and hint shapes, the stored `last_test` and the `test_id` rules are 1.10's.

### One policy generator: `POST /api/cloud/policy`

Admin, session only. `for` is required:

| `for` | Body | Gate | Answer |
|---|---|---|---|
| `connection` | `connection_id` (required) + the 1.10 hop (`role_arn`, `external_id`, both optional) | none | the 1.10 connection policies |
| `traffic_source` | the 1.10 `POST /api/aws/flowlogs/policies` body | `cloud_traffic` | the 1.10 source policies |
| `inventory` | nothing else (any other key → `422`) | `cloud_inventory` | the same document as `GET /api/cloud/policy` |

`GET /api/cloud/policy` (viewer) is unchanged. Every policy is rendered by one generator per provider
(`netmon.aws.policies`); the documents are byte for byte those of 1.10 and read-only (no create / modify action).

### One flow search: `/api/flows/search/*?source=device|cloud` (H11)

`GET /api/flows/search/filter`, `/records`, `/records.csv`, `/suggest`, `/records/status`; viewer. `source` is
required (`422` when missing or not `device` / `cloud`). Gates: `source=cloud` needs `cloud_traffic`;
`source=device` needs `flows` and `flows_device_search_enabled` (the 1.10 `409` details). Each source takes the
parameters it took in 1.10 and answers the 1.10 shapes; a parameter of the other source is a `422` naming it
(`exporter_id` / `device_id` with `source=cloud`; `action` / `symmetric` with `source=device`). `suggest`'s
`field` is checked against the source's field list.

**NetFlow raw records** (device source). While `flow_records_enabled` is OFF (default) everything is exactly 1.10:
the device source searches the per-minute top conversations. While ON, the collector also keeps every decoded
NetFlow / IPFIX / sFlow record (bytes and packets corrected for sampling) in `flow_records` for
`flow_records_retention_hours`, at most `flow_records_max_per_day` per UTC day; over the cap a record is still
summarised and counted, its raw row is not stored. `records` and `records.csv` then read the raw records inside
their retention: `meta.source` is `"records"` (1.10 `"conversations"`) and `unsearched_bytes` is `0` (no flow is
hidden in "other"). `filter` and `suggest` and the top / series views keep reading the summaries.

`GET /api/flows/search/records/status?source=device` adds:

```json
"raw_records": {"enabled": false, "retention_h": 24, "boundary": "2026-12-29T12:00:00Z", "max_per_day": 10000000,
                "stored_today": 0, "capped": 0}
```

`stored_today`: raw rows stored on the current UTC day; `capped`: records not stored because of the cap since
the collector started.

Settings (`GET` / `PUT /api/settings`, admin):

| Key | Type | Default | Range | Reason |
|---|---|---|---|---|
| `flow_records_enabled` | bool | `false` | — | new feature, needs disk (about 100 bytes per record) |
| `flow_records_retention_hours` | int | `24` | 1–720 | the raw table stays small; the summaries keep their own retention |
| `flow_records_max_per_day` | int | `10000000` | 10 000–1 000 000 000 | a size cap so a flood cannot fill the disk |

### Cloud devices (H12)

Setting `cloud_inventory_devices_enabled` (bool, default `false`, admin). While ON and `cloud_inventory` is ON,
each inventory refresh of an account links its machines and gateways to the device list: an instance → a device
of kind `vm`; a NAT gateway, a transit gateway or ([1.11] H12) a site-to-site VPN connection (`type`
`vpn_connection`) → kind `router`; networks, subnets, interfaces and security groups stay in the map and search
only. The addresses matched and shown (`ips`) are an instance's private addresses, a NAT gateway's private and
public addresses, a VPN connection's tunnel outside addresses; a transit gateway has none. A new device goes to
the top-level group "Cloud" (created on first need) with the resource's first address as host (else its id). **No sensor is created** and nothing is polled because of it. A resource
joins an existing device by itself only when exactly one device matches both an address (host or a learned
source address) and the name, and no other device matches either; any other match waits as `pending`
(`reason` `ip_only`: one address match and no name match; `ambiguous`: anything else — a name-only match is
`ambiguous` with its one candidate, and the UI shows it as "Only the name matches"). A resource that is no longer
listed writes one event (a resource AWS still lists in a going-away state counts as no longer listed:
an instance `shutting-down` / `terminated`, a NAT gateway `deleting` / `deleted` / `failed`, a transit gateway `deleting` / `deleted`, a VPN connection `deleted`; a `stopped` instance is not gone).
**[1.11 cloud fixes] A** (a protection, always ON with this setting): every enabled `cloud_resource_state` sensor
that watches the resource (any device) is checked at once through the normal check path (status change event,
alert rules, status counts) and goes `down` with "… was deleted: no longer in cloud account …", "… (deleted or
being deleted in cloud account …)" or "… was not found in cloud account …". The linked device is paused
(`enabled = false`) only when it has no enabled sensor (a paused device discards its checks and counts as
`paused`, which would hide the alert); a device with a sensor stays active. When the resource comes back the link
is restored and its watching sensors are checked at once; a paused device stays paused for an admin to resume.
Nothing is deleted. These cloud events carry a `message_code` (`cloud_gone_paused`, `cloud_gone_kept`, `cloud_gone`,
`cloud_back_paused`, `cloud_back`; § [1.11 F] Message codes), read back from the stored English with the templates of
`netmon/cloud/texts.py`.

**[1.11 cloud fixes] C**: turning the setting ON (`PUT /api/settings`, OFF → ON, while `cloud_inventory` is ON)
queues a refresh of every enabled account at once — the "refresh now" queue of `POST /api/cloud/refresh`,
read-only as the timed refresh — so the machines and gateways appear without waiting for
`cloud_inventory_interval_min`; `GET /api/cloud/status` shows it `queued` / `running` (the card: "Refreshing…",
then "Next inventory refresh: …").

**[1.11 cloud fixes] D**: `GET /api/cloud/device-links/{device_id}` (any signed-in user; gate `cloud_inventory`)
→ `{"items": [{"provider", "account_id", "account_name", "location", "type", "resource_id", "name",
"link" ("created" | "joined"), "gone", "first_seen", "last_seen"}]}` — the cloud resources linked to one device,
shown on the device page only while `cloud_inventory` is ON and a link exists (empty `items` otherwise).

`GET /api/cloud/devices?link=created|joined|pending&page=&page_size=` (admin; gate `cloud_inventory`):

```json
{"enabled": true, "pending": 1, "total": 3, "page": 1, "page_size": 50,
 "items": [{"id": 7, "provider": "aws", "account_id": "123456789012", "location": "eu-west-1", "type": "instance",
            "kind": "vm", "resource_id": "i-0aaaaaaaaaaaaaaa1", "name": "web-1", "ips": ["10.0.1.10"],
            "device_id": null, "device_name": null, "link": "pending", "reason": "ambiguous",
            "candidates": [{"id": 11, "name": "web-1"}, {"id": 12, "name": "web-1-old"}], "gone": false,
            "first_seen": "…", "last_seen": "…", "decided_by": null, "decided_at": null}]}
```

Pending rows first. `POST /api/cloud/devices/{id}/approve` `{"device_id": 12}` (admin, session only) joins the
resource to one of its `candidates` (`422` for another device, `409 conflict` when the row is not pending or the
device no longer exists); `POST /api/cloud/devices/{id}/reject` gives the resource a device of its own. Both answer
the updated row and write an audit entry (`cloud_device.approve` / `cloud_device.reject`, entity `cloud_device`).

### Inventory answers (additive)

Resource and change rows add `provider`, `network` and `location`; `vpc_id` and `region` stay in the answer with
the same values in 1.11. Graph nodes add the generic `kind` (`account` / `network` / `subnet` / `interface` /
`instance` / `gateway` / `internet` / `external`). Connection, account and traffic-source answers are unchanged
(their tables gain a `provider` column, always `aws` in 1.11, not in the answer). The sensor type `aws_tgw_attachment` is now `cloud_resource_state` (config `provider` = `aws`,
`resource_type` = `tgw_attachment` | `tgw` | `nat_gateway` | `instance`, `account_id`, `resource_id`,
`location` optional; channel `available`); it exists only while `cloud_inventory` is ON, as in 1.10.

## [1.11 H7] Nested templates (`include:`)

Design: docs/design-1.11.md §1 item 6, §2 row "Template YAML", §7 row "(in 1.11, H7)". Data: data-model.md
§ [1.11 H7]. **No migration and no toggle**: nothing changes until a template file uses `include:`, and no shipped
template does. A template without `include:` loads, lists, applies, syncs and unlinks exactly as before (its API
answers carry no new key).

### The template file

Schema 1 and schema 2 gain one optional top-level key:

```yaml
include: [qa_psu, qa_fans]   # 1 to 100 distinct template ids of the same schema
```

- A schema-1 parent may have no entries of its own (`entries` may then be omitted or empty); a schema-2 parent
  without queries of its own writes `collects: false` and `queries: []` as before.
- An included template is a normal template of the library (shipped or user file); it can still be linked on its
  own.
- Refused at load (`GET /api/device-templates` → `library.errors`, the Templates page error panel) and in the import
  preview (`POST /api/device-templates/import` with `dry_run`, `ok: false`), never silently fixed. Each error has
  `path: "include[<i>]"`, `message` (English) and `message_l10n: {en, he}`:
  - a cycle: `include cycle: a -> b -> a` (a template including itself too);
  - a missing template, one that does not load itself, or one of the other schema:
    `included template "x" (in "a") not found or not loaded` / `... is not a device template` /
    `... is not a service template`;
  - a depth over the setting: `include depth N ("a -> b -> ...") is over the limit M (setting
    template_include_max_depth)`;
  - a duplicate item across the tree (two templates of the tree create the same item: the same sensor identity,
    the same table walk, a second `snmp_interfaces` entry, or the same schema-2 sensor / instance set / rollup id):
    `duplicate item <label>: in "a" and in "b"`, naming both templates and the item;
  - the same template included twice in one tree (by two parents): `duplicate: template "x" is included twice
    (by "a" and by "b")`;
  - schema 2: an included template's parameter that the parent declares with another type, or a required one the
    parent does not declare: `included template "x" needs parameter p, which "a" does not declare`.
  A refused template is not loaded (a refused user file that overrides a shipped template leaves the shipped one
  in place); a parent whose included template is refused is refused too (`included template "x" was refused: ...`).

### Setting

`template_include_max_depth` (`GET` / `PUT /api/settings`, admin): how many levels of `include:` a tree may have.
Default **3**, range 1 – 10000 (the upper bound is only a sanity bound, not a product ceiling). Reason: a deeper
tree is almost always a mistake and makes the provenance hard to follow; an installation that needs more raises
it. Changing it reloads the template library at once (like `POST /api/device-templates/reload`). It has no screen
of its own in 1.11 (as the `template_sync_*` keys); the load error names it.

### Template answers

`GET /api/device-templates` (each item) and `GET /api/device-templates/{id}`, for a template that includes
others only:

```json
"include": ["qa_psu", "qa_fans"],
"includes": [
  {"id": "qa_psu",  "name": {"en": "...", "he": "..."}, "parent": "qa_box", "depth": 1, "schema": 1},
  {"id": "qa_fans", "name": {"en": "...", "he": "..."}, "parent": "qa_box", "depth": 1, "schema": 1}
]
```

`includes` is the whole tree, depth-first (`parent` = the template that includes it). `GET
/api/devices/{id}/apply-template/interfaces` and `.../replaces` read the whole tree (an included template may own
the `snmp_interfaces` entry; the tree's own sensors are never offered as "replaced").

### Apply / link a parent (schema 1)

`POST /api/devices/{id}/apply-template`, `POST /api/devices/{id}/template-links` and the `template.apply`
operation, for a parent:

- One link per template of the tree: the parent's link, and a **child link** per included template with
  `parent_link_id` = the link of the template that includes it. Each template's items are created and linked to
  its own link (`origin = template:<its id>`), so keep-in-sync and the row follow (NET-257 / NET-259) work per
  template exactly as for a single template.
- A template of the tree already linked to the device on its own keeps its link as it is (`linked: "own"`, never
  taken over); its missing items are still created into its link.
- `interfaces` / `remove_unselected_interfaces` apply to the template that owns the `snmp_interfaces` entry;
  `remove_sensor_ids` to the parent's apply.
- The result gains (a parent only):
  ```json
  "includes": [{"template_id": "qa_psu", "parent_template_id": "qa_box", "link_id": 41,
                "linked": "child" | "own", "created": 2, "skipped": 0}],
  "include_changes": {"removed": [], "back": [], "new": [], "moved": []}
  ```
  and each `created` / `skipped` item carries `template_id` (the template of the tree that made it). The
  `template.apply` operation stores the same: an `included` result item per child link (`item_type:
  template_link`, `name` = template id, `detail: {parent_template_id, linked, created}`) and `detail.template_id`
  on its `created` / `skipped` items.
- An apply again of a parent whose file changed links the templates it now includes (an include added) and
  pauses the child links of templates it no longer includes (below).

### Keep in sync through the tree

`GET /api/devices/{id}/template-sync` lists the parent's link (even without tables of its own) with `includes`
(the tree's templates with tables); a child row has `included_by` (the parent template) and `included` (false while
its include was removed). `PUT .../{parent}` with `enabled` turns the parent's and every tree template's sync on or
off together and runs the children's first syncs (`result.includes`: one sync result each). `POST
.../{parent}/preview` adds `includes` (each child's own preview) and `include_changes` (what the next sync does to
the child links; nothing is written). A sync of the parent (scheduled or `POST .../run`) answers `include_changes`:

- `removed`: a child link whose template the parent no longer includes: **paused and kept** — its enabled sensors
  are paused with "No longer included by its parent template: paused" (`state.template_include_removed`), the
  link's `state` is `paused`; nothing is deleted. Its own sync then does nothing (`error: "not_included"`).
- `back`: included again: resumed (only the sensors this pause paused).
- `new`: a template the parent now includes that has no child link yet: listed only — it is linked by the next
  apply of the parent, never by a sync (nothing starts silently).
- `moved`: a child link re-parented under another linked parent that still includes it.
One `system` event per sync that changed something ("Template <name> on <device>: <x> is no longer included: N
sensors paused and kept"), and an audit entry `template_link.include_changed`.

**A paused link never claims to sync.** A list item whose link is paused gains `paused: true` (absent otherwise); the
UI shows "No longer included: paused and kept" (he "כבר לא נכללת: מושהית ונשמרת") in place of "In sync" / "Off",
without "Run now" or "Preview". The scheduler skips the rules of a paused link (table and interface rules alike, any
origin). In `/api/devices/{id}/discovery-rules` and `/api/discovery-rules/{id}`, a rule of a paused link gains
`link_paused: true` and `paused_reason`: `not_included` (a child link whose include was removed) or `paused` (a link
paused by a user, e.g. a schema-2 binding paused with `PATCH /api/bindings/{id}`); absent for an active link, so
those answers are unchanged. `POST /api/discovery-rules/{id}/run` and turning an SNMP rule ON (`PATCH` with
`auto_add: "rules"`) answer `409 link_paused` for such a rule; turning it OFF is allowed. The UI shows the paused
wording ("Paused with its template link: not checked" for `paused`) in place of "On" / "Checked at every
collection", without the switch and "Run now".

**After an unlink** the `device_template_sync` rows of the unlinked templates are kept with `enabled` false
(data-model.md § Sensors, stage B: their `ignored` rows hold for a new link) but are **not listed** by `GET
/api/devices/{id}/template-sync` while no link and no sensor of the template remain: the list holds "the templates
the device's sensors came from and those kept in sync" (§ [idea-S5]), and such a row is neither. A row with
`enabled` true, or of a template still linked, is listed as before. Nothing is deleted, so nothing is audited.

### Templates tab and unlink

`GET /api/devices/{id}/template-links`: each item already has `parent_link_id`; it gains `included`: `null` for a
link that is not a child, else whether its parent still includes it (`false` = paused and kept). The UI lists each
child link right under its parent ("Included by ...").

`GET /api/template-links/{id}/unlink` for a parent: the preview gains `child_links` (each child link's own
`sensors`, `status_sensors`, `counts`, `keep_in_sync_turned_off`, `devices_kept`, deepest last); `counts` sums the
tree; the `token` covers every link of the tree (a change in any of them → `409 preview_changed`). `POST` unlinks
the children (deepest first) and then the parent with the same `choice`; one event names the included templates.
A child link may still be unlinked alone (its parent keeps the others).

### Schema 2

`POST /api/devices/{id}/bindings` of a parent: `dry_run: true` adds `includes: [{template_id, parent_template_id,
linked, binding_id, preview}]` (each child's own preview); the bind creates one child binding per included template
(`parent_link_id` set) with the parent's params that the child declares (validated by the child's rules: an error
is `422` at `["body","params",<key>]`, "included template "x": ..."), and answers `includes: [{template_id,
parent_template_id, binding_id, linked}]`. A child already bound on its own is kept (`linked: "own"`).
`DELETE /api/bindings/{id}` of a parent is refused with `409 has_child_links` (use the unlink with its preview).
An upgrade preview (`GET /api/bindings/{id}/upgrade`) of a parent whose new version changes its includes adds
`includes_added` / `includes_removed` (and is then not `only_adds`, so it is never applied automatically); the
upgrade binds the added ones as child bindings and pauses (keeps) the child bindings of removed ones.

`resource_type` = `tgw_attachment` | `tgw` | `nat_gateway` | `instance` | `vpn_connection` ([1.11]), `account_id`,
`resource_id`, `location` optional; channel `available`); it exists only while `cloud_inventory` is ON, as in 1.10.
Nothing creates such a sensor by itself; an admin adds it to a device. For a `vpn_connection` the status follows the
connection's state (`available` = up) and the message adds the tunnels that are up (`… : available (tunnels up: 1
of 2)`); the tunnels' UP / DOWN alone does not change the status.

### VPN connections in the inventory ([1.11], H12)

The inventory reads site-to-site VPN connections with `ec2:DescribeVpnConnections` (read-only; the call takes no
`MaxResults` / `NextToken`, so it is sent once per region and is never truncated by `cloud_inventory_max_pages`).
New resource type `vpn_connection` in `/api/cloud/resources`, `/changes` and the account status `counts`
(`type` filter included): `parent_id` = its transit gateway, else its virtual private gateway; `network` /
`vpc_id` `null`; `state` = the connection's state (`pending` / `available` / `deleting` / `deleted`); `data`:

```json
{"vpn_type": "ipsec.1", "category": "VPN", "customer_gateway_id": "cgw-…", "vpn_gateway_id": "vgw-…",
 "transit_gateway_id": null, "static_routes_only": false, "outside_ip_type": "PublicIpv4",
 "tunnels": [{"outside_ip": "198.51.100.10", "status": "UP"}, {"outside_ip": "198.51.100.20", "status": "DOWN"}]}
```

A tunnel's change of status is an `updated` change with `tunnels` keyed by `outside_ip` (`{"added": […],
"removed": […]}`). The answer of `DescribeVpnConnections` also carries the tunnels' pre-shared keys and the customer
gateway configuration: they are dropped while reading and never stored, logged or answered. The call refused alone
is reported like every inventory call, by its name (`status.regions.<region>.errors` =
`{"ec2:DescribeVpnConnections": "UnauthorizedOperation"}`; the account Test warns `missing:ec2:DescribeVpnConnections`);
the other types are refreshed and the stored VPN rows stay unchanged. The rendered inventory policy (`GET` /
`POST /api/cloud/policy` `for: inventory`) lists the action. VPN connections are not drawn on the map
(graph node kind `gateway` reserved); they are listed and searched.


## [1.11 F] Message codes

The system's own sensor status messages and event texts are stored in English, as before: `status_message`
and `Event.message` are unchanged for every client, notification and export. Since 1.11 an answer that
carries such a text also carries its **stable code**, so the UI shows it in the viewer's language (en / he):

```ts
type MessageCode = { code: string; params?: Record<string, string | number | MessageCode[]> };
```

- `Sensor.status_message_code` (`GET /api/sensors`, `/api/sensors/{id}`, the tree, `GET /api/groups/…`,
  the WebSocket `sensor.update`, the template "replaces" rows, dashboard value / gauge widgets);
- `Event.message_code` (`GET /api/events`, the device and sensor event lists) and `message_code` on the
  device timeline's event items (`GET /api/devices/{id}/timeline`);
- `message_code` on the home map's problem rows, dashboard status lists, tables, selectors and copies,
  and the infrastructure object widgets.

The key is **absent** when the message is not a system text (a check's own result such as "Timed out",
or a target's own error): a network-only answer is exactly as in 1.10. The code is read back from the
stored text when the answer is built (`netmon/services/status_codes.py`), so rows written by 1.10 or before
show in Hebrew too; nothing is migrated. A text that names a sensor type (the 32-bit counter note, the
blocked re-point, the cloud resource state) is coded only for that type. The UI uses the code only while its
English rendering equals the shown message (a live update that changes the message first shows the message
as it is). Codes (en text = the stored text; `{x}` = a parameter):

- `sync_missing`: No longer present on the device
- `sync_back`: Present on the device again
- `apply_gone`: No longer present on the device: paused
- `apply_back`: Present on the device again: resumed
- `include_gone`: No longer included by its parent template: paused
- `include_back`: Included by its parent template again: resumed
- `area_switch_removed`: Paused: the area switch was removed in 1.11. Resume to collect
- `binding_paused`: Template binding paused
- `cmdlets_off`: Management cmdlets are off
- `collector_off`: {collector} collector is off (Settings › Features)
- `cluster_no_members`: No data yet: the cluster has no enabled member node to collect through
- `condition_off`: Condition turned off
- `if_wrap32`: 32-bit counters wrap faster than the poll interval at this speed, so no traffic rate is shown; use SNMP v2c/v3 (64-bit counters) or a shorter interval
- `if_repoint_blocked`: Interface {name} is now ifIndex {new} on the device, but another sensor of the template link holds that ifIndex: this sensor stays on ifIndex {old} (no value until the other sensor moves or interface discovery re-points them)
- `cloud_inventory_off`: The cloud inventory is OFF: no state to show
- `cloud_unknown_type`: {provider} {type}: not a resource with a known state
- `cloud_not_in_inventory`: {resource} is not in the cloud inventory of account {account}
- `cloud_deleted`: {resource} was deleted
- `cloud_not_found`: {resource} was not found in cloud account {account} (any row: no type)
- `cloud_deleted_gone`: {label} was deleted: no longer in cloud account {account} (any row: no type)
- `cloud_deleting`: {label}: {state} (deleted or being deleted in cloud account {account}) (any row: no type)
- `cloud_state_tunnels_stale`: {label}: {state} (tunnels up: {up} of {total}) (may be out of date: the last inventory refresh could not read {noun}s)
- `cloud_state_stale`: {label}: {state} (may be out of date: the last inventory refresh could not read {noun}s)
- `cloud_state_tunnels`: {label}: {state} (tunnels up: {up} of {total})
- `cloud_state`: {label}: {state}
- `events_off`: Event alerts are turned off
- `flap_off`: Port flapping detection is turned off
- `cleared_by_admin`: Cleared by admin
- `idle_trap`: Receiving traps
- `idle_syslog`: Receiving syslog
- `idle_port_flap`: No flapping ports
- `idle_config_backup`: Configuration backup OK
- `idle_new_mac`: No new devices
- `config_backup_off`: Configuration backup is turned off
- `newdev_off`: New-device alerts are turned off
- `sync_summary`: Template {template} on {device}: {parts}
- `part_renumbered`: {count} renumbered by the device (same sensor, new ifIndex)
- `part_added`: {count} added
- `part_missing`: {count} no longer present (paused)
- `part_back`: {count} present again
- `part_moved`: {count} followed their renumbered row ({names})
- `interfaces_summary`: Interfaces of template {template} on {device}: {parts}
- `include_summary`: Template {template} on {device}: {parts}
- `part_not_included`: {template} is no longer included: {count} sensors paused and kept
- `part_included_again`: {template} is included again: {count} sensors resumed
- `upgrade_links` (kind `system`): Upgrade to {version}: {total} template links ({device_templates} device templates, {service_templates} service templates), {standalone} template sensors stay standalone, {paused} links paused. Nothing was started or stopped. Admins: see the upgrade report.
- `upgrade_kinds` (kind `system`): Upgrade to {version}: {count} devices have a device kind that could not be decided (their discovered class and their server kind disagree); they show as unknown until a kind is chosen. Nothing was started or stopped. Admins: see the upgrade report.
- `upgrade_protections` (kind `system`): Upgrade to {version}: the protections were merged (13 -> 8). {count} areas keep the setting they had because it was turned off: {areas}. Nothing was started or stopped. Admins: see Settings > Protections.
- **[1.11 F] the cloud layer's events** (kind `system`; the templates, en and he, are written once in
  `netmon/cloud/texts.py`, and the frontend's catalogue is checked against them in both languages):
  `cloud_gone_paused`, `cloud_gone_kept`, `cloud_gone`, `cloud_back_paused`, `cloud_back` ("Cloud {cloud_type} {id}
  is no longer in the inventory…"; `cloud_type` is a name the UI translates, `statusMessages.cloudType.*`);
  `flow_source_ok`, `flow_source_error`, `flow_source_warning`, `flow_raw_budget`, `flow_raw_error` and
  `flow_limit` ("Flow-log source '{name}' {parts}. Raise {key} ({value}).", whose one part is a `flow_limit_*`
  code: `vpcs`, `enis`, `keys`, `partitions`, `list_pages`, `object_mb`, `lookback`, `decompressed_mb`,
  `cwl_pages`, `cwl_tail`). The `flow_*` codes are present **only while `cloud_traffic` is ON**: with it OFF those
  events read exactly as before (they can exist from an earlier run). The flow-log source Test's successful steps
  carry `detail_l10n` (`{en, he}`) as the cloud Tests do.
- `upgrade_holds_both` / `upgrade_holds_links` / `upgrade_holds_sensors` (kind `system`): Upgrade to {version}: the area switches were removed. {links} template links and {sensors} detached sensors / {links} template links / {sensors} detached sensors on {device} collected nothing in 1.10 (their area was off) and stay paused. Resume them to collect.

`sync_summary`, `interfaces_summary` (kind `infra_sync`) and `include_summary` (kind `system`) carry
`params.parts`: a list of `part_*` codes, joined with ", " (`include_summary`: "; "). A summary with any part
that is not in the list gets no code. The `upgrade_*` codes are the upgrade's own events (migrations 0050,
0051, 0053, written once); the UI links `upgrade_links` / `upgrade_kinds` to the upgrade report page
(`/upgrade-report`, admins) and `upgrade_protections` to the protections on Settings › Features. `resource_type` and `collector` are names the UI translates too
(`statusMessages.cloudNoun.*`, `statusMessages.collectorName.*`). The en / he texts are
`frontend/src/i18n/locales/{en,he}.json` `statusMessages`; a backend test checks that the English equals the
server's text for every code.

## [1.11 stage E] Server and hardware collectors (Hyper-V, Linux, Redfish, IPMI)

Design: docs/design-1.11.md §13. **No migration.** Four schema-2 templates on stage B's sensor-per-service model,
each behind its own switch nested under one parent switch; every switch is OFF on a fresh install and after the
upgrade. **With every new switch OFF every answer below is exactly stage I's** (the new feature names appear in
`/api/settings/public` `features` and in `GET /api/settings` as `false`, like every OFF toggle).

### Features (owner question E-Q1)

| Setting key | `features.<name>` | Parent | Template | Source / kind |
|---|---|---|---|---|
| `feature_server_collectors_enabled` | `server_collectors` | — | — | — |
| `feature_hyperv_enabled` | `hyperv` | `server_collectors` | `hyperv_host` | `winrm` (existing kinds `wmi_class`, `perf_counter`, `service_state`) |
| `feature_linux_ssh_enabled` | `linux_ssh` | `server_collectors` | `linux_server` | `ssh`, kind `ssh_read` |
| `feature_redfish_enabled` | `redfish` | `server_collectors` | `redfish_bmc` | `redfish`, kind `redfish_get` |
| `feature_ipmi_enabled` | `ipmi` | `server_collectors` | `ipmi_bmc` | `ipmi`, kind `ipmi_read` |

A collector is ON only when its switch **and** the parent are ON: `/api/settings/public` reports a child `true` only
then (the stored child value is kept while the parent is OFF, as with the other nested switches). While a collector
is OFF:

- `GET /api/device-templates` does not list its template; `POST /api/bindings` (and a companion of an apply) with it →
  `409 feature_disabled`, `details: [{"feature": "server_collectors"}, {"feature": "<child>"}]` while the parent is
  OFF, `[{"feature": "<child>"}]` while only the child is.
- an existing link is kept (nothing deleted); its sensors read `unknown` with the status message
  `"<Label> collector is off (Settings › Features)"` (`Hyper-V`, `Linux`, `Redfish`, `IPMI`) and nothing is sent to
  the device. Switching it ON again replans at once.
- `ipmi` only: the credential kind `ipmi` is not offered (`GET /api/devices|groups/{id}/node-credentials` lists no
  `ipmi` entry; `POST /api/connection-profiles` kind `ipmi`, `PUT …/node-credentials/ipmi` and
  `POST /api/connection-profiles[/{id}]/test` kind `ipmi` → `409 feature_disabled`). Stored `ipmi` profiles stay
  readable and deletable.

### Read-only, enforced in code

| Kind | A query names | Allowed on the wire | Refused (before anything is sent; tested) |
|---|---|---|---|
| `ssh_read` | `command`: a catalog id — `loadavg`, `meminfo`, `cpu` (two reads `sample_s` apart, 0.2–10, default 1), `uptime`, `os_release`, `kernel`, `df`, `netdev`, `failed_units` | exactly the catalog's argv (`cat /proc/…`, `cat /etc/os-release`, `df -P -k`, `systemctl list-units --state=failed --no-legend --plain --no-pager`); exec channel, no shell, no PTY, no agent / X11 / port forwarding | any other argv, a command line, `;` `|` `&` `$(` `` ` ``, `reboot`, `rm`, `systemctl restart` … (`CommandRefused`) |
| `redfish_get` | `resource`: `systems`, `managers`, `temperatures`, `fans`, `power_supplies`, `power_control` | `GET` only, paths under `/redfish/v1` of the BMC's own origin (DMTF standard paths; `Thermal` / `Power` with `ThermalSubsystem`, `PowerSubsystem`, `Sensors`, `EnvironmentMetrics` as generic fallbacks) | any other method (`MethodRefused`), a path outside `/redfish/v1`, `..`, a query string, another origin; redirects are not followed |
| `ipmi_read` | `command`: `sdr` (with optional `sensor_kind`), `chassis`, `fru`, `mc` | `ipmitool -I lanplus -L USER` + exactly `sdr elist full`, `chassis status`, `fru print 0`, `mc info` | `chassis power …`, `chassis bootdev`, `raw`, `set`, `user`, `lan set`, `sol` … (`CommandRefused`); cipher suite 0 / 1 / anything outside 3, 8, 12, 17; a host that starts with `-` |

The IPMI password reaches ipmitool through its environment (`-E`, `IPMI_PASSWORD`), never the command line.
[1.11] Without `ipmitool` (a native Windows install; setting `infra_ipmi_backend`) the built-in pyghmi client runs the
same four reads over RMCP+ at privilege level USER and returns the same rows: it sends only the IPMI requests of the
read (`mc`: Get Device ID; `chassis`: Get Chassis Status; `fru`: Get FRU Inventory Area Info, Read FRU Data; `sdr`:
Get SDR Repository Info, Reserve SDR Repository, Get SDR, Get Sensor Reading), cipher suites 3 and 17 only (8 / 12
need ipmitool: `error`). The kind is `not_installed` only when neither client is available.
Hyper-V uses the existing WS-Man client (Identify / Enumerate / Pull / Release; no method call).

### Credentials (stage G's one list)

| Collector | Kind | Resolution |
|---|---|---|
| Hyper-V | `winrm` (existing) | as every WinRM link |
| Linux | `ssh` (existing: the config backup's profile kind and the device's / group's `ssh_credentials`) | device → group chain of the SSH credential; key (default) or password, sealed |
| Redfish | `http_api` (existing) | basic login, or the bearer token sent as `X-Auth-Token` (a Redfish session token); TLS verify or a pin |
| IPMI | **`ipmi` (new, node table)** | device → group → profile, as every node kind |

`ipmi` credential (`ConnectionProfile.credentials` / node-credential `credentials`):

```json
{"username": "monitor", "password": null, "password_set": true, "port": 623, "cipher_suite": 17,
 "credentials_unreadable": false}
```

Input: `username` (required, ≤ 16), `password` (write-only, ≤ 20; omitted / `null` keep; required for a new one;
`""` → `422`), `port` (1–65535, default 623), `cipher_suite` (`3 | 8 | 12 | 17`, default 17; `0` → `422`). The
password is never in an answer, an audit row or a log.

Linux host key: the same `ssh_host_keys` row the config backup pins (first use pins; a changed key is refused
before login, the row turns `changed` and one system event "SSH host key of <device> changed" is written). A
collection with no pin context never connects (`host_key_unknown`). Reading, accepting and resetting the key work
while config backup **or** the Linux collector is ON (`409 feature_disabled` with both OFF, as before):

- `GET /api/devices/{id}/ssh-host-key` (viewer, new) → `{"host_key": HostKey | null}` (the config backup's
  `HostKey` shape: algorithm, fingerprint, state, pinned_at, presented_*, changed_at, accepted_by; never a secret).
- `POST /api/devices/{id}/config/host-key/accept` and `DELETE /api/devices/{id}/config/host-key` (admin,
  existing) — unchanged bodies; the gate is widened from `config_backup` to `config_backup` or `linux_ssh`.

The device page shows the card while the Linux collector is ON and config backup is OFF (with config backup ON the
Config tab has it).

### Connection test: kind `ipmi`

`POST /api/connection-profiles/test` (`{"kind": "ipmi", "host" | "device_id", "port"?, "credentials": {…}}`) and
`POST /api/connection-profiles/{id}/test` (unsaved edits merged): one `mc info`, nothing stored:

```json
{"ok": true, "kind": "ipmi", "host": "10.0.0.5", "port": 623, "ms": 180,
 "steps": [{"step": "auth", "ok": true, "detail": "IPMI 2.0, firmware 1.2", "ms": 180}],
 "bmc": {"firmware": "1.2", "ipmi_version": "2.0", "manufacturer_id": "…", "manufacturer": "…", "product_id": "…"}}
```

A failure → `502 ipmi_error`, `details: [{"step": "auth", "steps": [...]}]` (never the password).

### Settings (bounds; defaults and reasons in `services/settings.py` `SERVERS_LIMITS`)

| Key | Default | Range | Reason |
|---|---|---|---|
| `infra_ssh_connect_timeout_s` | 15 | 1–600 | an SSH login (TCP, key exchange, auth) |
| `infra_ssh_command_timeout_s` | 30 | 1–3600 | one catalog command |
| `infra_redfish_timeout_s` | 15 | 1–600 | one Redfish GET |
| `infra_redfish_max_members` | 256 | 1–100000 | members followed per collection (the rest counted as skipped) |
| `infra_ipmi_timeout_s` | 10 | 1–600 | ipmitool `-N`; the built-in client's budget per read is this × (retries + 1) + 5 s |
| `infra_ipmi_retries` | 1 | 0–10 | ipmitool `-R`; the built-in client repeats an unanswered read |
| `infra_ipmi_max_processes` | 4 | 1–256 | IPMI reads at a time (ipmitool processes or built-in client threads) |
| `infra_ipmi_backend` | `auto` | `auto` \| `ipmitool` \| `pyghmi` | [1.11] the IPMI client: `auto` = ipmitool when it is on the PATH, else the built-in client (string; `SERVERS_OTHER`) |

Concurrency per device stays `infra_sessions_per_target`; intervals are each query's `interval_s`; answer sizes
`infra_response_max_bytes`.

### Connection health

Every collector writes `infra_collection_state` per (device, source): `GET /api/connection-health` `infra` rows
gain sources `ssh`, `redfish`, `ipmi` (Hyper-V is `winrm`). A Linux link's credential reads
`{"kind": "manual", "name": null}` for the device's / group's own SSH credential, the profile's name otherwise.
