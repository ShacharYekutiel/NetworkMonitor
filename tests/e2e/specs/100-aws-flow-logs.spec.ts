// [1.10.0] part 2: VPC Flow Logs from S3 (docs/architecture.md § 15.2, § 15.2.16 "E2E", § 15.2.20 Q3; api.md
// "[1.10.0] Phase 4, part 2"). Against the AWS stubs of the shared mock (tests/sim/aws/mock_s3.py,
// mock_ec2_flowlogs.py; fixtures from tests/sim/aws/flowlogs/build.py through $BEDROCK_URL/_flowlogs), reached
// only through the connection's s3 / ec2 endpoint overrides:
//   feature OFF → no card, no cloud scope, the API answers 409 and nothing calls AWS; turn ON in Settings ›
//   Features → Settings › AWS shows the "VPC Flow Logs" card; Discover (two VPC flow logs, a Parquet one greyed)
//   → Use → form prefilled; a Test without the bucket policy fails at `list` with s3_list_permission naming the
//   bucket; Save of an enabled source needs a successful Test while the protection is ON; Test → every step
//   green + Detected → Save; Poll now → Flows (AWS scope): top talkers, Accepted / Rejected, ports, Breakdown by
//   VPC / subnet / ENI, flow-only note (inventory OFF); a backend restart neither loses nor duplicates totals; a
//   volume limit hit (object size) shows the degradation banner; Hebrew RTL at 390 px; the stubs saw no request
//   outside the read-only allowlist. Polish cases: SSE-KMS objects (KMS key field + hint, `read` fails with
//   s3_kms_decrypt, kms:Decrypt in the expected policy, then read), a bucket in another region (`list`,
//   s3_bucket_region), Hive-compatible / hourly layouts (detected, every partition read once), an assume-role hop
//   with ExternalId (`hop` fails on a wrong one; read through the hop role). Leaves aws_flow_logs OFF and `flows` as
//   it found it.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, loginViaApi, type Api, lbl } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { PHASE3B, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import {
  ACCT, BUCKET, BUCKET_ELSEWHERE, BUCKET_HOP, BUCKET_KMS, BUCKET_LAYOUTS, CONN_NAME, ENI_A, ENI_B, ENI_C, FL_A, FL_B,
  FL_PARQUET, HOP_ACCT, HOP_EXT_ID, HOP_ROLE, KMS_KEY, OTHER_REGION, OTHER_ROLE, OWNER, PREFIX, REGION, SUBNET_A1,
  SUBNET_A2, SUBNET_B1, VPC_A, VPC_B, VPC_H, VPC_K, VPC_P, VPC_R, canRestart, cloudTotals, createTestedSource,
  deleteSources, discoverRows, ensureFlowConnection, expectReadOnlyTraffic, flowFeatures, flowMock, flowRequests,
  hintVarsMissing, lastMockSeq, mockRequests, nowS, pollAndWait, rangeQ, recF, restartBackend, s3Object, s3ObjectIn,
  SEARCH_API_MISSING, searchApiServed, setFlowFeatures, sourceByName, stsHopTrust, stsRequests, type V5,
} from '../lib/flowlogs';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the flow-log stubs) is not running');

const ADMIN_FL = { username: 'qa-flowlogs-admin', password: 'Flowlogs-admin-1' };
const SRC = 'qa-central-logs';
// the polish cases: admins of their own (the source Test is rate limited: 10 per admin per 10 min)
const ADMIN_KMS = { username: 'qa-flowlogs-kms-admin', password: 'Flowlogs-kms-1' };
const ADMIN_HOP = { username: 'qa-flowlogs-hop-admin', password: 'Flowlogs-hop-1' };
const SRC_KMS = 'qa-kms-logs';
const SRC_REGION = 'qa-wrong-region-logs';
const SRC_HOP = 'qa-hop-logs';
const LAYOUTS = [
  { name: 'qa-layout-hive-hourly', prefix: 'hive-hourly/', hive: true, hourly: true, vpc: VPC_H[0] },
  { name: 'qa-layout-plain-hourly', prefix: 'plain-hourly/', hive: false, hourly: true, vpc: VPC_H[1] },
  { name: 'qa-layout-hive-daily', prefix: 'hive-daily/', hive: true, hourly: false, vpc: VPC_H[2] },
] as const;
const ALL_SOURCES = [SRC, FL_A, SRC_KMS, SRC_REGION, SRC_HOP, ...LAYOUTS.map((l) => l.name)];
const FL_POLISH = 'fl-0f1b2c3d4e5f60001';
let admin: Api; // the run's admin (settings, features)
let api: Api; // own admin: own Test / Discover rate-limit bucket
let was: { flows: boolean; aws_flow_logs: boolean };
let conn: any;
let seq0 = 0;

// the data of the first poll (custom v5 records: vpc-id / subnet-id / flow-direction in every line)
let T = 0;
const recA = (): V5[] => [
  { vpc: VPC_A, subnet: SUBNET_A1, eni: ENI_A, src: '10.0.1.10', dst: '198.51.100.7', sport: 40001, dport: 443, nbytes: 5000, start: T - 1200, end: T - 1140, direction: 'egress' },
  { vpc: VPC_A, subnet: SUBNET_A1, eni: ENI_A, src: '10.0.1.10', dst: '10.0.2.20', sport: 40002, dport: 5432, nbytes: 3000, start: T - 1190, end: T - 1130, direction: 'egress' },
  { vpc: VPC_A, subnet: SUBNET_A2, eni: ENI_B, src: '203.0.113.9', dst: '10.0.2.20', sport: 51515, dport: 22, nbytes: 600, start: T - 1180, end: T - 1120, direction: 'ingress', action: 'REJECT' },
];
const recB = (): V5[] => [
  { vpc: VPC_B, subnet: SUBNET_B1, eni: ENI_C, src: '10.1.1.30', dst: '192.0.2.50', sport: 40003, dport: 8443, nbytes: 400, start: T - 1170, end: T - 1110, direction: 'egress' },
];
const ACCEPT_1 = 5000 + 3000 + 400;
const REJECT_1 = 600;

