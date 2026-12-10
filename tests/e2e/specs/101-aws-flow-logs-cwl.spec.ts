// [1.10.0] part 2: VPC Flow Logs from CloudWatch Logs (docs/architecture.md § 15.2.6, § 15.2.16 "E2E", § 15.2.20
// Q3). Against the CloudWatch Logs and EC2 stubs of the shared mock (tests/sim/aws/mock_logs.py,
// mock_ec2_flowlogs.py; driven through $BEDROCK_URL/_flowlogs), reached only through the connection's logs / ec2
// endpoint overrides:
//   a CloudWatch Logs source with a typed field list (DescribeFlowLogs denied → an optional-step warning and
//   the admin's fields), a failing Test names its step (`filter`, logs_permission); Test → Save; poll → data;
//   the ingestion-time cursor across a backend restart: the events read before are not counted again, new
//   events once; an event delivered later than 80 % of the overlap → late_risk on the source and in the Flows
//   banner; an event that becomes visible to FilterLogEvents only after a poll is counted by the next poll, once
//   (the event-id tail); the stubs saw no request outside the read-only allowlist. Leaves aws_flow_logs OFF.
import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { PHASE3B, ensureAdminUser, shot3b } from '../lib/lab3b';
import {
  CONN_NAME, CWL_FIELDS, ENI_D, ENI_E, FL_CWL, LOG_GROUP, OWNER, REGION, SUBNET_D1, SUBNET_E1, VPC_D, VPC_E,
  canRestart, cloudTotals, cwlMessage, deleteSources, ensureFlowConnection, expectReadOnlyTraffic, flowFeatures,
  flowMock, flowRequests, lastMockSeq, pollAndWait, rangeQ, restartBackend, SEARCH_API_MISSING, searchApiServed,
  setFlowFeatures, sourceByName, type V5,
} from '../lib/flowlogs';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the flow-log stubs) is not running');

const ADMIN_CWL = { username: 'qa-flowlogs-cwl-admin', password: 'Flowlogs-cwl-1' };
const SRC = 'qa-prod-cwl';
let admin: Api;
let api: Api;
let was: { flows: boolean; aws_flow_logs: boolean };
let conn: any;
let seq0 = 0;
let n = 0;

/** A CloudWatch Logs event of the log group: event time `t` (s), ingested `delay` s later. */
function ev(r: V5, t: number, delayS: number, stream = `${r.eni}-all`) {
  n += 1;
  return {
    group: LOG_GROUP, eventId: `3${String(Date.now()).slice(-10)}${String(n).padStart(6, '0')}`, logStreamName: stream,
    timestamp: t * 1000, ingestionTime: (t + delayS) * 1000, message: cwlMessage(r),
  };
}
const rec = (over: Partial<V5>, t: number): V5 => ({
  vpc: VPC_D, subnet: SUBNET_D1, eni: ENI_D, src: '10.4.1.10', dst: '198.51.100.7', sport: 40010, dport: 443,
  nbytes: 1000, start: t - 60, end: t, direction: 'egress', ...over,
});

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_CWL);
  was = await flowFeatures(admin);
  await setFlowFeatures(admin, { aws_flow_logs: true });
  await deleteSources(admin, [SRC]);
  conn = await ensureFlowConnection(admin);
  const t = Math.floor(Date.now() / 1000) - 600;
  await flowMock({
    reset: true,
    groups: { [LOG_GROUP]: { region: REGION, account: OWNER } },
    // the reader may not call DescribeFlowLogs: the field list comes from the admin
    modes: { ec2: { denied: 1 } },
    flow_logs: [{ FlowLogId: FL_CWL, ResourceId: VPC_D, LogDestinationType: 'cloud-watch-logs', LogGroupName: LOG_GROUP, LogFormat: CWL_FIELDS, FlowLogStatus: 'ACTIVE' }],
    events: [
      ev(rec({ nbytes: 2000 }, t), t, 120),
      ev(rec({ dst: '10.4.2.20', dport: 5432, nbytes: 700 }, t + 5), t + 5, 120),
      ev(rec({ src: '203.0.113.9', dst: '10.4.1.10', sport: 51515, dport: 22, nbytes: 300, direction: 'ingress', action: 'REJECT' }, t + 10), t + 10, 120),
      ev(rec({ vpc: VPC_E, subnet: SUBNET_E1, eni: ENI_E, src: '10.5.1.30', dst: '192.0.2.50', dport: 8443, nbytes: 150 }, t + 15), t + 15, 120),
    ],
  });
  seq0 = await lastMockSeq();
});

