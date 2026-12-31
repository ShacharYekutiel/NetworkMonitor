// [infra-F0] Infrastructure foundations: the types and endpoints the device's server page uses
// (docs/api.md § [infra-F0]). Paths and fields as the contract; nothing invented.
import { api, buildUrl } from './client';
import type { L10n } from './dashboards';
import type { CredentialKind, CredentialMode, CredentialOrigin, NetHint, Status } from './types';
import type { VspherePreview, VsphereBindBody } from './infraVsphere';
import type { StorageBindBody, StoragePreview } from './infraStorage';
import type { WinrmBindBody, WinrmPreview } from './infraServers';
import type { ClusterBindBody, ClusterPreview } from './infraClusters';
import type { SqlBindBody, SqlPreview } from './infraSql';
import type { ExchangePreview } from './infraExchange';
import type { SharePointBindBody, SharePointPreview } from './infraSharePoint';

export const INFRA_KINDS = ['server', 'hypervisor', 'vm', 'storage', 'bmc', 'service'] as const;
export type InfraKind = (typeof INFRA_KINDS)[number];
/** The area toggles; a template's `requires.feature` names one of them. */
export const INFRA_AREAS = [
  'infra_servers',
  'infra_virtualization',
  'infra_storage',
  'infra_hardware',
  'infra_applications',
] as const;
export type InfraArea = (typeof INFRA_AREAS)[number];
/**
 * [1.11 stage D] the removed toggles (api.md § [1.11 stage D] "What is removed"): no setting key and
 * no API gate any more; a template's `requires.feature` may still name an area, which is always
 * available.
 */
export const RETIRED_INFRA_FEATURES = [...INFRA_AREAS, 'infra_mgmt_cmdlets'] as const;
/** [1.11 stage D] a feature name that is no switch any more (an area, or the cmdlets toggle). */
export function isRetiredInfraFeature(name: string | null | undefined): boolean {
  return !!name && (RETIRED_INFRA_FEATURES as readonly string[]).includes(name);
}

/** `Device.infra_kind` (api.md § [infra-F0] Type changes); the shared `Device` type is not widened. */
export function deviceInfraKind(d: object): InfraKind | null {
  const k = (d as { infra_kind?: unknown }).infra_kind;
  return typeof k === 'string' && (INFRA_KINDS as readonly string[]).includes(k)
    ? (k as InfraKind)
    : null;
}

export type QueryStatus =
  'ok' | 'denied' | 'not_present' | 'unsupported_version' | 'timeout' | 'error';
export type VersionStatus = 'supported' | 'best_effort' | 'newer' | 'unknown';

/** [infra-S1] S1 decision 6 (data-model § Support phases): vendor support phases. */
export const SUPPORT_PHASES = [
  'general',
  'mainstream',
  'extended',
  'technical_guidance',
  'limited',
  'self_service',
  'paid_esu',
] as const;
export type SupportPhase = (typeof SUPPORT_PHASES)[number];
/** `Binding.support` (api.md § [infra-S1] Type changes), computed at read time. */
export type BindingSupport = {
  range: string;
  phase: string | null;
  phase_ends: string | null;
  support_ends: string | null;
  ended: boolean;
  days_left: number | null;
  notice: boolean;
};
/** `ServiceTemplateListItem.support_phases` item. */
export type SupportPhaseRange = {
  range: string;
  phases: { phase: string; ends: string | null; counted: boolean }[];
  support_ends: string | null;
};

export type Binding = {
  id: number;
  device_id: number;
  template_id: string;
  template_name: L10n;
  template_version: number;
  template_source: 'builtin' | 'user';
  instance_key: string;
  params: Record<string, unknown>;
  state: 'active' | 'paused';
  feature_on: boolean;
  detected_version: string | null;
  /** 1547a29: values may be booleans (e.g. `{"cluster_member": true}`); an absent key = not determined yet */
  detected_facts: Record<string, string | boolean> | null;
  detected_at: string | null;
  version_status: VersionStatus | null;
  queries: {
    id: string;
    kind: string;
    variant: number | null;
    supported: boolean;
    verified: boolean;
    last_status: QueryStatus | null;
    last_message: string | null;
  }[];
  upgrade_available: number | null;
  /** [infra-S1] S1 decision 6: support facts at read time; absent on an older server */
  support?: BindingSupport | null;
  sensor_count: number;
  set_count: number;
  view_ids: string[];
  /**
   * [infra-S6] f6edc6b: a binding a confirm / promote created — "waiting" while its first version check
   * and collection are queued behind `infra_first_run_concurrency`, "running" from its version probe
   * until its first collection is asked; null otherwise (absent on an older server)
   */
  first_run?: 'waiting' | 'running' | null;
  /**
   * [1.11 stage D] "area_switch_removed": the upgrade paused this link because its area switch was
   * removed (it collected nothing in 1.10); any state change by an admin ends the hold. null / absent
   * otherwise
   */
  paused_reason?: 'area_switch_removed' | null;
  created_at: string;
  updated_at: string;
};

