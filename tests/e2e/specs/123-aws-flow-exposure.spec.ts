// [1.10.0 search, exposure] Internet exposure in Flows › AWS (owner's last 1.10.0 item; docs/architecture.md
// § 15.2.36, api.md "Internet exposure"). Against the shared AWS mock: a source storing records and the simulator
// scenario `public_inbound` (tests/sim/aws/flowlogs/build.py; ending now): TCP 3389 from 3 public sources (one
// accepted, one rejected, one alternating), from a private (10.20.0.9) and a CGNAT (100.64.1.5) source; TCP 443
// from 4 public sources. The mock's `expect` gives the two rows:
//   OFF (flows_exposure_enabled default, cloud_traffic ON): no tab, no /exposure request, 409 with the setting,
//   public settings without flows_exposure; ON: the empty states (no records stored / nothing public); the 3389 row
//   first and marked sensitive (glyph + word) with 3 public sources and the ACCEPT / REJECT split, the 443 row second
//   with 4; the private / CGNAT sources nowhere; top sources and "and 1 more" with top_sources = 2; "Open in search"
//   gives exactly the row's records (records API and the records table: count, packets, bytes); "Save filter" (cloud
//   scope); CSV direct = background (finish toast), no bucket / prefix / log group / ARN; Hebrew RTL at 390 px.
// Screenshots 123-* in $QA3B_SHOT_DIR. Leaves the setting OFF and everything else as it found it.
import { expect, test, type Page } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { apiAs, loginViaApi, setPrefs, type Api } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { PHASE3B, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import { OWNER, REGION, deleteSources, flowFeatures, setFlowFeatures } from '../lib/flowlogs';
import { searchSource } from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (flow-log stubs) is not running');

const ADMIN_X = { username: 'qa-exposure-admin', password: 'Exposure-admin-1' };
const SRC = 'qa-exposure-logs';
const BUCKET_X = 'qa-e2e-flow-exposure';
const PREFIX_X = 'exposure/';
const FL_X = 'fl-0c1d2e3f4a5b60123';
const VPC_X = 'vpc-0c1d2e3f4a5b60123';
const SUBNET_X = 'subnet-0c1d2e3f4a5b60123';
const ENI_X = 'eni-0c1d2e3f4a5b60123';
const PREFS = { flows_cloud: { scope: 'cloud', action: 'all' } };
const SETTING_DETAILS = [{ feature: 'cloud_traffic', setting: 'flows_exposure_enabled' }];
const SENSITIVE_PUBLIC = ['192.0.2.30', '198.51.100.20', '203.0.113.10']; // ordered by address (equal packets / bytes)
const MIX: Record<string, string> = { '203.0.113.10': 'accept', '198.51.100.20': 'reject', '192.0.2.30': 'mixed' };
const OTHER_PUBLIC = ['203.0.113.40', '203.0.113.41', '203.0.113.42', '203.0.113.43'];
const NOT_PUBLIC = ['10.20.0.9', '100.64.1.5'];
// required wording of the limits line (late records are counted: real connection attempts)
const LATE_EN = 'Records AWS delivered late are counted too: they are real connection attempts.';
const LATE_HE = 'גם רשומות ש-AWS מסר באיחור נספרות: אלה ניסיונות התחברות אמיתיים.';

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let prev: Record<string, unknown> = {};
let ex: { t0: number; end: number; rows: any[] };
let since = '';
let until = '';

const iso = (s: number) => new Date(s * 1000).toISOString();
const qs = (o: Record<string, string>) => new URLSearchParams(o).toString();
async function setToggle(on: boolean): Promise<void> {
  await setScalars(admin, { flows_exposure_enabled: on });
  await expect.poll(async () => !!(await api.get('/api/settings/public')).flows_exposure).toBe(on);
}
function exposureRequests(page: Page): string[] {
  const seen: string[] = [];
  page.on('request', (r) => {
    const p = new URL(r.url()).pathname;
    if (p === '/api/flows/cloud/exposure' || p === '/api/flows/cloud/exposure.csv') seen.push(`${r.method()} ${p}`);
  });
  return seen;
}
const tabUrl = (s = since, u = until) => `/flows?${qs({ tab: 'exposure', range: 'custom', since: s, until: u })}`;
const rowOf = (page: Page, port: number) => page.getByTestId('exposure-rows').locator(`[data-testid="exposure-row"][data-eni="${ENI_X}"][data-port="${port}"]`);
async function exposure(extra: Record<string, string> = {}): Promise<any> {
  return api.get(`/api/flows/cloud/exposure?${qs({ since, until, ...extra })}`);
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_X);
  was = await flowFeatures(admin);
  const s = await admin.get('/api/settings');
  prev = {
    flows_exposure_enabled: s.flows_exposure_enabled ?? false,
    cloud_traffic_exposure_top_sources: s.cloud_traffic_exposure_top_sources ?? 5,
  };
  await setFlowFeatures(admin, { cloud_traffic: true });
  await deleteSources(admin, [SRC]);
  await setScalars(admin, { flows_exposure_enabled: false, cloud_traffic_exposure_top_sources: 5, cloud_traffic_raw_retention_hours: 72 });
});

