// [1.10.0] Hand-written mirror of docs/api.md "[1.10.0] Phase 4, part 2: VPC Flow Logs"
// (feature `cloud_traffic`). Field names are exact; the shapes are frozen by architecture § 15.2.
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
/** [1.10.0 search] `source` is "records" when served from the record store (FilterAnswer). */
export type CloudTop = Omit<FlowTop, 'items'> & {
  scope?: 'cloud';
  approximate?: boolean;
  names?: FlowNames;
  degraded?: FlowDegraded[];
  items: CloudTopItem[];
} & FilterAnswer;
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
} & FilterAnswer;

export type CloudFlowQuery = Omit<CloudFlowScope, 'scope'> & {
  scope: 'cloud';
  since?: string;
  until?: string;
  limit?: number;
  /** [1.10.0 search] the expression (never together with the legacy cloud parameters) */
  filter?: string;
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
  source: 'minute' | 'hour' | 'records';
  by: CloudBreakdownBy;
  total_bytes: number;
  items: CloudBreakdownItem[];
  other: { accept_bytes: number; reject_bytes: number };
  approximate: boolean;
  names: FlowNames;
  degraded: FlowDegraded[];
} & FilterAnswer;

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
  /** cloud_traffic_raw_max_records_day (0 = unlimited) */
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

// --- [1.10.0 search] search (docs/api.md "[1.10.0 search] Shapes") ------------------------------

export const FILTER_FIELDS = [
  'instance',
  'ip',
  'src_ip',
  'dst_ip',
  'port',
  'src_port',
  'dst_port',
  'protocol',
  'action',
  'direction',
  'eni',
  'subnet',
  'vpc',
  'account',
  'region',
  'source',
  'flow_direction',
  'tcp_flags',
] as const;
export type CloudFilterField = (typeof FILTER_FIELDS)[number];

/**
 * [1.10.0 search, on-prem] The device scope's fields (NetFlow / IPFIX / sFlow conversation
 * summaries; api.md "[1.10.0 search] On-prem flows"), in the order of the Add filter list.
 */
export const DEVICE_FILTER_FIELDS = [
  'exporter',
  'ip',
  'src_ip',
  'dst_ip',
  'port',
  'src_port',
  'dst_port',
  'protocol',
  'interface',
  'in_if',
  'out_if',
] as const;
export type DeviceFilterField = (typeof DEVICE_FILTER_FIELDS)[number];
/** a field of either scope's language */
export type FilterField = CloudFilterField | DeviceFilterField;
/** which language / data a search bar works with */
export type FlowSearchScope = 'cloud' | 'device';

export type NamedRef = {
  kind: 'instance' | 'eni' | 'subnet' | 'vpc' | 'account' | 'region' | 'source' | 'exporter';
  id: string;
  name: string | null;
  account_id: string | null;
  region: string | null;
  vpc_id: string | null;
  subnet_id: string | null;
  /** e.g. "10.0.1.10 · subnet web-a · eu-west-1" */
  detail: string | null;
};

export const FILTER_ERROR_CODES = [
  'syntax',
  'unknown_field',
  'bad_value',
  'unknown_name',
  'ambiguous_name',
  'too_many_matches',
  'lookup_timeout',
  'too_long',
  'too_many_terms',
  'too_deep',
  'too_many_values',
  'field_unavailable',
] as const;
export type FilterErrorCode = (typeof FILTER_ERROR_CODES)[number];

export type FilterError = {
  code: FilterErrorCode;
  /** English; the UI shows awsFlow.filter.err.<code> with the fields below */
  message: string;
  /** [start, end) in Unicode code points of `filter` */
  start: number;
  end: number;
  field: FilterField | null;
  expected: string[] | null;
  suggestion: string | null;
  /** ambiguous_name (≤ cloud_traffic_filter_candidates_max, default 10) */
  candidates: NamedRef[] | null;
  /** [1.10.0] how many matched, present only when `candidates` lists fewer */
  candidates_total?: number;
  /** unknown_name while the inventory lookup is unavailable */
  hint: 'inventory' | null;
  /** the limit to raise (too_* codes, too_many_matches) */
  setting: string | null;
};

export type FilterTerm = {
  start: number;
  end: number;
  simple: boolean;
  negated: boolean;
  field: FilterField | null;
  op: '=' | 'in' | null;
  values: string[];
  /** names of resolved ids */
  labels: (string | null)[];
};

export type FilterCoarse = {
  account_id?: string;
  region?: string;
  vpc_id?: string;
  subnet_id?: string;
  eni_id?: string;
  source_id?: number;
  action?: 'accept' | 'reject';
};

