// [1.10.0 search] Milestone A, the per-source record store (docs/architecture.md § 15.2.22–15.2.24, § 15.2.29 "Source
// card / form", § 15.2.31 E2E "A"; api.md "[1.10.0 search]"). Against the S3 stub of the shared AWS mock
// (tests/sim/aws/mock_s3.py through $BEDROCK_URL/_flowlogs, lib/flowlogs.ts), a bucket / VPC of its own:
//   Add source → "Store records for search" is OFF and says "Run Test to see the estimated volume" → Test → the
//   toggle shows the Test's estimate (records a day at the current retention) → Save enabled, OFF → poll: the
//   summaries count the records, nothing is stored, and neither Settings › AWS nor the Flows page asks for the
//   records status or records (OFF is today) → toggle ON (no new Test needed) → a new object, poll: stored today
//   = its records, the size on the card, the Record store line (mode, retention) → daily budget
//   cloud_traffic_raw_max_records_day = stored today + 1, a new object, poll: 1 stored and 2 not, the
//   "Daily budget reached" chip and the reason in words on the card, the counters in the form; the summaries
//   still count every record → toggle OFF → a new object, poll: nothing more stored or dropped, the summaries
//   count it. The search over the stored records is milestone B (specs of B); not here.
// Leaves cloud_traffic as it found it, the budget at 0 (unlimited), the source deleted.
import { expect, test, type Page, type Request } from '@playwright/test';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { PHASE3B, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import {
  ACCT, OWNER, REGION, deleteSources, ensureFlowConnection, flowFeatures, flowMock, nowS, pollAndWait,
  rangeQ, recordsStatus, recordsUsage, setFlowFeatures, sourceByName, type V5,
} from '../lib/flowlogs';
import { SEARCH_PATHS, searchKey } from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the flow-log stubs) is not running');

const ADMIN_REC = { username: 'qa-flowrec-admin', password: 'Flowrec-admin-1' };
const SRC = 'qa-records-store';
const BUCKET_REC = 'qa-e2e-flow-records';
const PREFIX_REC = 'store/';
const FL_REC = 'fl-0a2b2c3d4e5f60119';
const VPC_S = 'vpc-0a2b2c3d4e5f60119';
const SUBNET_S = 'subnet-0a2b2c3d4e5f60119';
const ENI_S = 'eni-0a2b2c3d4e5f60119';
const BUDGET_KEY = 'cloud_traffic_raw_max_records_day';

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let conn: any;
let sid = 0;
let total = 0; // bytes of every record delivered so far (the summaries count all of them, whatever the store)

/** One gzip v5 object of this spec's bucket (plain layout); `n` records of `nbytes` each. */
function obj(t: number, n: number, nbytes: number, sport0: number) {
  const records: V5[] = Array.from({ length: n }, (_, i) => ({
    vpc: VPC_S, subnet: SUBNET_S, eni: ENI_S, src: '10.19.1.10', dst: '198.51.100.19', sport: sport0 + i, dport: 443,
    nbytes, start: t - 120, end: t - 60, direction: 'egress',
  }));
  total += n * nbytes;
  return {
    bucket: BUCKET_REC,
    key: { prefix: PREFIX_REC, account: ACCT, region: REGION, fl: FL_REC, t },
    header: 'v5',
    records: records.map((r) => ({ v: 5, account: ACCT, action: 'ACCEPT', ...r })),
  };
}
async function deliver(n: number, nbytes: number, sport0: number): Promise<void> {
  const t = nowS() - 60;
  await flowMock({ objects: [obj(t, n, nbytes, sport0)] });
}
async function bytesOfSource(): Promise<number> {
  return (await api.get(`/api/flows/cloud/breakdown?by=action&${rangeQ()}&source_id=${sid}`)).total_bytes;
}
async function source(): Promise<any> {
  return api.get(`/api/cloud/traffic/sources/${sid}`);
}
/** Every request of the page to the record store's endpoints (exact paths). */
function recordRequests(page: Page): string[] {
  const seen: string[] = [];
  page.on('request', (r: Request) => {
    const path = searchKey(r.url());
    if (SEARCH_PATHS.includes(path)) seen.push(path);
  });
  return seen;
}
async function card(page: Page) {
  const c = page.getByTestId('flowlog-sources-card');
  await expect(c).toBeVisible({ timeout: 20_000 });
  return c;
}
async function openEdit(page: Page) {
  await loginViaApi(page, ADMIN_REC, '/settings?tab=cloud');
  await (await card(page)).locator(`tr[data-source="${SRC}"]`).getByTestId('flowlog-edit').click();
  const form = page.getByTestId('flowlog-source-form');
  await expect(form).toBeVisible();
  return form;
}
const toggle = (form: ReturnType<Page['getByTestId']>) =>
  form.getByTestId('flowlog-raw-store').getByLabel(tr('awsFlow.raw.toggle'), { exact: true });

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_REC);
  was = await flowFeatures(admin);
  await setFlowFeatures(admin, { cloud_traffic: true });
  await deleteSources(admin, [SRC]);
  await setScalars(admin, { [BUDGET_KEY]: 0 });
  conn = await ensureFlowConnection(admin);
  await flowMock({
    buckets: { [BUCKET_REC]: { owner: OWNER, region: REGION, principals: null, clear: true } },
    objects: [obj(nowS() - 300, 3, 1000, 41900)],
  });
});