/**
 * An instance set (api.md § [infra-F0] `InstanceSet`), the fields the UI reads. `last_sync_result`:
 * `capped` = matching instances left without a sensor by the cap; [infra-S5] `limit_setting` = the
 * setting the max follows, present when that cap bit.
 */
export type InstanceSet = {
  id: number;
  binding_id: number;
  set_key: string;
  name: L10n;
  max_instances: number;
  capped: boolean;
  last_sync_at: string | null;
  last_sync_result: ({ capped?: number; limit_setting?: string } & Record<string, unknown>) | null;
  counts: { present: number; missing: number; monitored: number; ignored: number; new?: number };
  /** [ש5] last_sync_at + sync_interval_s; null = at the next collection */
  next_sync_at?: string | null;
};

/** A set of the dry-run preview (api.md § [infra-F0] BindingPreview, 9d279d5 / bd18a18). Invariants:
 * instances = with_sensor + capped + rows_only; rows = instances + Σ dropped. */
export type PreviewSet = {
  set: string;
  name: L10n;
  query: string;
  rows: number;
  dropped: { duplicate_key: number; missing_key: number; excluded: number };
  instances: number;
  with_sensor: number;
  capped: number;
  rows_only: number;
  max: number;
  max_clamped_from: number | null;
  sample: { key: string; label: string; will_monitor: boolean }[];
  /** [infra-S5] the setting the set's max follows (e.g. `infra_sql_database_sensor_max`) */
  max_setting?: string;
};

export type BindingPreview = {
  template_id: string;
  template_version: number;
  params: Record<string, unknown>;
  detected_version: string | null;
  version_status: Binding['version_status'];
  infra_kind_change: { from: InfraKind | null; to: InfraKind } | null;
  queries: {
    id: string;
    kind: string;
    variant: number | null;
    status: QueryStatus;
    message: string | null;
    /** [win-preview] the preview's own text of `message` in en / he; null / absent: show `message` */
    message_l10n?: L10n | null;
    /** l10n since IT-X8 (the query's `grant`, else the kind's built-in text); a string before */
    right_to_grant: L10n | string | null;
    rows: number;
    /** [infra-S7] an `each_member` query: one result per member */
    member?: string;
    /** [infra-S7] the member checks of one pass were capped by the setting */
    capped?: { setting: string; checked: number; skipped: number };
  }[];
  sensors: { key: string; name: string; channels: string[] }[];
  sets: PreviewSet[];
  views: string[];
  dashboards: string[];
  collection_status_sensor: boolean;
  warnings: string[];
  /** [win-preview] aligned item by item with `warnings`: the en / he text, null where the server
   * has none (a code such as `kerberos_short_hostname`, a remote text); absent on an older server */
  warnings_l10n?: (L10n | null)[] | null;
  /** [infra-S1] as `Binding.support` */
  support?: BindingSupport | null;
  /** [infra-S1] non-null for `vmware_vcenter` / standalone `vmware_esxi_host`; absent on an older server */
  vsphere?: VspherePreview | null;
  /** [infra-S2] non-null for `netapp_ontap`; null for other schema-2 templates; absent on an older server */
  storage?: StoragePreview | null;
  /** [infra-S3] non-null for templates with `requires.source: winrm`; null for other schema-2 templates */
  winrm?: WinrmPreview | null;
  /** [infra-S3] IT.8.5a (0654ed3): one full preview per companion, in request order; [] without */
  companions?: (BindingPreview & { template_id: string })[];
  /** [infra-S4] non-null for `windows_failover_cluster`; null for other schema-2 templates */
  cluster?: ClusterPreview | null;
  /** [infra-S5] non-null for `mssql_instance`; null for other schema-2 templates */
  sql?: SqlPreview | null;
  /** [infra-S6] non-null for `exchange_org`; null for other schema-2 templates */
  exchange?: ExchangePreview | null;
  /** [infra-S7] non-null for `sharepoint_farm`; null for other schema-2 templates */
  sharepoint?: SharePointPreview | null;
};