async function hebrew(page: Page, on: boolean): Promise<void> {
  await page.request.patch('/api/auth/me', { data: { language: on ? 'he' : 'en' } });
  await page.addInitScript((l) => localStorage.setItem('netmon.lang', l), on ? 'he' : 'en');
}

async function card(page: Page) {
  const c = page.getByTestId('flowlog-sources-card');
  await expect(c).toBeVisible({ timeout: 20_000 });
  return c;
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_FL);
  was = await flowFeatures(admin);
  // a rerun starts clean: no source of this spec, feature OFF
  if (!was.aws_flow_logs) await setFlowFeatures(admin, { aws_flow_logs: true });
  await deleteSources(admin, ALL_SOURCES);
  await setFlowFeatures(admin, { aws_flow_logs: false, flows: false });
  T = nowS();
  const r = await flowMock({
    reset: true,
    buckets: { [BUCKET]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    flow_logs: discoverRows(),
    objects: [s3Object(FL_A, T - 900, recA()), s3Object(FL_B, T - 890, recB())],
  });
  expect(r.keys).toHaveLength(2);
  seq0 = await lastMockSeq();
});

test.afterAll(async () => {
  if (!admin) return;
  await raw(admin, 'PUT', '/api/settings', { aws_flowlogs_max_object_mb: 256, aws_flowlogs_require_test: true });
  await setFlowFeatures(admin, { aws_flow_logs: true }).catch(() => undefined);
  await deleteSources(admin, ALL_SOURCES).catch(() => undefined);
  const c = ((await admin.get('/api/aws/connections')) as any[]).find((x) => x.name === CONN_NAME);
  if (c) await raw(admin, 'DELETE', `/api/aws/connections/${c.id}`);
  await setFlowFeatures(admin, { aws_flow_logs: false, flows: was.flows }).catch(() => undefined);
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
});

test('feature OFF: no VPC Flow Logs card, no cloud scope on Flows, the API answers 409, nothing calls AWS', async ({ page }) => {
  await loginViaApi(page, ADMIN_FL, '/settings?tab=aws');
  await expect(page.locator('main')).toContainText(tr('settings.tab.aws'));
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('flowlog-sources-card')).toHaveCount(0);
  await expect(page.getByText(tr('awsFlow.title'), { exact: true })).toHaveCount(0);
  // Flows: neither flows nor aws_flow_logs is ON → the feature-off notice of 1.8.0, no scope switch, no cloud view
  await page.goto('/flows');
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('flows-scope')).toHaveCount(0);
  await expect(page.getByTestId('flows-cloud')).toHaveCount(0);
  // the Features tab lists the switch, OFF, in the Network group right after the 1.8.0 rows
  await page.goto('/settings?tab=features');
  const row = page.locator('li[data-feature="aws_flow_logs"]');
  await expect(row).toBeVisible();
  await expect(row.getByRole('switch')).toHaveAttribute('aria-checked', 'false');
  await expect(row).toContainText(tr('features.desc.aws_flow_logs'));
  await expect(row).toContainText(tr('features.hint.awsFlowLogsConfigured'));
  // API: 409 feature_disabled for the configuration and every cloud read
  for (const [m, p] of [['GET', '/api/aws/flowlogs/sources'], ['GET', `/api/flows/cloud/status?${rangeQ()}`],
    ['GET', `/api/flows/top/talkers?scope=cloud&${rangeQ()}`], ['POST', '/api/aws/flowlogs/discover']] as const) {
    const r = await raw(api, m, p, m === 'POST' ? { connection_id: null, access: null, region: REGION, destination: null } : undefined);
    expect(r.status, `${m} ${p}`).toBe(409);
    expect(r.body.error.code).toBe('feature_disabled');
  }
  expect(await flowRequests(seq0), 'no S3 / CloudWatch Logs / EC2 request while OFF').toEqual([]);
});

test('turn ON in Settings › Features → Settings › AWS shows the VPC Flow Logs card (empty, Add source, Discover)', async ({ page }) => {
  await loginViaApi(page, ADMIN_FL, '/settings?tab=features');
  const row = page.locator('li[data-feature="aws_flow_logs"]');
  await row.getByRole('switch').click();
  await expect(row.getByRole('switch')).toHaveAttribute('aria-checked', 'true');
  await expect.poll(async () => (await flowFeatures(admin)).aws_flow_logs).toBe(true);
  conn = await ensureFlowConnection(admin);
  await page.goto('/settings?tab=aws');
  const c = await card(page);
  await expect(page.getByText(tr('awsFlow.title'), { exact: true })).toBeVisible();
  await expect(c.getByText(tr('awsFlow.sources.empty'))).toBeVisible();
  await expect(page.getByTestId('flowlog-add')).toBeVisible();
  await expect(page.getByTestId('flowlog-discover-open')).toBeVisible();
  await shot3b(page, '100-card-empty');
});

