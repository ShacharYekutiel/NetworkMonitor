// [1.10.0] Pure helpers of the VPC Flow Logs UI (architecture § 15.2.15, data-model
// `cloud_traffic_sources`): the source form, its validation (the server's patterns), the Test
// binding key, the `flows_cloud` preference and labels of cloud entities.
import type {
  AwsAccess,
  AwsAccessMode,
  AwsAuthMode,
  CloudAction,
  CloudBreakdownPref,
  CloudEntity,
  CloudGroup,
  CloudTopItem,
  FlowLogDestination,
  FlowLogLayout,
  FlowLogSource,
  FlowLogSourceIn,
  FlowsCloudPref,
} from '../api/types';
import { CLOUD_ACTIONS, CLOUD_BREAKDOWNS, CLOUD_GROUPS } from '../api/types';
import { accessErrors, isRegion, normalizeAccess, type AccessErrors } from './aws';

// --- the source form -------------------------------------------------------------------------

export type FlowLogForm = {
  name: string;
  enabled: boolean;
  destination: FlowLogDestination;
  /** '' = the default connection */
  connection_id: string;
  mode: AwsAccessMode;
  role_arn: string;
  external_id: string;
  region: string;
  bucket: string;
  bucket_owner: string;
  prefix: string;
  layout: FlowLogLayout;
  hourly: 'auto' | 'yes' | 'no';
  log_accounts: string;
  log_regions: string;
  flow_log_ids: string;
  log_group: string;
  stream_prefix: string;
  fields: string;
  kms_key_arn: string;
  lookback_h: string;
  max_records_per_poll: string;
  cwl_overlap_s: string;
  cwl_safety_s: string;
  cwl_tail_s: string;
  cwl_slice_s: string;
  /** [1.10.0 search] store every record for search (OFF by default) */
  raw_store: boolean;
};

/** Per-source limits: data-model `cloud_traffic_sources` (range, default). */
export const SOURCE_LIMITS = {
  lookback_h: { min: 1, max: 168, def: 6 },
  max_records_per_poll: { min: 10_000, max: 100_000_000, def: 2_000_000 },
  cwl_overlap_s: { min: 120, max: 21_600, def: 1200 },
  cwl_safety_s: { min: 10, max: 600, def: 60 },
  cwl_tail_s: { min: 10, max: 3600, def: 300 },
  cwl_slice_s: { min: 10, max: 3600, def: 300 },
} as const;
export type SourceLimitKey = keyof typeof SOURCE_LIMITS;
export const SOURCE_LIMIT_KEYS = Object.keys(SOURCE_LIMITS) as SourceLimitKey[];
/** The limits that apply to CloudWatch Logs sources only. */
export const CWL_LIMIT_KEYS: SourceLimitKey[] = [
  'cwl_overlap_s',
  'cwl_safety_s',
  'cwl_tail_s',
  'cwl_slice_s',
];

const list = (v: string[] | null | undefined) => (v ?? []).join(', ');

/** The form of a stored source, a Discover prefill, or a new source. */
export function flowLogFormFrom(
  s: FlowLogSource | FlowLogSourceIn | null,
  defaultRegion = '',
): FlowLogForm {
  const access = normalizeAccess(s?.access ?? null);
  const fields = s?.fields;
  const num = (k: SourceLimitKey) => String(s?.[k] ?? SOURCE_LIMITS[k].def);
  return {
    name: s?.name ?? '',
    enabled: s?.enabled ?? false,
    destination: s?.destination ?? 's3',
    connection_id:
      s?.connection_id === null || s?.connection_id === undefined ? '' : String(s.connection_id),
    mode: access.mode,
    role_arn: access.role_arn ?? '',
    external_id: access.external_id ?? '',
    region: s?.region ?? defaultRegion,
    bucket: s?.bucket ?? '',
    bucket_owner: s?.bucket_owner ?? '',
    prefix: s?.prefix ?? '',
    layout: s?.layout ?? 'auto',
    hourly: s?.hourly === true ? 'yes' : s?.hourly === false ? 'no' : 'auto',
    log_accounts: list(s?.log_accounts),
    log_regions: list(s?.log_regions),
    flow_log_ids: list(s?.flow_log_ids),
    log_group: s?.log_group ?? '',
    stream_prefix: s?.stream_prefix ?? '',
    fields: typeof fields === 'string' ? fields : (fields ?? []).join(' '),
    kms_key_arn: s?.kms_key_arn ?? '',
    lookback_h: num('lookback_h'),
    max_records_per_poll: num('max_records_per_poll'),
    cwl_overlap_s: num('cwl_overlap_s'),
    cwl_safety_s: num('cwl_safety_s'),
    cwl_tail_s: num('cwl_tail_s'),
    cwl_slice_s: num('cwl_slice_s'),
    raw_store: s?.raw_store ?? false,
  };
}

