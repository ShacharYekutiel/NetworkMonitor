// [1.10.0] part 2: helpers of the VPC Flow Logs specs 100 / 101 (docs/architecture.md § 15.2.16, § 15.2.20 Q3).
// The AWS side is the shared Bedrock mock started by run.sh ($BEDROCK_URL) with its flow-log stubs
// (tests/sim/aws/mock_s3.py, mock_logs.py, mock_ec2_flowlogs.py), driven over HTTP through
// `POST $BEDROCK_URL/_flowlogs` (tests/sim/aws/mock_flowlogs_control.py). The fixtures are generated at test
// time by tests/sim/aws/flowlogs/build.py inside the mock (their key and record times must lie inside the
// source's lookback). NetworkMonitor reaches the stubs only through the connection's endpoint overrides
// (s3 / logs / ec2 of REGION → the mock), i.e. through the read-only transport with its operation allowlist.
import { expect } from '@playwright/test';
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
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
  // the finished poll must have started (at − ms) after the request (1 s slack: same host clock)
  let src: any = null;
  await expect
    .poll(async () => {
      src = await api.get(`/api/aws/flowlogs/sources/${id}`);
      const lp = src.stats?.last_poll;
      if (!lp?.at || lp.at === before) return false;
      return Date.parse(lp.at) - (lp.ms ?? 0) >= queuedAt - 1000;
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