test.afterAll(async () => {
  if (!admin) return;
  await raw(admin, 'PUT', '/api/settings', { [BUDGET_KEY]: 0 }).catch(() => undefined);
  const s = await sourceByName(admin, SRC).catch(() => undefined);
  if (s?.raw_store) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic }).catch(() => undefined);
});

test('a new source: "Store records for search" OFF by default; the Test shows the volume estimate; Save enabled', async ({ page }) => {
  test.setTimeout(150_000);
  await loginViaApi(page, ADMIN_REC, '/settings?tab=cloud');
  await card(page);
  await page.getByTestId('flowlog-add').click();
  const form = page.getByTestId('flowlog-source-form');
  await expect(form).toBeVisible();
  const store = form.getByTestId('flowlog-raw-store');
  await expect(store).toHaveAttribute('data-on', 'false');
  await expect(toggle(form)).not.toBeChecked();
  await expect(store).toContainText(tr('awsFlow.raw.toggleHint'));
  await expect(store.getByTestId('flowlog-estimate-none')).toHaveText(tr('awsFlow.raw.runTest'));
  await expect(store.getByTestId('flowlog-estimate')).toHaveCount(0);

  await form.getByTestId('flowlog-name').fill(SRC);
  await form.getByTestId('flowlog-dest-s3').check();
  await form.getByTestId('access-connection').selectOption(String(conn.id));
  await form.getByTestId('flowlog-region').fill(REGION);
  await form.getByTestId('flowlog-bucket').fill(BUCKET_REC);
  await form.getByTestId('flowlog-bucket-owner').fill(OWNER);
  await form.getByTestId('flowlog-prefix').fill(PREFIX_REC);
  await form.getByLabel(tr('awsFlow.form.enabled'), { exact: true }).check();
  const testResp = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/api/cloud/test' && r.request().method() === 'POST',
  );
  await form.getByTestId('flowlog-test').click();
  const body = await (await testResp).json();
  const res = form.getByTestId('flowlog-test-result');
  await expect(res).toHaveAttribute('data-ok', 'true', { timeout: 60_000 });
  // the estimate (api.md FlowLogVolumeEstimate): S3 sample, approximate, one partition, current retention
  const e = body.detected?.estimate;
  expect(e, JSON.stringify(body.detected)).toMatchObject({ basis: 's3_sample', approximate: true, partial: false, budget: 0, over_budget_per_day: 0 });
  expect(e.records_per_day).toBeGreaterThan(0);
  expect(e.retention_h).toBe(72);
  expect(['hypertable', 'partitioned']).toContain(e.mode);
  // the toggle shows it: "Estimated volume: about N records a day → about X at 72 h retention"
  expect(e.records_per_day, 'a small fixture: formatCount shows the exact integer').toBeLessThan(1000);
  const [head, tail] = tr('awsFlow.raw.estimate', { n: e.records_per_day, size: '\u0000', h: e.retention_h }).split('\u0000');
  const est = store.getByTestId('flowlog-estimate');
  await expect(est).toBeVisible();
  await expect(est).toContainText(head);
  await expect(est).toContainText(tail);
  await expect(est.getByTestId('estimate-budget')).toHaveCount(0); // budget 0 = unlimited
  await expect(res.getByTestId('flowlog-estimate')).toBeVisible(); // also in the Detected panel
  await expect(toggle(form)).not.toBeChecked(); // the estimate never turns it on
  await shot3b(page, '119-form-estimate');
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await sourceByName(api, SRC))?.enabled ?? null, { timeout: 15_000 }).toBe(true);
  const s = await sourceByName(api, SRC);
  sid = s.id;
  expect(s.raw_store).toBe(false);
  expect(s.raw).toMatchObject({ stored_today: 0, stored_total: 0, dropped_total: 0, budget: 0, over_budget: false });
});