export type FilterInfo = {
  expr: string;
  /** canonical spelling (canonical field names, single spaces) */
  normalized: string;
  empty: boolean;
  /** the top-level AND list (chips = simple ones) */
  conjuncts: FilterTerm[];
  /** non-null → served from the summaries */
  coarse: FilterCoarse | null;
  rr: {
    eligible: boolean;
    kind: 'port' | 'conversation' | null;
    port: number | null;
    protocol: number | null;
    /** `scope`: the device scope has no requests-vs-replies view */
    reason: 'not_narrow' | 'scope' | null;
  };
  warnings: {
    code: 'no_data' | 'field_absent';
    field: FilterField;
    start: number;
    end: number;
    message: string;
  }[];
  resolved: {
    start: number;
    end: number;
    field: FilterField;
    value: string;
    ids: string[];
    label: string | null;
  }[];
};

export type FlowRecordsMeta = {
  /** the effective start: max(since, now − retention) */
  records_since: string;
  /** the request started before the retention */
  clipped: boolean;
  retention_h: number;
  /** the sources the scope can reach */
  sources: FlowRecordsSource[];
};

export type FlowRecord = {
  id: string;
  start: string;
  end: string;
  source_id: number;
  /** null: deleted source */
  source_name: string | null;
  account_id: string | null;
  region: string | null;
  vpc_id: string | null;
  subnet_id: string | null;
  eni_id: string | null;
  instance_id: string | null;
  eni_name: string | null;
  instance_name: string | null;
  subnet_name: string | null;
  vpc_name: string | null;
  src_ip: string | null;
  src_port: number;
  src_name: string | null;
  dst_ip: string | null;
  dst_port: number;
  dst_name: string | null;
  protocol: number;
  /** "tcp", "udp", … or null */
  protocol_name: string | null;
  action: 'accept' | 'reject' | null;
  direction: 'in' | 'out' | null;
  flow_direction: 'ingress' | 'egress' | null;
  tcp_flags: number | null;
  tcp_flag_names: ('fin' | 'syn' | 'rst' | 'syn-ack')[];
  pkt_src_ip: string | null;
  pkt_dst_ip: string | null;
  packets: number;
  bytes: number;
  log_status: 'ok' | 'nodata' | 'skipdata';
  counted: boolean;
};

export type FlowRecordPage = FlowRecordsMeta & {
  since: string;
  until: string;
  order: 'desc' | 'asc';
  items: FlowRecord[];
  next_cursor: string | null;
  has_more: boolean;
  filter: FilterInfo;
  names: FlowNames;
  degraded: FlowDegraded[];
};

export type FlowSuggestItem = {
  field: FilterField;
  /** what the chip / expression gets (an id for named kinds) */
  value: string;
  /** what the list shows ("web-1", "10.0.1.10 (web-1)", "443 (https)") */
  label: string;
  kind: NamedRef['kind'] | 'ip' | 'port' | 'enum';
  id: string | null;
  detail: string | null;
  match: 'name' | 'id' | 'value';
};

export type FlowSuggest = {
  field: FilterField | 'any' | 'fields';
  items: FlowSuggestItem[];
  truncated: boolean;
  names: FlowNames;
};

export type FlowRecordsQuery = {
  filter: string;
  since: string;
  until: string;
  action?: CloudAction;
  symmetric?: boolean;
  order?: 'desc' | 'asc';
  limit?: number;
  cursor?: string;
};

/** Additive fields of a summary answer asked with `filter` (api.md: basis rule). */
export type FilterAnswer = {
  filter?: FilterInfo;
  records_since?: string;
  clipped?: boolean;
  retention_h?: number;
  sources?: FlowRecordsSource[];
};

/** [prefs] `flows_saved_filters` (data-model § [search] Preference). */
/** `scope` absent = the AWS scope (entries saved before the on-prem search have none). */
export type SavedFlowFilter = { name: string; expr: string; scope?: 'device' | 'cloud' };

// --- [1.10.0 search] requests vs replies (api.md "[1.10.0 search]", GET /api/flows/cloud/rr) ---

export type RrState = 'ok' | 'red' | 'idle' | 'missing' | 'pending';
export type RrPoint = {
  /** bucket start */
  t: string;
  req_packets: number;
  rep_packets: number;
  answered_packets: number;
  ratio: number | null;
  req_rejected_packets: number;
  rep_rejected_packets: number;
  conversations: number;
  syn: number | null;
  syn_ack: number | null;
  syn_unanswered: number | null;
  state: RrState;
  missing: 'nodata' | 'skipdata' | null;
};
export type RrSpan = {
  start: string;
  end: string;
  state: 'red';
  req_packets: number;
  rep_packets: number;
  answered_packets: number;
  ratio: number;
  /** floor(ratio × 100) */
  pct: number;
};
export type RrSeries = FlowRecordsMeta & {
  since: string;
  until: string;
  bucket_s: number;
  window_s: 60 | 600;
  orientation: 'in' | 'out';
  orientation_source: 'filter_port' | 'lower_port' | 'request';
  service: { port: number | null; protocol: number | null };
  threshold_pct: number;
  min_requests: number;
  tcp_flags: boolean;
  /** buckets from here on are "pending" */
  pending_from: string | null;
  points: RrPoint[];
  spans: RrSpan[];
  filter: FilterInfo;
  names: FlowNames;
  degraded: FlowDegraded[];
};
export type RrQuery = {
  filter: string;
  since: string;
  until: string;
  bucket_s?: number;
  orientation?: 'auto' | 'in' | 'out';
};