test.afterAll(async () => {
  if (!admin) return;
  await raw(admin, 'PUT', '/api/settings', { flows_exposure_enabled: false, cloud_traffic_exposure_top_sources: prev.cloud_traffic_exposure_top_sources ?? 5 }).catch(() => undefined);
  const s = (await admin.get('/api/cloud/traffic/sources').catch(() => ({ items: [] }))).items.find((x: any) => x.name === SRC);
  if (s) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic, flows: was.flows }).catch(() => undefined);
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
});

test('OFF (default): no tab, no /exposure request, 409 with the setting, public settings without flows_exposure', async ({ page }) => {
  expect((await admin.get('/api/settings')).flows_exposure_enabled).toBe(false);
  expect('flows_exposure' in (await api.get('/api/settings/public'))).toBe(false);
  const s0 = iso(Math.floor(Date.now() / 1000) - 3600);
  const u0 = iso(Math.floor(Date.now() / 1000));
  for (const p of [`/api/flows/cloud/exposure?${qs({ since: s0, until: u0 })}`, `/api/flows/cloud/exposure.csv?${qs({ since: s0, until: u0 })}`]) {
    const r = await raw(api, 'GET', p);
    expect(r.status, p).toBe(409);
    expect(r.body.error.code).toBe('feature_disabled');
    expect(r.body.error.details).toEqual(SETTING_DETAILS);
  }
  const op = await raw(api, 'POST', '/api/operations', { kind: 'export.flow_exposure_csv', request_id: randomUUID(), params: { filter: '', since: s0, until: u0, action: 'all' } });
  expect(op.status, op.text).toBe(409);
  expect(op.body.error.details).toEqual(SETTING_DETAILS);
  const seen = exposureRequests(page);
  await loginViaApi(page, ADMIN_X, `/flows?${qs({ tab: 'exposure' })}`, { prefs: PREFS });
  await expect(page.getByTestId('flows-cloud')).toBeVisible();
  await expect(page.getByRole('tab', { name: tr('flows.tab.exposure'), exact: true })).toHaveCount(0);
  await expect(page.getByTestId('flow-exposure')).toHaveCount(0);
  await expect(page.getByTestId('flow-search')).toBeVisible(); // tab=exposure falls back to the Top tab
  await page.waitForLoadState('networkidle');
  expect(seen, 'exposure requests while OFF').toEqual([]);
  // Settings › AWS › VPC Flow Logs › Limits: the group "Internet exposure", the toggle OFF
  await page.goto('/settings?tab=cloud');
  await page.getByTestId('flowlog-limits-toggle').click();
  const grp = page.getByTestId('exposure-settings');
  await expect(grp).toBeVisible();
  await expect(grp.getByTestId('exposure-enabled').getByRole('checkbox')).not.toBeChecked();
  await expect(grp.getByTestId('exposure-ports')).toBeVisible();
  await expect(page.getByTestId('limit-cloud_traffic_exposure_top_sources')).toBeVisible();
});

test('ON: the tab; with no stored records the empty state says so, else a window without public records says so', async ({ page }) => {
  await setToggle(true);
  expect((await api.get('/api/settings/public')).flows_exposure).toBe(true);
  const st = await api.get('/api/flows/search/records/status?source=cloud');
  const stored = (st.sources as any[]).some((x) => x.raw_store || x.usage.stored_total > 0);
  // a window inside the retention where nothing was stored by any spec
  const s0 = iso(Math.floor(Date.now() / 1000) - 71 * 3600);
  const u0 = iso(Math.floor(Date.now() / 1000) - 70 * 3600);
  const a = await api.get(`/api/flows/cloud/exposure?${qs({ since: s0, until: u0 })}`);
  expect(a.items).toEqual([]);
  expect(a.reason).toBe(stored ? null : 'no_records_stored');
  await loginViaApi(page, ADMIN_X, tabUrl(s0, u0), { prefs: PREFS });
  await expect(page.getByRole('tab', { name: tr('flows.tab.exposure'), exact: true })).toHaveAttribute('aria-selected', 'true');
  const empty = page.getByTestId('exposure-empty');
  await expect(empty).toHaveAttribute('data-reason', stored ? 'none_public' : 'no_records_stored');
  await expect(empty).toContainText(stored ? tr('awsFlow.exposure.noneTitle') : tr('awsFlow.exposure.noStoreTitle'));
  await expect(page.getByTestId('exposure-limits')).toHaveText(tr('awsFlow.exposure.limits'));
  await expect(page.getByTestId('exposure-limits')).toContainText(LATE_EN);
});