/** A chip list typed as text: commas, spaces or new lines separate the values. */
export function splitList(v: string): string[] {
  return [
    ...new Set(
      v
        .split(/[\s,]+/)
        .map((x) => x.trim())
        .filter(Boolean),
    ),
  ];
}

/** `normalize_field_name`: lower case, `_` → `-`. */
export function normalizeFieldName(v: string): string {
  return v.trim().toLowerCase().replace(/_/g, '-');
}

/**
 * The admin's field list: a `${…}` format string ("${version} ${vpc-id} …") or plain names
 * separated by spaces / commas (parse_log_format, client side for validation only; the server
 * splits the string itself).
 */
export function parseFields(v: string): string[] {
  const s = v.trim();
  if (!s) return [];
  const names = s.includes('${')
    ? [...s.matchAll(/\$\{([^}]*)\}/g)].map((m) => m[1] ?? '')
    : s.split(/[\s,]+/);
  return names.map(normalizeFieldName).filter(Boolean);
}

/** Required fields of a usable format (api.md `flowlog_format_unusable`). */
export function fieldsMissing(fields: string[]): string[] {
  if (!fields.length) return [];
  const miss = ['srcaddr', 'dstaddr', 'bytes', 'packets'].filter((f) => !fields.includes(f));
  if (!fields.includes('start') && !fields.includes('end')) miss.push('start / end');
  return miss;
}

/** Stored with a trailing `/` when not empty (data-model). */
export function normalizePrefix(v: string): string {
  const s = v.trim();
  return s && !s.endsWith('/') ? `${s}/` : s;
}

function intOrDefault(v: string, k: SourceLimitKey): number {
  const n = Number(v.trim());
  return /^\d+$/.test(v.trim()) ? n : SOURCE_LIMITS[k].def;
}

/** The writable fields of the form (`POST` / `PATCH …/sources`; `test_id` added by the caller). */
export function flowLogInput(f: FlowLogForm): FlowLogSourceIn {
  const s3 = f.destination === 's3';
  const access: AwsAccess = normalizeAccess({
    mode: f.mode,
    role_arn: f.role_arn,
    external_id: f.external_id,
  });
  const out: FlowLogSourceIn = {
    name: f.name.trim(),
    enabled: f.enabled,
    destination: f.destination,
    connection_id: f.connection_id ? Number(f.connection_id) : null,
    access,
    region: f.region.trim(),
    bucket: s3 ? f.bucket.trim() : null,
    bucket_owner: s3 ? f.bucket_owner.trim() : null,
    prefix: s3 ? normalizePrefix(f.prefix) : '',
    layout: f.layout,
    hourly: f.hourly === 'auto' ? null : f.hourly === 'yes',
    log_accounts: s3 ? splitList(f.log_accounts) : [],
    log_regions: s3 ? splitList(f.log_regions) : [],
    flow_log_ids: s3 ? splitList(f.flow_log_ids) : [],
    log_group: s3 ? null : f.log_group.trim(),
    stream_prefix: s3 ? null : f.stream_prefix.trim() || null,
    fields: !s3 && f.fields.trim() ? f.fields.trim() : null,
    kms_key_arn: f.kms_key_arn.trim() || null,
    raw_store: f.raw_store,
  };
  for (const k of SOURCE_LIMIT_KEYS) out[k] = intOrDefault(f[k], k);
  return out;
}