test('Discover → Use → prefilled form; Test without the bucket policy fails at `list`; Save needs a successful Test; Test green → Save', async ({ page }) => {
  test.setTimeout(180_000);
  await loginViaApi(page, ADMIN_FL, '/settings?tab=aws');
  await card(page);
  // Discover: DescribeFlowLogs in eu-west-1 through the connection's ec2 override
  await page.getByTestId('flowlog-discover-open').click();
  const dlg = page.getByTestId('flowlog-discover');
  await expect(dlg).toBeVisible();
  await dlg.getByTestId('access-connection').selectOption(String(conn.id));
  await dlg.getByTestId('discover-region').fill(REGION);
  await dlg.getByTestId('discover-run').click();
  const rowA = dlg.locator(`tr[data-flow-log="${FL_A}"]`);
  await expect(rowA).toBeVisible({ timeout: 30_000 });
  await expect(rowA).toHaveAttribute('data-supported', 'true');
  await expect(rowA).toContainText(VPC_A);
  await expect(rowA).toContainText(`${BUCKET}/${PREFIX}`);
  await expect(dlg.locator(`tr[data-flow-log="${FL_B}"]`)).toHaveAttribute('data-supported', 'true');
  const pq = dlg.locator(`tr[data-flow-log="${FL_PARQUET}"]`);
  await expect(pq).toHaveAttribute('data-supported', 'false');
  await expect(pq.getByTestId('unsupported-reason')).toHaveText(tr('awsFlow.discover.reason.parquet'));
  await expect(pq.getByTestId('discover-use')).toHaveCount(0);
  await shot3b(page, '100-discover');
  await rowA.getByTestId('discover-use').click();

  // the form, prefilled from the Discover row
  const form = page.getByTestId('flowlog-source-form');
  await expect(form).toBeVisible();
  await expect(form.getByTestId('flowlog-name')).toHaveValue(FL_A);
  await expect(form.getByTestId('flowlog-dest-s3')).toBeChecked();
  await expect(form.getByTestId('flowlog-region')).toHaveValue(REGION);
  await expect(form.getByTestId('flowlog-bucket')).toHaveValue(BUCKET);
  await expect(form.getByTestId('flowlog-prefix')).toHaveValue(PREFIX);
  await expect(form.getByTestId('flowlog-ids')).toHaveValue(FL_A);
  await expect(form.getByTestId('flowlog-layout')).toHaveValue('plain');
  await expect(form.getByTestId('access-connection')).toHaveValue(String(conn.id));
  // the owner is not in DescribeFlowLogs: typed; both flow logs of the bucket are read (ids emptied = all)
  await form.getByTestId('flowlog-name').fill(SRC);
  await form.getByTestId('flowlog-bucket-owner').fill(OWNER);
  await form.getByTestId('flowlog-ids').fill('');
  await form.getByLabel(tr('awsFlow.form.enabled'), { exact: true }).check();
  // protection ON: an enabled source cannot be saved before a successful Test of these values
  await expect(form.getByTestId('flowlog-needs-test')).toBeVisible();
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();

  // the bucket policy does not name our identity → AccessDenied on ListObjectsV2
  await flowMock({ buckets: { [BUCKET]: { owner: OWNER, region: REGION, principals: [OTHER_ROLE] } } });
  await form.getByTestId('flowlog-test').click();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'false', { timeout: 60_000 });
  for (const st of ['config', 'credentials', 'identity', 'describe_flow_logs'])
    await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  const list = res.locator('[data-step="list"]');
  await expect(list).toHaveAttribute('data-ok', 'false');
  await expect(list.locator('[data-hint="s3_list_permission"]')).toBeVisible();
  await expect(list.locator('[data-hint="s3_list_permission"] [data-value="bucket"]')).toHaveText(BUCKET);
  await expect(res.locator('[data-step="read"]')).toHaveCount(0);
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();
  await shot3b(page, '100-test-failed');

  // the API agrees: no test_id → 422 test_required
  const body = {
    name: `${SRC}-api`, enabled: true, destination: 's3', connection_id: conn.id, region: REGION, bucket: BUCKET,
    bucket_owner: OWNER, prefix: PREFIX,
  };
  const r = await raw(api, 'POST', '/api/aws/flowlogs/sources', body);
  expect(r.status, r.text).toBe(422);
  expect(r.body.error.code).toBe('test_required');

  // bucket policy fixed → every step green, the Detected panel, Save enabled
  await flowMock({ buckets: { [BUCKET]: { owner: OWNER, region: REGION, principals: null } } });
  await form.getByTestId('flowlog-test').click();
  await expect(res).toHaveAttribute('data-ok', 'true', { timeout: 60_000 });
  for (const st of ['config', 'credentials', 'identity', 'describe_flow_logs', 'list', 'read', 'parse'])
    await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  const det = res.getByTestId('flowlog-detected');
  await expect(det).toContainText(tr('awsFlow.layout.plain'));
  await expect(det).toContainText(ACCT);
  await expect(det).toContainText('vpc-id');
  await expect(det).toContainText(tr('awsFlow.fieldSource.header'));
  await expect(det).toContainText(VPC_A);
  await expect(form.getByTestId('flowlog-needs-test')).toHaveCount(0);
  await expect(form.getByTestId('flowlog-save')).toBeEnabled();
  await shot3b(page, '100-test-ok');
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await sourceByName(api, SRC))?.enabled ?? null, { timeout: 15_000 }).toBe(true);
  const s = await sourceByName(api, SRC);
  expect(s).toMatchObject({ destination: 's3', bucket: BUCKET, bucket_owner: OWNER, prefix: PREFIX, flow_log_ids: [], connection_id: conn.id });
  await page.keyboard.press('Escape');
  await expect(page.locator(`tr[data-source="${SRC}"]`)).toBeVisible();
});

