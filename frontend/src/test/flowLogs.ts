// [1.10.0] Fixtures of the VPC Flow Logs UI (Vitest only; never imported by the app). Built from
// the examples of docs/api.md "[1.10.0] Phase 4, part 2" (the frozen shapes): the S3 source
// `central-logs`, the CloudWatch Logs source `prod-cwl`, the failed `list` step, the cloud talkers.
import type {
  AwsHint,
  CloudBreakdown,
  CloudFlowStatus,
  CloudTop,
  FlowLogCounter,
  FlowLogDiscoverResult,
  FlowLogRawUsage,
  FlowLogSource,
  FlowLogTestResult,
  FlowLogVolumeEstimate,
  FlowRecordsStatus,
  FilterCoarse,
  FilterField,
  FilterInfo,
  FilterTerm,
  FlowRecord,
  FlowRecordPage,
  FlowSuggest,
  RrPoint,
  RrSeries,
} from '../api/types';
import { FLOWLOG_COUNTERS } from '../api/types';
import type { Route } from './aws';

export const READER_ROLE = 'arn:aws:iam::123456789010:role/netmon-flowlogs-reader';
export const EXT_ID = 'Zq81kP0wNw2s7XbD4mVc9LrT6aYe3HfG';
export const VPC = 'vpc-0a1b2c3d4e5f67890';
export const ENI_A = 'eni-0aaaaaaaaaaaaaaaa';

const zero = Object.fromEntries(FLOWLOG_COUNTERS.map((k) => [k, 0])) as Record<
  FlowLogCounter,
  number
>;

/** api.md "Example POST /api/cloud/traffic/sources (S3)" as stored. */
export function mkSource(id: number, extra: Partial<FlowLogSource> = {}): FlowLogSource {
  return {
    id,
    name: 'central-logs',
    enabled: true,
    destination: 's3',
    connection_id: null,
    connection: { id: 1, name: 'Default', is_default: true },
    access: { mode: 'assume_role', role_arn: READER_ROLE, external_id: EXT_ID },
    region: 'eu-west-1',
    bucket: 'example-flow-logs',
    bucket_owner: '123456789010',
    prefix: 'central/',
    layout: 'auto',
    hourly: null,
    log_accounts: [],
    log_regions: ['eu-west-1'],
    flow_log_ids: [],
    log_group: null,
    stream_prefix: null,
    fields: null,
    kms_key_arn: null,
    lookback_h: 6,
    max_records_per_poll: 2_000_000,
    cwl_overlap_s: 1200,
    cwl_safety_s: 60,
    cwl_tail_s: 300,
    cwl_slice_s: 300,
    detected: { layout: 'hive', hourly: true, accounts: ['123456789010'] },
    health: 'ok',
    health_reasons: [],
    stats: {
      since: '2026-12-01T00:00:00Z',
      counters: { ...zero, objects: 40, records: 120_000, skipped_old: 12 },
      last_poll: {
        at: '2026-12-09T02:55:00Z',
        ms: 820,
        objects: 3,
        events: 0,
        records: 4200,
        ok: true,
      },
      lag_s: 420,
      newest_object_at: '2026-12-09T02:50:00Z',
      delay_p99_s: 300,
      delay_max_s: 540,
      last_ok: '2026-12-09T02:55:00Z',
      last_error: null,
    },
    last_test: { ok: true, at: '2026-12-08T10:00:00Z', by: 'admin', error_code: null },
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-08T10:00:00Z',
    raw_store: false,
    raw: null,
    ...extra,
  };
}

/** api.md example CloudWatch Logs source (disabled). */
export const cwlSource = mkSource(2, {
  name: 'prod-cwl',
  enabled: false,
  destination: 'cwl',
  access: { mode: 'direct', role_arn: null, external_id: null },
  bucket: null,
  bucket_owner: null,
  prefix: '',
  log_regions: [],
  log_group: '/aws/vpc/flowlogs',
  fields: ['version', 'vpc-id', 'subnet-id', 'interface-id', 'srcaddr', 'dstaddr', 'bytes'],
  health: 'disabled',
  last_test: null,
});

const step = (s: string, hop: 0 | 1 | null, ok = true) => ({
  step: s,
  hop,
  ok,
  detail: '',
  ms: 10,
  error_code: null,
  hints: [],
});

