// [1.10.0] part 2: helpers of the VPC Flow Logs specs 100 / 101 (docs/architecture.md § 15.2.16, § 15.2.20 Q3).
// The AWS side is the shared Bedrock mock started by run.sh ($BEDROCK_URL) with its flow-log stubs
// (tests/sim/aws/mock_s3.py, mock_logs.py, mock_ec2_flowlogs.py), driven over HTTP through
// `POST $BEDROCK_URL/_flowlogs` (tests/sim/aws/mock_flowlogs_control.py). The fixtures are generated at test
// time by tests/sim/aws/flowlogs/build.py inside the mock (their key and record times must lie inside the
// source's lookback). NetworkMonitor reaches the stubs only through the connection's endpoint overrides
// (s3 / logs / ec2 of REGION → the mock), i.e. through the read-only transport with its operation allowlist.
import { expect } from '@playwright/test';
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { type Api } from './helpers';
import { raw } from './lab';
import { setFeatures } from './lab3';
import { AK, BEDROCK_URL, MOCK_ENDPOINT, SK } from './lab3b';

export const REGION = 'eu-west-1';
/** The mock's static access key belongs to this account (arn:aws:iam::111122223333:user/netmon-static). */
export const OWNER = '111122223333';
/** The account the flow logs are of (records' account-id, the AWSLogs/<account>/ level). */
export const ACCT = '123456789010';
export const BUCKET = 'qa-e2e-flow-logs';
export const PREFIX = 'central/';
export const LOG_GROUP = '/aws/vpc/qa-e2e-flowlogs';
export const CONN_NAME = 'QA flow logs (mock)';
export const OTHER_ROLE = `arn:aws:iam::${OWNER}:role/qa-someone-else`;

export const FL_A = 'fl-0a1b2c3d4e5f60001';
export const FL_B = 'fl-0a1b2c3d4e5f60002';
export const FL_PARQUET = 'fl-0a1b2c3d4e5f60003';
export const FL_CWL = 'fl-0a1b2c3d4e5f60004';
export const VPC_A = 'vpc-0a1b2c3d4e5f67890';
export const VPC_B = 'vpc-0b1b2c3d4e5f67890';
export const VPC_C = 'vpc-0c1b2c3d4e5f67890';
export const SUBNET_A1 = 'subnet-0a1b2c3d4e5f60001';
export const SUBNET_A2 = 'subnet-0a1b2c3d4e5f60002';
export const SUBNET_B1 = 'subnet-0b1b2c3d4e5f60001';
export const ENI_A = 'eni-0aaaaaaaaaaaaaaaa';
export const ENI_B = 'eni-0bbbbbbbbbbbbbbbb';
export const ENI_C = 'eni-0cccccccccccccccc';
// the CloudWatch Logs spec (101) has VPCs / ENIs of its own: flow data outlives its source, and a source filter
// selects the VPC exporters its records went to (shared with any other source of the same VPC)
export const VPC_D = 'vpc-0d1b2c3d4e5f67890';
export const VPC_E = 'vpc-0e1b2c3d4e5f67890';
export const SUBNET_D1 = 'subnet-0d1b2c3d4e5f60001';
export const SUBNET_E1 = 'subnet-0e1b2c3d4e5f60001';
export const ENI_D = 'eni-0dddddddddddddddd';
export const ENI_E = 'eni-0eeeeeeeeeeeeeeee';

