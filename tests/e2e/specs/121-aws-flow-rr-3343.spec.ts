// [1.10.0 search] Milestone C: requests vs replies, the 3343 walkthrough (docs/architecture.md § 15.2.28, § 15.2.29,
// § 15.2.31 E2E "104"; api.md "[1.10.0 search]" GET /api/flows/cloud/rr). Simulator scenarios of the shared AWS
// mock (tests/sim/aws/mock_flowlogs_control.py `scenarios`, tests/sim/aws/flowlogs/build.py): `heartbeat_3343`
// (UDP 3343 ↔ 3343 at sql-node-2's ENI, 60 packets / min both ways for 2 h, ending now, except 15 minutes with
// replies [37]*10 + [38]*5; a NODATA and a SKIPDATA minute) and `tcp_syn` (TCP 1433, 5 minutes of SYN without
// SYN-ACK). The mock answers the exact expectations (`expect`: epoch seconds and sums):
//   `port = 3343` alone shows the panel; exactly one red span reading "Received 900 packets, sent 560 replies
//   (62%)" over exactly the red minutes; the NODATA / SKIPDATA minutes are grey ("missing"), never red; a click on
//   the span opens the records of exactly that window (both directions, the URL range); `port = 3343 AND instance
//   = sql-node-2` the same; tcp_syn shows the SYN markers and "5 connection attempts (SYN) without SYN-ACK"; a
//   broader filter shows the hint and makes no rr request; Hebrew RTL at 390 px without horizontal overflow.
// Screenshots for the owner in $QA3B_SHOT_DIR (121-*.png). Leaves cloud_traffic / cloud_inventory as it found them.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { setFeatures } from '../lib/lab3';
import { PHASE3B, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import { REGION, deleteSources, flowFeatures, setFlowFeatures } from '../lib/flowlogs';
import {
  ENI_SQL, I_SQL, S_ACCT, S_SUB_DB, S_VPC, ensureSearchInventory, flowsUrl, recordRows, searchRequests, searchSource,
  urlQ,
} from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (flow-log and EC2 inventory stubs) is not running');

const ADMIN_RR = { username: 'qa-flowrr-admin', password: 'Flowrr-admin-1' };
const SRC = 'qa-rr-logs';
const BUCKET_RR = 'qa-e2e-flow-rr';
const PREFIX_RR = 'rr/';
const FL_RR = 'fl-0ab1c2d3e4f501240';
const PREFS = { flows_cloud: { scope: 'cloud', action: 'all' } };
const Q_PORT = 'port = 3343';
const Q_INST = `port = 3343 AND instance = ${I_SQL}`;
const Q_SYN = 'port = 1433 AND instance = sql-node-2';

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let wasInventory = false;
let hb: { t0: number; red: { start: number; end: number; req_packets: number; rep_packets: number; pct: number }; nodata: number[]; skipdata: number[] };
let syn: { t0: number; unanswered: { start: number; end: number; syn_unanswered_per_bucket: number } };

async function hebrew(page: Page, on: boolean): Promise<void> {
  await page.request.patch('/api/auth/me', { data: { language: on ? 'he' : 'en' } });
  await page.addInitScript((l) => localStorage.setItem('netmon.lang', l), on ? 'he' : 'en');
}
async function open(page: Page, q: string, extra: Record<string, string> = {}): Promise<void> {
  await loginViaApi(page, ADMIN_RR, flowsUrl(q, '6h', extra), { prefs: PREFS });
  await expect(page.getByTestId('flow-search')).toBeVisible();
}
/** The chart's buckets: [epoch s, state]. */
async function buckets(page: Page): Promise<[number, string][]> {
  return page.getByTestId('rr-chart').locator('rect[data-rr-state]').evaluateAll((els) =>
    els.map((e) => [Date.parse(e.getAttribute('data-t') ?? '') / 1000, e.getAttribute('data-rr-state') ?? ''] as [number, string]));
}

test.beforeAll(async () => {
  test.setTimeout(240_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_RR);
  was = await flowFeatures(admin);
  wasInventory = !!(await admin.get('/api/settings/public')).features.cloud_inventory;
  await setScalars(admin, { cloud_traffic_raw_max_records_day: 0, cloud_traffic_raw_retention_hours: 72 });
  await ensureSearchInventory(admin);
  const where = { bucket: BUCKET_RR, prefix: PREFIX_RR, account: S_ACCT, region: REGION, fl: FL_RR, vpc: S_VPC, subnet: S_SUB_DB, eni: ENI_SQL, instance: I_SQL };
  const { source, mock } = await searchSource(admin, api, {
    name: SRC, bucket: BUCKET_RR, prefix: PREFIX_RR,
    scenarios: [{ name: 'heartbeat_3343', ...where }, { name: 'tcp_syn', ...where }],
  });
  hb = mock.scenarios.find((s: any) => s.name === 'heartbeat_3343').expect;
  syn = mock.scenarios.find((s: any) => s.name === 'tcp_syn').expect;
  expect(hb.red).toMatchObject({ req_packets: 900, rep_packets: 560, pct: 62 });
  // heartbeat: 118 minutes × 2 records + NODATA + SKIPDATA; tcp_syn: 30 SYN + 25 SYN-ACK
  await expect
    .poll(async () => (await api.get(`/api/cloud/traffic/sources/${source.id}`)).raw?.stored_total, { timeout: 60_000 })
    .toBe(118 * 2 + 2 + 30 + 25);
});

test.afterAll(async () => {
  if (!admin) return;
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: true }).catch(() => undefined);
  const s = (await admin.get('/api/cloud/traffic/sources').catch(() => ({ items: [] }))).items.find((x: any) => x.name === SRC);
  if (s) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic, flows: was.flows }).catch(() => undefined);
  await setFeatures(admin, { cloud_inventory: wasInventory }).catch(() => undefined);
});