export const okTest: FlowLogTestResult = {
  ok: true,
  test_id: 't_5f0c',
  expires_at: new Date(Date.now() + 900_000).toISOString(),
  steps: [
    step('config', null),
    step('credentials', 0),
    step('identity', 0),
    step('hop', 1),
    step('hop_identity', 1),
    {
      ...step('describe_flow_logs', 1),
      hints: [{ code: 'describe_flow_logs_optional', text: 'optional', values: {} }],
    },
    step('list', 1),
    step('read', 1),
    step('parse', null),
  ],
  warnings: ['describe_denied'],
  error: null,
  identity: { account: '111111111111', arn: 'arn:aws:iam::111111111111:role/netmon-base' },
  hop_identity: { account: '123456789010', arn: READER_ROLE },
  detected: {
    layout: 'hive',
    hourly: true,
    accounts: ['123456789010'],
    regions: ['eu-west-1'],
    fields: ['version', 'account-id', 'interface-id', 'srcaddr', 'dstaddr', 'bytes'],
    field_source: 'header',
    newest_object_key_time: '2026-12-09T02:50:00Z',
    newest_record_end: '2026-12-09T02:49:00Z',
    sample: {
      lines: 1001,
      records: 1000,
      parse_errors: 0,
      nodata: 1,
      skipdata: 0,
      accept: 950,
      reject: 50,
      enis: [ENI_A],
      vpcs: [VPC],
      subnets: [],
    },
  },
};

/** api.md "Example Test step (failed list)". */
export const failedListTest: FlowLogTestResult = {
  ...okTest,
  ok: false,
  test_id: null,
  expires_at: null,
  warnings: [],
  error: { code: 'aws_s3_access_denied', message: 'refused' },
  steps: [
    step('config', null),
    step('credentials', 0),
    step('identity', 0),
    {
      step: 'list',
      hop: 1,
      ok: false,
      ms: 182,
      error_code: 'aws_s3_access_denied',
      detail: 'ListObjectsV2 example-flow-logs/central/AWSLogs/ was refused',
      hints: [
        {
          code: 's3_list_permission',
          text: 'Allow s3:ListBucket on arn:aws:s3:::example-flow-logs with the condition s3:prefix = central/AWSLogs/* for arn:aws:iam::123456789010:role/netmon-flowlogs-reader.',
          values: {
            bucket: 'example-flow-logs',
            prefix: 'central/AWSLogs/*',
            role_arn: READER_ROLE,
          },
        },
      ],
    },
  ],
  detected: { newest_object_key_time: null, newest_record_end: null, sample: null },
};

const TLS_CAUSE =
  'Cannot reach example-flow-logs.s3.il-central-1.amazonaws.com: ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)';
const tlsHints = (host: string, service: string): AwsHint[] => [
  {
    code: 'tls_corporate_ca',
    text: `The certificate presented for ${host} is not trusted`,
    values: { host },
  },
  {
    code: 'vpc_endpoint_or_proxy',
    text: `Allow ${host} through the proxy`,
    values: { host, service, region: 'il-central-1' },
  },
];

/** [1.10.0] owner's first real-AWS run: a TLS-inspecting proxy (untrusted corporate CA). */
export const tlsFailedTest: FlowLogTestResult = {
  ...failedListTest,
  warnings: ['sts_unreachable', 'describe_error', 'format_vpc_id'],
  error: { code: 'aws_network', message: `ListObjectsV2 example-flow-logs/AWSLogs/: ${TLS_CAUSE}` },
  steps: [
    step('config', null),
    step('credentials', 0),
    {
      ...step('describe_flow_logs', 0),
      detail: `warning: DescribeFlowLogs failed (${TLS_CAUSE.replace('example-flow-logs.s3', 'ec2')})`,
      hints: tlsHints('ec2.il-central-1.amazonaws.com', 'ec2'),
    },
    {
      step: 'list',
      hop: 0,
      ok: false,
      ms: 144,
      error_code: 'aws_network',
      detail: `ListObjectsV2 example-flow-logs/AWSLogs/: ${TLS_CAUSE}`,
      hints: tlsHints('example-flow-logs.s3.il-central-1.amazonaws.com', 's3'),
    },
  ],
};

