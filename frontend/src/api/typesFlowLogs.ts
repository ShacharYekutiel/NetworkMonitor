// [1.10.0] Hand-written mirror of docs/api.md "[1.10.0] Phase 4, part 2: VPC Flow Logs"
// (feature `aws_flow_logs`). Field names are exact; the shapes are frozen by architecture § 15.2.
import type { FlowTop, FlowTopItem, FlowSeries } from './types3';
import type { AwsAccess, AwsTestResult } from './types4';

export type FlowLogDestination = 's3' | 'cwl';
export const FLOWLOG_DESTINATIONS: FlowLogDestination[] = ['s3', 'cwl'];
export type FlowLogHealth = 'ok' | 'warning' | 'error' | 'disabled';
export type FlowLogLevel = 'vpc' | 'subnet' | 'eni';
export type FlowLogLayout = 'auto' | 'plain' | 'hive';
export const FLOWLOG_LAYOUTS: FlowLogLayout[] = ['auto', 'plain', 'hive'];
export type FlowLogFieldSource = 'header' | 'describe' | 'admin' | 'default';

export type FlowLogDetected = {
  layout?: 'plain' | 'hive';
  hourly?: boolean;
  accounts?: string[];
  regions?: string[];
  flow_logs?: {
    id: string;
    resource_id: string;
    level: FlowLogLevel;
    log_format: string;
    destination: string;
  }[];
  fields?: string[];
  field_source?: FlowLogFieldSource;
  describe?: 'ok' | 'denied' | 'error';
  at?: string;
};

export const FLOWLOG_COUNTERS = [
  'objects',
  'events',
  'records',
  'bytes',
  'skipped_old',
  'unsupported_format',
  'foreign_keys',
  'failed_objects',
  'too_large',
  'changed_after_read',
  'parse_errors',
  'nodata',
  'skipdata',
  'action_unknown',
  'direction_unknown',
  'twin_skipped',
  'too_old',
  'conv_too_old',
  'deferred_pages',
  'deferred_partitions',
  'deferred_polls',
  'late_recovered',
  'throttled',
  'tail_overflow',
  'eni_limit',
  'vpc_limit',
  'aggregation_overflow',
  'db_error',
] as const;
export type FlowLogCounter = (typeof FLOWLOG_COUNTERS)[number];

export type FlowLogStats = {
  since: string | null;
  counters: Record<FlowLogCounter, number>;
  last_poll: {
    at: string;
    ms: number;
    objects: number;
    events: number;
    records: number;
    ok: boolean;
  } | null;
  lag_s: number | null;
  newest_object_at: string | null;
  delay_p99_s: number | null;
  delay_max_s: number | null;
  last_ok: string | null;
  last_error: { code: string; at: string } | null;
};

export type FlowLogSource = {
  id: number;
  name: string;
  enabled: boolean;
  destination: FlowLogDestination;
  /** null = the default connection */
  connection_id: number | null;
  /** read-only, resolved */
  connection: { id: number; name: string; is_default: boolean } | null;
  access: AwsAccess;
  region: string;
  bucket: string | null;
  bucket_owner: string | null;
  prefix: string;
  layout: FlowLogLayout;
  hourly: boolean | null;
  log_accounts: string[];
  log_regions: string[];
  flow_log_ids: string[];
  log_group: string | null;
  stream_prefix: string | null;
  fields: string[] | null;
  kms_key_arn: string | null;
  lookback_h: number;
  max_records_per_poll: number;
  cwl_overlap_s: number;
  cwl_safety_s: number;
  cwl_tail_s: number;
  cwl_slice_s: number;
  detected: FlowLogDetected;
  health: FlowLogHealth;
  health_reasons: string[];
  stats: FlowLogStats;
  last_test: { ok: boolean; at: string; by: string; error_code: string | null } | null;
  created_at: string;
  updated_at: string;
  /** [1.10.0 search] keep every record of this source for search (OFF by default) */
  raw_store: boolean;
  /** [1.10.0 search] record store usage (absent on a server before the record store) */
  raw?: FlowLogRawUsage | null;
};

/** `fields` also accepts one string ("${version} ${account-id} …"), split by the server. */
export type FlowLogSourceIn = Partial<
  Omit<
    FlowLogSource,
    | 'id'
    | 'connection'
    | 'detected'
    | 'health'
    | 'health_reasons'
    | 'stats'
    | 'last_test'
    | 'created_at'
    | 'updated_at'
    | 'fields'
    | 'raw'
  >
> & { fields?: string[] | string | null; test_id?: string | null };

