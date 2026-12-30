// [1.10.0 search] Milestone B: search the stored flow-log records (docs/architecture.md § 15.2.25–15.2.29, § 15.2.31
// E2E "103"; api.md "[1.10.0 search]"). Against the shared AWS mock: the S3 flow-log stub (records) and the EC2
// inventory stub (names; world in lib/flowsearch.ts: web-1 / web-2 in subnet web-a, sql-node-2, two "cache"):
//   feature OFF → the Flows page makes no search request; an empty filter answers byte for byte like no filter
//   (talkers, applications, conversations, series, breakdown); the bar: typing `web` suggests web-1, web-2 and
//   Subnet web-a, picking web-1 gives the chip `instance = web-1` (the id in the URL) and the records table shows
//   "10.0.1.10 (web-1)"; Add filter (field list → value) adds `port = 443`; a click on a table value adds
//   `field = value`, an Alt-click `NOT field = value`; a free expression with AND / OR / NOT / parentheses gives
//   exactly its records; an error marks exactly the bad characters; an ambiguous name offers "Use <id>"; ranges
//   (preset, Custom) and a 7-day range shows the record boundary; saved filters (save, apply, the 32 KiB
//   preferences cap refused with the limit named); Copy link opened in a second browser context shows the same
//   page; CSV export direct and in the background, the same rows; the limits panel. Screenshots for the owner in
//   $QA3B_SHOT_DIR (120-*.png). Leaves cloud_traffic / cloud_inventory as it found them.
import { expect, test, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { apiAs, loginViaApi, setPrefs, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { setFeatures } from '../lib/lab3';
import { AK, PHASE3B, SK, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import {
  ENI_A, HOP_EXT_ID, KMS_KEY, LOG_GROUP, deleteSources, flowFeatures, nowS, setFlowFeatures,
} from '../lib/flowlogs';
import {
  ENI_CACHE1, ENI_SQL, ENI_WEB1, ENI_WEB2, IP, I_CACHE1, I_CACHE2, I_WEB1, I_WEB2, S_SUB_DB, S_SUB_WEB, S_VPC,
  ensureSearchInventory, flowsUrl, recordRows, sObject, searchRequests, searchSource, urlQ, type SRec,
} from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (flow-log and EC2 inventory stubs) is not running');

const ADMIN_S = { username: 'qa-flowsearch-admin', password: 'Flowsearch-admin-1' };
const SRC = 'qa-search-logs';
const BUCKET_S = 'qa-e2e-flow-search';
const PREFIX_S = 'search/';
const FL_S = 'fl-0ab1c2d3e4f501230';
const PREFS = { flows_cloud: { scope: 'cloud', action: 'all' } };

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let wasInventory = false;
let sid = 0;
let T = 0;

/** The records of this spec: [captured at, …]; r3 is r2 seen at the SQL ENI, r6 is r5 seen at cache-1. */
function records(): SRec[] {
  const at = (i: number) => ({ start: T - 900 + i * 10, end: T - 840 + i * 10 });
  return [
    { subnet: S_SUB_WEB, eni: ENI_WEB1, src: IP.web1, dst: '198.51.100.7', sport: 40001, dport: 443, nbytes: 5000, direction: 'egress', ...at(1) },
    { subnet: S_SUB_WEB, eni: ENI_WEB2, src: IP.web2, dst: IP.sql, sport: 40002, dport: 5432, nbytes: 3000, direction: 'egress', ...at(2) },
    { subnet: S_SUB_DB, eni: ENI_SQL, src: IP.web2, dst: IP.sql, sport: 40002, dport: 5432, nbytes: 3000, direction: 'ingress', ...at(3) },
    { subnet: S_SUB_WEB, eni: ENI_WEB1, src: '203.0.113.9', dst: IP.web1, sport: 51515, dport: 22, nbytes: 600, direction: 'ingress', action: 'REJECT', ...at(4) },
    { subnet: S_SUB_WEB, eni: ENI_WEB1, src: IP.web1, dst: IP.cache1, sport: 40003, dport: 6379, nbytes: 800, direction: 'egress', ...at(5) },
    { subnet: S_SUB_DB, eni: ENI_CACHE1, src: IP.web1, dst: IP.cache1, sport: 40003, dport: 6379, nbytes: 800, direction: 'ingress', ...at(6) },
    { subnet: S_SUB_WEB, eni: ENI_WEB2, src: '192.0.2.77', dst: IP.web2, sport: 50111, dport: 3389, nbytes: 400, direction: 'ingress', action: 'REJECT', ...at(7) },
  ];
}

const R_COUNT = 7;

/** Rows of the records table as "src → dst :dport" (src / dst as shown, with names). */
async function rowsShown(page: Page): Promise<string[]> {
  const rows = await recordRows(page).evaluateAll((els) =>
    els.map((tr) => {
      const t = (id: string) => (tr.querySelector(`[data-testid="${id}"]`) as HTMLElement | null)?.innerText.trim() ?? '—';
      return `${t('rec-src')} → ${t('rec-dst')} :${t('rec-dport')}`;
    }));
  return rows.sort();
}
const row = (src: string, dst: string, dport: number) => `${src} → ${dst} :${dport}`;
const W1 = `${IP.web1} (web-1)`;
const W2 = `${IP.web2} (web-2)`;
const SQL = `${IP.sql} (sql-node-2)`;
const C1 = `${IP.cache1} (cache)`;

async function openFlows(page: Page, q = '', range = '1h', extra: Record<string, string> = {}): Promise<void> {
  await loginViaApi(page, ADMIN_S, flowsUrl(q, range, extra), { prefs: PREFS });
  await expect(page.getByTestId('flow-search')).toBeVisible();
}
const input = (page: Page) => page.getByTestId('flow-search').getByTestId('filter-input');
const chipButton = (page: Page, term: string) =>
  page.getByTestId('flow-search').getByRole('button', { name: tr('awsFlow.search.editChip', { term }), exact: true });

test.beforeAll(async () => {
  test.setTimeout(240_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_S);
  was = await flowFeatures(admin);
  wasInventory = !!(await admin.get('/api/settings/public')).features.cloud_inventory;
  await setScalars(admin, { cloud_traffic_raw_max_records_day: 0, cloud_traffic_raw_retention_hours: 72 });
  await ensureSearchInventory(admin);
});

test.afterAll(async () => {
  if (!admin) return;
  await setFlowFeatures(admin, { cloud_traffic: true }).catch(() => undefined);
  const s = (await admin.get('/api/cloud/traffic/sources').catch(() => ({ items: [] }))).items.find((x: any) => x.name === SRC);
  if (s) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic, flows: was.flows }).catch(() => undefined);
  await setFeatures(admin, { cloud_inventory: wasInventory }).catch(() => undefined);
});

test('feature OFF: the Flows page makes no search, records or rr request (OFF is today)', async ({ page }) => {
  await setFlowFeatures(admin, { cloud_traffic: false });
  const seen = searchRequests(page);
  await openFlowsOff(page);
  await page.goto(flowsUrl(`instance = ${I_WEB1}`));
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('flows-cloud')).toHaveCount(0);
  await expect(page.getByTestId('flow-search')).toHaveCount(0);
  expect(seen, 'search requests while cloud_traffic is OFF').toEqual([]);
  for (const p of ['/api/flows/search/filter?source=cloud&filter=port%20%3D%20443', '/api/flows/search/suggest?source=cloud&q=web',
    `/api/flows/search/records?source=cloud&filter=&since=${encodeURIComponent(new Date(Date.now() - 3600_000).toISOString())}&until=${encodeURIComponent(new Date().toISOString())}`]) {
    const r = await raw(api, 'GET', p);
    expect(r.status, p).toBe(409);
    expect(r.body.error.code).toBe('feature_disabled');
  }
});
async function openFlowsOff(page: Page): Promise<void> {
  await loginViaApi(page, ADMIN_S, '/flows', { prefs: PREFS });
  await page.waitForLoadState('networkidle');
}

