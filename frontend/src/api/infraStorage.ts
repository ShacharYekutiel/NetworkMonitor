// [infra-S2] NetApp ONTAP: the types and endpoints of the storage line (docs/api.md § [infra-S2],
// data-model § [infra-S2]). Paths and fields as the contract; nothing invented. Every endpoint needs
// the `infra_storage` feature (OFF → 409 feature_disabled): callers only ask while it is ON.
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState } from './infra';
import type { PrivilegeReport } from './infraVsphere';

/** The node-table kind (data-model § [infra-S2] Credential kind `storage_api`). */
export const STORAGE_API = 'storage_api';

/** Informational codes of a privilege report that never block (owner list decision 5). */
/** [infra-S3] adds `uac_filtered` (a local administrator whose remote token UAC filters). */
/** [infra-S4] the cluster access notes (IT.9.5): the cluster's security settings unreadable, or a */
/** group (not the account by name) with full cluster access. */
/** [infra-S5] owner item 58: the login's SQL Agent role also lets it create its own jobs. */
/** [infra-owner] SQL Server's per-database notes (`sql/privileges.py`), shown since this round: */
/** `databases_skipped: <count>` (owner item 40), `database_unreadable: <db>`, */
/** `database_not_checked: <db>` and `databases_unreadable` (the database list refused). */
/** owner (Server 2025): `services_denied` (the Service Control Manager refuses the service list) and */
/** `services_start_mode_unknown: <service>` (listed without a start mode), WinRM, warnings. */
export const PRIVILEGE_NOTES = [
  'broad_read',
  'uac_filtered',
  'cluster_access_unknown',
  'cluster_access_via_group_unknown',
  'agent_own_jobs',
  'databases_skipped',
  'database_unreadable',
  'database_not_checked',
  'databases_unreadable',
  'services_denied',
  'services_start_mode_unknown',
] as const;
export type PrivilegeNote = (typeof PRIVILEGE_NOTES)[number];

/**
 * How a note is shown. Information: nothing is unknown that the admin did not choose (a wider
 * read role, the item-40 skip rule, the Agent role). Warning: the check could not see part of
 * the account's rights (a database it could not read or enter, the database list refused), so
 * an excess right may be missing from the report, as with the `unknown` state. Never a block.
 */
export const PRIVILEGE_NOTE_TONE: Record<PrivilegeNote, 'info' | 'warning'> = {
  broad_read: 'info',
  uac_filtered: 'info',
  cluster_access_unknown: 'info',
  cluster_access_via_group_unknown: 'info',
  agent_own_jobs: 'info',
  databases_skipped: 'info',
  database_unreadable: 'warning',
  database_not_checked: 'warning',
  databases_unreadable: 'warning',
  services_denied: 'warning',
  services_start_mode_unknown: 'warning',
};

/** Names shown per note (the report's entity limit, `excess[].entities` ≤ 5); the rest counted. */
export const PRIVILEGE_NOTE_NAMES_MAX = 5;

/** One note this build knows, with the data its entries carry (`<code>: <value>`), in order. */
export type PrivilegeNoteItem = { note: PrivilegeNote; values: string[] };

/** The notes of a report this build knows, one item per code (absent on a vSphere report of an older server). */
export function privilegeNoteItemsOf(p: PrivilegeReport): PrivilegeNoteItem[] {
  const n = (p as { notes?: unknown }).notes;
  const out = new Map<PrivilegeNote, string[]>();
  for (const x of Array.isArray(n) ? n : []) {
    if (typeof x !== 'string') continue;
    const i = x.indexOf(': ');
    const code = i < 0 ? x : x.slice(0, i);
    if (!(PRIVILEGE_NOTES as readonly string[]).includes(code)) continue;
    const values = out.get(code as PrivilegeNote) ?? [];
    if (i >= 0) values.push(x.slice(i + 2));
    out.set(code as PrivilegeNote, values);
  }
  return [...out].map(([note, values]) => ({ note, values }));
}