// --- [1.10.0 search, exposure] Internet exposure (docs/api.md "[1.10.0 search] Internet exposure")

export type ExposureAction = 'all' | 'accept' | 'reject';
export type ExposureQuery = {
  since: string;
  until: string;
  action?: ExposureAction;
  /** an optional extra narrowing in the search language */
  filter?: string;
};
export type ExposureCounts = { packets: number; bytes: number };
export type ExposureSource = {
  ip: string;
  packets: number;
  bytes: number;
  action_mix: 'accept' | 'reject' | 'mixed' | 'none';
};
/** One row: an ENI, a protocol and a destination port reached from public addresses. */
export type ExposureItem = {
  target: {
    eni: string;
    instance_id: string | null;
    /** from the AWS inventory (Name tag): untrusted text */
    name: string | null;
    subnet_id: string | null;
    vpc_id: string | null;
  };
  protocol: number;
  protocol_name: string | null;
  port: number;
  sensitive: boolean;
  /** distinct public source addresses */
  public_sources: number;
  records: number;
  packets: number;
  bytes: number;
  accept: ExposureCounts;
  reject: ExposureCounts;
  first_seen: string;
  last_seen: string;
  /** ≤ cloud_traffic_exposure_top_sources, most packets first */
  top_sources: ExposureSource[];
  /** the public sources beyond top_sources (never cut silently) */
  more_sources: number;
  /** the row as a search filter: opened with the same range it returns exactly these records */
  search_q: string | null;
  /** why there is no search_q: an ENI id that is not id-shaped, or a filter limit code */
  search_q_reason: string | null;
  /** [1.11 exposure rollup] present only while `cloud_traffic_exposure_reject_rollup` is ON:
   * null on a per-port row; on a merged row of rejected-only ports, the range (`port` =
   * `port_from`) and how many ports it merges */
  rollup?: ExposureRollup | null;
};
export type ExposureRollup = { port_from: number; port_to: number; ports: number };
export type Exposure = FlowRecordsMeta & {
  since: string;
  until: string;
  action: ExposureAction;
  /** "no_records_stored": no source stores records (turn on "Store records for search") */
  reason: 'no_records_stored' | null;
  items: ExposureItem[];
  truncated: boolean;
  row_cap: number;
  row_cap_setting: string;
  top_sources_n: number;
  sensitive_ports: number[];
  filter: FilterInfo;
  names: FlowNames;
  untrusted_fields: string[];
  degraded: FlowDegraded[];
  /** [1.11 exposure rollup] present only while the rollup is ON */
  reject_rollup?: { min_ports: number; setting: string; min_ports_setting: string };
};

// --- [1.10.0 search, on-prem] device scope (docs/api.md "[1.10.0 search] On-prem flows") ---------

/** One conversation row: one exporter, one minute, one conversation of the summaries. */
export type DeviceFlowRecord = {
  id: string;
  time: string;
  exporter_id: number;
  exporter_address: string | null;
  device_id: number | null;
  device_name: string | null;
  in_if: number;
  in_if_name: string;
  out_if: number;
  out_if_name: string;
  src_ip: string;
  src_name: string | null;
  /** 0 when it is the client side (only the service port is kept) */
  src_port: number;
  dst_ip: string;
  dst_name: string | null;
  dst_port: number;
  protocol: number;
  protocol_name: string | null;
  service: string | null;
  packets: number;
  bytes: number;
  flows: number;
};

export type DeviceFlowRecordPage = {
  since: string;
  until: string;
  records_since: string;
  clipped: boolean;
  retention_h: number;
  top_conversations: number;
  unsearched_bytes: number;
  source: 'conversations';
  order: 'desc' | 'asc';
  items: DeviceFlowRecord[];
  next_cursor: string | null;
  has_more: boolean;
  filter: FilterInfo;
};

export type DeviceFlowRecordsQuery = {
  filter?: string;
  since: string;
  until: string;
  exporter_id?: number;
  order?: 'desc' | 'asc';
  limit?: number;
  cursor?: string;
};

export type DeviceSearchStatus = {
  /** flow_raw_retention_hours: how long the conversation summaries are kept */
  retention_h: number;
  boundary: string;
  /** flow_top_conversations: kept per exporter and minute */
  top_conversations: number;
  rollup: 'cagg' | 'table' | null;
};