test('OFF is today: the poll fills the summaries, stores no record, and no page asks for records', async ({ page }) => {
  test.setTimeout(150_000);
  // the precondition of "no request": no source anywhere stores records
  expect((await api.get('/api/cloud/traffic/sources')).items.filter((x: any) => x.raw_store).map((x: any) => x.name)).toEqual([]);
  await pollAndWait(api, sid);
  await expect.poll(bytesOfSource, { timeout: 60_000 }).toBe(3000);
  const s = await source();
  expect(s.stats.counters).toMatchObject({ objects: 1, records: 3 });
  expect(s.raw).toMatchObject({ stored_today: 0, stored_total: 0, dropped_total: 0, too_old_total: 0, errors_total: 0 });
  expect(s.health_reasons).not.toContain(`limit:${BUDGET_KEY}`);
  expect(await recordsUsage(api, sid)).toMatchObject({ stored_total: 0 });

  const seen = recordRequests(page);
  await loginViaApi(page, ADMIN_REC, '/settings?tab=cloud');
  const row = (await card(page)).locator(`tr[data-source="${SRC}"]`);
  await expect(row.locator('[data-raw-store="off"]')).toHaveText(tr('awsFlow.raw.off'));
  await expect(page.getByTestId('record-store-line')).toHaveCount(0);
  await page.goto('/flows');
  await expect(page.getByTestId('flows-cloud')).toBeVisible();
  await page.getByTestId('cloud-action').getByRole('tab', { name: tr('awsFlow.action.all'), exact: true }).click();
  await expect(page.getByTestId('chart-talkers')).toContainText('10.19.1.10', { timeout: 30_000 });
  await expect(page.getByTestId('flow-records')).toHaveCount(0);
  // no search part beyond the bar: no requests vs replies, no hint, no boundary, no "not searched" line
  for (const id of ['flow-rr', 'rr-hint', 'records-boundary', 'records-none', 'records-not-searched', 'records-export'])
    await expect(page.getByTestId(id), id).toHaveCount(0);
  await page.waitForLoadState('networkidle');
  expect(seen, 'search / record-store requests while no source stores records').toEqual([]);
});

test('turn ON (no new Test): a new object is stored; the card shows stored today, the size and the Record store line', async ({ page }) => {
  test.setTimeout(150_000);
  const form = await openEdit(page);
  await toggle(form).check();
  await expect(form.getByTestId('flowlog-raw-store')).toHaveAttribute('data-on', 'true');
  await expect(form.getByTestId('flowlog-needs-test')).toHaveCount(0);
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await source()).raw_store, { timeout: 15_000 }).toBe(true);

  await deliver(2, 700, 41910);
  await pollAndWait(api, sid);
  await expect.poll(bytesOfSource, { timeout: 60_000 }).toBe(total);
  const s = await source();
  expect(s.stats.counters).toMatchObject({ objects: 2, records: 5 });
  // only the new object's records: the first one was read while OFF (the register is not re-read)
  expect(s.raw).toMatchObject({ stored_today: 2, stored_total: 2, dropped_today: 0, too_old_total: 0, errors_total: 0, over_budget: false });
  expect(s.raw.first_stored_at).not.toBeNull();
  expect(s.health, JSON.stringify(s.health_reasons)).toBe('ok');
  const st = await recordsStatus(api);
  expect(['hypertable', 'partitioned']).toContain(st.mode);
  expect(st.retention_h).toBe(72);
  // table size / oldest record are the global usage, refreshed at start and by the 5-minute maintenance
  // (architecture § 15.2.22 "Usage counters"): not asserted right after the first write
  expect((st.sources as any[]).find((x) => x.id === sid)).toMatchObject({ name: SRC, raw_store: true, usage: { stored_today: 2 } });
  // viewers' status carries the source name, never bucket / prefix
  expect(JSON.stringify(st)).not.toContain(BUCKET_REC);

  await page.goto('/settings?tab=cloud');
  const c = await card(page);
  const row = c.locator(`tr[data-source="${SRC}"]`);
  await expect(row.locator('[data-raw-store="on"]')).toBeVisible();
  await expect(row.getByTestId('raw-stored-today')).toHaveText(tr('awsFlow.raw.storedToday', { n: 2 }));
  await expect(row.getByTestId('raw-size')).toContainText(tr('awsFlow.raw.size', { size: '\u0000' }).split('\u0000')[0]);
  await expect(row.getByTestId('raw-over-budget')).toHaveCount(0);
  const line = page.getByTestId('record-store-line');
  await expect(line).toContainText(tr('awsFlow.raw.storeLine'));
  await expect(line).toContainText(tr(`awsFlow.raw.mode.${st.mode}`));
  await expect(line).toContainText(tr('awsFlow.raw.retention', { h: 72 }));
  await shot3b(page, '119-card-stored');
});