test.afterAll(async () => {
  if (!admin) return;
  await setFlowFeatures(admin, { aws_flow_logs: true }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  const c = ((await admin.get('/api/aws/connections')) as any[]).find((x) => x.name === CONN_NAME);
  if (c) await raw(admin, 'DELETE', `/api/aws/connections/${c.id}`);
  await setFlowFeatures(admin, { aws_flow_logs: false, flows: was.flows }).catch(() => undefined);
});

test('CloudWatch Logs source with a typed field list: a refused FilterLogEvents fails at `filter`; Test green (DescribeFlowLogs optional) → Save', async ({ page }) => {
  test.setTimeout(180_000);
  await loginViaApi(page, ADMIN_CWL, '/settings?tab=aws');
  await expect(page.getByTestId('flowlog-sources-card')).toBeVisible({ timeout: 20_000 });
  await page.getByTestId('flowlog-add').click();
  const form = page.getByTestId('flowlog-source-form');
  await expect(form).toBeVisible();
  await form.getByTestId('flowlog-name').fill(SRC);
  await form.getByTestId('flowlog-dest-cwl').check();
  await form.getByTestId('access-connection').selectOption(String(conn.id));
  await form.getByTestId('flowlog-region').fill(REGION);
  await form.getByTestId('flowlog-log-group').fill(LOG_GROUP);
  // an incomplete list is flagged before anything is sent
  await form.getByTestId('flowlog-fields').fill('${version} ${interface-id} ${srcaddr}');
  await expect(form.getByTestId('fields-missing')).toBeVisible();
  await form.getByTestId('flowlog-fields').fill(CWL_FIELDS);
  await expect(form.getByTestId('fields-missing')).toHaveCount(0);
  await form.getByLabel(tr('awsFlow.form.enabled'), { exact: true }).check();
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();
  await form.getByTestId('flowlog-advanced').locator('summary').click();
  await expect(form.getByTestId('cwl-rereads')).toBeVisible();

  // logs:FilterLogEvents refused for this log group → the step that failed is named, with the permission hint
  // (keyed to the log group, not a one-shot count a background poll could use up; cleared below)
  await flowMock({ modes: { logs: { denied_groups: [LOG_GROUP] } } });
  await form.getByTestId('flowlog-test').click();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'false', { timeout: 60_000 });
  const filter = res.locator('[data-step="filter"]');
  await expect(filter).toHaveAttribute('data-ok', 'false');
  await expect(filter.locator('[data-hint="logs_permission"]')).toBeVisible();
  await expect(filter.locator('[data-hint="logs_permission"] [data-value="log_group_arn"]'))
    .toHaveText(`arn:aws:logs:${REGION}:${OWNER}:log-group:${LOG_GROUP}:*`);
  await expect(form.getByTestId('flowlog-save')).toBeDisabled();

  await flowMock({ modes: { logs: { denied_groups: [] } } });
  await form.getByTestId('flowlog-test').click();
  await expect(res).toHaveAttribute('data-ok', 'true', { timeout: 60_000 });
  for (const st of ['config', 'credentials', 'identity', 'describe_flow_logs', 'filter', 'read', 'parse'])
    await expect(res.locator(`[data-step="${st}"]`), st).toHaveAttribute('data-ok', 'true');
  await expect(res.locator('[data-step="describe_flow_logs"] [data-hint="describe_flow_logs_optional"]')).toBeVisible();
  const det = res.getByTestId('flowlog-detected');
  await expect(det).toContainText(tr('awsFlow.fieldSource.admin'));
  await expect(det).toContainText('flow-direction');
  await expect(det).toContainText(ENI_D);
  await shot3b(page, '101-test-ok');
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await sourceByName(api, SRC))?.enabled ?? null, { timeout: 15_000 }).toBe(true);
  const s = await sourceByName(api, SRC);
  expect(s).toMatchObject({ destination: 'cwl', log_group: LOG_GROUP, region: REGION, connection_id: conn.id });
  expect(s.fields).toEqual(CWL_FIELDS.replace(/\$\{|\}/g, '').split(' '));
});