test('setup: a source storing records of the search world, polled', async () => {
  test.setTimeout(180_000);
  T = nowS();
  const { source } = await searchSource(admin, api, {
    name: SRC, bucket: BUCKET_S, prefix: PREFIX_S, objects: [sObject(BUCKET_S, PREFIX_S, FL_S, T - 600, records())],
  });
  sid = source.id;
  await expect
    .poll(async () => (await api.get(`/api/cloud/traffic/sources/${sid}`)).raw?.stored_total, { timeout: 60_000 })
    .toBe(R_COUNT);
});

test('an empty filter answers byte for byte like no filter (talkers, applications, conversations, series, breakdown)', async () => {
  const since = new Date((T - 3600) * 1000).toISOString();
  const until = new Date((T + 600) * 1000).toISOString();
  const r = `since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`;
  for (const p of [
    `/api/flows/top/talkers?scope=cloud&action=all&${r}`,
    `/api/flows/top/applications?scope=cloud&action=all&${r}`,
    `/api/flows/top/conversations?scope=cloud&action=all&${r}`,
    `/api/flows/series?scope=cloud&action=all&${r}`,
    `/api/flows/cloud/breakdown?by=vpc&${r}`,
    `/api/flows/cloud/breakdown?by=eni&${r}`,
  ]) {
    const plain = await raw(api, 'GET', p);
    const empty = await raw(api, 'GET', `${p}&filter=`);
    expect(plain.status, p).toBe(200);
    expect(empty.status, `${p}&filter=`).toBe(200);
    expect(empty.text, `${p}: an empty filter changes nothing`).toBe(plain.text);
  }
});

