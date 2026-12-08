// [infra-S5] SQL Server: the types and endpoints of the application line's first slice (docs/api.md
// § [infra-S5], data-model § [infra-S5], architecture § IT.10). Paths and fields as the contract;
// nothing invented. Every endpoint needs the `infra_applications` feature (OFF → 409
// feature_disabled): callers only ask while it is ON. NL-3: no answer carries a statement's text or a
// password, so nothing here has a field for one (queries are named by id).
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState } from './infra';
import type { SetCap } from './infraStorage';
import type { PrivilegeReport } from './infraVsphere';

/** The node-table kind (data-model § [infra-S5] Credential kind `db`). */
export const DB = 'db';
/** The feature that offers it. */
export const SQL_FEATURE = 'infra_applications';

/** architecture § IT.10.4; `sql` (a SQL Server login) is listed first. */
export const DB_AUTHS = ['sql', 'kerberos', 'ntlm', 'service_identity'] as const;
export type DbAuth = (typeof DB_AUTHS)[number];
/** `mandatory` only: `strict` (TDS 8) → `422 strict_not_supported`; there is no "off". */
export type DbEncrypt = 'mandatory' | 'strict';
export const DB_PORT = 1433;

// ---------------------------------------------------------------------------------------------
// S5-F1: the `db` credential kind and its connection test
// ---------------------------------------------------------------------------------------------

