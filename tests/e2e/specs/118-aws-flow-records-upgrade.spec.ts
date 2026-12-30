// [1.10.0 search] Upgrade with flow-log data (docs/architecture.md § 15.2.31 "an upgrade job", § 15.2.22;
// data-model "[search] Migration 0048_aws_flow_records"; release notes "Upgrade: migration 0048 adds the record table
// (empty) and the per-source switch (OFF). Nothing changes until you turn storage on for a source."):
//   an S3 source polled at the head → the downgrade to the record store's parent revision (read from the
//   migration's down_revision: 0047 on `aws`, 0046 before the infrastructure line lands) is REFUSED while a source
//   has the switch ON (never a silent deletion; the server comes back at the head) → switch OFF → the downgrade
//   runs and the restart upgrades again (serve migrates, as an operator's upgrade does) → the source, its counters
//   and every summary (totals, breakdown by VPC / subnet / ENI, talkers, applications, series) are byte-identical
//   before and after; the switch is OFF; the record store is empty and ready (mode, no rows); the register
//   survived (a poll reads nothing again) and a new object counts once and stores no record.
// Runs BEFORE 119 (which stores records): with a row in cloud_traffic_records the downgrade is refused by design.
// Uses "$BACKEND_RESTART --to REV" (tests/e2e/run.sh), like specs 98 and 108. Leaves cloud_traffic as it found it.
import { expect, test } from '@playwright/test';
import { apiAs, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { PHASE3B, ensureAdminUser } from '../lib/lab3b';
import {
  ACCT, OWNER, REGION, canRestart, createTestedSource, deleteSources, ensureFlowConnection, flowFeatures, flowMock,
  nowS, pollAndWait, recordsParentRevision, recordsStatus, recordsUsage, restartBackendTo, setFlowFeatures,
  sourceByName, type V5,
} from '../lib/flowlogs';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the flow-log stubs) is not running');
test.skip(!canRestart(), 'BACKEND_RESTART (run.sh) not available');

const ADMIN_UP = { username: 'qa-flowrec-upgrade-admin', password: 'Flowrec-upgrade-1' };
const SRC = 'qa-records-upgrade';
const BUCKET_UP = 'qa-e2e-flow-records-upgrade';
const PREFIX_UP = 'upgrade/';
const FL_UP = 'fl-0a3b2c3d4e5f60118';
const VPC_U = 'vpc-0a3b2c3d4e5f60118';
const SUBNET_U1 = 'subnet-0a3b2c3d4e5f60118';
const SUBNET_U2 = 'subnet-0a3b2c3d4e5f60119';
const ENI_U1 = 'eni-0a3b2c3d4e5f60118';
const ENI_U2 = 'eni-0a3b2c3d4e5f60119';
const PARENT = recordsParentRevision();

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let conn: any;
let range = '';

/** One gzip v5 object of this spec's bucket (plain layout). */
function obj(t: number, records: V5[]) {
  return {
    bucket: BUCKET_UP,
    key: { prefix: PREFIX_UP, account: ACCT, region: REGION, fl: FL_UP, t },
    header: 'v5',
    records: records.map((r) => ({ v: 5, account: ACCT, action: 'ACCEPT', ...r })),
  };
}
const rec = (t: number, over: Partial<V5>): V5 => ({
  vpc: VPC_U, subnet: SUBNET_U1, eni: ENI_U1, src: '10.18.1.10', dst: '198.51.100.18', sport: 41800, dport: 443,
  nbytes: 1000, start: t - 120, end: t - 60, direction: 'egress', ...over,
});

/** Everything the summaries answer for this spec's VPC over a FIXED range (same request before and after). */
async function snapshot(id: number): Promise<Record<string, unknown>> {
  const out: Record<string, unknown> = {};
  for (const by of ['vpc', 'subnet', 'eni', 'action', 'source'])
    out[`breakdown_${by}`] = await api.get(`/api/flows/cloud/breakdown?by=${by}&${range}&vpc_id=${VPC_U}`);
  for (const what of ['talkers', 'applications', 'conversations'])
    out[what] = await api.get(`/api/flows/top/${what}?scope=cloud&action=all&${range}&vpc_id=${VPC_U}`);
  out.series = await api.get(`/api/flows/series?scope=cloud&action=all&${range}&vpc_id=${VPC_U}`);
  out.by_source = await api.get(`/api/flows/cloud/breakdown?by=action&${range}&source_id=${id}`);
  const s = await api.get(`/api/cloud/traffic/sources/${id}`);
  out.source = {
    name: s.name, enabled: s.enabled, destination: s.destination, bucket: s.bucket, prefix: s.prefix,
    health: s.health, health_reasons: s.health_reasons, counters: s.stats.counters,
  };
  return out;
}