test('the bar: `web` suggests web-1, web-2, Subnet web-a; web-1 → chip; records "10.0.1.10 (web-1)"; Add filter port = 443', async ({ page }) => {
  await openFlows(page);
  // other specs' stored records (119) may be in the range too: wait for this spec's, count only filtered views
  await expect(recordRows(page).filter({ hasText: W2 }).first()).toBeVisible({ timeout: 30_000 });
  await input(page).click();
  await input(page).pressSequentially('web');
  const list = page.getByTestId('flow-search').getByTestId('filter-suggest');
  await expect(list).toBeVisible();
  const opts = list.locator('[data-suggest]'); // instances, their ENIs (named after them) and the subnet
  await expect(list.locator(`[data-suggest="instance=${I_WEB1}"]`)).toHaveCount(1);
  expect((await opts.evaluateAll((els) => els.map((e) => e.getAttribute('data-suggest')))).sort())
    .toEqual([`eni=${ENI_WEB1}`, `eni=${ENI_WEB2}`, `instance=${I_WEB1}`, `instance=${I_WEB2}`, `subnet=${S_SUB_WEB}`].sort());
  // the name is shown whole (never truncated in favour of the detail): exactly "web-1", "web-2", "web-a"
  await expect(list.locator(`[data-suggest="instance=${I_WEB1}"]`).getByTestId('suggest-label')).toHaveText('web-1');
  await expect(list.locator(`[data-suggest="instance=${I_WEB2}"]`).getByTestId('suggest-label')).toHaveText('web-2');
  await expect(list.locator(`[data-suggest="subnet=${S_SUB_WEB}"]`).getByTestId('suggest-label')).toHaveText('web-a');
  for (const sel of [`instance=${I_WEB1}`, `subnet=${S_SUB_WEB}`]) {
    const lab = list.locator(`[data-suggest="${sel}"]`).getByTestId('suggest-label');
    const clipped = await lab.evaluate((e) => e.scrollWidth > e.clientWidth + 1);
    expect(clipped, `${sel}: the name is not cut off`).toBe(false);
  }
  await expect(list.locator(`[data-suggest="instance=${I_WEB1}"]`).getByTestId('suggest-detail')).toContainText(I_WEB1);
  await shot3b(page, '120-autocomplete');
  await list.locator(`[data-suggest="instance=${I_WEB1}"]`).dispatchEvent('mousedown');
  await expect.poll(() => urlQ(page)).toBe(`instance = ${I_WEB1}`);
  await expect(chipButton(page, 'instance = web-1')).toBeVisible();
  // the records captured at web-1's ENI, with names
  await expect.poll(() => rowsShown(page), { timeout: 30_000 }).toEqual([
    row(W1, '198.51.100.7', 443), row('203.0.113.9', W1, 22), row(W1, C1, 6379),
  ].sort());
  // Add filter: field list → Port → 443
  await page.getByTestId('filter-add').click();
  const panel = page.getByTestId('filter-add-panel');
  await panel.locator('[data-field="port"]').click();
  await panel.getByTestId('filter-add-value').fill('443');
  await panel.getByTestId('filter-add-value').press('Enter');
  await expect.poll(() => urlQ(page)).toBe(`instance = ${I_WEB1} AND port = 443`);
  await expect(chipButton(page, 'port = 443')).toBeVisible();
  await expect.poll(() => rowsShown(page)).toEqual([row(W1, '198.51.100.7', 443)]);
  // Top conversations: exactly the one conversation at web-1's ENI — never a row of another VPC's ENI with the
  // same 5-tuple (spec 100 has 10.0.1.10:40001 → 198.51.100.7:443 at ENI_A of VPC A; keys are per exporter)
  const conv = page.getByTestId('top-conversations').locator('tbody tr');
  await expect(conv).toHaveCount(1);
  await expect(conv.first().getByTestId('conv-enis')).toHaveText(`${ENI_WEB1} → —`);
  await expect(conv.first()).toContainText(`${IP.web1} → 198.51.100.7`);
  await expect(page.getByTestId('top-conversations')).not.toContainText(ENI_A);
  await shot3b(page, '120-search-chips');
  // the records table: one row per AWS record, the address with its instance name; a row expands
  const r1 = recordRows(page).first();
  await expect(r1.getByTestId('rec-src')).toHaveText(W1);
  await r1.getByRole('button', { name: tr('awsFlow.records.expand'), exact: true }).click();
  const detail = page.getByTestId('flow-records').locator('tr[data-record-detail]');
  await expect(detail).toContainText(ENI_WEB1);
  await expect(detail).toContainText(`web-1 (${I_WEB1})`);
  await expect(detail).toContainText(`web-a (${S_SUB_WEB})`);
  await expect(detail).toContainText(SRC);
  await shot3b(page, '120-records-table');
  // ✕ removes a chip
  await page.getByTestId('flow-search').getByRole('button', { name: tr('awsFlow.search.removeChip', { term: 'port = 443' }), exact: true }).click();
  await expect.poll(() => urlQ(page)).toBe(`instance = ${I_WEB1}`);
});