const BUCKET_RE = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/;
const IPV4_RE = /^\d{1,3}(\.\d{1,3}){3}$/;
const ACCOUNT_RE = /^\d{12}$/;
const PREFIX_RE = /^[A-Za-z0-9!_.*'()=/-]*$/;
const FLOW_LOG_ID_RE = /^fl-[0-9a-f]{8,17}$/;
const LOG_GROUP_NAME_RE = /^[.\-_/#A-Za-z0-9]{1,512}$/;
const LOG_GROUP_ARN_RE =
  /^arn:aws:logs:([a-z0-9-]+):\d{12}:log-group:([.\-_/#A-Za-z0-9]{1,512})(:\*)?$/;
const FIELD_RE = /^[a-z0-9-]{1,64}$/;
const KMS_RE = /^arn:aws:kms:([a-z0-9-]+):\d{12}:(key|alias)\/[\w/-]{1,256}$/;

/** i18n keys under `awsFlow.err`. */
export type FlowLogErrKey =
  | 'required'
  | 'name'
  | 'region'
  | 'bucket'
  | 'account'
  | 'prefix'
  | 'prefixAwsLogs'
  | 'accounts'
  | 'regions'
  | 'flowLogIds'
  | 'logGroup'
  | 'streamPrefix'
  | 'fields'
  | 'kms'
  | 'range'
  | 'tailSafety';

export type FlowLogErrors = Partial<Record<keyof FlowLogForm, FlowLogErrKey>> & {
  access?: AccessErrors;
};

/** Client-side mirror of the server's field rules (data-model `cloud_traffic_sources`). */
export function flowLogErrors(f: FlowLogForm, authMode: AwsAuthMode | null = null): FlowLogErrors {
  const e: FlowLogErrors = {};
  const name = f.name.trim();
  if (!name) e.name = 'required';
  else if (name.length > 128) e.name = 'name';
  if (!f.region.trim()) e.region = 'required';
  else if (!isRegion(f.region)) e.region = 'region';
  if (f.destination === 's3') {
    const b = f.bucket.trim();
    if (!b) e.bucket = 'required';
    else if (!BUCKET_RE.test(b) || b.includes('..') || IPV4_RE.test(b)) e.bucket = 'bucket';
    const o = f.bucket_owner.trim();
    if (!o) e.bucket_owner = 'required';
    else if (!ACCOUNT_RE.test(o)) e.bucket_owner = 'account';
    const p = f.prefix.trim();
    if (p.length > 512 || !PREFIX_RE.test(p) || p.startsWith('/') || p.includes('..'))
      e.prefix = 'prefix';
    else if (/AWSLogs\/?$/.test(p)) e.prefix = 'prefixAwsLogs';
    const accounts = splitList(f.log_accounts);
    if (accounts.length > 1000 || accounts.some((a) => !ACCOUNT_RE.test(a)))
      e.log_accounts = 'accounts';
    const regions = splitList(f.log_regions);
    if (regions.length > 50 || regions.some((r) => !isRegion(r))) e.log_regions = 'regions';
    const ids = splitList(f.flow_log_ids);
    if (ids.length > 1000 || ids.some((x) => !FLOW_LOG_ID_RE.test(x)))
      e.flow_log_ids = 'flowLogIds';
  } else {
    const g = f.log_group.trim();
    if (!g) e.log_group = 'required';
    else if (!(LOG_GROUP_NAME_RE.test(g) || LOG_GROUP_ARN_RE.test(g))) e.log_group = 'logGroup';
    const sp = f.stream_prefix.trim();
    if (sp.length > 512 || /[:*]/.test(sp)) e.stream_prefix = 'streamPrefix';
    const fields = parseFields(f.fields);
    if (fields.length > 64 || fields.some((x) => !FIELD_RE.test(x))) e.fields = 'fields';
  }
  const kms = f.kms_key_arn.trim();
  if (kms && (kms.length > 2048 || !KMS_RE.test(kms))) e.kms_key_arn = 'kms';
  for (const k of SOURCE_LIMIT_KEYS) {
    if (f.destination === 's3' && CWL_LIMIT_KEYS.includes(k)) continue;
    const raw = f[k].trim();
    const n = Number(raw);
    const r = SOURCE_LIMITS[k];
    if (!/^\d+$/.test(raw) || n < r.min || n > r.max) e[k] = 'range';
  }
  if (
    f.destination === 'cwl' &&
    !e.cwl_tail_s &&
    !e.cwl_safety_s &&
    Number(f.cwl_tail_s) < Number(f.cwl_safety_s)
  )
    e.cwl_tail_s = 'tailSafety';
  const acc = accessErrors(
    normalizeAccess({ mode: f.mode, role_arn: f.role_arn, external_id: f.external_id }),
    authMode,
  );
  if (Object.keys(acc).length) e.access = acc;
  return e;
}

/**
 * The values a Test is bound to (data-model `source_hash`: connection, access, destination,
 * region, bucket, bucket owner, prefix, log group, stream prefix, fields). Kept in memory only.
 */
export function flowLogKey(id: number | null, f: FlowLogForm): string {
  const i = flowLogInput(f);
  return `flowlog:${JSON.stringify([
    id,
    i.connection_id,
    i.access,
    i.destination,
    i.region,
    i.bucket,
    i.bucket_owner,
    i.prefix,
    i.log_group,
    i.stream_prefix,
    i.destination === 'cwl' ? parseFields(f.fields) : null,
  ])}`;
}

/** `test_required` details (`reason: "enable" | "changed"`), else null. */
export function testRequiredReason(details: unknown): 'enable' | 'changed' | null {
  const d = Array.isArray(details) ? (details[0] as { reason?: unknown } | undefined) : undefined;
  return d?.reason === 'enable' || d?.reason === 'changed' ? d.reason : null;
}

/** "bucket/prefix" or the log group of a source (the table's location column). */
export function sourceLocation(
  s: Pick<FlowLogSource, 'destination' | 'bucket' | 'prefix' | 'log_group' | 'stream_prefix'>,
): string {
  if (s.destination === 's3') return `${s.bucket ?? ''}/${s.prefix ?? ''}`;
  return s.stream_prefix ? `${s.log_group ?? ''} · ${s.stream_prefix}` : (s.log_group ?? '');
}

/** "1 h 5 min" style lag (seconds), null → "—". */
export function formatLag(s: number | null | undefined): string {
  if (s === null || s === undefined) return '—';
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

// --- global limits (Settings → AWS → VPC Flow Logs → Limits) --------------------------------

export type FlowLogLimitDef = { key: string; min: number; max: number; def: number };

/** data-model § "Flow-log settings keys" (numeric keys, in the contract's order). */
export const FLOWLOG_LIMITS: FlowLogLimitDef[] = [
  { key: 'cloud_traffic_poll_s', min: 60, max: 3600, def: 300 },
  { key: 'cloud_traffic_max_sources', min: 1, max: 10_000, def: 100 },
  { key: 'cloud_traffic_max_records_s', min: 1000, max: 1_000_000, def: 20_000 },
  { key: 'cloud_traffic_max_concurrent_reads', min: 1, max: 64, def: 4 },
  { key: 'cloud_traffic_max_object_mb', min: 1, max: 10_240, def: 256 },
  { key: 'cloud_traffic_max_decompressed_mb', min: 64, max: 102_400, def: 4096 },
  { key: 'cloud_traffic_batch_records', min: 10_000, max: 10_000_000, def: 500_000 },
  { key: 'cloud_traffic_batch_objects', min: 1, max: 1000, def: 16 },
  { key: 'cloud_traffic_max_list_pages', min: 1, max: 100_000, def: 50 },
  { key: 'cloud_traffic_full_list_pages', min: 1, max: 1000, def: 5 },
  { key: 'cloud_traffic_max_partitions', min: 1, max: 100_000, def: 500 },
  { key: 'cloud_traffic_discovery_min', min: 5, max: 1440, def: 60 },
  { key: 'cloud_traffic_max_page_mb', min: 1, max: 256, def: 16 },
  { key: 'cloud_traffic_cwl_max_pages', min: 1, max: 100_000, def: 200 },
  { key: 'cloud_traffic_cwl_tail_max', min: 10_000, max: 100_000_000, def: 1_000_000 },
  { key: 'cloud_traffic_max_keys_per_batch', min: 10_000, max: 10_000_000, def: 300_000 },
  { key: 'cloud_traffic_max_vpcs', min: 1, max: 100_000, def: 500 },
  { key: 'cloud_traffic_max_enis_per_vpc', min: 10, max: 1_000_000, def: 5000 },
  { key: 'cloud_traffic_max_addresses_per_eni', min: 1, max: 1000, def: 16 },
  { key: 'cloud_traffic_retry_failed', min: 0, max: 100, def: 3 },
  { key: 'cloud_traffic_lookup_timeout_ms', min: 50, max: 10_000, def: 300 },
  { key: 'cloud_traffic_group_prefix_v4', min: 8, max: 32, def: 16 },
  { key: 'cloud_traffic_group_prefix_v6', min: 16, max: 128, def: 48 },
];

/**
 * [1.10.0 search] The record store's keys (data-model § [search] Settings keys), shown as their own
 * group of the Limits section.
 */
export const FLOWLOG_STORE_LIMITS: FlowLogLimitDef[] = [
  { key: 'cloud_traffic_raw_retention_hours', min: 1, max: 87_600, def: 72 },
  { key: 'cloud_traffic_raw_max_records_day', min: 0, max: 10_000_000_000, def: 0 },
  { key: 'cloud_traffic_raw_compress_after_hours', min: 1, max: 87_600, def: 6 },
  { key: 'cloud_traffic_raw_chunk_minutes', min: 15, max: 1440, def: 60 },
  { key: 'cloud_traffic_raw_partitions_ahead_days', min: 1, max: 365, def: 2 },
  { key: 'cloud_traffic_test_estimate_pages', min: 1, max: 10_000, def: 5 },
];

/** [1.10.0 search] The search keys: query time and load, the filter language, autocomplete, CSV. */
export const FLOWLOG_SEARCH_LIMITS: FlowLogLimitDef[] = [
  { key: 'cloud_traffic_search_timeout_ms', min: 100, max: 3_600_000, def: 15_000 },
  { key: 'cloud_traffic_search_concurrency', min: 1, max: 256, def: 4 },
  { key: 'cloud_traffic_search_page_max', min: 10, max: 1_000_000, def: 1000 },
  { key: 'cloud_traffic_filter_max_chars', min: 100, max: 1_000_000, def: 2000 },
  { key: 'cloud_traffic_filter_max_terms', min: 1, max: 100_000, def: 64 },
  { key: 'cloud_traffic_filter_max_depth', min: 1, max: 1000, def: 16 },
  { key: 'cloud_traffic_filter_max_in_values', min: 1, max: 1_000_000, def: 256 },
  { key: 'cloud_traffic_filter_max_expansion', min: 10, max: 10_000_000, def: 5000 },
  { key: 'cloud_traffic_suggest_window_min', min: 1, max: 10_080, def: 60 },
  { key: 'cloud_traffic_suggest_timeout_ms', min: 100, max: 60_000, def: 2000 },
  { key: 'cloud_traffic_export_direct_max_rows', min: 1000, max: 100_000_000, def: 100_000 },
  { key: 'cloud_traffic_export_max_rows', min: 1000, max: 10_000_000_000, def: 10_000_000 },
  // [1.10.0] former constants (the defaults are their values)
  { key: 'cloud_traffic_filter_errors_max', min: 1, max: 1000, def: 20 },
  { key: 'cloud_traffic_filter_candidates_max', min: 1, max: 1000, def: 10 },
  { key: 'cloud_traffic_lookup_max', min: 1, max: 10_000, def: 100 },
];

/** [1.10.0 search, exposure] The Internet exposure view's numeric key (the toggle and the
 * sensitive ports are in the same group of the form). */
export const FLOWLOG_EXPOSURE_LIMITS: FlowLogLimitDef[] = [
  { key: 'cloud_traffic_exposure_top_sources', min: 1, max: 50, def: 5 },
  // [1.11 exposure rollup] rejected-only ports before they are merged (with its toggle)
  { key: 'cloud_traffic_exposure_rollup_min_ports', min: 2, max: 65_535, def: 10 },
];
/** data-model "[exposure] Settings keys": the default sensitive ports */
export const EXPOSURE_SENSITIVE_PORTS = [
  22, 23, 135, 139, 445, 1433, 1521, 2375, 3306, 3389, 5432, 5900, 5985, 5986, 6379, 9200, 11211,
  27017,
];
export const EXPOSURE_PORTS_MAX = 1024;

/** The sensitive ports typed as text ("22, 3389 …"): the list, or null when one is not a port
 * (1–65535), repeats, or there are too many. */
export function parsePortList(text: string): number[] | null {
  const parts = text.split(/[\s,]+/).filter(Boolean);
  const out: number[] = [];
  for (const p of parts) {
    if (!/^\d{1,5}$/.test(p)) return null;
    const n = Number(p);
    if (n < 1 || n > 65535 || out.includes(n)) return null;
    out.push(n);
  }
  return out.length <= EXPOSURE_PORTS_MAX ? out : null;
}

/** The groups of the Limits section, in order (`awsFlow.limits.group.<id>` titles). */
export const FLOWLOG_LIMIT_GROUPS: { id: string; defs: FlowLogLimitDef[] }[] = [
  { id: 'ingest', defs: FLOWLOG_LIMITS },
  { id: 'store', defs: FLOWLOG_STORE_LIMITS },
  { id: 'search', defs: FLOWLOG_SEARCH_LIMITS },
  { id: 'exposure', defs: FLOWLOG_EXPOSURE_LIMITS },
];

/** Every numeric flow-log limit (all groups). */
export function allFlowLogLimits(): FlowLogLimitDef[] {
  return FLOWLOG_LIMIT_GROUPS.flatMap((g) => g.defs);
}

// --- [1.10.0 search] record store -----------------------------------------------------------

/** True when the health reasons say the daily record budget was reached. */
export const RAW_BUDGET_REASON = 'limit:cloud_traffic_raw_max_records_day';

/** The storage of an estimate in the running mode (TimescaleDB compressed, else plain). */
export function estimateBytes(e: {
  mode: 'hypertable' | 'partitioned' | 'table' | null;
  storage_bytes: { plain: number; plain_max: number; timescale: number };
}): number {
  return e.mode === 'hypertable' ? e.storage_bytes.timescale : e.storage_bytes.plain;
}

// --- the Flows page: cloud scope ----------------------------------------------------------------

export const FLOWS_CLOUD_DEFAULT: FlowsCloudPref = {
  scope: 'device',
  action: 'accept',
  group: 'ip',
  breakdown_by: 'vpc',
};

/** The account value of `flows_cloud`; each field that does not fit falls back to its default. */
export function normalizeFlowsCloud(v: unknown): FlowsCloudPref | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined;
  const o = v as Record<string, unknown>;
  const pick = <T extends string>(x: unknown, all: readonly T[], def: T): T =>
    (all as readonly unknown[]).includes(x) ? (x as T) : def;
  return {
    scope: pick(o.scope, ['device', 'cloud'] as const, FLOWS_CLOUD_DEFAULT.scope),
    action: pick<CloudAction>(o.action, CLOUD_ACTIONS, FLOWS_CLOUD_DEFAULT.action),
    group: pick<CloudGroup>(o.group, CLOUD_GROUPS, FLOWS_CLOUD_DEFAULT.group),
    breakdown_by: pick<CloudBreakdownPref>(
      o.breakdown_by,
      CLOUD_BREAKDOWNS,
      FLOWS_CLOUD_DEFAULT.breakdown_by,
    ),
  };
}

/** The scope the page shows: the preference when both features are ON, else the one that is. */
export function effectiveScope(
  pref: FlowsCloudPref['scope'],
  flowsOn: boolean,
  cloudOn: boolean,
): 'device' | 'cloud' {
  if (flowsOn && cloudOn) return pref;
  return cloudOn ? 'cloud' : 'device';
}

/** "name (id)" when the lookup knows a name, else the id (flow-only mode). */
export function entityLabel(e: Pick<CloudEntity, 'id' | 'name'>): string {
  return e.name ? `${e.name} (${e.id})` : e.id;
}

/** The cloud filters of the page (all optional, combinable: AND). */
export type CloudFilters = {
  account_id?: string;
  region?: string;
  vpc_id?: string;
  subnet_id?: string;
  eni_id?: string;
  source_id?: number;
};
export const CLOUD_FILTER_ORDER = [
  'account_id',
  'region',
  'vpc_id',
  'subnet_id',
  'eni_id',
] as const;

/**
 * Cascading filters: changing a level clears the levels under it (a subnet of another VPC would
 * select nothing).
 */
export function setCloudFilter(
  f: CloudFilters,
  k: keyof CloudFilters,
  v: string | number | undefined,
): CloudFilters {
  const next: CloudFilters = { ...f, [k]: v === '' ? undefined : v };
  const i = (CLOUD_FILTER_ORDER as readonly string[]).indexOf(k);
  if (i >= 0) for (const below of CLOUD_FILTER_ORDER.slice(i + 1)) delete next[below];
  return next;
}

/** The label of a cloud top row: name (id) when known; special groups by their kind. */
export function cloudItemLabel(x: CloudTopItem, t: (k: string) => string): string {
  if (x.group_kind === 'internet') return t('awsFlow.group.internet');
  if (x.group_kind === 'outside') return t('awsFlow.group.outside');
  return x.name && x.name !== x.label ? `${x.name} (${x.label})` : x.label;
}

/**
 * The range of the cloud status / degradation banner query. The page's range is anchored to the
 * start of the current minute (cached queries); the banner's counters are per hour, so in the first
 * minute after an hour that anchor equals the new hour and a counter just recorded (e.g. too_large)
 * fell outside the range and was not shown. The banner covers up to the end of the anchored minute.
 */
export function statusRange(range: { since: string; until: string }): {
  since: string;
  until: string;
} {
  return { since: range.since, until: new Date(Date.parse(range.until) + 60_000).toISOString() };
}
