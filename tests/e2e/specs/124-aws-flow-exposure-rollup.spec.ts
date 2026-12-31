// [1.11 exposure rollup] Blocked scans as one row in Flows › AWS › Internet exposure (api.md "[1.11 exposure
// rollup]", data-model "[1.11 exposure rollup]"). Against the shared AWS mock: a source storing records and the
// simulator scenario `public_inbound` with a blocked port scan (`scan`: one REJECT SYN from 203.0.113.99 to every TCP
// port 1–1200 except the scenario's own 443; tests/sim/aws/flowlogs/build.py), ending now, on its own ENI:
//   OFF (`cloud_traffic_exposure_reject_rollup` default): today's view — one row per port (1201 for this ENI), the
//   row cap (1000) reached and said so, no `rollup` key anywhere; the settings show the toggle OFF and the minimum 10.
//   ON: 8 rows for the ENI — 3389 and the rejected sensitive ports 22, 23, 135, 139, 445 (never merged), 443
//   (accepted) and ONE merged row 1–1200 (1194 ports) with its tag and (i); no cap banner; its "Open in search"
//   filter returns exactly its records; the CSV gains `rollup_ports`, the merged row's port is "1-1200";
//   Hebrew RTL at 390 px. OFF again: the API answer is byte-for-byte the first one.
// Screenshots 124-* (deviceScaleFactor 2) in $QA3B_SHOT_DIR. Leaves every setting as it found it.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { PHASE3B, ensureAdminUser, setScalars, shot3b } from '../lib/lab3b';
import { OWNER, REGION, deleteSources, flowFeatures, setFlowFeatures } from '../lib/flowlogs';
import { searchSource } from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (flow-log stubs) is not running');
test.use({ deviceScaleFactor: 2 });

const ADMIN_X = { username: 'qa-rollup-admin', password: 'Rollup-admin-1' };
const SRC = 'qa-rollup-logs';
const BUCKET_X = 'qa-e2e-flow-rollup';
const PREFIX_X = 'rollup/';
const FL_X = 'fl-0d1e2f3a4b5c60124';
const VPC_X = 'vpc-0d1e2f3a4b5c60124';
const SUBNET_X = 'subnet-0d1e2f3a4b5c60124';
const ENI_X = 'eni-0d1e2f3a4b5c60124';
const SCAN_IP = '203.0.113.99';
const PREFS = { flows_cloud: { scope: 'cloud', action: 'all' } };
const SENSITIVE_IN_SCAN = [22, 23, 135, 139, 445];
const ROLLED = 1200 - 1 - SENSITIVE_IN_SCAN.length; // 1–1200 without 443 and the sensitive ports

let admin: Api;
let api: Api;
let was: { flows: boolean; cloud_traffic: boolean };
let prev: Record<string, unknown> = {};
let since = '';
let until = '';
let offBody = '';

const iso = (s: number) => new Date(s * 1000).toISOString();
const qs = (o: Record<string, string>) => new URLSearchParams(o).toString();
const tabUrl = () => `/flows?${qs({ tab: 'exposure', range: 'custom', since, until })}`;
const rowsOf = (page: Page) => page.getByTestId('exposure-rows').locator(`[data-testid="exposure-row"][data-eni="${ENI_X}"]`);
const rowOf = (page: Page, port: number) => page.getByTestId('exposure-rows').locator(`[data-testid="exposure-row"][data-eni="${ENI_X}"][data-port="${port}"]`);
const exposurePath = () => `/api/flows/cloud/exposure?${qs({ since, until, filter: `eni = ${ENI_X}` })}`;
async function exposure(): Promise<any> {
  return api.get(exposurePath());
}
async function openLimits(page: Page): Promise<void> {
  await page.goto('/settings?tab=cloud');
  await page.getByTestId('flowlog-limits-toggle').click();
  await expect(page.getByTestId('exposure-settings')).toBeVisible();
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_X);
  was = await flowFeatures(admin);
  const s = await admin.get('/api/settings');
  prev = {
    flows_exposure_enabled: s.flows_exposure_enabled ?? false,
    cloud_traffic_exposure_reject_rollup: s.cloud_traffic_exposure_reject_rollup ?? false,
    cloud_traffic_exposure_rollup_min_ports: s.cloud_traffic_exposure_rollup_min_ports ?? 10,
  };
  await setFlowFeatures(admin, { cloud_traffic: true });
  await deleteSources(admin, [SRC]);
  await setScalars(admin, { flows_exposure_enabled: true, cloud_traffic_exposure_reject_rollup: false, cloud_traffic_exposure_rollup_min_ports: 10, cloud_traffic_raw_retention_hours: 72 });
});

test.afterAll(async () => {
  if (!admin) return;
  await raw(admin, 'PUT', '/api/settings', prev).catch(() => undefined);
  const s = (await admin.get('/api/cloud/traffic/sources').catch(() => ({ items: [] }))).items.find((x: any) => x.name === SRC);
  if (s) await raw(admin, 'PATCH', `/api/cloud/traffic/sources/${s.id}`, { raw_store: false }).catch(() => undefined);
  await deleteSources(admin, [SRC]).catch(() => undefined);
  await setFlowFeatures(admin, { cloud_traffic: was.cloud_traffic, flows: was.flows }).catch(() => undefined);
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
});