test('setup: a source storing records + the public_inbound scenario (ending now), polled', async () => {
  test.setTimeout(180_000);
  const { source, mock } = await searchSource(admin, api, {
    name: SRC, bucket: BUCKET_X, prefix: PREFIX_X,
    scenarios: [{ name: 'public_inbound', bucket: BUCKET_X, prefix: PREFIX_X, account: OWNER, region: REGION, fl: FL_X, vpc: VPC_X, subnet: SUBNET_X, eni: ENI_X }],
  });
  ex = mock.scenarios.find((x: any) => x.name === 'public_inbound').expect;
  expect(ex.rows[0]).toMatchObject({ port: 3389, sensitive: true, public_sources: 3, records: 30, accept: { packets: 30, bytes: 1800 }, reject: { packets: 30, bytes: 1800 } });
  // 40 records × 2 packets × 60 bytes (the scenario's packets / packet_bytes)
  expect(ex.rows[1]).toMatchObject({ port: 443, sensitive: false, public_sources: 4, records: 40, accept: { packets: 80, bytes: 4800 }, reject: { packets: 0, bytes: 0 } });
  expect(ex.rows[0].not_public).toEqual(NOT_PUBLIC);
  since = iso(ex.t0);
  until = iso(ex.end);
  // 10 minutes × (5 sources to 3389 + the SYN-ACKs to 2 accepted public sources and the 2 private ones, about half
  // of the alternating one's) + 40 to 443: wait until the poll stored them all, then the answer is stable
  await expect.poll(async () => (await api.get(`/api/cloud/traffic/sources/${source.id}`)).raw?.stored_total ?? 0, { timeout: 60_000 }).toBeGreaterThan(0);
  await expect.poll(async () => (await exposure()).items.length, { timeout: 60_000 }).toBe(2);
});

test('API rows: 3389 sensitive first (3 sources, the ACCEPT / REJECT split), 443 second (4); private / CGNAT nowhere', async () => {
  const a = await exposure();
  expect(a).toMatchObject({ action: 'all', reason: null, truncated: false, clipped: false, top_sources_n: 5 });
  expect([Date.parse(a.since), Date.parse(a.until)]).toEqual([ex.t0 * 1000, ex.end * 1000]);
  expect(a.items.map((i: any) => [i.target.eni, i.protocol, i.port, i.sensitive])).toEqual([[ENI_X, 6, 3389, true], [ENI_X, 6, 443, false]]);
  for (const [i, e] of ex.rows.entries()) {
    const it = a.items[i];
    expect(it).toMatchObject({ public_sources: e.public_sources, records: e.records, accept: e.accept, reject: e.reject, more_sources: 0 });
    expect(it.packets).toBe(e.accept.packets + e.reject.packets);
    expect(it.bytes).toBe(e.accept.bytes + e.reject.bytes);
    expect(it.target).toMatchObject({ eni: ENI_X, subnet_id: SUBNET_X, vpc_id: VPC_X });
  }
  expect(a.items[0].top_sources.map((s: any) => [s.ip, s.action_mix])).toEqual(SENSITIVE_PUBLIC.map((ip) => [ip, MIX[ip]]));
  expect(a.items[1].top_sources.map((s: any) => [s.ip, s.action_mix])).toEqual(OTHER_PUBLIC.map((ip) => [ip, 'accept']));
  const text = JSON.stringify(a);
  for (const ip of NOT_PUBLIC) expect(text, ip).not.toContain(`"${ip}"`);
  for (const secret of [BUCKET_X, PREFIX_X, 'arn:aws']) expect(text).not.toContain(secret);
  // the action switch: accept / reject narrow the rows' counts
  const rej = await exposure({ action: 'reject' });
  expect(rej.items.map((i: any) => [i.port, i.reject.packets, i.accept.packets])).toEqual([[3389, 30, 0]]);
});