// polish (spec 100, second part): buckets / VPCs of their own per case, so a source filter (the source's
// unresolved exporters + the VPCs its records went to) never mixes the cases
/** SSE-KMS bucket: GetObject is refused with "… kms:Decrypt" while the stub's key policy denies the reader. */
export const BUCKET_KMS = 'qa-e2e-flow-logs-kms';
/** A bucket in OTHER_REGION, read by a source of REGION: 301 PermanentRedirect + x-amz-bucket-region. */
export const BUCKET_ELSEWHERE = 'qa-e2e-flow-logs-elsewhere';
export const OTHER_REGION = 'eu-central-1';
/** Hive-compatible / hourly layouts, one prefix per layout. */
export const BUCKET_LAYOUTS = 'qa-e2e-flow-logs-layouts';
/** Read only through the assume-role hop (the bucket policy names the hop role, not the static user). */
export const BUCKET_HOP = 'qa-e2e-flow-logs-hop';
export const HOP_ACCT = '555566667777';
export const HOP_ROLE = `arn:aws:iam::${HOP_ACCT}:role/qa-flowlogs-reader`;
export const HOP_EXT_ID = 'qa-fake-external-id-0001';
/** The mock's static access-key user (tests/sim/aws/mock_sts.py STATIC_USER). */
export const STATIC_USER = `arn:aws:iam::${OWNER}:user/netmon-static`;
export const KMS_KEY = `arn:aws:kms:${REGION}:${ACCT}:key/00000000-0000-4000-8000-00000000f10a`;
export const VPC_K = 'vpc-0f1b2c3d4e5f60001';
export const VPC_H = ['vpc-0f1b2c3d4e5f60002', 'vpc-0f1b2c3d4e5f60003', 'vpc-0f1b2c3d4e5f60004'];
export const VPC_R = 'vpc-0f1b2c3d4e5f60005';
export const VPC_P = 'vpc-0f1b2c3d4e5f60006';
export const SUBNET_F1 = 'subnet-0f1b2c3d4e5f60001';
export const ENI_F = 'eni-0ffffffffffffffff';

/** build.CUSTOM_V5 as a flow log's LogFormat (DescribeFlowLogs). */
export const CUSTOM_V5_FORMAT =
  '${version} ${vpc-id} ${subnet-id} ${instance-id} ${interface-id} ${account-id} ${type} ${srcaddr} ${dstaddr} ' +
  '${srcport} ${dstport} ${pkt-srcaddr} ${pkt-dstaddr} ${protocol} ${bytes} ${packets} ${start} ${end} ${action} ' +
  '${tcp-flags} ${log-status} ${flow-direction} ${traffic-path}';
/** The field list an admin types for a CloudWatch Logs source (api.md example). */
export const CWL_FIELDS =
  '${version} ${vpc-id} ${subnet-id} ${interface-id} ${account-id} ${srcaddr} ${dstaddr} ${srcport} ${dstport} ' +
  '${protocol} ${packets} ${bytes} ${start} ${end} ${action} ${log-status} ${flow-direction}';

export const nowS = () => Math.floor(Date.now() / 1000);

// ------------------------------------------------------------------------------------------------ mock control
export async function flowMock(body?: Record<string, unknown>): Promise<any> {
  const r = await fetch(`${BEDROCK_URL}/_flowlogs`, {
    method: body ? 'POST' : 'GET',
    body: body ? JSON.stringify(body) : undefined,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
  });
  const t = await r.text();
  if (!r.ok) throw new Error(`/_flowlogs -> ${r.status} ${t}`);
  return JSON.parse(t);
}

/** Every request the mock recorded (all services). */
export async function mockRequests(q = ''): Promise<any[]> {
  const r = await fetch(`${BEDROCK_URL}/_requests${q ? `?${q}` : ''}`);
  expect(r.status).toBe(200);
  return r.json();
}
export async function lastMockSeq(): Promise<number> {
  const all = await mockRequests();
  return all.length ? all[all.length - 1].seq : 0;
}
const FLOW_OPS = ['s3_list_objects_v2', 's3_get_object', 's3_forbidden', 'logs_filter_log_events', 'logs_forbidden',
  'ec2_describe_flow_logs', 'ec2_forbidden'];
/** The flow-log requests (S3, CloudWatch Logs, EC2) the mock recorded after `since`. */
export async function flowRequests(since = 0): Promise<any[]> {
  return mockRequests(`op=${FLOW_OPS.join(',')}&since=${since}`);
}
/**
 * The design's read-only rule as the stubs see it: no request outside ListObjectsV2 / GetObject /
 * FilterLogEvents / DescribeFlowLogs ever arrived (`forbidden: true` in the stub's log), and every one that
 * did was SigV4-verified (botocore; S3 with the S3 signer).
 */