// Contract of the Test hints (api.md: "Hint texts carry the exact values"): the SPA renders awsFlow.hint.<code>
// with the hint's `values`, so every {{variable}} of that text must be among them — else the admin reads "?".
test('every variable of a flow-log hint text is in the hint values (logs_permission)', async () => {
  // refused only for a log group no saved source reads: the enabled source SRC polls LOG_GROUP in the
  // background, and a one-shot denial could be used up by that poll instead of this Test (flaky on CI)
  const DENIED_GROUP = 'qa-hint-check-denied';
  await flowMock({ modes: { logs: { denied_groups: [DENIED_GROUP] } } });
  let r: any;
  try {
    r = await raw(api, 'POST', '/api/aws/flowlogs/test', {
      source_id: null,
      source: { name: 'qa-hint-check', destination: 'cwl', connection_id: conn.id, region: REGION, log_group: DENIED_GROUP, fields: CWL_FIELDS },
    });
  } finally {
    await flowMock({ modes: { logs: { denied_groups: [] } } });
  }
  expect(r.status, r.text).toBe(200);
  const step = (r.body.steps as any[]).find((x) => x.step === 'filter');
  expect(step, JSON.stringify(r.body.steps)).toMatchObject({ ok: false, error_code: 'aws_logs_access_denied' });
  const h = step.hints.find((x: any) => x.code === 'logs_permission');
  expect(h, JSON.stringify(step.hints)).toBeTruthy();
  const missing: string[] = [];
  for (const lang of ['en', 'he'] as const) {
    const tpl: string = JSON.parse(readFileSync(join(__dirname, '..', '..', '..', 'frontend', 'src', 'i18n', 'locales', `${lang}.json`), 'utf8'))
      .awsFlow.hint.logs_permission;
    for (const m of tpl.matchAll(/\{\{\s*(\w+)\s*\}\}/g)) if (!(m[1] in h.values)) missing.push(`${lang}:${m[1]}`);
  }
  expect(missing, `hint values ${JSON.stringify(Object.keys(h.values))}`).toEqual([]);
});

test('poll → AWS scope data from the log group; the Flows page shows the search bar', async ({ page }) => {
  test.setTimeout(150_000);
  const s = await sourceByName(api, SRC);
  await pollAndWait(api, s.id);
  await expect.poll(async () => cloudTotals(api, `source_id=${s.id}`), { timeout: 60_000 })
    .toEqual({ accept: 2850, reject: 300, total: 3150 });
  const src = await api.get(`/api/aws/flowlogs/sources/${s.id}`);
  expect(src.stats.counters).toMatchObject({ events: 4, records: 4 });
  expect(src.health).toBe('ok');
  expect(src.detected).toMatchObject({ describe: 'denied', field_source: 'admin' });
  expect(src.health_reasons).toContain('describe_denied'); // informational: not a warning
  await loginViaApi(page, ADMIN_CWL, '/flows');
  await expect(page.getByTestId('flows-cloud')).toBeVisible();
  // [1.10.0 search] the source select is gone from the Top tab; the source is a term of the ONE search bar
  await expect(page.getByTestId('flow-search')).toBeVisible();
  await expect(page.getByTestId('cloud-filter-source')).toHaveCount(0);
  // no filter: the whole cloud scope, this source's talker among them
  await expect(page.getByTestId('chart-talkers')).toContainText('10.4.1.10', { timeout: 30_000 });
});