test('OFF (default): the settings show the rollup OFF with its minimum and (i)', async ({ page }) => {
  const st = await admin.get('/api/settings');
  expect(st.cloud_traffic_exposure_reject_rollup).toBe(false);
  expect(st.cloud_traffic_exposure_rollup_min_ports).toBe(10);
  await loginViaApi(page, ADMIN_X, '/', { prefs: PREFS });
  await openLimits(page);
  const box = page.getByTestId('exposure-rollup');
  await expect(box.getByRole('checkbox')).not.toBeChecked();
  await expect(box).toContainText(tr('awsFlow.limits.exposureRollup'));
  await expect(box.locator('[data-helptip="help.awsFlowLimits.cloud_traffic_exposure_reject_rollup"]')).toHaveCount(1);
  const min = page.getByTestId('limit-cloud_traffic_exposure_rollup_min_ports');
  await expect(min).toHaveValue('10');
  await page.getByTestId('exposure-settings').scrollIntoViewIfNeeded();
  await shot3b(page, '124-settings-off');
});

test('setup: a source storing records + public_inbound with a blocked scan of TCP 1–1200 (ending now), polled', async () => {
  test.setTimeout(240_000);
  const { source } = await searchSource(admin, api, {
    name: SRC, bucket: BUCKET_X, prefix: PREFIX_X,
    scenarios: [{ name: 'public_inbound', bucket: BUCKET_X, prefix: PREFIX_X, account: OWNER, region: REGION, fl: FL_X, vpc: VPC_X, subnet: SUBNET_X, eni: ENI_X, scan: { src: SCAN_IP, from: 1, to: 1200 } }],
  });
  await expect.poll(async () => (await api.get(`/api/cloud/traffic/sources/${source.id}`)).raw?.stored_total ?? 0, { timeout: 60_000 }).toBeGreaterThan(1000);
  // the range of the scenario: its first minute to now (+1 min)
  const now = Math.floor(Date.now() / 1000);
  since = iso(Math.floor(now / 60) * 60 - 12 * 60);
  until = iso(Math.floor(now / 60) * 60 + 60);
  await expect.poll(async () => (await exposure()).truncated, { timeout: 60_000 }).toBe(true);
});

test('OFF: one row per port, the row cap reached and said so, no rollup key (before)', async ({ page }) => {
  const r = await raw(api, 'GET', exposurePath());
  expect(r.status).toBe(200);
  offBody = r.text;
  const a = r.body;
  expect(a.truncated).toBe(true);
  expect(a.items).toHaveLength(1000);
  expect('reject_rollup' in a).toBe(false);
  expect(a.items.some((i: any) => 'rollup' in i)).toBe(false);
  expect(a.items.slice(0, 6).map((i: any) => i.port)).toEqual([3389, ...SENSITIVE_IN_SCAN]);
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  await expect(page.getByTestId('exposure-truncated')).toBeVisible();
  await expect(rowOf(page, 3389)).toBeVisible();
  await expect(page.locator('[data-testid="exposure-row"][data-rollup]')).toHaveCount(0);
  await expect(page.getByTestId('exposure-rollup')).toHaveCount(0);
  await expect(page.getByTestId('exposure-legend-rollup')).toHaveCount(0);
  await shot3b(page, '124-before-off-cap-reached');
});