export type UpgradePreview = {
  binding_id: number;
  from_version: number;
  to_version: number;
  digest: string;
  only_adds: boolean;
  queries_changed: { id: string; change: 'added' | 'removed' | 'changed' }[];
  sensors_added: string[];
  sensors_unfed: string[];
  thresholds_changed: {
    sensor: string;
    channel: string;
    from: Record<string, number | null>;
    to: Record<string, number | null>;
    user_edited: boolean;
  }[];
  sets_added: string[];
  sets_changed: string[];
  views_changed: string[];
  dashboards_changed: string[];
  /** IT-X8 (5842131): parameters of the new version; may be absent on a backend before IT-X8 */
  params_added?: {
    key: string;
    label: L10n;
    help: L10n | null;
    type: TemplateParam['type'];
    required: boolean;
    default: unknown;
    min: number | null;
    max: number | null;
    unit: string | null;
    values: { value: string; label: L10n }[] | null;
    needs_value: boolean;
  }[];
  params_removed?: { key: string; value: unknown }[];
  params_changed?: { key: string; change: string }[];
};

export type CellStatus = 'up' | 'warning' | 'down' | 'unknown';
/** ontap-views: a forecast cell's last evaluation when it gave no value (api.md `cell_forecast`). */
export type CellForecast = {
  state: 'not_enough_data' | 'not_growing' | 'too_noisy' | 'no_capacity';
  days_of_data: number;
  min_days: number;
};
export type ViewColumn = {
  field: string;
  title: L10n;
  address: boolean;
  /** ratified d0cbf51 (additive): a `channel.<k>` column's declared unit, else null; absent on an older server */
  unit?: string | null;
  /**
   * [cluster-views] additive, present only when the template declares it on an `attr.<a>` column:
   * the text of each raw value (a WMI State 0 → "Up"); a value not in the map is shown as it is.
   */
  map?: Record<string, L10n>;
  /** [cluster-views] additive: `packed_version` = an integer `major << 16 | minor` shown "major.minor" */
  format?: string;
};
export type ViewPage = {
  binding_id: number | null;
  template: string;
  view: string;
  title: L10n;
  columns: ViewColumn[];
  rows: {
    instance_id: number;
    device_id: number;
    cells: Record<string, string | number | boolean | null>;
    status: Status | null;
    since: string | null;
    /** IT-X12 (additive): the stored status of single `channel.<k>` cells; absent on an older server */
    cell_status?: Record<string, CellStatus>;
    /**
     * ontap-views (additive): why a forecast cell (`forecast_days`, e.g. `channel.days_to_full`) has
     * no value yet; absent on an older server
     */
    cell_forecast?: Record<string, CellForecast>;
    /** ratified 3f1b0b2 (additive): false = the instance no longer exists; absent on an older server */
    present?: boolean;
    /**
     * S2-15 (additive, views with `backed_by` only): the backing matched several candidates; the
     * `backed_by.*` cells show the first one
     */
    backed_by_ambiguous?: boolean;
  }[];
  total: number;
  capped: boolean;
  next_cursor: string | null;
  prev_cursor: string | null;
  /**
   * [infra-S7] foreign views only: rows of bindings the reader may not see (a count, never names);
   * absent on any other view and on an older server
   */
  hidden_rows?: number;
  /**
   * [infra-S7] foreign views only (9e183ee): the target template's feature when it is OFF — then no
   * rows (total 0); null otherwise; absent on any other view
   */
  feature_off?: string | null;
};

export type CollectionState = {
  device_id: number;
  source: string;
  state: 'ok' | 'failed' | 'backoff' | 'disabled';
  last_success_at: string | null;
  last_attempt_at: string | null;
  error_step: string | null;
  error_class: string | null;
  error: string | null;
  backoff_until: string | null;
  credential: string | null;
  /** IT-X25 (additive): {en, he}; null / absent (older server) → `error` */
  error_l10n?: L10n | null;
  /** IT-X25 (additive): {en, he}; null / absent (older server) → `credential` */
  credential_l10n?: L10n | null;
  /** [1.10.0] owner item 3 (additive): the plain cause of a connection failure + hints */
  cause?: string | null;
  hints?: NetHint[];
};

