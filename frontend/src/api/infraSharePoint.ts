// [infra-S7] SharePoint Server: the types and endpoints of the slice (docs/api.md § [infra-S7],
// data-model § [infra-S7], architecture § IT.12). Paths and fields as the contract; nothing invented.
// Everything needs `infra_applications` (no new toggle); OFF → 409 feature_disabled, so callers only
// ask while it is ON. NL-1 / NL-3: the farm's web-application checks carry no credential and no
// answer carries a password, the registry `dsn` value, a response body or a header outside the
// allow-list — nothing here has a field for one.
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState } from './infra';
import type { SetCap } from './infraStorage';
import type { Status } from './types';

export const SHAREPOINT_FEATURE = 'infra_applications';
export const SHAREPOINT_FARM_TEMPLATE = 'sharepoint_farm';
export const SHAREPOINT_SERVER_TEMPLATE = 'sharepoint_server';
export const WINDOWS_SERVER_TEMPLATE = 'windows_server';
/** The SQL Server template whose bindings the farm's `sql_instances` param lists (S5). */
export const MSSQL_TEMPLATE = 'mssql_instance';

/** The farm's params (architecture § IT.12.7). */
export const WEB_APPS_PARAM = 'web_apps';
export const SQL_INSTANCES_PARAM = 'sql_instances';
export const CONTENT_DB_PATTERN_PARAM = 'content_db_pattern';

/** api.md: `add_by_name` ≤ 50 DNS names (bind body and members preview). */
export const ADD_BY_NAME_MAX = 50;
/** api.md: the members confirm takes ≤ 100 items. */
export const MEMBERS_MAX = 100;

/** The settings S7 shows beside its limits (architecture § IT.12.12) and their defaults. */
export const SP_SETTING = {
  webAppWarningMs: 'infra_sharepoint_web_app_warning_ms',
  webAppDownMs: 'infra_sharepoint_web_app_down_ms',
  memberRequestsMax: 'infra_each_member_requests_max',
  // [infra-S7] S7-F2: the farm card's limits
  certWarningDays: 'infra_sharepoint_cert_warning_days',
  certDownDays: 'infra_sharepoint_cert_down_days',
  contentDbWarningGb: 'infra_sharepoint_content_db_warning_gb',
  contentDbDownGb: 'infra_sharepoint_content_db_down_gb',
  healthWarning: 'infra_sharepoint_health_score_warning',
  healthDown: 'infra_sharepoint_health_score_down',
} as const;
export const SP_SETTING_DEFAULT: Record<string, number> = {
  infra_sharepoint_web_app_warning_ms: 2000,
  infra_sharepoint_web_app_down_ms: 10_000,
  infra_each_member_requests_max: 400,
  infra_sharepoint_cert_warning_days: 60,
  infra_sharepoint_cert_down_days: 14,
  infra_sharepoint_content_db_warning_gb: 200,
  /** 0 = no red */
  infra_sharepoint_content_db_down_gb: 0,
  /** crossed by `>` (architecture § IT.12.12): above 6 = 7–10 yellow, above 9 = 10 red */
  infra_sharepoint_health_score_warning: 6,
  infra_sharepoint_health_score_down: 9,
};

// ---------------------------------------------------------------------------------------------
// Types (api.md § [infra-S7] Types)
// ---------------------------------------------------------------------------------------------

export type SharePointServerRow = {
  device_id: number | null;
  name: string;
  farm_id: string | null;
  version: string | null;
  server_role: string | null;
  action: 'link' | 'create' | 'skip';
  source: 'farm_id' | 'by_name';
  /** ambiguous → skip + candidates */
  candidates: { device_id: number; name: string }[];
};

/** [1.11 stage D] a confirmed member of the farm (its `member_of` row), with its stored role */
export type SharePointMemberRow = {
  device_id: number;
  name: string;
  server_role: string | null;
  version: string | null;
};

export type SharePointProduct = 'se' | '2019' | '2016';

export type SharePointPreview = {
  seed: { device_id: number; name: string } | null;
  /** null: not readable → membership by hand only */
  farm_id: string | null;
  farm_id_note: 'unreadable' | 'not_present' | null;
  seed_error: {
    step: 'resolve' | 'connect' | 'tls' | 'auth' | 'read';
    reason: string | null;
    message_l10n: L10n;
  } | null;
  servers: SharePointServerRow[];
  version: {
    build: string | null;
    product: SharePointProduct | null;
    version_status: Binding['version_status'];
    support: Binding['support'];
  };
  /** with the pattern applied */
  sql_instances: { binding_id: number; label: string; content_dbs: number }[];
  /** requests per pass: `checks` all of them (farm + members + certificate), `member_checks` the
   *  member part, which `infra_each_member_requests_max` limits (bfdf4d4) */
  web_apps: { id: string; host: string; checks: number; member_checks: number }[];
  counts: Record<
    string,
    { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }
  >;
};