export async function expectReadOnlyTraffic(since = 0): Promise<number> {
  const reqs = await flowRequests(since);
  expect(reqs.filter((e) => e.forbidden), 'forbidden requests recorded by the AWS stubs').toEqual([]);
  const badSig = reqs.filter((e) => e.sig && !e.sig.ok).map((e) => ({ op: e.op, path: e.path, sig: e.sig }));
  expect(badSig, 'flow-log requests with a failing SigV4 check').toEqual([]);
  for (const e of reqs.filter((x) => x.op?.startsWith('s3_')))
    expect(e.method, `${e.op} ${e.path}`).toBe('GET');
  return reqs.length;
}

// ------------------------------------------------------------------------------------------------ fixtures
export type V5 = {
  vpc: string; subnet: string; eni: string; src: string; dst: string; sport: number; dport: number;
  nbytes: number; start: number; end: number; direction: 'ingress' | 'egress'; action?: 'ACCEPT' | 'REJECT';
  account?: string;
};
export const v5 = (r: V5) => ({ v: 5, account: ACCT, action: 'ACCEPT', ...r });
/** One gzip text object of the custom v5 format under PREFIX (plain layout, daily partition). */
export function s3Object(fl: string, t: number, records: V5[], extra: Record<string, unknown> = {}) {
  return {
    bucket: BUCKET,
    key: { prefix: PREFIX, account: ACCT, region: REGION, fl, t },
    header: 'v5',
    records: records.map(v5),
    ...extra,
  };
}
/** One gzip text object of the custom v5 format in any bucket / prefix / layout. */
export function s3ObjectIn(
  bucket: string, prefix: string, fl: string, t: number, records: V5[],
  layout: { hive?: boolean; hourly?: boolean; account?: string; region?: string } = {},
) {
  return {
    bucket,
    key: { prefix, account: layout.account ?? ACCT, region: layout.region ?? REGION, fl, t, hive: !!layout.hive, hourly: !!layout.hourly },
    header: 'v5',
    records: records.map(v5),
  };
}
/** One v5 record of the polish cases (ENI_F / SUBNET_F1 in `vpc`), `nbytes` at `t`. */
export const recF = (vpc: string, t: number, nbytes: number, sport = 40100): V5 => ({
  vpc, subnet: SUBNET_F1, eni: ENI_F, src: '10.15.1.10', dst: '198.51.100.7', sport, dport: 443, nbytes,
  start: t - 60, end: t, direction: 'egress',
});
/**
 * The STS stub's trust model for the hop (`POST $BEDROCK_URL/_sts/roles`, added to what is there): the static
 * user may assume HOP_ROLE, whose trust policy names it and requires HOP_EXT_ID.
 */
export async function stsHopTrust(): Promise<void> {
  const r = await fetch(`${BEDROCK_URL}/_sts/roles`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      roles: [{ arn: HOP_ROLE, trusted_principals: [STATIC_USER], external_id: HOP_EXT_ID, trust_allows: ['sts:AssumeRole'] }],
      callers: [{ arn: STATIC_USER, allows: ['sts:AssumeRole'], resources: [HOP_ROLE] }],
    }),
  });
  expect(r.status, await r.text()).toBe(200);
}
/** The STS requests (GetCallerIdentity / AssumeRole) the mock recorded after `since`. */
export async function stsRequests(since = 0): Promise<any[]> {
  return (await mockRequests(`since=${since}`)).filter((e) => String(e.op ?? '').startsWith('sts_'));
}
/** A flow-log source Test through the API (`POST /api/aws/flowlogs/test`, draft). */
export async function testSource(api: Api, source: Record<string, unknown>): Promise<any> {
  const r = await raw(api, 'POST', '/api/aws/flowlogs/test', { source_id: null, source });
  expect(r.status, r.text).toBe(200);
  return r.body;
}
/** Test, then save enabled with the Test's test_id (the protection stays ON). */
export async function createTestedSource(api: Api, source: Record<string, unknown>): Promise<{ test: any; source: any }> {
  const t = await testSource(api, source);
  expect(t.ok, JSON.stringify(t.steps)).toBe(true);
  const r = await raw(api, 'POST', '/api/aws/flowlogs/sources', { ...source, enabled: true, test_id: t.test_id });
  expect(r.status, r.text).toBe(201);
  return { test: t, source: r.body };
}
/**
 * The hint-text contract of 101 for any flow-log hint: every {{variable}} of awsFlow.hint.<code> / aws.hint.<code>
 * (en, he) must be among the hint's `values` — else the admin reads "?". Returns the missing ones.
 */