export const discovered: FlowLogDiscoverResult = {
  truncated: false,
  error: null,
  items: [
    {
      flow_log_id: 'fl-0123456789abcdef0',
      resource_id: VPC,
      level: 'vpc',
      destination_type: 's3',
      destination: 'example-flow-logs/central/',
      log_format: '${version} ${account-id} ${interface-id} ${srcaddr} ${dstaddr}',
      fields: ['version', 'account-id', 'interface-id', 'srcaddr', 'dstaddr'],
      max_aggregation_s: 600,
      file_format: 'plain-text',
      hive: true,
      hourly: true,
      status: 'ACTIVE',
      traffic_type: 'ALL',
      supported: true,
      reason: null,
      source_id: null,
      prefill: {
        name: 'fl-0123456789abcdef0',
        destination: 's3',
        region: 'eu-west-1',
        bucket: 'example-flow-logs',
        bucket_owner: '123456789010',
        prefix: 'central/',
        layout: 'hive',
        hourly: true,
        flow_log_ids: ['fl-0123456789abcdef0'],
      },
    },
    {
      flow_log_id: 'fl-0fedcba9876543210',
      resource_id: 'vpc-0ffffffffffffffff',
      level: 'vpc',
      destination_type: 's3',
      destination: 'example-flow-logs/parquet/',
      log_format: '${version} ${srcaddr}',
      fields: ['version', 'srcaddr'],
      max_aggregation_s: 60,
      file_format: 'parquet',
      hive: false,
      hourly: false,
      status: 'ACTIVE',
      traffic_type: 'ALL',
      supported: false,
      reason: 'parquet',
      source_id: null,
      prefill: null,
    },
  ],
};

/** api.md "Example GET /api/flows/top/talkers?scope=cloud&…&action=reject". */
export const cloudTalkers: CloudTop = {
  since: '2026-12-09T02:00:00Z',
  until: '2026-12-09T03:00:00Z',
  source: 'minute',
  scope: 'cloud',
  total_bytes: 180,
  other_bytes: 0,
  approximate: false,
  names: 'ids',
  degraded: [],
  items: [
    {
      key: '10.0.1.10',
      label: '10.0.1.10',
      ip: '10.0.1.10',
      hostname: null,
      device_id: null,
      eni_id: ENI_A,
      vpc_id: VPC,
      subnet_id: null,
      name: null,
      group_kind: 'ip',
      bytes: 120,
      packets: 2,
      flows: 1,
      share: 0.667,
    },
    {
      key: '198.51.100.7',
      label: '198.51.100.7',
      ip: '198.51.100.7',
      hostname: null,
      device_id: null,
      eni_id: null,
      vpc_id: null,
      subnet_id: null,
      name: null,
      group_kind: 'ip',
      bytes: 60,
      packets: 1,
      flows: 1,
      share: 0.333,
    },
  ],
};

export const emptyTop: CloudTop = { ...cloudTalkers, total_bytes: 0, items: [] };

export const cloudStatus: CloudFlowStatus = {
  names: 'ids',
  records_per_s: 1200.5,
  budget_per_s: 20000,
  sources: [
    {
      id: 1,
      name: 'central-logs',
      destination: 's3',
      enabled: true,
      health: 'warning',
      health_reasons: ['falling_behind'],
      lag_s: 420,
      last_poll: '2026-12-09T02:55:00Z',
      last_ok: '2026-12-09T02:55:00Z',
      newest_object_at: '2026-12-09T02:50:00Z',
      records_last_poll: 4200,
      last_error: null,
    },
  ],
  degraded: [
    {
      source_id: 1,
      source_name: 'central-logs',
      code: 'skipped_old',
      count: 12,
      since: '2026-12-09T02:00:00Z',
      setting: null,
    },
  ],
};

export const breakdownVpc: CloudBreakdown = {
  since: '2026-12-09T02:00:00Z',
  until: '2026-12-09T03:00:00Z',
  source: 'minute',
  by: 'vpc',
  total_bytes: 1000,
  items: [
    {
      key: VPC,
      label: VPC,
      name: null,
      accept_bytes: 900,
      reject_bytes: 100,
      sent_bytes: null,
      received_bytes: null,
      packets: 10,
      flows: 4,
      share: 1,
    },
  ],
  other: { accept_bytes: 0, reject_bytes: 0 },
  approximate: false,
  names: 'ids',
  degraded: [],
};

/** Path of a URL without its query. */
export const pathOf = (url: string) => url.split('?')[0];
/** Query of a URL as an object (single values). */
export const queryOf = (url: string) =>
  Object.fromEntries(new URLSearchParams(url.split('?')[1] ?? '').entries());