/** The stored form as the API returns it: the password always null; `password_set` says one is stored. */
export type DbCredentials = {
  auth: DbAuth;
  username: string | null;
  password: null;
  password_set: boolean;
  realm: string | null;
  kdc: string[] | null;
  spn_host: string | null;
  port: number | null;
  instance: string | null;
  use_browser: boolean;
  encrypt: DbEncrypt;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
  /** `kdc_required_with_sso` (Kerberos, as S3), `browser_ignored` (a port and the Browser: the port wins) */
  warnings?: string[];
};
/** Request form: `password` omitted / null keeps the stored one, "" clears it, a string replaces it. */
export type DbCredentialsInput = {
  auth: DbAuth;
  username: string | null;
  password?: string | null;
  realm: string | null;
  kdc: string[] | null;
  spn_host: string | null;
  port: number | null;
  instance: string | null;
  use_browser: boolean;
  encrypt: DbEncrypt;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type DbTestStep = {
  step: 'resolve' | 'connect' | 'tls' | 'login' | 'about' | 'privileges' | string;
  ok: boolean;
  detail: string;
  ms: number;
};
export type DbTestInput = ({ device_id: number } | { host: string }) & {
  port?: number;
  instance?: string;
};

export type SqlAbout = {
  product_version: string;
  product_level: string | null;
  edition: string;
  /** 2 Standard, 3 Enterprise / Developer, 4 Express, 5 / 8 Azure */
  engine_edition: number;
  host_os: 'Windows' | 'Linux' | null;
  instance_name: string | null;
  clustered: boolean;
  hadr: boolean;
  encryption: DbEncrypt;
};
export type DbTestResult = {
  ok: true;
  kind: 'db';
  host: string;
  port: number;
  ms: number;
  steps: DbTestStep[];
  about: SqlAbout | null;
  privileges: PrivilegeReport;
  certificate_sha256: string | null;
  address_tried: number;
};
/** api.md § [infra-S5] reason codes of a failed test (and of `SqlPreview.about_error`). */
export const DB_REASONS = [
  'encryption_required',
  'strict_not_supported',
  'routing_refused',
  'tls',
  'login_failed',
  'kdc_required_with_sso',
  'ntlm_disabled',
  'browser_no_answer',
  'instance_not_found',
  'refused',
  'unreachable',
  'timeout',
  'not_installed',
] as const;
export type DbReason = (typeof DB_REASONS)[number];
/** `details[0]` of a `502 db_error`. */
export type DbTestFailure = {
  step?: string;
  steps?: DbTestStep[];
  certificate_sha256?: string | null;
  reason?: DbReason | string | null;
  message_l10n?: L10n | null;
};

export const dbCredApi = {
  /** a saved profile (unsaved edits merged over it, nothing stored) */
  testProfile: (id: number, body: DbTestInput & { credentials?: Partial<DbCredentialsInput> }) =>
    api.post<DbTestResult>(`/connection-profiles/${id}/test`, body),
  /** credentials not saved anywhere */
  testCredentials: (body: DbTestInput & { credentials: DbCredentialsInput }) =>
    api.post<DbTestResult>('/connection-profiles/test', { kind: DB, ...body }),
};

// ---------------------------------------------------------------------------------------------
// S5-F2…F4: bind block, instance card, AG device (api.md § [infra-S5] Types / Endpoints)
// ---------------------------------------------------------------------------------------------

export type SqlTopology = 'standalone' | 'fci' | 'ag_replica' | 'fci_ag';
export type SqlAboutError = {
  step: 'resolve' | 'connect' | 'tls' | 'login' | 'about';
  reason: string | null;
  message_l10n: L10n;
};
export type SqlSetCount = {
  rows: number;
  with_sensor: number;
  capped: boolean;
  cap: SetCap | null;
};
export type SqlAgOffer = { ag: string; listener: string | null; device_id: number | null };
export type SqlPreview = {
  about: SqlAbout | null;
  about_error: SqlAboutError | null;
  topology: SqlTopology | null;
  privileges: PrivilegeReport;
  ag_offers: SqlAgOffer[];
  counts: Record<string, SqlSetCount>;
};
/** The `sql` part of the bind apply body (omitted / {} = no acceptance). */
export type SqlBindBody = { accept_risk_digest?: string };

export type SqlRisk = {
  accepted: boolean;
  accepted_at: string | null;
  accepted_by: string | null;
  digest: string | null;
  current: boolean;
};
export type SqlSource = {
  binding_id: number;
  device_id: number;
  device_name: string;
  about: SqlAbout | null;
  version_status: Binding['version_status'];
  support: Binding['support'];
  topology: SqlTopology | null;
  /** from the S4 cluster binding (null without one) */
  fci_owner_node: string | null;
  privileges: PrivilegeReport;
  risk: SqlRisk;
  ag: { ag: string; device_id: number | null; listener: string | null }[];
  stale: boolean;
  collection: CollectionState | null;
};

/** `engine_edition` 4 = Express: no SQL Server Agent (no jobs to read). */
export const isExpress = (a: SqlAbout | null | undefined) => a?.engine_edition === 4;
/** `engine_edition` 5 / 8 = Azure SQL: out of scope, best effort (architecture § IT.10.10). */
export const isAzure = (a: SqlAbout | null | undefined) =>
  a?.engine_edition === 5 || a?.engine_edition === 8;

/** [infra-S5] owner item 40: the setting of the rights check's skip rule (RE2, "" = none). */
export const SQL_PRIVILEGE_SKIP_KEY = 'infra_sql_privilege_skip_dbs';
/** ≤ 200 characters (data-model § [infra-S5] Settings keys) */
export const SQL_PRIVILEGE_SKIP_MAX = 200;

/**
 * [infra-S5] owner item 40: the report's note `databases_skipped: <count>` (the databases the rule
 * kept the rights check out of; a count, never names), else null (no note, or an older server).
 */
export function databasesSkippedOf(p: { notes?: unknown }): number | null {
  const n = Array.isArray(p.notes) ? p.notes : [];
  for (const x of n) {
    const m = typeof x === 'string' ? /^databases_skipped: (\d+)$/.exec(x) : null;
    if (m) return Number(m[1]);
  }
  return null;
}

export const qkSql = {
  all: ['infra', 'sql'] as const,
  list: (q: object) => ['infra', 'sql', 'list', q] as const,
  source: (bindingId: number) => ['infra', 'sql', 'source', bindingId] as const,
};

const src = (b: number) => `/infra/sql/${b}`;
export const sqlApi = {
  list: (q: { q?: string; cursor?: string; limit?: number; state?: string }) =>
    api.get<{ items: SqlSource[]; next_cursor: string | null }>('/infra/sql', q),
  source: (b: number) => api.get<SqlSource>(src(b)),
  checkPrivileges: (b: number) => api.post<SqlSource>(`${src(b)}/privileges/check`),
  acceptRisk: (b: number, digest: string) =>
    api.post<SqlSource>(`${src(b)}/privileges/accept`, { digest, confirm: 'accept_risk' }),
  withdrawRisk: (b: number) => api.del<SqlSource>(`${src(b)}/privileges/accept`),
  /** item 22: the AG service device (host defaults to the listener DNS name) */
  agDevice: (b: number, ag: string, body: { group_id: number; host?: string }) =>
    api.post<{ device_id: number; linked_replicas: number }>(
      `${src(b)}/ag/${encodeURIComponent(ag)}/device`,
      body,
    ),
};

/**
 * `Sensor.binding` of a binding sensor (api.md § [infra-S3] reading S3-F3: `kind`, `sensor_key`,
 * `instance_key`, `item_id`), read by the instance card to find its rollups and database sensors.
 */
export type SensorBinding = {
  id: number;
  template_id: string;
  kind?: 'sensor' | 'instance' | 'rollup';
  sensor_key?: string;
  instance_key?: string | null;
  item_id?: string | null;
};
/** The `mssql_instance` sensor ids the card summarises (data-model § [infra-S5] Sets). */
export const SQL_SENSOR = {
  databases: 'databases',
  jobsFailed: 'jobs_failed',
  blocked: 'blocked_sessions',
} as const;
export const SQL_BACKUP_CHANNELS = ['full_backup_age_h', 'log_backup_age_h'] as const;