test('the tab: rows, the sensitive mark (glyph + word), sources, split, bytes; expanded top sources; "and 1 more" with top 2', async ({ page }) => {
  const a = await exposure();
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  const rows = page.getByTestId('exposure-rows').locator('[data-testid="exposure-row"]');
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toHaveAttribute('data-port', '3389');
  await expect(rows.nth(1)).toHaveAttribute('data-port', '443');
  const r1 = rowOf(page, 3389);
  await expect(r1).toHaveAttribute('data-sensitive', 'true');
  await expect(r1).toHaveAttribute('data-protocol', '6');
  const mark = r1.getByTestId('exposure-sensitive');
  await expect(mark).toHaveText(tr('awsFlow.exposure.sensitive'));
  await expect(mark.locator('svg')).toHaveCount(1);
  await expect(rowOf(page, 443).getByTestId('exposure-sensitive')).toHaveCount(0);
  await expect(r1.getByTestId('exposure-target')).toContainText(ENI_X);
  await expect(r1.getByTestId('exposure-port')).toHaveText('3389/tcp');
  await expect(r1.getByTestId('exposure-sources')).toHaveText('3');
  await expect(rowOf(page, 443).getByTestId('exposure-sources')).toHaveText('4');
  await expect(r1.getByTestId('exposure-accept')).toContainText(tr('awsFlow.exposure.packets', { n: '30' }));
  await expect(r1.getByTestId('exposure-accept')).toContainText('1.8 kB');
  await expect(r1.getByTestId('exposure-reject')).toContainText(tr('awsFlow.exposure.packets', { n: '30' }));
  await expect(r1.getByTestId('exposure-bytes')).toContainText('3.6 kB');
  await expect(page.getByTestId('flow-exposure')).not.toContainText(NOT_PUBLIC[0]);
  await expect(page.getByTestId('flow-exposure')).not.toContainText(NOT_PUBLIC[1]);
  await shot3b(page, '123-exposure-tab');
  await r1.getByTestId('exposure-expand').click();
  const top = r1.getByTestId('exposure-top').getByTestId('exposure-top-source');
  await expect(top).toHaveCount(3);
  expect(await top.evaluateAll((els) => els.map((e) => [e.getAttribute('data-ip'), e.getAttribute('data-mix')])))
    .toEqual(a.items[0].top_sources.map((s: any) => [s.ip, s.action_mix]));
  await expect(r1.getByTestId('exposure-more')).toHaveCount(0);
  await shot3b(page, '123-exposure-expanded');
  // top sources = 2: the third is "and 1 more", never cut silently
  await setScalars(admin, { cloud_traffic_exposure_top_sources: 2 });
  try {
    const a2 = await exposure();
    expect(a2.items[0]).toMatchObject({ more_sources: 1 });
    expect(a2.items[0].top_sources.map((s: any) => s.ip)).toEqual(SENSITIVE_PUBLIC.slice(0, 2));
    await page.reload();
    await rowOf(page, 3389).getByTestId('exposure-expand').click();
    await expect(rowOf(page, 3389).getByTestId('exposure-top-source')).toHaveCount(2);
    await expect(rowOf(page, 3389).getByTestId('exposure-more')).toHaveText(tr('awsFlow.exposure.more', { n: '1' }));
    await rowOf(page, 443).getByTestId('exposure-expand').click();
    await expect(rowOf(page, 443).getByTestId('exposure-more')).toHaveText(tr('awsFlow.exposure.more', { n: '2' }));
  } finally {
    await setScalars(admin, { cloud_traffic_exposure_top_sources: 5 });
  }
});