test('a click on a table value adds `field = value`, an Alt-click `NOT field = value`', async ({ page }) => {
  await openFlows(page);
  // other specs' stored records (119) may be in the range too: wait for this spec's, count only filtered views
  await expect(recordRows(page).filter({ hasText: W2 }).first()).toBeVisible({ timeout: 30_000 });
  // Alt-click REJECT → NOT action = REJECT (the Action control is then off)
  await recordRows(page).getByTestId('rec-action').filter({ hasText: 'REJECT' }).first().click({ modifiers: ['Alt'] });
  await expect.poll(() => urlQ(page)).toBe('NOT action = REJECT');
  await expect(chipButton(page, 'NOT action = REJECT')).toBeVisible();
  await expect(page.getByTestId('action-in-filter')).toHaveText(tr('awsFlow.search.actionInFilter'));
  await expect(recordRows(page).getByTestId('rec-action').filter({ hasText: 'REJECT' })).toHaveCount(0);
  await expect(recordRows(page).filter({ hasText: W2 })).toHaveCount(2); // r2, r3 (r7 is REJECT)
  // click a destination port → dst_port = 5432
  await recordRows(page).getByTestId('rec-dport').filter({ hasText: /^5432$/ }).first().click();
  await expect.poll(() => urlQ(page)).toBe('NOT action = REJECT AND dst_port = 5432');
  await expect.poll(() => rowsShown(page)).toEqual([row(W2, SQL, 5432), row(W2, SQL, 5432)]);
  // keyboard: Enter on a focused value opens the menu "Add to filter" / "Exclude"
  const v = recordRows(page).first().getByTestId('rec-sport');
  await v.focus();
  await v.press('Enter');
  await expect(page.getByRole('menuitem', { name: tr('awsFlow.search.exclude'), exact: true })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: tr('awsFlow.search.addToFilter'), exact: true })).toBeVisible();
  await page.keyboard.press('Escape');
});