test('Poll now → Flows (AWS scope): talkers, Accepted / Rejected, ports, Breakdown by VPC / subnet / ENI, flow-only note', async ({ page }) => {
  test.setTimeout(180_000);
  const s = await sourceByName(api, SRC);
  await loginViaApi(page, ADMIN_FL, '/settings?tab=aws');
  const row = (await card(page)).locator(`tr[data-source="${SRC}"]`);
  await row.getByTestId('flowlog-poll').click();
  await expect
    .poll(async () => cloudTotals(api, `source_id=${s.id}`), { timeout: 90_000, intervals: [1000, 2000] })
    .toEqual({ accept: ACCEPT_1, reject: REJECT_1, total: ACCEPT_1 + REJECT_1 });
  const after = await api.get(`/api/aws/flowlogs/sources/${s.id}`);
  expect(after.health, JSON.stringify(after.health_reasons)).toBe('ok');
  expect(after.stats.counters).toMatchObject({ objects: 2, records: 4 });
  await page.reload();
  await expect(page.locator(`tr[data-source="${SRC}"] [data-health="ok"]`)).toBeVisible();

  // API: per VPC exact, ACCEPT / REJECT split, ports
  const byVpc = await api.get(`/api/flows/cloud/breakdown?by=vpc&${rangeQ()}`);
  const vpc = Object.fromEntries((byVpc.items as any[]).map((x) => [x.key, [x.accept_bytes, x.reject_bytes]]));
  expect(vpc).toEqual({ [VPC_A]: [8000, 600], [VPC_B]: [400, 0] });
  const apps = await api.get(`/api/flows/top/applications?scope=cloud&action=all&${rangeQ()}`);
  expect(apps.names).toBe('ids');
  const appText = JSON.stringify(apps.items);
  for (const port of ['443', '5432', '8443', '22']) expect(appText, `port ${port}`).toContain(port);

  // the page: only aws_flow_logs ON → cloud scope without the source switch
  await page.goto('/flows');
  const cloud = page.getByTestId('flows-cloud');
  await expect(cloud).toBeVisible();
  await expect(page.getByTestId('flows-scope')).toHaveCount(0);
  await expect(page.getByTestId('flow-only-note')).toBeVisible();
  await expect(page.locator('main')).toContainText(tr('awsFlow.page.flowOnly'));
  const talkers = page.getByTestId('chart-talkers');
  await expect(talkers).toContainText('10.0.1.10', { timeout: 30_000 });
  await expect(talkers).toContainText('198.51.100.7');
  await expect(talkers).not.toContainText('203.0.113.9');
  const appsCard = page.getByTestId('chart-apps');
  await expect(appsCard).not.toContainText(tr('flows.noData'));
  await shot3b(page, '100-flows-accepted');
  // Rejected: the rejected talker only
  await page.getByTestId('cloud-action').getByRole('tab', { name: tr('awsFlow.action.reject'), exact: true }).click();
  await expect(talkers).toContainText('203.0.113.9');
  await expect(talkers).not.toContainText('198.51.100.7');
  // All again; group by CIDR block (flow-only grouping: private /16)
  await page.getByTestId('cloud-action').getByRole('tab', { name: tr('awsFlow.action.all'), exact: true }).click();
  await page.getByTestId('cloud-group').selectOption('cidr');
  await expect(talkers).toContainText('10.0.0.0/16');
  await page.getByTestId('cloud-group').selectOption('ip');
  // Breakdown per VPC / subnet / ENI
  const bd = page.getByTestId('cloud-breakdown');
  for (const [by, keys] of [['vpc', [VPC_A, VPC_B]], ['subnet', [SUBNET_A1, SUBNET_A2, SUBNET_B1]], ['eni', [ENI_A, ENI_B, ENI_C]]] as const) {
    await page.getByTestId('breakdown-by').selectOption(by);
    for (const k of keys) await expect(bd.locator(`tr[data-breakdown="${k}"]`), `${by} ${k}`).toBeVisible();
  }
  await shot3b(page, '100-flows-breakdown-eni');
  await page.getByTestId('breakdown-by').selectOption('vpc');
  // [1.10.0 search] the cascading account / region / VPC / subnet / ENI selects are gone from the Top tab
  await expect(page.getByTestId('flow-search')).toBeVisible();
  await expect(page.getByTestId('cloud-filters')).toHaveCount(0);
  await expect(page.getByTestId('cloud-filter-vpc')).toHaveCount(0);
  // the preference is kept in the account
  await expect
    .poll(async () => (await api.get('/api/auth/me')).user.preferences?.flows_cloud ?? null, { timeout: 15_000 })
    .toMatchObject({ breakdown_by: 'vpc', action: 'all', group: 'ip' });
});

// [1.10.0 search] a breakdown row adds `vpc = <id>` to the ONE search bar (architecture § 15.2.29 "From any table"),
// the filter is in the URL (`q`), and the page shows VPC B only — with the same numbers as the summaries.
test('a breakdown row adds the chip `vpc = <id>` to the search bar (q in the URL): VPC B only, same numbers', async ({ page }) => {
  test.skip(!(await searchApiServed(api)), SEARCH_API_MISSING);
  await loginViaApi(page, ADMIN_FL, '/flows');
  const talkers = page.getByTestId('chart-talkers');
  await expect(talkers).toContainText('10.0.1.10', { timeout: 30_000 });
  await page.getByTestId('cloud-action').getByRole('tab', { name: tr('awsFlow.action.all'), exact: true }).click();
  await page.getByTestId('breakdown-by').selectOption('vpc');
  const bd = page.getByTestId('cloud-breakdown');
  await bd.locator(`tr[data-breakdown="${VPC_B}"]`).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe(`vpc = ${VPC_B}`);
  // inventory OFF: the chip shows the id (no name to show)
  const term = `vpc = ${VPC_B}`;
  const bar = page.getByTestId('flow-search');
  await expect(bar.getByRole('button', { name: tr('awsFlow.search.editChip', { term }), exact: true })).toHaveText(term);
  await expect(bar.getByRole('button', { name: tr('awsFlow.search.removeChip', { term }), exact: true })).toBeVisible();
  await expect(talkers).toContainText('10.1.1.30');
  await expect(talkers).not.toContainText('10.0.1.10');
  await expect(bd.locator(`tr[data-breakdown="${VPC_B}"]`)).toBeVisible();
  await expect(bd.locator(`tr[data-breakdown="${VPC_A}"]`)).toHaveCount(0);
  // a pin filter is served from the summaries: the same bytes as the legacy vpc_id parameter
  const f = encodeURIComponent(term);
  const viaFilter = await api.get(`/api/flows/cloud/breakdown?by=vpc&${rangeQ()}&filter=${f}`);
  expect(viaFilter.filter?.coarse, JSON.stringify(viaFilter.filter)).toMatchObject({ vpc_id: VPC_B });
  expect((viaFilter.items as any[]).map((x) => [x.key, x.accept_bytes, x.reject_bytes])).toEqual([[VPC_B, 400, 0]]);
});