/** The note codes of a report this build knows. */
export function privilegeNotesOf(p: PrivilegeReport): PrivilegeNote[] {
  return privilegeNoteItemsOf(p).map((x) => x.note);
}

// ---------------------------------------------------------------------------------------------
// S2-F1: the `storage_api` credential kind and its connection test
// ---------------------------------------------------------------------------------------------

/** The stored form as the API returns it: the password is always null, `password_set` says one is stored. */
export type StorageCredentials = {
  auth: 'basic';
  username: string | null;
  password: null;
  password_set: boolean;
  port: number;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
};
/** Request form: the password omitted / null keeps the stored one, "" clears it, a string replaces it. */
export type StorageCredentialsInput = {
  auth: 'basic';
  username: string;
  password?: string | null;
  port?: number;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type StorageTestStep = {
  step: 'connect' | 'tls' | 'auth' | 'about' | 'privileges' | string;
  ok: boolean;
  detail: string;
  ms: number;
};
export type StorageTestInput = ({ device_id: number } | { host: string }) & { port?: number };
export type StorageAbout = {
  product: 'ONTAP' | string;
  version: string;
  cluster_name: string;
  cluster_uuid: string;
};
export type AccountScope = 'cluster' | 'svm';
export type StorageTestResult = {
  ok: true;
  kind: 'storage_api';
  host: string;
  port: number;
  ms: number;
  steps: StorageTestStep[];
  about: StorageAbout | null;
  account: { scope: AccountScope | null; svm: string | null };
  privileges: PrivilegeReport;
  certificate_sha256: string | null;
};
/** Why a connection test (or the bind dry run's sign-in) failed (api.md § [infra-S2], c26d694). */
export const STORAGE_FAILURE_REASONS = [
  'rest_unavailable',
  'not_ontap',
  'auth_failed',
  'denied',
  'tls',
  'unreachable',
  'timeout',
] as const;
export type StorageFailureReason = (typeof STORAGE_FAILURE_REASONS)[number];

/** `details[0]` of a `502 storage_api_error`. */
export type StorageTestFailure = {
  step?: string;
  steps?: StorageTestStep[];
  certificate_sha256?: string | null;
  /** null when none applies; a value this build does not know is treated as null */
  reason?: StorageFailureReason | string | null;
  message_l10n?: L10n | null;
};

export const storageCredApi = {
  /** a saved profile (unsaved edits merged over it, nothing stored) */
  testProfile: (id: number, body: StorageTestInput & { credentials?: StorageCredentialsInput }) =>
    api.post<StorageTestResult>(`/connection-profiles/${id}/test`, body),
  /** credentials not saved anywhere */
  testCredentials: (body: StorageTestInput & { credentials: StorageCredentialsInput }) =>
    api.post<StorageTestResult>('/connection-profiles/test', { kind: STORAGE_API, ...body }),
};

// ---------------------------------------------------------------------------------------------
// S2-F2: the bind dialog's `storage` block (api.md § [infra-S2] `BindingPreview.storage`, apply body)
// ---------------------------------------------------------------------------------------------

/**
 * Which limit capped a set and what to raise (api.md § [infra-S2] `SetCap`): `set_max` — more
 * matching instances than the set's `max_instances` (only sensors are limited; raise the set's max up
 * to `ceiling`, then the setting); `query_rows` — the array answered more rows than
 * `infra_query_max_rows` (the list itself is incomplete).
 */
export type SetCap = {
  set: string;
  /** null in a dry run (nothing stored yet) */
  set_id: number | null;
  limit: 'set_max' | 'query_rows';
  matching: number | null;
  max_instances: number;
  ceiling: number;
  /** [infra-S5] or the setting a set's max follows (`max_setting`, e.g. `infra_sql_database_sensor_max`) */
  setting: 'infra_set_max_instances' | 'infra_query_max_rows' | (string & {});
};
export type StoragePreviewCount = {
  rows: number;
  with_sensor: number;
  capped: boolean;
  /** non-null exactly when capped */
  cap: SetCap | null;
};
export type StoragePreview = {
  /** null: no login */
  about: StorageAbout | null;
  /** why `about` is null — the connection test's reasons */
  about_error: {
    step: 'connect' | 'tls' | 'auth' | 'about' | string;
    reason: StorageFailureReason | string | null;
    message_l10n: L10n;
  } | null;
  account: { scope: AccountScope | null; svm: string | null; partial_text: L10n | null };
  privileges: PrivilegeReport;
  counts: Record<string, StoragePreviewCount>;
};
/** The `storage` part of the bind apply body (`dry_run: false`). */
export type StorageBindBody = { accept_risk_digest?: string };

// ---------------------------------------------------------------------------------------------
// S2-F3: the cluster card (`GET /api/infra/storage[/{binding_id}]`, privileges check / accept / withdraw)
// ---------------------------------------------------------------------------------------------

export type StorageSource = {
  binding_id: number;
  device_id: number;
  device_name: string;
  vendor: 'netapp' | string;
  cluster: { name: string | null; uuid: string | null; version: string | null };
  version_status: Binding['version_status'];
  support: Binding['support'];
  /** never the username or password */
  account: { scope: AccountScope | null; svm: string | null };
  privileges: PrivilegeReport;
  risk: {
    accepted: boolean;
    accepted_at: string | null;
    accepted_by: string | null;
    digest: string | null;
    current: boolean;
  };
  /** per set: nodes, aggregates, volumes, luns, disks, svms, ports, lifs, snapmirror */
  counts: Record<string, number>;
  /** sets whose last sync hit a limit ([] when none) */
  capped: SetCap[];
  /** feature OFF, collection not ok, or blocked */
  stale: boolean;
  /** the (device, "storage_api") state; may be "blocked"; null until the first collection
   *  (as `VsphereSource.collection`) */
  collection:
    (Omit<CollectionState, 'state'> & { state: CollectionState['state'] | 'blocked' }) | null;
};

/** The ONTAP sets in the contract's order (data-model § [infra-S2] Instance sets of `netapp_ontap`). */
export const STORAGE_SETS = [
  'nodes',
  'takeover', // ONTAP 9.12.1P5 round, finding 4: the two attributes-only node sets
  'node_health',
  'aggregates',
  'volumes',
  'luns',
  'disks',
  'svms',
  'ports',
  'lifs',
  'snapmirror',
] as const;

/** Every set of a counts map: the known ones in contract order, then any other the server sends. */
export function orderedSets(keys: Iterable<string>): string[] {
  const all = [...new Set(keys)];
  const known = STORAGE_SETS.filter((s) => all.includes(s)) as string[];
  return [...known, ...all.filter((k) => !known.includes(k)).sort()];
}

export const qkStorage = {
  all: ['infra', 'storage'] as const,
  sources: ['infra', 'storage', 'sources'] as const,
  source: (b: number) => ['infra', 'storage', 'source', b] as const,
};

const st = (b: number) => `/infra/storage/${b}`;
export const storageApi = {
  sources: () => api.get<{ items: StorageSource[] }>('/infra/storage'),
  source: (b: number) => api.get<StorageSource>(st(b)),
  checkPrivileges: (b: number) => api.post<StorageSource>(`${st(b)}/privileges/check`),
  acceptRisk: (b: number, digest: string) =>
    api.post<StorageSource>(`${st(b)}/privileges/accept`, { digest, confirm: 'accept_risk' }),
  withdrawRisk: (b: number) => api.del<StorageSource>(`${st(b)}/privileges/accept`),
};

/** [infra-F0] `PATCH /api/infra/sets/{id}` (admin): the set's own sensor limit. */
export const infraSetApi = {
  setMax: (setId: number, max_instances: number) =>
    api.patch<unknown>(`/infra/sets/${setId}`, { max_instances }),
};