/** IT-X20: one item of `GET /api/bindings` (bindings by template, every visible device). */
export type BindingListItem = {
  id: number;
  device: { id: number; name: string; host: string };
  template_id: string;
  template_name: L10n;
  template_version: number;
  instance_key: string;
  state: 'active' | 'paused';
  feature_on: boolean;
  version_status: VersionStatus | null;
  /** [infra-S1] as `Binding.support` */
  support?: BindingSupport | null;
  /** "<device name> / <template name in the caller's language>" + " (<instance_key>)" */
  label: string;
};
export type BindingListQuery = {
  template?: string;
  group_id?: number;
  device_id?: number;
  /** at most 100 ids */
  ids?: number[];
  state?: 'active' | 'paused';
  q?: string;
  cursor?: string | null;
  limit?: number;
};
export type BindingListPage = {
  items: BindingListItem[];
  total: number;
  next_cursor: string | null;
};

/** Template list items: the [infra-F0] additions (`GET /api/device-templates`). */
export type TemplateListInfra = {
  id: string;
  name: L10n | string;
  schema?: 1 | 2;
  requires?: { feature?: string } | null;
};

// ---------------------------------------------------------------------------------------------
// F0-F2: template list additions, import with the safety summary, export (api.md § [infra-F0])
// ---------------------------------------------------------------------------------------------

export type SafetyClass = 'R1' | 'R2' | 'X';
export type SafetySummary = {
  template_id: string;
  schema: 2;
  version: number;
  source: 'builtin' | 'user' | 'community';
  overrides_builtin: boolean;
  kinds: { kind: string; safety_class: SafetyClass; queries: number }[];
  reads: { query_id: string; kind: string; what: string }[];
  hosts: 'bound_device_only';
  by_reference: string[];
  user_sql: number;
  features_required: string[];
  warnings: string[];
};
export type InfraTemplateLoadError = {
  source: string;
  file: string;
  template_id: string | null;
  path: string;
  message: string;
  /** [1.11 H7] an include problem: the text in both languages */
  message_l10n?: { en: string; he?: string };
};
/** A query of a normalised schema-2 template, as the list item carries it (variant coverage). */
export type TemplateQueryInfo = {
  id: string;
  name?: L10n | string | null;
  description?: L10n | string | null;
  kind: string | null;
  source: string;
  variants:
    | {
        when: { version: string | null; edition: string | null; platform: string | null };
        verified: boolean;
        kind: string;
      }[]
    | null;
};
/** The [infra-F0] keys of a schema-2 list item, `ServiceTemplateListItem` (schema-1 items carry none). */
export type ServiceTemplateInfo = {
  schema: 2;
  requires: { source: string; feature: string };
  applies_to: { infra_kind?: InfraKind[] } | null;
  safety: SafetySummary;
  coverage_date: string | null;
  supported_versions: string[];
  best_effort_below: string | null;
  /** [infra-S1] S1 decision 6 (additive; absent on an older server) */
  support_phases?: SupportPhaseRange[];
  coverage_note?: L10n | null;
  counts: {
    params: number;
    queries: number;
    sensors: number;
    instance_sets: number;
    rollups: number;
    views: number;
    dashboards: number;
  };
  bound_count: number;
  upgrade_available_count: number;
  maturity: 'shipped' | 'community' | 'user';
};
export function serviceInfo(t: object): ServiceTemplateInfo | null {
  return (t as { schema?: unknown }).schema === 2 ? (t as ServiceTemplateInfo) : null;
}
export type TemplateImportPreview = {
  ok: boolean;
  summary: SafetySummary | null;
  errors: InfraTemplateLoadError[];
  digest: string;
  exists: 'none' | 'user' | 'builtin';
};
export const TEMPLATE_IMPORT_MAX_CHARS = 256 * 1024;