export type FlowLogSample = {
  lines: number;
  records: number;
  parse_errors: number;
  nodata: number;
  skipdata: number;
  accept: number;
  reject: number;
  enis: string[];
  vpcs: string[];
  subnets: string[];
};

export type FlowLogTestResult = Omit<AwsTestResult, 'identity' | 'hop_identity'> & {
  identity: { account: string; arn: string } | null;
  hop_identity: { account: string; arn: string } | null;
  detected: FlowLogDetected & {
    newest_object_key_time: string | null;
    newest_record_end: string | null;
    sample: FlowLogSample | null;
    /** [1.10.0 search] null when the Test did not reach `parse` (absent on an older server) */
    estimate?: FlowLogVolumeEstimate | null;
  };
};

export type FlowLogTestRequest = { source_id: number | null; source: FlowLogSourceIn | null };

export type FlowLogDiscovered = {
  flow_log_id: string;
  resource_id: string;
  level: 'vpc' | 'subnet' | 'eni' | 'tgw' | 'tgw_attachment' | 'other';
  destination_type: 's3' | 'cwl' | 'firehose';
  /** "bucket/prefix" or the log group name */
  destination: string;
  log_format: string;
  fields: string[];
  max_aggregation_s: number | null;
  file_format: 'plain-text' | 'parquet' | null;
  hive: boolean | null;
  hourly: boolean | null;
  status: string;
  traffic_type: 'ACCEPT' | 'REJECT' | 'ALL' | null;
  supported: boolean;
  reason: null | 'transit_gateway' | 'parquet' | 'firehose';
  /** an existing source already reads this destination */
  source_id: number | null;
  /** null when !supported */
  prefill: FlowLogSourceIn | null;
};
export type FlowLogDiscoverRequest = {
  connection_id: number | null;
  access: AwsAccess | null;
  region: string;
  destination: FlowLogDestination | null;
};
export type FlowLogDiscoverResult = {
  items: FlowLogDiscovered[];
  truncated: boolean;
  error: { code: string; message: string } | null;
};

export type FlowLogPolicies = {
  reader_policy: Record<string, unknown> | null;
  bucket_policy: Record<string, unknown> | null;
  hop_caller_policy: Record<string, unknown> | null;
  hop_trust_policy: Record<string, unknown> | null;
  notes: string[];
};

// --- Flows API: cloud scope (viewer) ----------------------------------------------------------

export type CloudAction = 'accept' | 'reject' | 'all';
export const CLOUD_ACTIONS: CloudAction[] = ['accept', 'reject', 'all'];
export type CloudGroup = 'ip' | 'cidr' | 'eni' | 'subnet' | 'vpc';
export const CLOUD_GROUPS: CloudGroup[] = ['ip', 'cidr', 'eni', 'subnet', 'vpc'];
export type CloudBreakdownBy =
  'vpc' | 'subnet' | 'eni' | 'account' | 'region' | 'action' | 'source';
/** The breakdowns the Flows page offers (architecture § 15.2.15; the preference values). */
export const CLOUD_BREAKDOWNS = ['vpc', 'subnet', 'eni', 'account', 'action'] as const;
export type CloudBreakdownPref = (typeof CLOUD_BREAKDOWNS)[number];

export type CloudFlowScope = {
  scope: 'cloud';
  action?: CloudAction;
  account_id?: string;
  region?: string;
  vpc_id?: string;
  subnet_id?: string;
  eni_id?: string;
  source_id?: number;
};
export type FlowNames = 'inventory' | 'ids' | 'partial';
export type FlowDegraded = {
  source_id: number;
  source_name: string;
  /** a counter name or a health reason */
  code: string;
  count: number | null;
  since: string | null;
  /** the limit to raise */
  setting: string | null;
};

export type CloudGroupKind =
  'ip' | 'cidr' | 'named_cidr' | 'eni' | 'subnet' | 'vpc' | 'internet' | 'outside';

/** Additive fields of a cloud answer (`scope=cloud`). */
export type CloudTopItem = FlowTopItem & {
  eni_id?: string | null;
  vpc_id?: string | null;
  subnet_id?: string | null;
  name?: string | null;
  group_kind?: CloudGroupKind;
  in_eni?: string | null;
  out_eni?: string | null;
};
export type CloudTop = Omit<FlowTop, 'items'> & {
  scope?: 'cloud';
  approximate?: boolean;
  names?: FlowNames;
  degraded?: FlowDegraded[];
  items: CloudTopItem[];
};
export type CloudSeries = Omit<FlowSeries, 'interface'> & {
  scope?: 'cloud';
  approximate?: boolean;
  names?: FlowNames;
  degraded?: FlowDegraded[];
  interface: {
    exporter_id: number;
    if_index: number;
    name: string;
    eni_id?: string | null;
    speed_bps: number | null;
  } | null;
};