test('a free expression with AND / OR / NOT / parentheses gives exactly its records; an error marks the bad characters', async ({ page }) => {
  await openFlows(page);
  // other specs' stored records (119) may be in the range too: wait for this spec's, count only filtered views
  await expect(recordRows(page).filter({ hasText: W2 }).first()).toBeVisible({ timeout: 30_000 });
  const expr = `(dst_port = 5432 OR dst_port = 443) AND NOT src_ip = ${IP.web2} AND subnet = web-a`;
  await input(page).fill(expr);
  await input(page).press('Enter');
  await expect.poll(() => urlQ(page)).toBe(expr);
  await expect(page.getByTestId('filter-error')).toHaveCount(0);
  await expect.poll(() => rowsShown(page), { timeout: 30_000 }).toEqual([row(W1, '198.51.100.7', 443)]);
  // CloudWatch-style alias and CIDR
  await page.getByTestId('filter-clear').click();
  await expect.poll(() => urlQ(page)).toBeNull();
  const cidr = 'dstPort = 5432 AND srcAddr = 10.0.1.0/24';
  await input(page).fill(cidr);
  await input(page).press('Enter');
  await expect.poll(() => urlQ(page)).toBe(cidr);
  await expect.poll(() => rowsShown(page)).toEqual([row(W2, SQL, 5432), row(W2, SQL, 5432)]);
  // an error: the port out of range is marked exactly; nothing is applied
  const bad = 'dst_port = 5432 AND port = 99999';
  await page.getByTestId('filter-clear').click();
  await input(page).fill(bad);
  await input(page).press('Enter');
  const err = page.getByTestId('filter-error');
  await expect(err).toBeVisible();
  await expect(err.getByTestId('filter-error-expr')).toHaveText(bad);
  await expect(err.getByTestId('filter-error-mark')).toHaveText('99999');
  await expect(err.locator('li[data-code]')).toHaveAttribute('data-code', 'bad_value');
  expect(urlQ(page), 'a refused expression is not applied').toBeNull();
  await shot3b(page, '120-search-error');
  // an unknown field: did you mean …
  await input(page).fill('dst_prot = 22');
  await input(page).press('Enter');
  await expect(err.locator('li[data-code]')).toHaveAttribute('data-code', 'unknown_field');
  await expect(err.getByTestId('filter-error-mark')).toHaveText('dst_prot');
});

test('an ambiguous name offers "Use <id>"; choosing one applies its id', async ({ page }) => {
  await openFlows(page);
  await input(page).fill('instance = cache');
  await input(page).press('Enter');
  const err = page.getByTestId('filter-error');
  await expect(err.locator('li[data-code]')).toHaveAttribute('data-code', 'ambiguous_name');
  await expect(err.getByTestId('filter-error-mark')).toHaveText('cache');
  const cands = err.getByTestId('filter-candidates').getByRole('button');
  await expect(cands).toHaveText([
    `${tr('awsFlow.search.useId', { id: I_CACHE1 })} (cache)`, `${tr('awsFlow.search.useId', { id: I_CACHE2 })} (cache)`,
  ]);
  await shot3b(page, '120-search-ambiguous');
  await cands.first().click();
  await expect.poll(() => urlQ(page)).toBe(`instance = ${I_CACHE1}`);
  await expect(chipButton(page, 'instance = cache')).toBeVisible();
  await expect.poll(() => rowsShown(page), { timeout: 30_000 }).toEqual([row(W1, C1, 6379)]);
});