export function hintVarsMissing(h: { code: string; values: Record<string, string> }): string[] {
  const missing: string[] = [];
  for (const lang of ['en', 'he'] as const) {
    const all = JSON.parse(readFileSync(join(__dirname, '..', '..', '..', 'frontend', 'src', 'i18n', 'locales', `${lang}.json`), 'utf8'));
    const tpl: string | undefined = all.aws?.hint?.[h.code] ?? all.awsFlow?.hint?.[h.code];
    if (tpl === undefined) { missing.push(`${lang}:<no text for ${h.code}>`); continue; }
    for (const m of tpl.matchAll(/\{\{\s*(\w+)\s*\}\}/g)) if (!(m[1] in h.values)) missing.push(`${lang}:${m[1]}`);
  }
  return missing;
}

/** The three flow logs Discover finds: two VPC flow logs to the bucket (supported), one Parquet (greyed). */
export function discoverRows(): Record<string, unknown>[] {
  const base = {
    LogDestinationType: 's3', LogFormat: CUSTOM_V5_FORMAT, FlowLogStatus: 'ACTIVE', TrafficType: 'ALL',
    MaxAggregationInterval: 60, HiveCompatiblePartitions: false, PerHourPartition: false,
  };
  return [
    { ...base, FlowLogId: FL_A, ResourceId: VPC_A, LogDestination: `arn:aws:s3:::${BUCKET}/${PREFIX}`, FileFormat: 'plain-text' },
    { ...base, FlowLogId: FL_B, ResourceId: VPC_B, LogDestination: `arn:aws:s3:::${BUCKET}/${PREFIX}`, FileFormat: 'plain-text' },
    { ...base, FlowLogId: FL_PARQUET, ResourceId: VPC_C, LogDestination: `arn:aws:s3:::${BUCKET}-parquet/`, FileFormat: 'parquet' },
  ];
}

/** A CloudWatch Logs message of CWL_FIELDS. */
export function cwlMessage(r: V5): string {
  return [5, r.vpc, r.subnet, r.eni, r.account ?? ACCT, r.src, r.dst, r.sport, r.dport, 6, 1, r.nbytes, r.start, r.end,
    r.action ?? 'ACCEPT', 'OK', r.direction].join(' ');
}

// ------------------------------------------------------------------------------------------------ NetworkMonitor
/** Endpoint overrides: STS of us-east-1 and S3 / CloudWatch Logs / EC2 of REGION go to the mock. */
export function flowOverrides(): Record<string, string>[] {
  return [
    { service: 'sts', region: 'us-east-1', url: MOCK_ENDPOINT },
    { service: 'rolesanywhere', region: 'us-east-1', url: MOCK_ENDPOINT },
    ...['s3', 'logs', 'ec2'].map((service) => ({ service, region: REGION, url: MOCK_ENDPOINT })),
  ];
}
/** The access-key connection of the flow-log specs (created once; its overrides refreshed). */
export async function ensureFlowConnection(api: Api): Promise<any> {
  const list: any[] = await api.get('/api/aws/connections');
  const cur = list.find((c) => c.name === CONN_NAME);
  const fields = {
    auth_mode: 'access_key', region: 'us-east-1', proxy_mode: 'direct', endpoint_overrides: flowOverrides(),
    access_key_id: AK, secret_access_key: SK,
  };
  if (!cur) {
    const r = await raw(api, 'POST', '/api/aws/connections', { name: CONN_NAME, ...fields });
    expect(r.status, `create the flow-log connection: ${r.text}`).toBe(201);
    return r.body;
  }
  return cur;
}