test('the API: one red span 900 / 560 (62 %) over exactly the red minutes; NODATA / SKIPDATA missing, never red', async () => {
  const since = new Date((hb.t0 - 600) * 1000).toISOString();
  const until = new Date((hb.t0 + 7200 + 60) * 1000).toISOString();
  const r = await api.get(`/api/flows/cloud/rr?filter=${encodeURIComponent(Q_PORT)}&since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`);
  expect(r).toMatchObject({ bucket_s: 60, window_s: 60, orientation: 'in', service: { port: 3343, protocol: 17 }, threshold_pct: 80 });
  expect(r.spans).toHaveLength(1);
  const sp = r.spans[0];
  expect([Date.parse(sp.start) / 1000, Date.parse(sp.end) / 1000]).toEqual([hb.red.start, hb.red.end]);
  expect(sp).toMatchObject({ req_packets: 900, rep_packets: 560, pct: 62 });
  const st = new Map<number, any>((r.points as any[]).map((p) => [Date.parse(p.t) / 1000, p]));
  for (const t of hb.nodata) expect(st.get(t), `NODATA ${t}`).toMatchObject({ state: 'missing', missing: 'nodata' });
  for (const t of hb.skipdata) expect(st.get(t), `SKIPDATA ${t}`).toMatchObject({ state: 'missing', missing: 'skipdata' });
  const red = (r.points as any[]).filter((p) => p.state === 'red').map((p) => Date.parse(p.t) / 1000);
  expect(red).toEqual(Array.from({ length: 15 }, (_, i) => hb.red.start + 60 * i));
});

test('`port = 3343` shows the panel: one red span "Received 900 packets, sent 560 replies (62%)", grey missing minutes', async ({ page }) => {
  const seen = searchRequests(page, ['/api/flows/cloud/rr']);
  await open(page, Q_PORT);
  const rr = page.getByTestId('flow-rr');
  await expect(rr).toBeVisible({ timeout: 30_000 });
  await expect(rr.getByTestId('rr-chart')).toBeVisible();
  const spans = rr.getByTestId('rr-span');
  await expect(spans).toHaveCount(1);
  await expect(spans.first()).toContainText('Received 900 packets, sent 560 replies (62%)');
  await expect(spans.first()).toContainText(tr('awsFlow.rr.red', { req: '900', rep: '560', pct: 62 }));
  expect(Date.parse((await spans.first().getAttribute('data-rr-span')) ?? '') / 1000).toBe(hb.red.start);
  await expect(rr.getByTestId('rr-side')).toContainText(tr('awsFlow.rr.source.filter_port'));
  const b = await buckets(page);
  const red = b.filter(([, s]) => s === 'red').map(([t]) => t);
  expect(red).toEqual(Array.from({ length: 15 }, (_, i) => hb.red.start + 60 * i));
  const missing = b.filter(([, s]) => s === 'missing').map(([t]) => t);
  expect(missing).toEqual([...hb.nodata, ...hb.skipdata].sort());
  // pending only at the right edge (AWS delivery lag), never before the data's last minutes
  const pending = b.filter(([, s]) => s === 'pending').map(([t]) => t);
  for (const t of pending) expect(t, 'pending at the right edge only').toBeGreaterThan(Math.max(...hb.skipdata));
  await expect(rr.getByTestId('rr-missing')).toHaveCount(1);
  await expect(rr.getByTestId('rr-missing')).toContainText(tr('awsFlow.rr.missing', { status: 'NODATA / SKIPDATA' }));
  await rr.scrollIntoViewIfNeeded();
  await shot3b(page, '121-rr-3343-red');
  await rr.getByTestId('rr-missing').scrollIntoViewIfNeeded();
  await shot3b(page, '121-rr-missing-grey');
  expect(seen.length, 'the rr series was requested').toBeGreaterThan(0);
});