/** Handlers of the cloud flows read endpoints (api.md examples). */
export const cloudFlowRoutes: Route = (m, url) => {
  if (m !== 'GET') return undefined;
  const p = pathOf(url);
  if (p === '/api/flows/cloud/status') return { status: 200, body: cloudStatus };
  // [1.10.0 search] the stand-in analysis; `prt` is the api.md unknown-field example
  if (p === '/api/flows/search/filter' && queryOf(url).source === 'cloud') {
    const f = queryOf(url).filter ?? '';
    return / prt /.test(f)
      ? { status: 422, body: { error: prtError } }
      : { status: 200, body: fakeFilterInfo(f) };
  }
  if (p === '/api/flows/cloud/entities') {
    const kind = queryOf(url).kind;
    const ids: Record<string, string> = { vpc: VPC, eni: ENI_A };
    const items = ids[kind]
      ? [
          {
            kind,
            id: ids[kind],
            name: null,
            account_id: '123456789010',
            region: 'eu-west-1',
            vpc_id: VPC,
            subnet_id: null,
            last_seen: null,
            deleted: false,
          },
        ]
      : [];
    return { status: 200, body: { items, names: 'ids' } };
  }
  if (p === '/api/flows/cloud/breakdown') return { status: 200, body: breakdownVpc };
  if (p === '/api/flows/top/talkers') return { status: 200, body: cloudTalkers };
  if (p.startsWith('/api/flows/top/')) return { status: 200, body: emptyTop };
  if (p === '/api/flows/series')
    return {
      status: 200,
      body: {
        since: cloudTalkers.since,
        until: cloudTalkers.until,
        bucket_s: 60,
        source: 'minute',
        interface: null,
        series: [],
      },
    };
  return undefined;
};

// --- [1.10.0 search] record store (api.md "[1.10.0 search]") ---------------------------------

/** A Test estimate: 1.2M records a day, plain PostgreSQL, budget 1M. */
export const estimate: FlowLogVolumeEstimate = {
  records_per_day: 1_200_000,
  basis: 's3_sample',
  approximate: true,
  partial: true,
  lower_bound: false,
  measured: {
    partition: 'AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/09/',
    objects_per_hour: 12,
    records_per_object: 4166,
  },
  row_bytes: { plain: 345, timescale: 40 },
  retention_h: 72,
  storage_bytes: { plain: 1_240_000_000, plain_max: 1_650_000_000, timescale: 150_000_000 },
  mode: 'partitioned',
  budget: 1_000_000,
  over_budget_per_day: 200_000,
};

export const okTestWithEstimate: FlowLogTestResult = {
  ...okTest,
  detected: { ...okTest.detected, estimate },
};

export function mkRaw(extra: Partial<FlowLogRawUsage> = {}): FlowLogRawUsage {
  return {
    day: '2026-12-10',
    stored_today: 412_000,
    dropped_today: 0,
    stored_total: 1_900_000,
    dropped_total: 0,
    too_old_total: 0,
    errors_total: 0,
    first_stored_at: '2026-12-08T09:12:00Z',
    last_stored_at: '2026-12-10T10:55:00Z',
    approx_bytes: 640_000_000,
    budget: 0,
    over_budget: false,
    ...extra,
  };
}

export const recordsStatus: FlowRecordsStatus = {
  mode: 'partitioned',
  retention_h: 72,
  compress_after_h: null,
  compression: null,
  table_bytes: 640_000_000,
  uncompressed_bytes: null,
  measured_row_bytes: 337,
  oldest_record_at: '2026-12-08T09:12:00Z',
  boundary: '2026-12-07T11:00:00Z',
  sources: [
    {
      id: 1,
      name: 'central-logs',
      raw_store: true,
      records_from: '2026-12-08T09:12:00Z',
      deleted: false,
      usage: mkRaw(),
    },
  ],
};

// --- [1.10.0 search] search fixtures (api.md "[1.10.0 search]" examples) ------------------------

const COARSE: Record<string, keyof FilterCoarse> = {
  account: 'account_id',
  region: 'region',
  vpc: 'vpc_id',
  subnet: 'subnet_id',
  eni: 'eni_id',
};

/**
 * A stand-in for GET /api/flows/search/filter?source=cloud in unit tests (the real analysis is the server's): the
 * top-level ` AND ` list of plain `field = value` / `NOT field = value` comparisons become simple
 * conjuncts (code-point positions), anything else one non-simple conjunct.
 */