test('flows and aws_flow_logs both ON: the source switch offers Devices / AWS; AWS shows the cloud view', async ({ page }) => {
  await setFlowFeatures(admin, { flows: true });
  try {
    await loginViaApi(page, ADMIN_FL, '/flows', { prefs: { flows_cloud: { scope: 'device' } } });
    const sw = page.getByTestId('flows-scope');
    await expect(sw).toBeVisible();
    await expect(sw).toContainText(tr('awsFlow.page.scopeDevice'));
    await expect(page.getByTestId('flows-cloud')).toHaveCount(0);
    await sw.getByRole('tab', { name: tr('awsFlow.page.scopeCloud'), exact: true }).click();
    await expect(page.getByTestId('flows-cloud')).toBeVisible();
    await expect(page.getByTestId('chart-talkers')).toContainText('10.0.1.10', { timeout: 30_000 });
  } finally {
    await setFlowFeatures(admin, { flows: false });
  }
});

test('a backend restart (restart_backend.sh) neither loses nor duplicates totals; a new object counts once', async () => {
  test.skip(!canRestart(), 'BACKEND_RESTART (run.sh) not available');
  test.setTimeout(240_000);
  const s = await sourceByName(api, SRC);
  const before = await cloudTotals(api, `source_id=${s.id}`);
  expect(before).toEqual({ accept: ACCEPT_1, reject: REJECT_1, total: ACCEPT_1 + REJECT_1 });
  // a new object delivered while the server is down
  const T2 = nowS();
  await flowMock({
    objects: [s3Object(FL_A, T2 - 300, [
      { vpc: VPC_A, subnet: SUBNET_A1, eni: ENI_A, src: '10.0.1.10', dst: '198.51.100.7', sport: 40004, dport: 443, nbytes: 1234, start: T2 - 400, end: T2 - 340, direction: 'egress' },
    ])],
  });
  restartBackend();
  // nothing lost, nothing counted twice: the register survived the restart (the collector may already have
  // read the new object at its start-up poll)
  const restarted = await cloudTotals(api, `source_id=${s.id}`);
  expect([ACCEPT_1, ACCEPT_1 + 1234], JSON.stringify(restarted)).toContain(restarted.accept);
  expect(restarted.reject).toBe(REJECT_1);
  await pollAndWait(api, s.id);
  await expect
    .poll(async () => cloudTotals(api, `source_id=${s.id}`), { timeout: 60_000 })
    .toEqual({ accept: ACCEPT_1 + 1234, reject: REJECT_1, total: ACCEPT_1 + 1234 + REJECT_1 });
  // a second poll and a second restart change nothing
  await pollAndWait(api, s.id);
  restartBackend();
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: ACCEPT_1 + 1234, reject: REJECT_1, total: ACCEPT_1 + 1234 + REJECT_1 });
  const after = await api.get(`/api/aws/flowlogs/sources/${s.id}`);
  expect(after.stats.counters).toMatchObject({ objects: 3, records: 5, changed_after_read: 0, failed_objects: 0 });
});

test('a volume limit hit (object over aws_flowlogs_max_object_mb) is counted and shown: degradation banner', async ({ page }) => {
  test.setTimeout(180_000);
  const s = await sourceByName(api, SRC);
  const totals = await cloudTotals(api, `source_id=${s.id}`);
  await setScalars(admin, { aws_flowlogs_max_object_mb: 1 });
  try {
    await flowMock({
      objects: [{ bucket: BUCKET, key: { prefix: PREFIX, account: ACCT, region: REGION, fl: FL_A, t: nowS() - 120 }, junk_bytes: 1_200_000 }],
    });
    const after = await pollAndWait(api, s.id);
    expect(after.stats.counters.too_large, JSON.stringify(after.stats.counters)).toBe(1);
    // nothing else changed: the oversize object was never read
    expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual(totals);
    const st = await api.get(`/api/flows/cloud/status?${rangeQ()}`);
    expect(st.degraded).toEqual(expect.arrayContaining([
      expect.objectContaining({ source_name: SRC, code: 'too_large', count: 1, setting: 'aws_flowlogs_max_object_mb' }),
    ]));
    await loginViaApi(page, ADMIN_FL, '/flows');
    const banner = page.getByTestId('cloud-degraded');
    await expect(banner).toBeVisible({ timeout: 30_000 });
    await expect(page.locator('main')).toContainText(tr('awsFlow.degraded.title'));
    await expect(banner.locator('[data-code="too_large"]')).toContainText(SRC);
    await expect(banner.locator('[data-code="too_large"]')).toContainText('aws_flowlogs_max_object_mb');
    await shot3b(page, '100-degraded');
    // Settings › AWS: the counter on the source
    await page.goto('/settings?tab=aws');
    await (await card(page)).locator(`tr[data-source="${SRC}"]`).getByTestId('flowlog-edit').click();
    const counters = page.getByTestId('flowlog-counters');
    await counters.locator('summary').click();
    await expect(counters.locator('[data-counter="too_large"]')).toContainText('1');
  } finally {
    await setScalars(admin, { aws_flowlogs_max_object_mb: 256 });
  }
});