test('ranges: presets and Custom in the URL; a 7-day range shows the record boundary', async ({ page }) => {
  const q = `instance = ${I_WEB2}`;
  await openFlows(page, q);
  await expect(recordRows(page)).toHaveCount(2, { timeout: 30_000 });
  const range = page.getByTestId('cloud-range');
  await range.getByRole('tab', { name: tr('flows.preset.15m'), exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('range')).toBe('15m');
  await range.getByRole('tab', { name: tr('awsFlow.search.custom'), exact: true }).click();
  const pad = (n: number) => String(n).padStart(2, '0');
  const local = (ms: number) => {
    const d = new Date(ms);
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  };
  const from = Math.floor((T - 3 * 3600) / 60) * 60_000;
  const to = Math.floor((T - 2 * 3600) / 60) * 60_000;
  await page.getByTestId('range-since').fill(local(from));
  await page.getByTestId('range-until').fill(local(to));
  await page.getByTestId('range-apply').click();
  await expect.poll(() => new URL(page.url()).searchParams.get('range')).toBe('custom');
  const u = new URL(page.url()).searchParams;
  expect(Date.parse(u.get('since') ?? '')).toBe(from);
  expect(Date.parse(u.get('until') ?? '')).toBe(to);
  await expect(page.getByTestId('records-empty')).toHaveAttribute('data-reason', 'no_match');
  // beyond the retention: the boundary banner, the records "from" text
  await page.goto(flowsUrl(q, '7d'));
  const banner = page.getByTestId('records-boundary');
  await expect(banner).toBeVisible({ timeout: 30_000 });
  const st = await api.get('/api/flows/search/records/status?source=cloud');
  await expect(banner).toContainText(tr('awsFlow.limitsPanel.boundary', { h: st.retention_h, time: '\u0000' }).split('\u0000')[0]);
  await expect(recordRows(page)).toHaveCount(2);
  await shot3b(page, '120-boundary-7d');
  // the limits panel: the seven texts
  await page.getByTestId('limits-link').click();
  const lim = page.getByTestId('flow-limits');
  await expect(lim).toBeVisible();
  for (const k of ['windows', 'content', 'cloud', 'lag', 'missing', 'boundary', 'names'])
    await expect(lim.locator(`li[data-limit="${k}"]`), k).toBeVisible();
  await lim.scrollIntoViewIfNeeded();
  await shot3b(page, '120-limits-panel');
});

test('saved filters: save, apply; a list over the 32 KiB preferences is refused with the limit named', async ({ page }) => {
  const q = `instance = ${I_WEB1} AND port = 443`;
  await openFlows(page, q);
  await page.getByTestId('saved-open').click();
  const dlg = page.getByTestId('saved-filters');
  await expect(dlg).toBeVisible();
  await dlg.getByTestId('saved-name').fill('web-1 https');
  await dlg.getByTestId('saved-save').click();
  const item = dlg.locator('[data-saved="web-1 https"]');
  await expect(item).toBeVisible();
  await expect(item).toHaveAttribute('data-invalid', 'false');
  await expect
    .poll(async () => (await api.get('/api/auth/me')).user.preferences?.flows_saved_filters ?? null)
    .toEqual([{ name: 'web-1 https', expr: q }]);
  await shot3b(page, '120-saved-filters');
  await page.keyboard.press('Escape');
  await page.getByTestId('filter-clear').click();
  await expect.poll(() => urlQ(page)).toBeNull();
  await page.getByTestId('saved-open').click();
  await dlg.locator('[data-saved="web-1 https"]').getByTestId('saved-apply').click();
  await expect.poll(() => urlQ(page)).toBe(q);

  // the cap: saved filters that bring the preferences just below 32 KiB (Hebrew names escape to 6 bytes each)
  const size = (v: unknown) => [...JSON.stringify(v)].reduce((n, c) => n + (c.charCodeAt(0) < 0x80 ? 1 : 6), 0);
  const pads: { name: string; expr: string }[] = [];
  for (let i = 0; i < 6; i += 1) pads.push({ name: `pad-${i}`, expr: `instance = "${'א'.repeat(980)}"` });
  const fill = (k: number) => {
    pads[5] = { name: 'pad-5', expr: `instance = "${'א'.repeat(k)}"` };
    return size({ ...PREFS, flows_saved_filters: pads });
  };
  let k = 980;
  while (k > 0 && fill(k) > 32 * 1024 - 30) k -= 1;
  const filled = fill(k);
  expect(filled).toBeLessThanOrEqual(32 * 1024);
  expect(filled, 'the new entry (~80 bytes) must not fit').toBeGreaterThan(32 * 1024 - 60);
  await loginViaApi(page, ADMIN_S, flowsUrl(q), { prefs: { ...PREFS, flows_saved_filters: pads } });
  await page.getByTestId('saved-open').click();
  await expect(dlg.locator('[data-saved]')).toHaveCount(6);
  await dlg.getByTestId('saved-name').fill('web-1 https');
  await dlg.getByTestId('saved-save').click();
  const e = dlg.getByTestId('saved-error');
  await expect(e).toBeVisible();
  await expect(e).toContainText(tr('awsFlow.saved.err.size', { max: 32, size: '\u0000' }).split('\u0000')[0]);
  await expect(dlg.locator('[data-saved]')).toHaveCount(6);
  expect((await api.get('/api/auth/me')).user.preferences.flows_saved_filters).toHaveLength(6);
  await shot3b(page, '120-saved-cap');
  await setPrefs(page, { flows_saved_filters: null });
});

test('Copy link: the copied URL is the page URL; opened in a second browser context it shows the same filter and records', async ({ page, browser }) => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const q = `NOT action = REJECT AND dst_port = 5432`;
  await openFlows(page, q, '6h');
  await expect(recordRows(page)).toHaveCount(2, { timeout: 30_000 });
  await page.getByTestId('copy-link').click();
  await expect(page.getByRole('status').filter({ hasText: tr('awsFlow.search.linkCopied') })).toBeVisible();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const cur = new URL(page.url());
  expect(copied).toBe(`${cur.origin}/flows${cur.search}`);
  const u = new URL(copied);
  expect(u.searchParams.get('q')).toBe(q);
  expect(u.searchParams.get('range')).toBe('6h');
  const ctx = await browser.newContext({ baseURL: cur.origin, locale: 'en-US', timezoneId: 'UTC' });
  try {
    const p2 = await ctx.newPage();
    await loginViaApi(p2, ADMIN_S, `${u.pathname}${u.search}`, { keepPrefs: true });
    await expect(chipButton(p2, 'NOT action = REJECT')).toBeVisible();
    await expect(chipButton(p2, 'dst_port = 5432')).toBeVisible();
    await expect.poll(() => rowsShown(p2), { timeout: 30_000 }).toEqual([row(W2, SQL, 5432), row(W2, SQL, 5432)]);
  } finally {
    await ctx.close();
  }
});