export async function sources(api: Api): Promise<any[]> {
  return (await api.get('/api/aws/flowlogs/sources')).items;
}
export async function sourceByName(api: Api, name: string): Promise<any | undefined> {
  return (await sources(api)).find((s) => s.name === name);
}
/** Deletes the named sources (disabled first) — a rerun starts clean. */
export async function deleteSources(api: Api, names: string[]): Promise<void> {
  const r = await raw(api, 'GET', '/api/aws/flowlogs/sources');
  if (r.status !== 200) return; // feature OFF: nothing to delete through the API
  for (const s of r.body.items as any[])
    if (names.includes(s.name)) await raw(api, 'DELETE', `/api/aws/flowlogs/sources/${s.id}`);
}

/**
 * Poll now and wait for that poll to finish (stats.last_poll.at moves). A poll already running (autopoll at
 * start, `queued: false, reason: running`) is waited for and the request repeated.
 */
export async function pollAndWait(api: Api, id: number, timeout = 90_000): Promise<any> {
  const before = (await api.get(`/api/aws/flowlogs/sources/${id}`)).stats?.last_poll?.at ?? null;
  const end = Date.now() + timeout;
  let queued = false;
  let queuedAt = 0;
  while (!queued && Date.now() < end) {
    queuedAt = Date.now();
    const r = await raw(api, 'POST', `/api/aws/flowlogs/sources/${id}/poll`);
    expect(r.status, r.text).toBe(202);
    queued = !!r.body.queued;
    if (!queued) {
      expect(r.body.reason, 'poll not queued').toBe('running');
      await new Promise((res) => setTimeout(res, 500));
    }
  }
  expect(queued, 'poll queued').toBe(true);
  // wait for THE poll queued above: a scheduled poll that was already running when it was queued (it
  // started before new objects / events existed) can finish first and change last_poll.at too — so
  // the finished poll must have started after the request. `last_poll.at` IS the poll's start time
  // (service.py: `now` taken before the poll, `ms` its duration) — not its end: subtracting `ms` made
  // any poll slower than ~1 s never match (CI 2ecbc2ee). 1 s slack: `at` has whole-second precision
  let src: any = null;
  await expect
    .poll(async () => {
      src = await api.get(`/api/aws/flowlogs/sources/${id}`);
      const lp = src.stats?.last_poll;
      if (!lp?.at || lp.at === before) return false;
      return Date.parse(lp.at) >= queuedAt - 1000;
    }, { timeout: Math.max(5_000, end - Date.now()), intervals: [500, 1000] })
    .toBe(true);
  return src;
}

export const rangeQ = () => {
  const since = new Date(Date.now() - 3 * 3600_000).toISOString();
  const until = new Date(Date.now() + 5 * 60_000).toISOString();
  return `since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`;
};
/** Accepted / rejected bytes of the cloud scope over the last 3 h (`GET /api/flows/cloud/breakdown?by=action`). */
export async function cloudTotals(api: Api, extra = ''): Promise<{ accept: number; reject: number; total: number }> {
  const b = await api.get(`/api/flows/cloud/breakdown?by=action&${rangeQ()}${extra ? `&${extra}` : ''}`);
  const accept = (b.items as any[]).reduce((n, x) => n + (x.accept_bytes ?? 0), 0) + (b.other?.accept_bytes ?? 0);
  const reject = (b.items as any[]).reduce((n, x) => n + (x.reject_bytes ?? 0), 0) + (b.other?.reject_bytes ?? 0);
  return { accept, reject, total: b.total_bytes };
}