test('Hebrew, RTL, 390 px: Settings › AWS card, source form, Flows (AWS scope) — no horizontal overflow', async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, ADMIN_FL, '/');
  await hebrew(page, true);
  try {
    await page.goto('/settings?tab=aws');
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const c = await card(page);
    await expect(page.getByText(tr('awsFlow.title', {}, 'he'), { exact: true })).toBeVisible();
    await expect(c.locator(`tr[data-source="${SRC}"]`)).toBeVisible();
    await expect(page.getByTestId('flowlog-add')).toContainText(tr('awsFlow.sources.add', {}, 'he'));
    let o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'settings › AWS at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, '100-he-390-card');
    await c.locator(`tr[data-source="${SRC}"]`).getByTestId('flowlog-edit').click();
    const form = page.getByTestId('flowlog-source-form');
    await expect(form).toBeVisible();
    // ids and buckets stay ltr inside the rtl form
    await expect(form.getByTestId('flowlog-bucket')).toHaveAttribute('dir', 'ltr');
    o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'source form at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, '100-he-390-form');
    await page.keyboard.press('Escape');
    await page.goto('/flows');
    await expect(page.getByTestId('flows-cloud')).toBeVisible();
    await expect(page.getByTestId('cloud-action')).toContainText(tr('awsFlow.action.reject', {}, 'he'));
    await expect(page.locator('main')).toContainText(tr('awsFlow.page.flowOnly', {}, 'he'));
    await expect(page.getByTestId('chart-talkers')).toContainText('10.0.1.10', { timeout: 30_000 });
    await page.getByTestId('cloud-breakdown').scrollIntoViewIfNeeded();
    o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'Flows (AWS) at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, '100-he-390-flows');
  } finally {
    await hebrew(page, false);
  }
});

// ------------------------------------------------------------------------------------------------ polish cases
/** The JSON of the next `POST /api/aws/flowlogs/test` the page makes (the UI's own Test). */
const nextTestResponse = (page: Page) =>
  page.waitForResponse((r) => r.url().includes('/api/aws/flowlogs/test') && r.request().method() === 'POST', { timeout: 60_000 });

async function openNewSource(page: Page, user: { username: string; password: string }, name: string) {
  await loginViaApi(page, user, '/settings?tab=aws');
  await card(page);
  await page.getByTestId('flowlog-add').click();
  const form = page.getByTestId('flowlog-source-form');
  await expect(form).toBeVisible();
  await form.getByTestId('flowlog-name').fill(name);
  await form.getByTestId('flowlog-dest-s3').check();
  await form.getByTestId('access-connection').selectOption(String(conn.id));
  await form.getByTestId('flowlog-region').fill(REGION);
  return form;
}

test('SSE-KMS bucket: KMS key field + hint; a refused kms:Decrypt fails at `read` (s3_kms_decrypt); the key ARN adds kms:Decrypt to the policy; key policy fixed → Test green → Save → data', async ({ page }) => {
  test.setTimeout(180_000);
  await ensureAdminUser(admin, ADMIN_KMS);
  const T3 = nowS();
  await flowMock({
    buckets: { [BUCKET_KMS]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    objects: [{ ...s3ObjectIn(BUCKET_KMS, '', FL_POLISH, T3 - 600, [recF(VPC_K, T3 - 660, 2100)]), kms_denied: true }],
  });
  const form = await openNewSource(page, ADMIN_KMS, SRC_KMS);
  await form.getByTestId('flowlog-bucket').fill(BUCKET_KMS);
  await form.getByTestId('flowlog-bucket-owner').fill(OWNER);
  await form.getByLabel(tr('awsFlow.form.enabled'), { exact: true }).check();
  // the KMS key field (Advanced) with its hint: only for the expected policy, never read from AWS
  await form.getByTestId('flowlog-advanced').locator('summary').click();
  const kms = form.getByLabel(lbl(tr('awsFlow.form.kms')));
  await expect(kms).toBeVisible();
  await expect(form.getByText(tr('awsFlow.form.kmsHint'))).toBeVisible();
  // a malformed ARN is flagged before anything is sent
  await kms.fill('arn:aws:kms:not-a-key');
  await expect(form.getByText(tr('awsFlow.err.kms'))).toBeVisible();
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();
  await kms.fill(KMS_KEY);
  await expect(form.getByText(tr('awsFlow.err.kms'))).toHaveCount(0);

  // the objects are SSE-KMS and the key policy does not allow the reader: list ok, read refused
  const resp = nextTestResponse(page);
  await form.getByTestId('flowlog-test').click();
  const body = await (await resp).json();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'false', { timeout: 60_000 });
  await expect(res.locator('[data-step="list"]')).toHaveAttribute('data-ok', 'true');
  const read = res.locator('[data-step="read"]');
  await expect(read).toHaveAttribute('data-ok', 'false');
  await expect(read.locator('[data-hint="s3_kms_decrypt"]')).toBeVisible();
  await expect(read.locator('[data-hint="s3_kms_decrypt"]')).not.toContainText('?');
  await expect(res.locator('[data-step="parse"]')).toHaveCount(0);
  const step = (body.steps as any[]).find((x) => x.step === 'read');
  expect(step, JSON.stringify(body.steps)).toMatchObject({ ok: false, error_code: 'aws_kms_denied' });
  const h = step.hints.find((x: any) => x.code === 's3_kms_decrypt');
  expect(hintVarsMissing(h), `hint values ${JSON.stringify(h.values)}`).toEqual([]);
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();
  await shot3b(page, '100-kms-denied');

  // Expected IAM policies: the reader policy carries kms:Decrypt on the typed key
  const pol = form.getByTestId('flowlog-policies');
  await pol.locator('summary').click();
  const reader = pol.locator('[data-policy="reader_policy"] pre');
  await expect(reader).toContainText('"kms:Decrypt"', { timeout: 20_000 });
  await expect(reader).toContainText(KMS_KEY);
  await expect(reader).toContainText('NetMonitorFlowLogsKms');

  // the key policy now allows the reader → every step green → Save
  await flowMock({ kms: [{ bucket: BUCKET_KMS, denied: false }] });
  await form.getByTestId('flowlog-test').click();
  await expect(res).toHaveAttribute('data-ok', 'true', { timeout: 60_000 });
  for (const st of ['list', 'read', 'parse']) await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await sourceByName(api, SRC_KMS))?.enabled ?? null, { timeout: 15_000 }).toBe(true);
  const s = await sourceByName(api, SRC_KMS);
  expect(s).toMatchObject({ bucket: BUCKET_KMS, kms_key_arn: KMS_KEY });
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: 2100, reject: 0, total: 2100 });
  const after = await api.get(`/api/aws/flowlogs/sources/${s.id}`);
  expect(after.stats.counters).toMatchObject({ objects: 1, records: 1 });
  expect(after.stats.counters.failed_objects ?? 0).toBe(0);
  expect(after.health, JSON.stringify(after.health_reasons)).toBe('ok');

  // a new object the key refuses during a poll: the poll succeeds, the source says why nothing new arrives
  // (§ 15.2.11 visible degradation: warning, failed_objects:aws_kms_denied) — on the source row in words
  const T3b = nowS();
  await flowMock({
    objects: [{ ...s3ObjectIn(BUCKET_KMS, '', FL_POLISH, T3b - 120, [recF(VPC_K, T3b - 180, 77)]), kms_denied: true }],
  });
  const w = await pollAndWait(api, s.id);
  expect(w.health).toBe('warning');
  expect(w.health_reasons).toContain('failed_objects:aws_kms_denied');
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: 2100, reject: 0, total: 2100 });
  await page.goto('/settings?tab=aws');
  const row = (await card(page)).locator(`tr[data-source="${SRC_KMS}"]`);
  await expect(row.locator('[data-health="warning"]')).toBeVisible({ timeout: 20_000 });
  await expect(row.getByTestId('health-reasons'))
    .toContainText(tr('awsFlow.reason.failedObjects', { error: tr('errors.aws_kms_denied') }));
  await shot3b(page, '100-kms-failed-reason');
});