test.beforeAll(async () => {
  test.setTimeout(150_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_UP);
  was = await flowFeatures(admin);
  await setFlowFeatures(admin, { cloud_traffic: true });
  await deleteSources(admin, [SRC]);
  conn = await ensureFlowConnection(admin);
  const T = nowS();
  await flowMock({
    buckets: { [BUCKET_UP]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    objects: [
      obj(T - 600, [
        rec(T - 600, { nbytes: 7000 }),
        rec(T - 600, { eni: ENI_U2, subnet: SUBNET_U2, src: '203.0.113.18', dst: '10.18.2.20', sport: 52000, dport: 22, nbytes: 900, direction: 'ingress', action: 'REJECT' }),
      ]),
      obj(T - 300, [rec(T - 300, { dst: '10.18.2.20', dport: 5432, sport: 41801, nbytes: 2500 })]),
    ],
  });
  const since = new Date((T - 3 * 3600) * 1000).toISOString();
  const until = new Date((T + 1800) * 1000).toISOString();
  range = `since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`;
});

test.afterAll(async () => {
  if (!admin) return;
  const s = await sourceByName(admin, SRC).catch(() => undefined);
  if (s?.raw_store) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic }).catch(() => undefined);
});

test(`upgrade from ${PARENT} with flow-log data: summaries identical, switch OFF, record store empty and ready`, async () => {
  test.setTimeout(420_000);
  // precondition: the record store is empty (no source stores, no row) — else the downgrade is refused by design
  const st0 = await recordsStatus(api);
  test.skip(
    st0.oldest_record_at !== null || (st0.sources as any[]).some((x) => x.raw_store || x.usage.stored_total > 0),
    'cloud_traffic_records already holds rows (a record-store spec ran before this one): the 0048 downgrade would be refused',
  );

  // at the head: a source, polled, with data in the summaries
  const { source } = await createTestedSource(api, {
    name: SRC, destination: 's3', connection_id: conn.id, region: REGION, bucket: BUCKET_UP, bucket_owner: OWNER,
    prefix: PREFIX_UP, layout: 'auto', hourly: null,
  });
  expect(source.raw_store, 'a new source does not store records').toBe(false);
  await pollAndWait(api, source.id);
  await expect
    .poll(async () => (await api.get(`/api/cloud/traffic/sources/${source.id}`)).stats.counters, { timeout: 60_000 })
    .toMatchObject({ objects: 2, records: 3 });
  const before = await snapshot(source.id);
  const bySrc = before.by_source as any;
  expect(bySrc.total_bytes).toBe(7000 + 900 + 2500);

  // the switch ON (no rows yet): the downgrade is refused, nothing is deleted, the server comes back at the head
  const on = await raw(api, 'PATCH', `/api/cloud/traffic/sources/${source.id}`, { raw_store: true });
  expect(on.status, on.text).toBe(200);
  const refused = restartBackendTo(PARENT);
  expect(refused.ok, 'the downgrade must be refused while a source stores records').toBe(false);
  expect(refused.out).toContain('0048 downgrade refused');
  expect((await api.get(`/api/cloud/traffic/sources/${source.id}`)).raw_store).toBe(true);
  expect(await snapshot(source.id), 'a refused downgrade changes nothing').toEqual({
    ...before, source: { ...(before.source as object), health: expect.any(String), health_reasons: expect.any(Array) },
  });

  // the switch OFF: down to the parent revision, the restart upgrades again
  const off = await raw(api, 'PATCH', `/api/cloud/traffic/sources/${source.id}`, { raw_store: false });
  expect(off.status, off.text).toBe(200);
  const down = restartBackendTo(PARENT);
  expect(down.ok, down.out).toBe(true);

  // after the upgrade: the same answers, byte for byte
  const after = await snapshot(source.id);
  expect(after).toEqual(before);
  const s = await api.get(`/api/cloud/traffic/sources/${source.id}`);
  expect(s.raw_store, 'migration 0048: every existing source keeps raw_store = false').toBe(false);
  expect(s.raw).toMatchObject({ stored_total: 0, dropped_total: 0, errors_total: 0, over_budget: false });
  const st = await recordsStatus(api);
  expect(['hypertable', 'partitioned'], `record store mode after the upgrade: ${st.mode}`).toContain(st.mode);
  expect(st.oldest_record_at).toBeNull();
  expect(await recordsUsage(api, source.id)).toMatchObject({ stored_total: 0, stored_today: 0 });

  // the register survived: a poll reads nothing again; a new object counts once and stores no record
  await pollAndWait(api, source.id);
  expect((await api.get(`/api/cloud/traffic/sources/${source.id}`)).stats.counters).toMatchObject({ objects: 2, records: 3 });
  const T = nowS();
  await flowMock({ objects: [obj(T - 120, [rec(T - 120, { sport: 41802, nbytes: 333 })])] });
  await pollAndWait(api, source.id);
  await expect
    .poll(async () => (await api.get(`/api/flows/cloud/breakdown?by=action&${range}&source_id=${source.id}`)).total_bytes, { timeout: 60_000 })
    .toBe(7000 + 900 + 2500 + 333);
  expect((await api.get(`/api/cloud/traffic/sources/${source.id}`)).stats.counters).toMatchObject({ objects: 3, records: 4 });
  expect(await recordsUsage(api, source.id)).toMatchObject({ stored_total: 0 });
  expect((await recordsStatus(api)).oldest_record_at).toBeNull();
});