// [1.10.0 search] `source = <name>` typed in the bar (a pin field: served from the summaries, architecture
// § 15.2.26 basis rule); the bar checks every expression with GET /api/flows/cloud/filter before it applies it.
test('the search bar: `source = <name>` + Enter → q in the URL, this source\'s talkers, Rejected, Breakdown by ENI', async ({ page }) => {
  test.skip(!(await searchApiServed(api)), SEARCH_API_MISSING);
  test.setTimeout(150_000);
  const s = await sourceByName(api, SRC);
  await loginViaApi(page, ADMIN_CWL, '/flows');
  await expect(page.getByTestId('flows-cloud')).toBeVisible();
  const input = page.getByTestId('flow-search').getByTestId('filter-input');
  await input.fill(`source = ${SRC}`);
  await input.press('Enter');
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe(`source = ${SRC}`);
  await expect(page.getByTestId('filter-error')).toHaveCount(0);
  const talkers = page.getByTestId('chart-talkers');
  await expect(talkers).toContainText('10.4.1.10', { timeout: 30_000 });
  await page.getByTestId('cloud-action').getByRole('tab', { name: tr('awsFlow.action.reject'), exact: true }).click();
  await expect(talkers).toContainText('203.0.113.9');
  await page.getByTestId('breakdown-by').selectOption('eni');
  await expect(page.getByTestId('cloud-breakdown').locator(`tr[data-breakdown="${ENI_D}"]`)).toBeVisible();
  // the same filter opened as a link (URL-encoded `q`) shows the same page
  await page.goto(`/flows?q=${encodeURIComponent(`source = ${SRC}`)}`);
  await expect(page.getByTestId('chart-talkers')).toContainText('10.4.1.10', { timeout: 30_000 });
  // a pin filter is served from the summaries: the numbers equal the legacy source_id parameter's
  const viaFilter = await api.get(`/api/flows/cloud/breakdown?by=action&${rangeQ()}&filter=${encodeURIComponent(`source = ${SRC}`)}`);
  const legacy = await api.get(`/api/flows/cloud/breakdown?by=action&${rangeQ()}&source_id=${s.id}`);
  expect(viaFilter.filter?.coarse, JSON.stringify(viaFilter.filter)).toMatchObject({ source_id: s.id });
  expect(viaFilter.items).toEqual(legacy.items);
  await shot3b(page, '101-flows');
});