export type CloudFlowQuery = Omit<CloudFlowScope, 'scope'> & {
  scope: 'cloud';
  since?: string;
  until?: string;
  limit?: number;
};

export type CloudFlowStatusSource = {
  id: number;
  name: string;
  destination: FlowLogDestination;
  enabled: boolean;
  health: FlowLogHealth;
  health_reasons: string[];
  lag_s: number | null;
  last_poll: string | null;
  last_ok: string | null;
  newest_object_at: string | null;
  records_last_poll: number | null;
  last_error: { code: string; at: string } | null;
  /** [1.10.0 search] the source stores records for search */
  raw_store?: boolean;
};
export type CloudFlowStatus = {
  names: FlowNames;
  records_per_s: number;
  budget_per_s: number;
  sources: CloudFlowStatusSource[];
  degraded: FlowDegraded[];
};

export type CloudEntityKind = 'account' | 'region' | 'vpc' | 'subnet' | 'eni' | 'source';
export type CloudEntity = {
  kind: CloudEntityKind;
  id: string;
  name: string | null;
  account_id: string | null;
  region: string | null;
  vpc_id: string | null;
  subnet_id: string | null;
  last_seen: string | null;
  deleted: boolean;
};
export type CloudEntities = { items: CloudEntity[]; names: FlowNames };

export type CloudBreakdownItem = {
  key: string;
  label: string;
  name: string | null;
  accept_bytes: number;
  reject_bytes: number;
  /** subnet / eni only */
  sent_bytes: number | null;
  received_bytes: number | null;
  packets: number;
  flows: number;
  share: number;
};
export type CloudBreakdown = {
  since: string;
  until: string;
  source: 'minute' | 'hour';
  by: CloudBreakdownBy;
  total_bytes: number;
  items: CloudBreakdownItem[];
  other: { accept_bytes: number; reject_bytes: number };
  approximate: boolean;
  names: FlowNames;
  degraded: FlowDegraded[];
};

/** [prefs] `preferences.flows_cloud` (merge patch through PATCH /api/auth/me/preferences). */
export type FlowsCloudPref = {
  scope: 'device' | 'cloud';
  action: CloudAction;
  group: CloudGroup;
  breakdown_by: CloudBreakdownPref;
};

// --- [1.10.0 search] record store (docs/api.md "[1.10.0 search]") ------------------------------

export type FlowRecordsMode = 'hypertable' | 'partitioned' | 'table';

/** FlowLogSource.raw (admin) and the records status (viewer, no bucket). */
export type FlowLogRawUsage = {
  day: string | null;
  stored_today: number;
  dropped_today: number;
  stored_total: number;
  dropped_total: number;
  too_old_total: number;
  errors_total: number;
  first_stored_at: string | null;
  last_stored_at: string | null;
  approx_bytes: number | null;
  /** aws_flowlogs_raw_max_records_day (0 = unlimited) */
  budget: number;
  over_budget: boolean;
};

export type FlowRecordsSource = {
  id: number;
  name: string;
  raw_store: boolean;
  records_from: string | null;
  deleted: boolean;
};

export type FlowRecordsStatus = {
  /** null: the bootstrap did not run (database error) */
  mode: FlowRecordsMode | null;
  retention_h: number;
  /** null outside TimescaleDB */
  compress_after_h: number | null;
  compression: boolean | null;
  table_bytes: number | null;
  uncompressed_bytes: number | null;
  measured_row_bytes: number | null;
  oldest_record_at: string | null;
  /** now − retention */
  boundary: string;
  sources: (FlowRecordsSource & { usage: FlowLogRawUsage })[];
};

/** FlowLogTestResult.detected.estimate */
export type FlowLogVolumeEstimate = {
  records_per_day: number;
  basis: 's3_sample' | 'cwl_window';
  approximate: true;
  partial: boolean;
  lower_bound: boolean;
  measured: {
    partition?: string;
    objects_per_hour?: number;
    records_per_object?: number;
    window_s?: number;
    events?: number;
  };
  row_bytes: { plain: number; timescale: number };
  retention_h: number;
  /** plain_max: before a day partition drops */
  storage_bytes: { plain: number; plain_max: number; timescale: number };
  mode: FlowRecordsMode | null;
  budget: number;
  /** records a day the current budget would not store */
  over_budget_per_day: number;
};