/** data-model § Service template file format `params[]` (as the normalised template carries it). */
/** [infra-S3] One field of an `object_list` item (architecture § IT.8.5a; no nesting). */
export type ObjectListField = {
  key: string;
  type: 'string' | 'integer' | 'number' | 'boolean' | 'enum' | 'string_list';
  label: L10n | string;
  help?: L10n | string | null;
  required?: boolean;
  default?: unknown;
  min?: number | null;
  max?: number | null;
  max_len?: number | null;
  max_items?: number | null;
  values?: (string | { value: string; label: L10n | string })[] | null;
};
export type TemplateParam = {
  key: string;
  type:
    | 'string'
    | 'string_list'
    | 'integer'
    | 'number'
    | 'boolean'
    | 'enum'
    | 'object_list'
    /** [infra-S7] binding ids of one template (`template`), at most `max_items` (default 16) */
    | 'binding_list';
  label: L10n | string;
  help?: L10n | string | null;
  required?: boolean;
  default?: unknown;
  min?: number | null;
  max?: number | null;
  unit?: string | null;
  /** [infra-S7] `binding_list`: the template whose bindings it holds */
  template?: string;
  max_len?: number | null;
  max_items?: number | null;
  /** enum: a plain string is its own label */
  values?: (string | { value: string; label: L10n | string })[] | null;
  /** [infra-S3] `object_list`: the field holding each item's stable id, and the item fields */
  item_key?: string;
  fields?: ObjectListField[];
};
/**
 * The parts of a normalised schema-2 template the bind dialog reads to name things in plain words
 * (GET /api/device-templates/{id}; the keys are the file format's, data-model § [infra-F0]).
 */
export type ServiceTemplateDetail = {
  id: string;
  name: L10n | string;
  params?: TemplateParam[];
  queries?: TemplateQueryInfo[];
  sensors?: {
    id: string;
    name: L10n | string;
    query: string;
    channels?: TemplateChannel[];
    /** [infra-S3] IT.8.5a: the list parameter a sensor is copied for */
    for_each?: string | null;
  }[];
  instance_sets?: {
    id: string;
    name: L10n | string;
    description?: L10n | string | null;
    query: string;
    sensor?: { channels?: TemplateChannel[] } | null;
  }[];
  rollups?: { id: string; name: L10n | string; set: string; channels?: TemplateChannel[] }[];
  views?: { id: string; title: L10n | string; set: string }[];
  /** the source and area toggle the template needs (IT-X21: names a feature that is OFF) */
  requires?: { source: string; feature: string } | null;
};

/** A channel of a template sensor / set sensor / rollup: its declared unit (view column units). */
export type TemplateChannel = { key: string; unit?: string | null };

export type UnbindChoice = 'keep' | 'pause' | 'delete';

// ---------------------------------------------------------------------------------------------
// F0-F3: node credentials of node-table kinds (`http_api`), the connection test, load
// (api.md § [infra-F0] Types / Endpoints; data-model § [infra-F0] `node_credentials`)
// ---------------------------------------------------------------------------------------------

/** Profile kinds: the [profiles] kinds plus the node-table kinds `http_api` (shown while infra is ON)
 * and [infra-S1] `vsphere` (shown while `infra_virtualization` is ON). */
export type ProfileKind =
  | CredentialKind
  | 'http_api'
  | 'vsphere'
  | 'storage_api'
  | 'winrm'
  | 'db'
  | 'ldap'
  | 'psrp'
  | 'ipmi'; // [1.11 stage E]
export type HttpApiAuth = 'none' | 'basic' | 'bearer';
/** The stored form as the API returns it: secrets are always null, `*_set` says one is stored. */
export type HttpApiCredentials = {
  auth: HttpApiAuth;
  username: string | null;
  password: null;
  password_set: boolean;
  token: null;
  token_set: boolean;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
};
/** Request form: a secret omitted / null keeps the stored one, "" clears it, a string replaces it. */
export type HttpApiCredentialsInput = {
  auth: HttpApiAuth;
  username?: string | null;
  password?: string | null;
  token?: string | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};
export type NodeCredentialState = {
  kind: string;
  mode: CredentialMode;
  profile_id: number | null;
  profile_name: string | null;
  has_saved_manual: boolean;
  credentials: HttpApiCredentials | null;
  effective: CredentialOrigin;
};
/** PUT body ([profiles] mode table with `K_profile_id` → `profile_id`, `K_credentials` → `credentials`). */
export type NodeCredentialPut<C = HttpApiCredentialsInput> = {
  profile_id?: number | null;
  credentials?: C | null;
};
export type NodeType = 'groups' | 'devices';