test('"Open in search": q = search_q, action all, the same custom range, Top tab; exactly the row\'s records', async ({ page }) => {
  const a = await exposure();
  for (const it of a.items) {
    expect(it.search_q, `${it.port}: ${it.search_q_reason}`).toBeTruthy();
    // the records API with the row's filter and window: exactly the row (count, packets, bytes, per action)
    const r = await api.get(`/api/flows/search/records?source=cloud&${qs({ filter: it.search_q, since: a.since, until: a.until, action: 'all', limit: '1000' })}`);
    expect(r.has_more).toBe(false);
    const items = r.items as any[];
    const sum = (xs: any[], k: string) => xs.reduce((n, x) => n + x[k], 0);
    expect([items.length, sum(items, 'packets'), sum(items, 'bytes')], `${it.port}`).toEqual([it.records, it.packets, it.bytes]);
    const acc = items.filter((x) => x.action === 'accept');
    const rej = items.filter((x) => x.action === 'reject');
    expect([sum(acc, 'packets'), sum(acc, 'bytes'), sum(rej, 'packets'), sum(rej, 'bytes')])
      .toEqual([it.accept.packets, it.accept.bytes, it.reject.packets, it.reject.bytes]);
    expect(items.every((x) => !NOT_PUBLIC.includes(x.src_ip))).toBe(true);
  }
  const it = a.items[0];
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  await rowOf(page, 3389).getByTestId('exposure-open').click();
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe(it.search_q);
  const u = new URL(page.url()).searchParams;
  expect([u.get('tab'), u.get('action'), u.get('range'), u.get('since'), u.get('until')]).toEqual([null, 'all', 'custom', a.since, a.until]);
  await expect(page.getByRole('tab', { name: tr('flows.tab.top'), exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('filter-error')).toHaveCount(0);
  const recs = page.getByTestId('flow-records').locator('tr[data-record]');
  await expect(recs).toHaveCount(it.records, { timeout: 30_000 });
  await expect(page.getByTestId('records-more')).toHaveCount(0);
  await page.getByTestId('flow-records').scrollIntoViewIfNeeded();
  await shot3b(page, '123-open-in-search');
});

test('"Save filter" stores the row\'s expression in the cloud scope', async ({ page }) => {
  const it = (await exposure()).items[0];
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  await rowOf(page, 3389).getByTestId('exposure-save').click();
  const dlg = page.getByTestId('saved-filters');
  await expect(dlg).toBeVisible();
  await dlg.getByTestId('saved-name').fill('rdp from the internet');
  await dlg.getByTestId('saved-save').click();
  await expect(dlg.locator('[data-saved="rdp from the internet"]')).toBeVisible();
  // the account preference is written after the dialog shows the entry
  await expect.poll(async () => (await api.get('/api/auth/me')).user.preferences?.flows_saved_filters ?? [])
    .toEqual([{ name: 'rdp from the internet', expr: it.search_q }]);
  await setPrefs(page, { flows_saved_filters: null });
});

test('CSV: direct = background (finish toast Download); no bucket, prefix, log group or ARN', async ({ page }) => {
  test.setTimeout(180_000);
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  await expect(page.getByTestId('exposure-rows').locator('[data-testid="exposure-row"]')).toHaveCount(2);
  await page.getByTestId('exposure-export-menu').click();
  const [direct] = await Promise.all([page.waitForEvent('download'), page.getByTestId('exposure-export-direct').click()]);
  expect(direct.suggestedFilename()).toMatch(/^flow-exposure-\d{8}T\d{4}Z-\d{8}T\d{4}Z\.csv$/);
  const dText = readFileSync(await direct.path(), 'utf8');
  const lines = dText.replace(/^﻿/, '').trim().split(/\r?\n/);
  expect(lines).toHaveLength(3);
  expect(lines[1]).toContain('3389');
  expect(lines[2]).toContain('443');
  await page.getByTestId('exposure-export-menu').click();
  const [started] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === '/api/operations' && r.request().method() === 'POST'),
    page.getByTestId('exposure-export-background').click(),
  ]);
  expect(started.status()).toBe(202);
  expect((await started.json()).operation.kind).toBe('export.flow_exposure_csv');
  const done = page.getByRole('status').filter({ hasText: tr('operations.download') });
  await expect(done.getByTestId('toast-action')).toBeVisible({ timeout: 120_000 });
  const [bg] = await Promise.all([page.waitForEvent('download'), done.getByTestId('toast-action').click()]);
  const bText = readFileSync(await bg.path(), 'utf8');
  expect(bText).toBe(dText);
  for (const t of [dText, bText])
    for (const secret of [BUCKET_X, PREFIX_X, 'arn:aws', '/aws/vpc', ...NOT_PUBLIC]) expect(t).not.toContain(secret);
});

test('Hebrew, RTL, 390 px: the exposure tab without horizontal overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, ADMIN_X, '/', { prefs: PREFS });
  await page.request.patch('/api/auth/me', { data: { language: 'he' } });
  await page.addInitScript(() => localStorage.setItem('netmon.lang', 'he'));
  try {
    await page.goto(tabUrl());
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    await expect(page.getByRole('tab', { name: tr('flows.tab.exposure', {}, 'he'), exact: true })).toHaveAttribute('aria-selected', 'true');
    const r1 = rowOf(page, 3389);
    await expect(r1.getByTestId('exposure-sensitive')).toHaveText(tr('awsFlow.exposure.sensitive', {}, 'he'));
    await expect(page.getByTestId('exposure-limits')).toContainText(LATE_HE);
    await r1.getByTestId('exposure-expand').click();
    await expect(r1.getByTestId('exposure-top-source')).toHaveCount(3);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'exposure tab at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await page.getByTestId('flow-exposure').scrollIntoViewIfNeeded();
    await shot3b(page, '123-he-390-exposure');
  } finally {
    await page.request.patch('/api/auth/me', { data: { language: 'en' } });
  }
});