test('a bucket in another region: the Test fails at `list` with s3_bucket_region naming the bucket\'s region', async ({ page }) => {
  test.setTimeout(120_000);
  const T4 = nowS();
  await flowMock({
    buckets: { [BUCKET_ELSEWHERE]: { owner: OWNER, region: OTHER_REGION, principals: null, clear: true } },
    objects: [s3ObjectIn(BUCKET_ELSEWHERE, '', FL_POLISH, T4 - 600, [recF(VPC_R, T4 - 660, 10)], { region: OTHER_REGION })],
  });
  const seq = await lastMockSeq();
  const form = await openNewSource(page, ADMIN_KMS, SRC_REGION);
  await form.getByTestId('flowlog-bucket').fill(BUCKET_ELSEWHERE);
  await form.getByTestId('flowlog-bucket-owner').fill(OWNER);
  const resp = nextTestResponse(page);
  await form.getByTestId('flowlog-test').click();
  const body = await (await resp).json();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'false', { timeout: 60_000 });
  for (const st of ['config', 'credentials', 'identity'])
    await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  const list = res.locator('[data-step="list"]');
  await expect(list).toHaveAttribute('data-ok', 'false');
  const hint = list.locator('[data-hint="s3_bucket_region"]');
  await expect(hint).toBeVisible();
  await expect(hint.locator('[data-value="bucket_region"]')).toHaveText(OTHER_REGION);
  await expect(hint.locator('[data-value="bucket"]')).toHaveText(BUCKET_ELSEWHERE);
  await expect(hint).toContainText(OTHER_REGION);
  await expect(res.locator('[data-step="read"]')).toHaveCount(0);
  const step = (body.steps as any[]).find((x) => x.step === 'list');
  expect(step, JSON.stringify(body.steps)).toMatchObject({ ok: false, error_code: 'aws_s3_wrong_region' });
  const h = step.hints.find((x: any) => x.code === 's3_bucket_region');
  expect(hintVarsMissing(h), `hint values ${JSON.stringify(h.values)}`).toEqual([]);
  await shot3b(page, '100-wrong-region');
  // the 301 was not followed anywhere: every S3 request went to the stub, signed for the source's region
  const s3 = (await flowRequests(seq)).filter((e) => e.op === 's3_list_objects_v2');
  expect(s3.length).toBeGreaterThan(0);
  expect(new Set(s3.map((e) => e.region))).toEqual(new Set([REGION]));
  expect(await sourceByName(api, SRC_REGION)).toBeUndefined();
});