test('cursor across a restart: events read before are not counted again, new events once', async () => {
  test.skip(!canRestart(), 'BACKEND_RESTART (run.sh) not available');
  test.setTimeout(240_000);
  const s = await sourceByName(api, SRC);
  const cur0 = (await api.get(`/api/aws/flowlogs/sources/${s.id}`)).stats;
  restartBackend();
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`), 'restart + poll: no event counted twice').toEqual({ accept: 2850, reject: 300, total: 3150 });
  // new events, ingested after the last cursor (≤ now − cwl_safety_s at the next poll)
  const t = Math.floor(Date.now() / 1000) - 180;
  await flowMock({ events: [ev(rec({ nbytes: 555 }, t), t, 90), ev(rec({ eni: ENI_E, vpc: VPC_E, subnet: SUBNET_E1, src: '10.5.1.30', nbytes: 45 }, t), t, 90)] });
  restartBackend();
  await pollAndWait(api, s.id);
  await expect.poll(async () => cloudTotals(api, `source_id=${s.id}`), { timeout: 60_000 })
    .toEqual({ accept: 2850 + 600, reject: 300, total: 3750 });
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: 3450, reject: 300, total: 3750 });
  const st = (await api.get(`/api/aws/flowlogs/sources/${s.id}`)).stats;
  expect(st.counters.events - cur0.counters.events).toBe(2);
});

test('an event delivered later than 80 % of the overlap: late_risk on the source and in the Flows banner', async ({ page }) => {
  test.setTimeout(150_000);
  const s = await sourceByName(api, SRC);
  // event time 1100 s ago, ingested 90 s ago: delay 1010 s > 0.8 × cwl_overlap_s (1200) — still inside the
  // overlap window of this poll, so it is read (and its delay measured)
  const t = Math.floor(Date.now() / 1000) - 1100;
  await flowMock({ events: [ev(rec({ nbytes: 77, sport: 40077 }, t), t, 1010)] });
  const src = await pollAndWait(api, s.id);
  expect(src.health, JSON.stringify(src.health_reasons)).toBe('warning');
  expect(src.health_reasons).toContain('late_risk');
  expect(src.stats.delay_max_s).toBeGreaterThan(960);
  expect(await cloudTotals(api, `source_id=${s.id}`)).toEqual({ accept: 3450 + 77, reject: 300, total: 3827 });
  await loginViaApi(page, ADMIN_CWL, '/settings?tab=aws');
  const row = page.locator(`tr[data-source="${SRC}"]`);
  await expect(row.locator('[data-health="warning"]')).toBeVisible({ timeout: 20_000 });
  await expect(row.getByTestId('health-reasons')).toContainText(tr('awsFlow.reason.late_risk'));
  await page.goto('/flows');
  const banner = page.getByTestId('cloud-degraded');
  await expect(banner.locator('[data-code="late_risk"]')).toBeVisible({ timeout: 30_000 });
  await expect(banner.locator('[data-code="late_risk"]')).toContainText(SRC);
  await shot3b(page, '101-late-risk');
  const st = await api.get(`/api/flows/cloud/status?${rangeQ()}`);
  expect(st.sources.find((x: any) => x.id === s.id)).toMatchObject({ health: 'warning' });
});

// § 15.2.6: FilterLogEvents can return an event some time after its ingestion time. The cursor accepts by ingestion
// time; the event-id tail (cwl_tail_s, 300 s) re-admits events ingested before the previous poll's c_cur that it
// could not see yet, so an event that becomes visible within cwl_safety_s + cwl_tail_s of its ingestion is counted
// by the next poll — once; one that becomes visible later than that is the documented miss.
test('delayed visibility: an event visible only after a poll is counted by the next poll, once; the tail keeps the rest from counting twice', async () => {
  test.setTimeout(180_000);
  const s = await sourceByName(api, SRC);
  const before = await cloudTotals(api, `source_id=${s.id}`);
  const c0 = (await api.get(`/api/aws/flowlogs/sources/${s.id}`)).stats.counters;
  const now = Math.floor(Date.now() / 1000);
  // A: visible, ingested 90 s ago; B: ingested 80 s ago but not yet visible to FilterLogEvents (inside the
  // tail); C: ingested 400 s ago and not visible (beyond cwl_safety_s + cwl_tail_s once it shows up)
  const a = ev(rec({ nbytes: 31, sport: 40031 }, now - 210), now - 210, 120);
  const b = { ...ev(rec({ nbytes: 47, sport: 40047 }, now - 200), now - 200, 120), visible: false };
  const c = { ...ev(rec({ nbytes: 5, sport: 40005 }, now - 520), now - 520, 120), visible: false };
  await flowMock({ events: [a, b, c] });
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`), 'A only: B and C are not visible yet')
    .toEqual({ accept: before.accept + 31, reject: before.reject, total: before.total + 31 });
  // B and C become visible
  await flowMock({ visible: [{ group: LOG_GROUP, eventId: b.eventId, visible: true }, { group: LOG_GROUP, eventId: c.eventId, visible: true }] });
  const src = await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`), 'B counted once, A not again, C missed (documented)')
    .toEqual({ accept: before.accept + 31 + 47, reject: before.reject, total: before.total + 78 });
  // B was found in the overlap although an earlier poll had reached its event time: late_recovered
  expect(src.stats.counters.late_recovered ?? 0).toBeGreaterThan(c0.late_recovered ?? 0);
  // further polls change nothing (A and B are in the tail; C stays outside the accepted range)
  await pollAndWait(api, s.id);
  expect(await cloudTotals(api, `source_id=${s.id}`))
    .toEqual({ accept: before.accept + 78, reject: before.reject, total: before.total + 78 });
  const c1 = (await api.get(`/api/aws/flowlogs/sources/${s.id}`)).stats.counters;
  expect(c1.events - c0.events, 'events accepted: A and B').toBe(2);
});

test('the AWS stubs recorded no forbidden request; every flow-log request was SigV4-verified', async () => {
  const count = await expectReadOnlyTraffic(seq0);
  expect(count).toBeGreaterThan(3);
  const ops = new Set((await flowRequests(seq0)).map((e) => e.op));
  expect(ops.has('logs_filter_log_events')).toBe(true);
  expect(ops.has('ec2_describe_flow_logs')).toBe(true);
  expect([...ops].filter((o) => o.startsWith('s3_'))).toEqual([]);
});