export type SharePointWebApp = {
  id: string;
  host: string;
  path: string;
  /** `SensorStatus` of api.md */
  status: Status | null;
  ms: number | null;
  health_score: number | null;
  sp_version: string | null;
  tls_ok: boolean | null;
  /** member names, reader-visible only */
  members_failing: string[];
  cert_days_left: number | null;
};

export type SharePointFarm = {
  binding_id: number;
  device_id: number;
  device_name: string;
  farm_id: string | null;
  version: SharePointPreview['version'];
  /** "2026-11" from builds.py (SE only) */
  build_released: string | null;
  /** owner item 37: shown only */
  build_older_than_12_months: boolean | null;
  builds: { build: string; servers: number }[];
  /** owner item 38: shown only */
  mixed_builds: boolean;
  members: {
    device_id: number;
    name: string;
    server_role: string | null;
    version: string | null;
    removed: boolean;
    collection: CollectionState | null;
  }[];
  member_notices: {
    server: string;
    device_id: number | null;
    change: 'new' | 'removed';
    at: string;
  }[];
  web_apps: SharePointWebApp[];
  sql_instances: { binding_id: number; label: string | null; missing: boolean }[];
  content_dbs: {
    count: number;
    hidden: number;
    over_warning: number;
    over_down: number;
    largest: { name: string; size_mb: number } | null;
  };
  problems: {
    services_stopped: number;
    app_pools_not_running: number;
    web_apps_down: number;
    member_checks_failing: number;
    certs_expiring: number;
    /** 47f919a: certificates with a wrong name, an untrusted chain, or expired */
    certs_invalid: number;
  };
  member_checks_capped: { checked: number; skipped: number } | null;
  stale: boolean;
  collection: CollectionState | null;
};

/** The `sharepoint` key of the bind body (`POST /api/devices/{id}/bindings`, `sharepoint_farm`). */
export type SharePointBindBody = {
  seed_device_id: number;
  add_by_name?: string[];
  /** a dry run sends one request per web application only with this (NL-2); never a credential */
  probe?: boolean;
};

export type SharePointMemberBind =
  typeof WINDOWS_SERVER_TEMPLATE | typeof SHAREPOINT_SERVER_TEMPLATE;
export type SharePointMemberItem = {
  server: string;
  action: 'link' | 'create' | 'skip';
  device_id?: number;
  group_id?: number;
  bind: SharePointMemberBind[];
};
export type SharePointMembersResult = {
  linked: number;
  created: number;
  bound: number;
  skipped: number;
};

// ---------------------------------------------------------------------------------------------
// Endpoints (api.md § [infra-S7] Endpoints)
// ---------------------------------------------------------------------------------------------

export const qkSharePoint = {
  all: ['infra', 'sharepoint'] as const,
  list: (q: object) => ['infra', 'sharepoint', 'list', q] as const,
  farm: (b: number) => ['infra', 'sharepoint', 'farm', b] as const,
  membersPreview: (b: number, names: string[]) =>
    ['infra', 'sharepoint', 'membersPreview', b, names] as const,
};

const farm = (b: number) => `/infra/sharepoint/${b}`;
// [1.11 stage D] H1: the list and farm reads are removed (404); the member routes stay.
export const sharePointApi = {
  /** stored `setup` rows only, no remote call; `add_by_name` is a repeatable query key */
  membersPreview: (b: number, addByName: string[] = []) =>
    api.get<{ items: SharePointServerRow[]; members: SharePointMemberRow[] }>(
      `${farm(b)}/members/preview`,
      {
        ...(addByName.length ? { add_by_name: addByName } : {}),
      },
    ),
  /** `addByName`: the typed names the preview was built with (ee1cc71); without them a typed
   *  name's `create` item is `422 unknown_server` */
  members: (b: number, items: SharePointMemberItem[], addByName: string[] = []) =>
    api.post<SharePointMembersResult>(`${farm(b)}/members`, {
      items,
      ...(addByName.length ? { add_by_name: addByName } : {}),
    }),
  removeMember: (b: number, deviceId: number) => api.del(`${farm(b)}/members/${deviceId}`),
};