test('the daily budget: over it records are counted, not stored; chip + reason in words; summaries complete', async ({ page }) => {
  test.setTimeout(150_000);
  // stored today = 2: a budget of 3 lets one more record in
  await setScalars(admin, { [BUDGET_KEY]: 3 });
  await deliver(3, 500, 41920);
  await pollAndWait(api, sid);
  await expect.poll(bytesOfSource, { timeout: 60_000 }).toBe(total);
  const s = await source();
  expect(s.stats.counters).toMatchObject({ objects: 3, records: 8 });
  expect(s.raw).toMatchObject({ stored_today: 3, stored_total: 3, dropped_today: 2, dropped_total: 2, budget: 3, over_budget: true });
  expect(s.health).toBe('warning');
  expect(s.health_reasons).toContain(`limit:${BUDGET_KEY}`);

  await loginViaApi(page, ADMIN_REC, '/settings?tab=cloud');
  const row = (await card(page)).locator(`tr[data-source="${SRC}"]`);
  await expect(row.getByTestId('raw-over-budget')).toHaveText(tr('awsFlow.raw.overBudgetShort'));
  await expect(row.getByTestId('raw-stored-today')).toHaveText(tr('awsFlow.raw.storedToday', { n: 3 }));
  await expect(row.locator('[data-health="warning"]')).toBeVisible();
  // the reason in words (what it means and the setting), not the bare key
  await expect(row.getByTestId('health-reasons')).toContainText(tr('awsFlow.reason.rawBudget', { setting: BUDGET_KEY }));
  await shot3b(page, '119-card-over-budget');
  await row.getByTestId('flowlog-edit').click();
  const form = page.getByTestId('flowlog-source-form');
  await expect(form.getByTestId('raw-dropped')).toHaveText(tr('awsFlow.raw.overBudget', { n: 2 }));
  await expect(form.getByTestId('raw-usage')).toContainText(tr('awsFlow.raw.storedToday', { n: 3 }));
});

test('turn OFF: a new object counts in the summaries, nothing more is stored or dropped', async ({ page }) => {
  test.setTimeout(150_000);
  await setScalars(admin, { [BUDGET_KEY]: 0 });
  const form = await openEdit(page);
  await toggle(form).uncheck();
  await form.getByTestId('flowlog-save').click();
  await expect.poll(async () => (await source()).raw_store, { timeout: 15_000 }).toBe(false);
  await deliver(2, 300, 41930);
  await pollAndWait(api, sid);
  await expect.poll(bytesOfSource, { timeout: 60_000 }).toBe(total);
  const s = await source();
  expect(s.stats.counters).toMatchObject({ objects: 4, records: 10 });
  expect(s.raw).toMatchObject({ stored_today: 3, stored_total: 3, dropped_today: 2, dropped_total: 2 });
  // the card keeps showing what is stored (records stay until the retention), marked Off
  await page.goto('/settings?tab=cloud');
  const row = (await card(page)).locator(`tr[data-source="${SRC}"]`);
  await expect(row.locator('[data-raw-store="off"]')).toBeVisible();
  await expect(row.getByTestId('raw-stored-today')).toHaveText(tr('awsFlow.raw.storedToday', { n: 3 }));
});