/** The `feature_aws_flow_logs_enabled` / `feature_flows_enabled` pair (restored by the specs' afterAll). */
export async function flowFeatures(api: Api): Promise<{ flows: boolean; aws_flow_logs: boolean }> {
  const f = (await api.get('/api/settings/public')).features;
  return { flows: !!f.flows, aws_flow_logs: !!f.aws_flow_logs };
}
export async function setFlowFeatures(api: Api, map: Partial<{ flows: boolean; aws_flow_logs: boolean }>): Promise<void> {
  await setFeatures(api, map as Record<string, boolean>);
}

export const BACKEND_RESTART = process.env.BACKEND_RESTART ?? '';
export const canRestart = () => !!BACKEND_RESTART && existsSync(BACKEND_RESTART);
/** restart_backend.sh without --to: graceful stop, start, /api/health answers. */
export function restartBackend(): void {
  const r = spawnSync('bash', [BACKEND_RESTART], { encoding: 'utf8', timeout: 120_000 });
  if (r.status !== 0) throw new Error(`backend restart failed: ${r.status} ${r.stdout} ${r.stderr}`);
}

// ------------------------------------------------------------------------------------------------ [1.10.0 search]
// docs/architecture.md § 15.2.21–15.2.33, api.md "[1.10.0 search]". Milestone A (record store) is testable on its
// own; the search bar of the Flows page (milestone B) needs GET /api/flows/cloud/filter before it renders the page
// under any `q`, and sends `filter=` to the summaries.

/** Why a step of the search bar cannot run yet (skip reason; exact, so the report names what is missing). */
export const SEARCH_API_MISSING =
  'blocked on backend milestone B: GET /api/flows/cloud/filter is not served (404), so the Flows page renders ' +
  'nothing under a `q` and the summaries do not take `filter=`';
/** True when the backend serves the 1.10.0 search API (milestone B): `/api/flows/cloud/filter` exists. */
export async function searchApiServed(api: Api): Promise<boolean> {
  const r = await raw(api, 'GET', `/api/flows/cloud/filter?filter=${encodeURIComponent('action = ACCEPT')}`);
  return r.status !== 404 && r.status !== 405;
}

/** `GET /api/flows/cloud/records/status` (FlowRecordsStatus). */
export async function recordsStatus(api: Api): Promise<any> {
  const r = await raw(api, 'GET', '/api/flows/cloud/records/status');
  expect(r.status, r.text).toBe(200);
  return r.body;
}
/** One source's record-store usage from the records status (viewer view, no bucket). */
export async function recordsUsage(api: Api, sourceId: number): Promise<any> {
  const st = await recordsStatus(api);
  const s = (st.sources as any[]).find((x) => x.id === sourceId);
  expect(s, `source ${sourceId} in /api/flows/cloud/records/status`).toBeTruthy();
  return s.usage;
}
/** The record-store requests of the SPA (records status, records, records.csv): exact paths. */
export const RECORDS_PATHS = ['/api/flows/cloud/records/status', '/api/flows/cloud/records', '/api/flows/cloud/records.csv'];

/**
 * The parent revision of the record-store migration (`down_revision` of 0048_aws_flow_records): read from the
 * migration itself, so the upgrade check follows the chain the branch has (0046 or 0047).
 */
export function recordsParentRevision(): string {
  const dir = join(__dirname, '..', '..', '..', 'backend', 'netmon', 'migrations', 'versions');
  const text = readFileSync(join(dir, '0048_aws_flow_records.py'), 'utf8');
  const m = text.match(/^down_revision\s*=\s*"([0-9a-z_]+)"/m);
  if (!m) throw new Error('down_revision of 0048_aws_flow_records not found');
  return m[1];
}
/** restart_backend.sh --to REV (the server stopped while `netmon migrate --to REV` runs): status and stderr. */
export function restartBackendTo(rev: string, env: Record<string, string> = {}): { ok: boolean; out: string } {
  const r = spawnSync('bash', [BACKEND_RESTART, '--to', rev], {
    encoding: 'utf8', timeout: 180_000, env: { ...process.env, ...env },
  });
  return { ok: r.status === 0, out: `${r.stdout}\n${r.stderr}` };
}