export type HttpTestStep = {
  step: 'connect' | 'tls' | 'auth' | string;
  ok: boolean;
  detail: string;
  ms: number;
  /** [1.10.0] owner item 3 (additive): the first failed step's connection-failure cause */
  cause?: string | null;
  hints?: NetHint[];
};
export type HttpApiTestTarget = { device_id: number } | { host: string };
/** `port` (IT-X16) is optional; a server before IT-X16 neither takes nor echoes it. */
export type HttpApiTestInput = HttpApiTestTarget & { path?: string; port?: number };
export type HttpApiTestResult = {
  ok: true;
  kind: 'http_api';
  host: string;
  port?: number;
  ms: number;
  steps: HttpTestStep[];
  http_status: number | null;
  certificate_sha256: string | null;
};
/** `details[0]` of a `502 http_error` (as built, F0-08). */
export type HttpTestFailure = {
  step?: string;
  steps?: HttpTestStep[];
  certificate_sha256?: string | null;
};

export type InfraLoad = {
  state: 'ok' | 'degraded' | 'overloaded';
  lag_p50_s: number;
  lag_p95_s: number;
  lag_max_s: number;
  runs_per_s: number;
  result_queue: number;
  result_queue_max: number;
  rows_per_s: number;
  write_failures: number;
  stretched_sensors: number;
  slowest: { sensor_id: number; name: string; device_name: string; lag_s: number }[];
  since: string;
  /** [1.10.0] ש7: network checks running longer than their timeout plus the margin (absent: older server) */
  stuck_runs?: {
    sensor_id: number;
    name: string;
    device_name: string;
    running_s: number;
    limit_s: number;
  }[];
  /** [1.10.0] ש7: check results not saved because a database lock / statement timed out */
  poll_write_timeouts?: {
    recent: number;
    total: number;
    lock: number;
    statement: number;
    last_at: string | null;
  };
};

export const qkF0 = {
  nodeCreds: (t: NodeType, id: number) => ['infra', 'nodeCreds', t, id] as const,
  load: ['infra', 'load'] as const,
};

export const f0Api = {
  nodeCredentials: (t: NodeType, id: number) =>
    api.get<{ items: NodeCredentialState[] }>(`/${t}/${id}/node-credentials`),
  putNodeCredential: <C = HttpApiCredentialsInput>(
    t: NodeType,
    id: number,
    kind: string,
    body: NodeCredentialPut<C>,
  ) =>
    api.put<NodeCredentialState>(`/${t}/${id}/node-credentials/${encodeURIComponent(kind)}`, body),
  copyNodeCredential: (t: NodeType, id: number, kind: string, body: { profile_id?: number }) =>
    api.post<NodeCredentialState>(
      `/${t}/${id}/node-credentials/${encodeURIComponent(kind)}/copy-from-profile`,
      body,
    ),
  /** a saved profile (unsaved edits merged over it, nothing stored) */
  testProfile: (id: number, body: HttpApiTestInput & { credentials?: HttpApiCredentialsInput }) =>
    api.post<HttpApiTestResult>(`/connection-profiles/${id}/test`, body),
  /** credentials not saved anywhere */
  testCredentials: (body: HttpApiTestInput & { credentials: HttpApiCredentialsInput }) =>
    api.post<HttpApiTestResult>('/connection-profiles/test', { kind: 'http_api', ...body }),
  load: () => api.get<InfraLoad>('/infra/load'),
};

export const qkInfra = {
  bindings: (deviceId: number) => ['infra', 'bindings', deviceId] as const,
  bindingSets: (bindingId: number) => ['infra', 'bindingSets', bindingId] as const,
  collection: (deviceId: number) => ['infra', 'collection', deviceId] as const,
  view: (bindingId: number, view: string, q: object) =>
    ['infra', 'view', bindingId, view, q] as const,
  upgrade: (bindingId: number) => ['infra', 'upgrade', bindingId] as const,
};