test('ON: the scan is one row (1–1200, 1194 ports), sensitive and accepted ports keep their rows, no cap (after)', async ({ page }) => {
  await setScalars(admin, { cloud_traffic_exposure_reject_rollup: true });
  const a = await exposure();
  expect(a.truncated).toBe(false);
  expect(a.reject_rollup).toEqual({ min_ports: 10, setting: 'cloud_traffic_exposure_reject_rollup', min_ports_setting: 'cloud_traffic_exposure_rollup_min_ports' });
  expect(a.items.map((i: any) => (i.rollup ? `${i.rollup.port_from}-${i.rollup.port_to}:${i.rollup.ports}` : String(i.port))))
    .toEqual(['3389', ...SENSITIVE_IN_SCAN.map(String), '443', `1-1200:${ROLLED}`]);
  const roll = a.items[7];
  expect(roll).toMatchObject({ port: 1, sensitive: false, public_sources: 1, records: ROLLED, packets: ROLLED, bytes: ROLLED * 44, accept: { packets: 0, bytes: 0 }, reject: { packets: ROLLED, bytes: ROLLED * 44 }, more_sources: 0 });
  expect(roll.top_sources).toEqual([{ ip: SCAN_IP, packets: ROLLED, bytes: ROLLED * 44, action_mix: 'reject' }]);
  expect(roll.search_q).toContain('dst_port = 1-1200 AND NOT dst_port IN (22-23, 135, 139, 443, 445)');
  // the merged row's filter in the records search (same range): exactly its records
  let n = 0;
  let pk = 0;
  const ports = new Set<number>();
  let cursor = '';
  for (;;) {
    const r = await api.get(`/api/flows/search/records?source=cloud&${qs({ filter: `${roll.search_q} AND eni = ${ENI_X}`, since: a.since, until: a.until, action: 'all', limit: '1000', ...(cursor ? { cursor } : {}) })}`);
    for (const x of r.items as any[]) {
      n += 1;
      pk += x.packets;
      ports.add(x.dst_port);
      expect(x.action).toBe('reject');
    }
    if (!r.next_cursor) break;
    cursor = r.next_cursor;
  }
  expect([n, pk, ports.size]).toEqual([roll.records, roll.packets, ROLLED]);
  await loginViaApi(page, ADMIN_X, tabUrl(), { prefs: PREFS });
  await expect(rowsOf(page)).toHaveCount(8);
  await expect(page.getByTestId('exposure-truncated')).toHaveCount(0);
  const r1 = rowOf(page, 1);
  await expect(r1).toHaveAttribute('data-rollup', String(ROLLED));
  await expect(r1.getByTestId('exposure-port')).toHaveText(`1–1200/tcp ${tr('awsFlow.exposure.rollupPorts', { n: '1,194' })}`);
  await expect(r1.getByTestId('exposure-rollup')).toContainText(tr('awsFlow.exposure.rollupTag'));
  await expect(r1.getByTestId('exposure-reject')).toContainText(tr('awsFlow.exposure.packets', { n: '1.19k' }));
  for (const p of SENSITIVE_IN_SCAN) await expect(rowOf(page, p)).toHaveAttribute('data-sensitive', 'true');
  await expect(rowOf(page, 443).getByTestId('exposure-port')).toHaveText('443/tcp');
  await expect(page.getByTestId('exposure-legend-rollup')).toContainText(tr('awsFlow.exposure.legendRollup', { n: '10' }));
  await shot3b(page, '124-after-on-top');
  await r1.scrollIntoViewIfNeeded();
  await shot3b(page, '124-after-on-rollup');
  // its (i): what the merged row is
  await r1.locator('[data-helptip="help.flowsExposure.rollup"]').click();
  const pop = page.getByTestId('help-pop');
  await expect(pop).toBeVisible();
  await expect(pop).toContainText('blocked scan');
  await shot3b(page, '124-after-rollup-help');
  await page.keyboard.press('Escape');
  // the top sources of the merged row
  await r1.getByTestId('exposure-expand').click();
  await expect(r1.getByTestId('exposure-top-source')).toHaveCount(1);
  await expect(r1.getByTestId('exposure-top-source')).toHaveAttribute('data-ip', SCAN_IP);
  // "Open in search": the merged row's records in the records table
  await r1.getByTestId('exposure-open').click();
  // (the page asks without the API check's `eni = …` narrowing)
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe(roll.search_q.replace(` AND (eni = ${ENI_X})`, ''));
  await expect(page.getByTestId('filter-error')).toHaveCount(0);
});

test('ON: the CSV follows the setting (rollup_ports column, the merged port as a range)', async () => {
  const r = await raw(api, 'GET', `/api/flows/cloud/exposure.csv?${qs({ since, until, filter: `eni = ${ENI_X}` })}`);
  expect(r.status).toBe(200);
  const lines = String(r.text).replace(/^﻿/, '').trim().split(/\r?\n/);
  expect(lines).toHaveLength(9);
  expect(lines[0].split(',').at(-1)).toBe('rollup_ports');
  expect(lines[8]).toContain(',1-1200,');
  expect(lines[8].endsWith(`,${ROLLED}`)).toBe(true);
  expect(lines[1].endsWith(',')).toBe(true); // a per-port row: the column is empty
});

test('ON: the settings show the toggle checked', async ({ page }) => {
  await loginViaApi(page, ADMIN_X, '/', { prefs: PREFS });
  await openLimits(page);
  await expect(page.getByTestId('exposure-rollup').getByRole('checkbox')).toBeChecked();
  await page.getByTestId('exposure-settings').scrollIntoViewIfNeeded();
  await shot3b(page, '124-settings-on');
});

test('Hebrew, RTL, 390 px: the merged row reads RTL, its range LTR, no horizontal overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, ADMIN_X, '/', { prefs: PREFS });
  await page.request.patch('/api/auth/me', { data: { language: 'he' } });
  await page.addInitScript(() => localStorage.setItem('netmon.lang', 'he'));
  try {
    await page.goto(tabUrl());
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const r1 = rowOf(page, 1);
    await expect(r1.getByTestId('exposure-rollup')).toContainText(tr('awsFlow.exposure.rollupTag', {}, 'he'));
    await expect(r1.getByTestId('exposure-port').locator('bdi')).toHaveAttribute('dir', 'ltr');
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'exposure tab at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await r1.scrollIntoViewIfNeeded();
    await shot3b(page, '124-he-390-rollup');
  } finally {
    await api.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  }
});

test('OFF again: the answer is byte-for-byte the first one', async () => {
  await setScalars(admin, { cloud_traffic_exposure_reject_rollup: false });
  const r = await raw(api, 'GET', exposurePath());
  expect(r.status).toBe(200);
  expect(r.text).toBe(offBody);
});