export function fakeFilterInfo(expr: string, labels: Record<string, string> = {}): FilterInfo {
  const conjuncts: FilterTerm[] = [];
  const simpleRe = /^(NOT )?([a-z_]+) = ("[^"]*"|\S+)$/;
  let at = 0;
  const pieces = expr.includes('(') || / OR /i.test(expr) ? [expr] : expr.split(' AND ');
  for (const piece of pieces) {
    const start = at;
    const end = start + Array.from(piece).length;
    at = end + 5;
    const m = simpleRe.exec(piece);
    if (m) {
      const value = m[3].startsWith('"') ? m[3].slice(1, -1) : m[3];
      conjuncts.push({
        start,
        end,
        simple: true,
        negated: !!m[1],
        field: m[2] as FilterField,
        op: '=',
        values: [value],
        labels: [labels[value] ?? null],
      });
    } else
      conjuncts.push({
        start,
        end,
        simple: false,
        negated: false,
        field: null,
        op: null,
        values: [],
        labels: [],
      });
  }
  const coarse: FilterCoarse = {};
  const allCoarse = conjuncts.every((c) => {
    if (!c.simple || c.negated || !c.field) return false;
    if (c.field === 'action') {
      coarse.action = c.values[0].toLowerCase() as 'accept' | 'reject';
      return true;
    }
    const k = COARSE[c.field];
    if (!k) return false;
    (coarse as Record<string, string>)[k] = c.values[0];
    return true;
  });
  return {
    expr,
    normalized: expr,
    empty: !expr.trim(),
    conjuncts,
    coarse: allCoarse ? coarse : null,
    rr: rrOf(conjuncts),
    warnings: [],
    resolved: [],
  };
}

/** The stand-in `rr` eligibility: one simple `port|src_port|dst_port = <number>` conjunct. */
function rrOf(conjuncts: FilterTerm[]): FilterInfo['rr'] {
  const p = conjuncts.find(
    (c) =>
      c.simple &&
      !c.negated &&
      ['port', 'src_port', 'dst_port'].includes(c.field ?? '') &&
      /^\d+$/.test(c.values[0] ?? ''),
  );
  return p
    ? { eligible: true, kind: 'port', port: Number(p.values[0]), protocol: null, reason: null }
    : { eligible: false, kind: null, port: null, protocol: null, reason: 'not_narrow' };
}

/** api.md: `instance = web-1 AND prt = 1` → 422 filter_invalid. */
export const prtError = {
  code: 'filter_invalid',
  message: "Unknown field 'prt'",
  details: [
    {
      code: 'unknown_field',
      message: "Unknown field 'prt' (did you mean 'port'?)",
      start: 21,
      end: 24,
      field: null,
      expected: null,
      suggestion: 'port',
      candidates: null,
      hint: null,
      setting: null,
    },
  ],
};

/** api.md "Example GET /api/flows/search/records?source=cloud?filter=port = 3343 AND instance = sql-node-2…". */
export const recordA: FlowRecord = {
  id: '48211907',
  start: '2026-12-10T14:10:00Z',
  end: '2026-12-10T14:11:00Z',
  source_id: 3,
  source_name: 'central-logs',
  account_id: '123456789010',
  region: 'eu-west-1',
  vpc_id: 'vpc-0a1b2c3d4e5f67890',
  subnet_id: 'subnet-0123456789abcdef0',
  eni_id: 'eni-0aaaaaaaaaaaaaaaa',
  instance_id: 'i-0123456789abcdef0',
  eni_name: null,
  instance_name: 'sql-node-2',
  subnet_name: 'db-a',
  vpc_name: 'prod',
  src_ip: '10.0.2.40',
  src_port: 3343,
  src_name: 'sql-node-2',
  dst_ip: '10.20.0.5',
  dst_port: 3343,
  dst_name: null,
  protocol: 17,
  protocol_name: 'udp',
  action: 'accept',
  direction: 'out',
  flow_direction: 'egress',
  tcp_flags: null,
  tcp_flag_names: [],
  pkt_src_ip: '10.0.2.40',
  pkt_dst_ip: '10.20.0.5',
  packets: 37,
  bytes: 3108,
  log_status: 'ok',
  counted: true,
};
export const recordB: FlowRecord = {
  ...recordA,
  id: '48211906',
  src_ip: '10.20.0.5',
  src_name: null,
  dst_ip: '10.0.2.40',
  dst_name: 'sql-node-2',
  direction: 'in',
  flow_direction: 'ingress',
  pkt_src_ip: '10.20.0.5',
  pkt_dst_ip: '10.0.2.40',
  packets: 60,
  bytes: 5040,
};