test('CSV export: direct download and the background operation give the same rows', async ({ page }) => {
  test.setTimeout(180_000);
  const q = `instance = ${I_WEB1}`;
  await openFlows(page, q);
  await expect(recordRows(page)).toHaveCount(3, { timeout: 30_000 });
  const exp = page.getByTestId('records-export');
  await expect(exp).toBeVisible();
  await page.getByTestId('records-export-menu').click();
  const [direct] = await Promise.all([page.waitForEvent('download'), page.getByTestId('records-export-direct').click()]);
  expect(direct.suggestedFilename()).toMatch(/^flow-records-.+\.csv$/);
  const directText = readFileSync(await direct.path(), 'utf8');
  const lines = directText.trim().split(/\r?\n/);
  expect(lines, directText).toHaveLength(1 + 3);
  expect(directText).toContain(SRC); // the source name only, never where or how it is read (below, both files)
  await page.getByTestId('records-export-menu').click();
  const [started] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === '/api/operations' && r.request().method() === 'POST'),
    page.getByTestId('records-export-background').click(),
  ]);
  expect(started.status()).toBe(202);
  const op = (await started.json()).operation;
  expect(op.kind).toBe('export.flow_records_csv');
  // the finish toast on /flows carries Download (as spec 116's audit export)
  const done = page.getByRole('status').filter({ hasText: tr('operations.download') });
  await expect(done.getByTestId('toast-action')).toBeVisible({ timeout: 120_000 });
  const [bg] = await Promise.all([page.waitForEvent('download'), done.getByTestId('toast-action').click()]);
  expect((await api.get(`/api/operations/${op.id}`)).state).toBe('succeeded');
  const bgText = readFileSync(await bg.path(), 'utf8');
  expect(bgText.trim().split(/\r?\n/).slice(1)).toEqual(lines.slice(1));
  expect(bgText.trim().split(/\r?\n/)[0]).toBe(lines[0]);
  // neither file names the source's location (bucket, prefix; the lab's log group, KMS key, any ARN) nor carries
  // secret material (the lab's static key pair, the hop role's external id, any AWS access key id)
  const LOCATION = [BUCKET_S, PREFIX_S, LOG_GROUP, KMS_KEY, KMS_KEY.split('/').pop()!, 'arn:aws'];
  const SECRETS = [AK, SK, HOP_EXT_ID];
  for (const [name, t] of [['direct', directText], ['background', bgText]] as const) {
    for (const v of [...LOCATION, ...SECRETS]) expect(t, `${name} CSV contains ${v}`).not.toContain(v);
    expect(t, `${name} CSV carries an access key id`).not.toMatch(/\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/);
  }
  // the same file from My operations (panel card)
  await page.getByTestId('ops-button').click();
  const opCard = page.getByTestId('op-panel').locator('[data-testid="op-card"]').first();
  await expect(opCard.getByTestId('op-download')).toBeVisible();
  const [again] = await Promise.all([page.waitForEvent('download'), opCard.getByTestId('op-download').click()]);
  expect(readFileSync(await again.path(), 'utf8')).toBe(bgText);
});