test('Hive-compatible and hourly layouts: the Test detects each (auto), polls read every partition of the lookback', async () => {
  test.setTimeout(180_000);
  const hopApi = await ensureAdminUser(admin, ADMIN_HOP);
  const T5 = nowS();
  // two objects per layout, about an hour apart (two hourly partitions when hourly)
  await flowMock({
    buckets: { [BUCKET_LAYOUTS]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    objects: LAYOUTS.flatMap((l, i) => [
      s3ObjectIn(BUCKET_LAYOUTS, l.prefix, FL_POLISH, T5 - 4200, [recF(l.vpc, T5 - 4260, 100 + i)], l),
      s3ObjectIn(BUCKET_LAYOUTS, l.prefix, FL_POLISH, T5 - 300, [recF(l.vpc, T5 - 360, 1000 + i, 40101)], l),
    ]),
  });
  const keys: string[] = (await flowMock()).buckets[BUCKET_LAYOUTS].objects.map((o: any) => o.key as string);
  expect(keys.filter((k) => k.startsWith('hive-hourly/AWSLogs/aws-account-id=') && /\/hour=\d\d\//.test(k))).toHaveLength(2);
  expect(keys.filter((k) => k.startsWith(`plain-hourly/AWSLogs/${ACCT}/vpcflowlogs/${REGION}/`) && /\/\d{4}\/\d\d\/\d\d\/\d\d\//.test(k))).toHaveLength(2);
  expect(keys.filter((k) => k.startsWith('hive-daily/') && !k.includes('/hour='))).toHaveLength(2);
  for (const [i, l] of LAYOUTS.entries()) {
    const { test: t, source: s } = await createTestedSource(hopApi, {
      name: l.name, destination: 's3', connection_id: conn.id, region: REGION, bucket: BUCKET_LAYOUTS,
      bucket_owner: OWNER, prefix: l.prefix, layout: 'auto', hourly: null,
    });
    expect(t.detected, l.name).toMatchObject({ layout: l.hive ? 'hive' : 'plain', hourly: l.hourly, accounts: [ACCT], regions: [REGION] });
    await pollAndWait(hopApi, s.id);
    const src = await hopApi.get(`/api/aws/flowlogs/sources/${s.id}`);
    expect(src.detected, l.name).toMatchObject({ layout: l.hive ? 'hive' : 'plain', hourly: l.hourly });
    expect(src.stats.counters, l.name).toMatchObject({ objects: 2, records: 2 });
    expect(src.stats.counters.foreign_keys ?? 0, l.name).toBe(0);
    expect(await cloudTotals(hopApi, `source_id=${s.id}`), l.name).toEqual({ accept: 1100 + 2 * i, reject: 0, total: 1100 + 2 * i });
    // a second poll reads nothing again
    await pollAndWait(hopApi, s.id);
    expect((await cloudTotals(hopApi, `source_id=${s.id}`)).total, l.name).toBe(1100 + 2 * i);
  }
});

test('assume-role hop with ExternalId: a wrong ExternalId fails at `hop`; the right one → hop steps green → Save → the poll reads through the hop', async ({ page }) => {
  test.setTimeout(180_000);
  await stsHopTrust();
  const T6 = nowS();
  // the bucket policy names only the hop role: the static user itself cannot read it
  await flowMock({
    buckets: { [BUCKET_HOP]: { owner: HOP_ACCT, region: REGION, principals: [HOP_ROLE], clear: true } },
    objects: [s3ObjectIn(BUCKET_HOP, '', FL_POLISH, T6 - 600, [recF(VPC_P, T6 - 660, 3300, 40102)], { account: HOP_ACCT })],
  });
  const seq = await lastMockSeq();
  const form = await openNewSource(page, ADMIN_HOP, SRC_HOP);
  await form.getByTestId('flowlog-bucket').fill(BUCKET_HOP);
  await form.getByTestId('flowlog-bucket-owner').fill(HOP_ACCT);
  await form.getByTestId('access-assume_role').check();
  await form.getByTestId('access-role-arn').fill(HOP_ROLE);
  await form.getByTestId('external-id').fill('qa-wrong-external-id-0000');
  await form.getByLabel(tr('awsFlow.form.enabled'), { exact: true }).check();
  await form.getByTestId('flowlog-test').click();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'false', { timeout: 60_000 });
  await expect(res.locator('[data-step="identity"]')).toHaveAttribute('data-ok', 'true');
  const hop = res.locator('[data-step="hop"]');
  await expect(hop).toHaveAttribute('data-ok', 'false');
  await expect(hop).toHaveAttribute('data-hop', '1');
  await expect(hop.locator('[data-hint="external_id"]')).toBeVisible();
  await expect(res.locator('[data-step="list"]')).toHaveCount(0);
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();
  await shot3b(page, '100-hop-failed');

  await form.getByTestId('external-id').fill(HOP_EXT_ID);
  await form.getByTestId('flowlog-test').click();
  await expect(res).toHaveAttribute('data-ok', 'true', { timeout: 60_000 });
  for (const st of ['config', 'credentials', 'identity', 'hop', 'hop_identity', 'describe_flow_logs', 'list', 'read', 'parse'])
    await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  await expect(res.locator('[data-step="hop"]')).toContainText(HOP_ROLE);
  await expect(res.locator('[data-step="hop_identity"]')).toContainText(`account ${HOP_ACCT}`);
  for (const st of ['list', 'read']) await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-hop', '1');
  await shot3b(page, '100-hop-ok');
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await sourceByName(api, SRC_HOP))?.enabled ?? null, { timeout: 15_000 }).toBe(true);
  const s = await sourceByName(api, SRC_HOP);
  // the ExternalId is shown to admins (the source API is admin-only; the form edits it — § 15.1); that it never
  // reaches an audit row is backend/tests/test_flowlogs_api.py's (the audit feature is OFF in this run)
  expect(s.access).toEqual({ mode: 'assume_role', role_arn: HOP_ROLE, external_id: HOP_EXT_ID });
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: 3300, reject: 0, total: 3300 });
  // read through the hop: AssumeRole with the ExternalId, every request to the bucket made by the hop role
  const ar = (await stsRequests(seq)).filter((e) => e.op === 'sts_assume_role');
  expect(ar.length).toBeGreaterThanOrEqual(2); // the passing Test and the poll (a refused one before)
  expect(ar.filter((e) => e.external_id_sent === HOP_EXT_ID).length).toBeGreaterThanOrEqual(2);
  expect(ar.every((e) => !e.forbidden_param), JSON.stringify(ar.map((e) => e.forbidden_param))).toBe(true);
  const reads = (await flowRequests(seq)).filter((e) => String(e.path).startsWith(`/${BUCKET_HOP}`));
  expect(reads.some((e) => e.op === 's3_get_object')).toBe(true);
  expect(new Set(reads.filter((e) => e.sig?.ok).map((e) => e.caller))).toEqual(new Set([HOP_ROLE]));
  // no request log entry carries the ExternalId in clear (the stub masks it in bodies)
  expect(JSON.stringify(await mockRequests(`since=${seq}`)).split(HOP_EXT_ID).length - 1)
    .toBe(ar.filter((e) => e.external_id_sent === HOP_EXT_ID).length);
});

test('the AWS stubs recorded no forbidden request; every flow-log request was SigV4-verified', async () => {
  const n = await expectReadOnlyTraffic(seq0);
  expect(n, 'the spec made S3 / EC2 requests').toBeGreaterThan(5);
  const ops = new Set((await flowRequests(seq0)).map((e) => e.op));
  expect([...ops].sort()).toEqual(['ec2_describe_flow_logs', 's3_get_object', 's3_list_objects_v2']);
});