export function recordPage(
  expr: string,
  items: FlowRecord[] = [recordA, recordB],
  extra: Partial<FlowRecordPage> = {},
): FlowRecordPage {
  return {
    since: '2026-12-10T14:10:00Z',
    until: '2026-12-10T14:11:00Z',
    records_since: '2026-12-10T14:10:00Z',
    clipped: false,
    retention_h: 72,
    order: 'desc',
    has_more: false,
    next_cursor: null,
    names: 'inventory',
    degraded: [],
    sources: [
      {
        id: 3,
        name: 'central-logs',
        raw_store: true,
        records_from: '2026-12-08T09:12:00Z',
        deleted: false,
      },
    ],
    filter: fakeFilterInfo(expr),
    items,
    ...extra,
  };
}

/** api.md "Example GET /api/flows/search/suggest?source=cloud?q=web". */
export const suggestWeb: FlowSuggest = {
  field: 'any',
  truncated: false,
  names: 'inventory',
  items: [
    {
      field: 'instance',
      value: 'i-0aaaaaaaaaaaaaaa1',
      label: 'web-1',
      kind: 'instance',
      id: 'i-0aaaaaaaaaaaaaaa1',
      detail: '10.0.1.10 · subnet web-a · eu-west-1',
      match: 'name',
    },
    {
      field: 'instance',
      value: 'i-0aaaaaaaaaaaaaaa2',
      label: 'web-2',
      kind: 'instance',
      id: 'i-0aaaaaaaaaaaaaaa2',
      detail: '10.0.1.11 · subnet web-a · eu-west-1',
      match: 'name',
    },
    {
      field: 'subnet',
      value: 'subnet-0123456789abcdef1',
      label: 'web-a',
      kind: 'subnet',
      id: 'subnet-0123456789abcdef1',
      detail: '10.0.1.0/24 · vpc prod',
      match: 'name',
    },
  ],
};

// --- [1.10.0 search] C: requests vs replies (api.md "Example GET /api/flows/cloud/rr") ----------

/**
 * The 3343 walkthrough, 14:00–14:40 in 1-minute buckets: 60 in / 60 out, except 14:10–14:24 with
 * 37 / 38 replies (one red span: 900 received, 560 replies, 62%), a NODATA minute at 14:30 and the
 * last three minutes pending. `tcp` adds SYN-without-SYN-ACK at 14:05.
 */
export function rrSeries(extra: Partial<RrSeries> = {}, tcp = false): RrSeries {
  const t0 = Date.parse('2026-12-10T14:00:00Z');
  const points: RrPoint[] = Array.from({ length: 40 }, (_, i) => {
    const t = new Date(t0 + i * 60_000).toISOString();
    const red = i >= 10 && i < 25;
    const rep = red ? (i < 20 ? 37 : 38) : 60;
    const state: RrPoint['state'] = i === 30 ? 'missing' : i >= 37 ? 'pending' : red ? 'red' : 'ok';
    return {
      t,
      req_packets: i === 30 ? 0 : 60,
      rep_packets: i === 30 ? 0 : rep,
      answered_packets: i === 30 ? 0 : rep,
      ratio: i === 30 ? null : Math.round((rep / 60) * 1000) / 1000,
      req_rejected_packets: 0,
      rep_rejected_packets: 0,
      conversations: 1,
      syn: tcp ? (i === 5 ? 3 : 0) : null,
      syn_ack: tcp ? 0 : null,
      syn_unanswered: tcp ? (i === 5 ? 3 : 0) : null,
      state,
      missing: i === 30 ? 'nodata' : null,
    };
  });
  return {
    since: '2026-12-10T14:00:00Z',
    until: '2026-12-10T14:40:00Z',
    records_since: '2026-12-10T14:00:00Z',
    clipped: false,
    retention_h: 72,
    bucket_s: 60,
    window_s: 60,
    orientation: 'in',
    orientation_source: 'filter_port',
    service: { port: 3343, protocol: 17 },
    threshold_pct: 80,
    min_requests: 10,
    tcp_flags: tcp,
    pending_from: '2026-12-10T14:37:00Z',
    points,
    spans: [
      {
        start: '2026-12-10T14:10:00Z',
        end: '2026-12-10T14:25:00Z',
        state: 'red',
        req_packets: 900,
        rep_packets: 610,
        answered_packets: 560,
        ratio: 0.622,
        pct: 62,
      },
    ],
    sources: [
      {
        id: 3,
        name: 'central-logs',
        raw_store: true,
        records_from: '2026-12-08T09:12:00Z',
        deleted: false,
      },
    ],
    filter: fakeFilterInfo('port = 3343 AND instance = sql-node-2'),
    names: 'inventory',
    degraded: [],
    ...extra,
  };
}