export const infraApi = {
  bindings: (deviceId: number) => api.get<{ items: Binding[] }>(`/devices/${deviceId}/bindings`),
  /** [infra-S5] a binding's instance sets (one request per binding) */
  bindingSets: (bindingId: number) =>
    api.get<{ items: InstanceSet[] }>(`/bindings/${bindingId}/sets`),
  /** IT-X20 `GET /api/bindings`; a server without it answers 404 / 405 (`isOlderServer`) */
  bindingList: ({ ids, cursor, q, ...rest }: BindingListQuery) =>
    api.get<BindingListPage>('/bindings', {
      ...rest,
      ...(ids ? { ids: ids.join(',') } : {}),
      ...(cursor ? { cursor } : {}),
      ...(q ? { q } : {}),
    }),
  previewBinding: (
    deviceId: number,
    body: {
      template_id: string;
      params: Record<string, unknown>;
      /** [infra-S3] IT.8.5a: previewed with the main template (0654ed3) */
      companions?: { template_id: string; params: Record<string, unknown> }[];
      /** [infra-S4] required for `windows_failover_cluster` */
      cluster?: ClusterBindBody;
      /** [infra-S7] required for `sharepoint_farm` */
      sharepoint?: SharePointBindBody;
    },
  ) => api.post<BindingPreview>(`/devices/${deviceId}/bindings`, { ...body, dry_run: true }),
  createBinding: (
    deviceId: number,
    body: {
      template_id: string;
      params: Record<string, unknown>;
      infra_kind?: InfraKind | null;
      /** [infra-S1] vCenter / standalone ESXi templates */
      vsphere?: VsphereBindBody;
      /** [infra-S2] `netapp_ontap` only (another template → 422) */
      storage?: StorageBindBody;
      /** [infra-S3] `windows_server` / `windows_app_generic` (omitted / {} = no acceptance) */
      winrm?: WinrmBindBody;
      /** [infra-S3] IT.8.5a companion bindings created in the same request (≤ 4) */
      companions?: { template_id: string; params: Record<string, unknown> }[];
      /** [infra-S4] required for `windows_failover_cluster` */
      cluster?: ClusterBindBody;
      /** [infra-S5] `mssql_instance` (omitted / {} = no acceptance) */
      sql?: SqlBindBody;
      /** [infra-S7] required for `sharepoint_farm` */
      sharepoint?: SharePointBindBody;
    },
  ) => api.post<Binding>(`/devices/${deviceId}/bindings`, { ...body, dry_run: false }),
  patchBinding: (
    id: number,
    body: {
      state?: 'active' | 'paused';
      params?: Record<string, unknown>;
      /** [infra-S3] IT.8.5a: what happens to the sensors of removed list items */
      removed_items?: 'keep' | 'pause' | 'delete';
    },
  ) => api.patch<Binding>(`/bindings/${id}`, body),
  upgradePreview: (id: number) => api.get<UpgradePreview>(`/bindings/${id}/upgrade`),
  /** [infra-F0] admin: probe the version now (`200 Binding`; QA8: the "Re-check version" button) */
  probeVersion: (id: number) => api.post<Binding>(`/bindings/${id}/probe-version`),
  upgrade: (
    id: number,
    body: {
      to_version: number;
      digest: string;
      take_new_defaults: boolean;
      params?: Record<string, unknown>;
    },
  ) => api.post<Binding>(`/bindings/${id}/upgrade`, body),
  skipUpgrade: (id: number, version: number) =>
    api.post<Binding>(`/bindings/${id}/upgrade/skip`, { version }),
  unbind: (id: number, sensors: UnbindChoice) => api.del(`/bindings/${id}`, { sensors }),
  view: (
    bindingId: number,
    view: string,
    q: { cursor?: string | null; limit?: number; q?: string },
  ) => api.get<ViewPage>(`/bindings/${bindingId}/views/${encodeURIComponent(view)}`, q),
  collection: (deviceId: number) =>
    api.get<{ items: CollectionState[] }>(`/devices/${deviceId}/infra/collection`),
  retryCollection: (deviceId: number, source: string) =>
    api.post<void>(`/devices/${deviceId}/infra/collection/${encodeURIComponent(source)}/retry`),
  templates: () => api.get<{ items: TemplateListInfra[] }>('/device-templates'),
  template: (id: string) =>
    api.get<ServiceTemplateDetail>(`/device-templates/${encodeURIComponent(id)}`),
  importPreview: (file_name: string, content: string) =>
    api.post<TemplateImportPreview>('/device-templates/import', {
      file_name,
      content,
      dry_run: true,
    }),
  importApply: (file_name: string, content: string, digest: string, replace: boolean) =>
    api.post<{ template: { id: string }; summary: SafetySummary | null }>(
      '/device-templates/import',
      {
        file_name,
        content,
        dry_run: false,
        digest,
        replace,
      },
    ),
  exportUrl: (id: string) => buildUrl(`/device-templates/${encodeURIComponent(id)}/export`),
};