test('a click on the red span opens the records of exactly that window (both directions, URL range)', async ({ page }) => {
  await open(page, Q_INST);
  const span = page.getByTestId('rr-span');
  await expect(span).toHaveCount(1, { timeout: 30_000 });
  await expect(span).toContainText('Received 900 packets, sent 560 replies (62%)');
  await span.click();
  await expect.poll(() => new URL(page.url()).searchParams.get('range')).toBe('custom');
  const u = new URL(page.url()).searchParams;
  expect(Date.parse(u.get('since') ?? '') / 1000).toBe(hb.red.start);
  expect(Date.parse(u.get('until') ?? '') / 1000).toBe(hb.red.end);
  expect(u.get('sym')).toBe('1');
  expect(urlQ(page)).toBe(Q_INST);
  await expect(page.getByTestId('records-symmetric')).toHaveText(tr('awsFlow.records.symmetric'));
  // 15 minutes × (one request in + one reply out), all ACCEPT
  await expect(recordRows(page)).toHaveCount(30, { timeout: 30_000 });
  await expect(recordRows(page).getByTestId('rec-action')).toHaveText(Array(30).fill('ACCEPT'));
  await expect(recordRows(page).filter({ has: page.locator('[data-testid="rec-dst"]', { hasText: '10.0.2.40 (sql-node-2)' }) })).toHaveCount(15);
  await expect(recordRows(page).filter({ has: page.locator('[data-testid="rec-src"]', { hasText: '10.0.2.40 (sql-node-2)' }) })).toHaveCount(15);
  await shot3b(page, '121-rr-window-records');
});

test('tcp_syn: SYN markers and "5 connection attempts (SYN) without SYN-ACK"', async ({ page }) => {
  await open(page, Q_SYN);
  const rr = page.getByTestId('flow-rr');
  await expect(rr).toBeVisible({ timeout: 30_000 });
  const n = syn.unanswered.syn_unanswered_per_bucket * ((syn.unanswered.end - syn.unanswered.start) / 60);
  expect(n).toBe(5);
  const marks = rr.locator('path[data-rr-syn]');
  await expect(marks).toHaveCount(5);
  const ts = await marks.evaluateAll((els) => els.map((e) => Date.parse(e.getAttribute('data-rr-syn') ?? '') / 1000));
  expect(ts).toEqual(Array.from({ length: 5 }, (_, i) => syn.unanswered.start + 60 * i));
  await expect(rr.getByTestId('rr-syn')).toHaveCount(1);
  await expect(rr.getByTestId('rr-syn')).toContainText('5 connection attempts (SYN) without SYN-ACK');
  await expect(rr.getByTestId('rr-legend').locator('[data-legend="syn"]')).toContainText(tr('awsFlow.rr.legendSyn'));
  await rr.scrollIntoViewIfNeeded();
  await shot3b(page, '121-rr-syn');
});

test('a broader filter: the hint, no panel, no rr request', async ({ page }) => {
  const seen = searchRequests(page, ['/api/flows/cloud/rr']);
  await open(page, `instance = ${I_SQL}`);
  await expect(page.getByTestId('rr-hint')).toHaveText(tr('awsFlow.rr.hint'), { timeout: 30_000 });
  await expect(page.getByTestId('flow-rr')).toHaveCount(0);
  await expect(recordRows(page).first()).toBeVisible();
  await page.waitForLoadState('networkidle');
  expect(seen).toEqual([]);
});

test('Hebrew, RTL, 390 px: the rr card, the search bar and the records table without horizontal overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, ADMIN_RR, '/', { prefs: PREFS });
  await hebrew(page, true);
  try {
    await page.goto(flowsUrl(Q_PORT, '6h'));
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const rr = page.getByTestId('flow-rr');
    await expect(rr).toBeVisible({ timeout: 30_000 });
    await expect(rr.getByTestId('rr-span')).toContainText(tr('awsFlow.rr.red', { req: '900', rep: '560', pct: 62 }, 'he'));
    await expect(page.getByTestId('flow-search').getByTestId('filter-input')).toHaveAttribute('dir', 'ltr');
    await expect(recordRows(page).first()).toBeVisible();
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'Flows (search + rr + records) at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, '121-he-390-search');
    await rr.scrollIntoViewIfNeeded();
    await shot3b(page, '121-he-390-rr');
    await page.getByTestId('flow-records').scrollIntoViewIfNeeded();
    await shot3b(page, '121-he-390-records');
  } finally {
    await hebrew(page, false);
  }
});
