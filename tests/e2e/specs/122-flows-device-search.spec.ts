// [1.10.0 search, on-prem] Search for on-prem flows (owner item 1; docs/architecture.md § 15.2.34, api.md "On-prem
// flows (device scope)"). Phase-3 simulators: NetFlow v9 scenario s1 (tests/sim/flows/scenarios/s1.yaml) from
// 127.0.0.92 (qa3-fw-netflow, as spec 54) and a 60-record flood from 127.0.0.95 (qa122-flood) with
// flow_top_conversations = 50, so 10 conversations land in the summaries' "other" row:
//   the toggle `flows_device_search_enabled` OFF (default) is 1.9: no bar, no clickable values, no Custom range, no
//   /api/flows/device/ request; `filter` → 422, /api/flows/device/* → 409. ON: an empty filter answers byte for byte
//   like none; a conversation filter answers from the summaries (source "conversations") with the scenario's numbers
//   (expectedFlows); `exporter = <device>` is coarse (today's answer + filter); the "other" bytes are reported
//   (unsearched_bytes) and shown; the bar: autocomplete of exporters / interfaces, chips, a free expression, the
//   field_unavailable error on `tcp_flags`, click / Alt-click, the Conversations per minute table, the limits panel,
//   saved filters with the scope marker (device entries only in the device scope, old entries without scope stay
//   cloud), Copy link, CSV direct and background (finish toast); Hebrew RTL at 390 px. Screenshots 122-* in
//   $QA3B_SHOT_DIR. Leaves the toggle OFF, flow_top_conversations and the features as it found them.
import { expect, test, type Page } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { apiAs, loginViaApi, setPrefs, type Api } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { NETFLOW_PORT, PHASE3, ensureDeviceAt, ensureGroupNamed, expectedFlows, sendFlows, setFeatures } from '../lib/lab3';
import { shot3b } from '../lib/lab3b';
import { searchKey } from '../lib/flowsearch';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3, 'phase-3 simulators (NetFlow receiver) not running');

const NF = '127.0.0.92';
const NF_NAME = 'qa3-fw-netflow';
const FLOOD = '127.0.0.95';
const FLOOD_NAME = 'qa122-flood';
const FLOOD_N = 60;
const TOP_N = 50;
const IF_NAME = 'qa122-uplink';
const DEVICE_PATHS = [
  '/api/flows/search/filter?source=device', '/api/flows/search/records?source=device', '/api/flows/search/records.csv?source=device',
  '/api/flows/search/suggest?source=device', '/api/flows/search/records/status?source=device',
];
const CSV_HEADER = 'time,exporter,device,in_if,in_if_name,out_if,out_if_name,src_ip,src_name,src_port,dst_ip,dst_name,dst_port,protocol,service,packets,bytes,flows';

let api: Api;
let wasFlows = false;
let wasCloud = false;
let topConv = 500;
let since = '';
let until = '';
const ex: Record<string, any> = {};
let sensorId = 0;
let e: any = null;

const qs = (o: Record<string, string | number>) => Object.entries(o).map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&');
async function setToggle(on: boolean): Promise<void> {
  const r = await raw(api, 'PUT', '/api/settings', { flows_device_search_enabled: on });
  expect(r.status, r.text).toBe(200);
  await expect.poll(async () => !!(await api.get('/api/settings/public')).flows_device_search).toBe(on);
}
async function exporterAt(addr: string): Promise<any> {
  let x: any = null;
  await expect.poll(async () => {
    x = ((await api.get('/api/flows/exporters')).items as any[]).find((i) => i.address === addr) ?? null;
    return x?.state ?? null;
  }, { timeout: 30_000, message: `exporter ${addr} accepted` }).toBe('accepted');
  return x;
}
/** The page URL of the device scope over this spec's own window (custom range). */
function devUrl(q: string, extra: Record<string, string> = {}): string {
  const p = new URLSearchParams();
  if (q) p.set('q', q);
  p.set('range', 'custom');
  p.set('since', since);
  p.set('until', until);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return `/flows?${p.toString()}`;
}
const urlQ = (page: Page) => new URL(page.url()).searchParams.get('q');
const bar = (page: Page) => page.getByTestId('flow-search');
const chip = (page: Page, term: string) => bar(page).getByRole('button', { name: tr('awsFlow.search.editChip', { term }), exact: true });
const recRows = (page: Page) => page.getByTestId('device-records').locator('tbody tr');
async function open(page: Page, q: string, extra: Record<string, string> = {}): Promise<void> {
  await loginViaApi(page, undefined, devUrl(q, extra));
  await expect(bar(page)).toBeVisible();
}
function deviceRequests(page: Page): string[] {
  const seen: string[] = [];
  page.on('request', (r) => {
    const u = new URL(r.url());
    const k = searchKey(r.url());
    if (DEVICE_PATHS.includes(k) || (u.pathname.startsWith('/api/flows/') && u.searchParams.has('filter')))
      seen.push(`${r.method()} ${k}`);
  });
  return seen;
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  api = await apiAs();
  e = expectedFlows('v9', 's1.yaml', NF);
  const g = await ensureGroupNamed(api, 'QA Flows 3');
  ex.nfDev = await ensureDeviceAt(api, g.id, NF, NF_NAME);
  ex.floodDev = await ensureDeviceAt(api, g.id, FLOOD, FLOOD_NAME);
  const f = (await api.get('/api/settings/public')).features;
  wasFlows = !!f.flows;
  wasCloud = !!f.cloud_traffic;
  topConv = (await api.get('/api/settings')).flow_top_conversations ?? 500;
  await setFeatures(api, { flows: true });
  await setToggle(false);
  // an interface name of the exporter's device (the snmp_interface sensor's if_name; no SNMP agent needed)
  const sens = await api.get(`/api/sensors?device_id=${ex.nfDev.id}&page_size=200`).catch(() => ({ items: [] }));
  const cur = ((sens.items ?? sens) as any[]).find((s) => s.type === 'snmp_interface' && s.config?.if_name === IF_NAME);
  sensorId = cur?.id ?? (await api.post('/api/sensors', {
    device_id: ex.nfDev.id, type: 'snmp_interface', name: IF_NAME, interval_s: 3600, config: { if_index: 4, if_name: IF_NAME },
  })).id;
});

test.afterAll(async () => {
  if (!api) return;
  await raw(api, 'PUT', '/api/settings', { flows_device_search_enabled: false, flow_top_conversations: topConv }).catch(() => undefined);
  if (sensorId) await raw(api, 'DELETE', `/api/sensors/${sensorId}`).catch(() => undefined);
  await setFeatures(api, { flows: wasFlows, cloud_traffic: wasCloud }).catch(() => undefined);
  await api.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
});

test('toggle OFF (default) is 1.9: no bar, no clickable values, no Custom, no device request; filter → 422, /device/* → 409', async ({ page }) => {
  expect((await api.get('/api/settings')).flows_device_search_enabled).toBe(false);
  expect((await api.get('/api/settings/public')).flows_device_search).toBeUndefined();
  for (const p of ['/api/flows/top/talkers?filter=', `/api/flows/top/talkers?filter=${encodeURIComponent('port = 443')}`,
    `/api/flows/series?split=none&filter=${encodeURIComponent('port = 443')}`]) {
    const r = await raw(api, 'GET', p);
    expect(r.status, p).toBe(422);
    expect(JSON.stringify(r.body.error.details), p).toContain('filter');
  }
  for (const p of [`/api/flows/search/filter?source=device&filter=${encodeURIComponent('port = 443')}`, '/api/flows/search/suggest?source=device&q=qa',
    '/api/flows/search/records/status?source=device',
    `/api/flows/search/records?source=device&filter=&since=${encodeURIComponent(new Date(Date.now() - 3600_000).toISOString())}&until=${encodeURIComponent(new Date().toISOString())}`]) {
    const r = await raw(api, 'GET', p);
    expect(r.status, p).toBe(409);
    expect(r.body.error.code).toBe('feature_disabled');
    expect(r.body.error.details).toEqual([{ feature: 'flows', setting: 'flows_device_search_enabled' }]);
  }
  const op = await raw(api, 'POST', '/api/operations', { kind: 'export.flow_conversations_csv', request_id: randomUUID(), params: { filter: 'port = 443', since: new Date(Date.now() - 3600_000).toISOString(), until: new Date().toISOString() } });
  expect(op.status, op.text).toBe(409);
  const seen = deviceRequests(page);
  await loginViaApi(page, undefined, `/flows?q=${encodeURIComponent('port = 443')}`);
  await expect(page.getByTestId('chart-talkers')).toBeVisible({ timeout: 20_000 });
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('flow-search')).toHaveCount(0);
  await expect(page.locator('[data-filter-value]')).toHaveCount(0);
  await expect(page.getByRole('tab', { name: tr('awsFlow.search.custom'), exact: true })).toHaveCount(0);
  await expect(page.getByTestId('cloud-range')).toHaveCount(0);
  expect(seen, 'device search requests while the toggle is OFF').toEqual([]);
});

test('setup: toggle ON, s1 from qa3-fw-netflow and a 60-record flood (top 50 conversations) in one fresh minute', async () => {
  test.setTimeout(240_000);
  await setToggle(true);
  const r = await raw(api, 'PUT', '/api/settings', { flow_top_conversations: TOP_N });
  expect(r.status, r.text).toBe(200);
  // a minute of its own: earlier sends of spec 54 (same exporter) stay outside [since, until)
  const next = (Math.floor(Date.now() / 60_000) + 1) * 60_000;
  await expect.poll(() => Date.now() >= next + 1000, { timeout: 70_000, intervals: [500] }).toBe(true);
  since = new Date(next).toISOString();
  until = new Date(next + 10 * 60_000).toISOString();
  expect(sendFlows('v9', 's1.yaml', NF, NETFLOW_PORT).sent).toBe(2);
  expect(sendFlows('v9', '', FLOOD, NETFLOW_PORT, ['--flood', String(FLOOD_N)]).sent).toBeGreaterThan(0);
  ex.nf = await exporterAt(NF);
  ex.flood = await exporterAt(FLOOD);
  const stored = async (id: number) => (await api.get(`/api/flows/interfaces?${qs({ exporter_id: id, since, until })}`))
    .items.reduce((a: number, i: any) => a + i.in_bytes, 0);
  const inTotal = Object.entries(e.if).filter(([k]) => k.endsWith('/in')).reduce((a, [, v]) => a + (v as number), 0);
  await expect.poll(() => stored(ex.nf.id), { timeout: 150_000, intervals: [2000, 5000] }).toBe(inTotal);
  await expect.poll(() => stored(ex.flood.id), { timeout: 60_000, intervals: [2000, 5000] }).toBe(FLOOD_N * 1000);
});

test('API: an empty filter = no filter; a conversation filter gives expectedFlows; exporter = <device> is coarse; other → unsearched_bytes', async () => {
  const base = { exporter_id: ex.nf.id, since, until, limit: 100 };
  // (1) empty / blank filter: byte for byte
  for (const ep of ['top/talkers', 'top/applications', 'top/conversations']) {
    const plain = await raw(api, 'GET', `/api/flows/${ep}?${qs(base)}`);
    for (const f of ['', ' ']) {
      const withF = await raw(api, 'GET', `/api/flows/${ep}?${qs({ ...base, filter: f })}`);
      expect(withF.text, `${ep} filter=${JSON.stringify(f)}`).toBe(plain.text);
    }
  }
  const talk = await api.get(`/api/flows/top/talkers?${qs({ ...base, side: 'src' })}`);
  expect(talk.total_bytes).toBe(e.total_bytes);
  expect(Object.fromEntries(talk.items.map((i: any) => [i.ip, i.bytes]))).toEqual(e.hosts_src);
  // (2) the top conversation of the scenario, by its destination and service port
  const c0 = e.conversations[0];
  const f2 = `dst_ip = ${c0.dst_ip} AND port = ${c0.service_port}`;
  const conv = await api.get(`/api/flows/top/conversations?${qs({ ...base, filter: f2 })}`);
  expect(conv.source).toBe('conversations');
  expect(conv.items).toHaveLength(1);
  expect(conv.items[0]).toMatchObject({ src_ip: c0.src_ip, dst_ip: c0.dst_ip, protocol: c0.protocol, bytes: c0.bytes, packets: c0.packets });
  expect(conv.filter.coarse).toBeNull();
  expect(conv).toMatchObject({ top_conversations: TOP_N, unsearched_bytes: 0, clipped: false });
  const apps = await api.get(`/api/flows/top/applications?${qs({ ...base, filter: f2 })}`);
  expect(Object.fromEntries(apps.items.map((i: any) => [`${i.protocol}/${i.port}`, i.bytes]))).toEqual({ [`${c0.protocol}/${c0.service_port}`]: c0.bytes });
  // every conversation of the scenario through the rows endpoint
  const rows = await api.get(`/api/flows/search/records?source=device&${qs({ filter: `exporter = ${NF_NAME}`, since, until, order: 'asc' })}`);
  const got = (rows.items as any[]).map((r) => [r.src_ip, r.dst_ip, r.protocol, r.src_port + r.dst_port, r.in_if, r.out_if, r.bytes]).sort();
  expect(got).toEqual(e.conversations.map((c: any) => [c.src_ip, c.dst_ip, c.protocol, c.service_port, c.in_if, c.out_if, c.bytes]).sort());
  // (3) exporter = <device name> alone: coarse, today's answer + filter
  const coarse = await api.get(`/api/flows/top/talkers?${qs({ since, until, limit: 100, side: 'src', filter: `exporter = ${NF_NAME}` })}`);
  expect(coarse.filter.coarse).toEqual({ exporter_id: ex.nf.id });
  expect(coarse.total_bytes).toBe(e.total_bytes);
  expect(coarse.items).toEqual(talk.items);
  // (4) the flood: 60 conversations, 50 kept, 10 × 1000 bytes in "other"
  // side=src: each conversation once (side=both counts it as source and destination, as today)
  const fl = await api.get(`/api/flows/top/talkers?${qs({ since, until, limit: 100, side: 'src', filter: `exporter = ${FLOOD_NAME} AND port = 443` })}`);
  expect(fl).toMatchObject({ source: 'conversations', unsearched_bytes: (FLOOD_N - TOP_N) * 1000 });
  expect(fl.total_bytes).toBe(TOP_N * 1000);
  // field_unavailable / unknown name
  const bad = await raw(api, 'GET', `/api/flows/search/filter?source=device&filter=${encodeURIComponent('tcp_flags = syn')}`);
  expect(bad.status).toBe(422);
  expect(bad.body.error.details[0]).toMatchObject({ code: 'field_unavailable', start: 0, end: 9 });
});

test('the bar: autocomplete of exporters and interfaces, chips, the Conversations per minute table', async ({ page }) => {
  await open(page, '');
  const input = bar(page).getByTestId('filter-input');
  await input.click();
  await input.pressSequentially('qa3-fw');
  const list = bar(page).getByTestId('filter-suggest');
  const nfItem = list.locator('[data-suggest^="exporter="]').filter({ has: page.getByTestId('suggest-label').getByText(NF_NAME, { exact: true }) });
  await expect(nfItem).toHaveCount(1);
  await shot3b(page, '122-autocomplete');
  await nfItem.dispatchEvent('mousedown');
  await expect.poll(() => urlQ(page)).toMatch(/^exporter = /);
  const q1 = urlQ(page) ?? '';
  await expect(chip(page, `exporter = ${NF_NAME}`).or(chip(page, q1))).toBeVisible();
  // the conversation rows of the exporter: the scenario's six, the top one first by bytes
  await expect(recRows(page)).toHaveCount(e.conversations.length, { timeout: 30_000 });
  await expect(page.getByTestId('device-records')).toContainText(e.conversations[0].src_ip);
  await page.getByTestId('device-records').scrollIntoViewIfNeeded();
  await shot3b(page, '122-conversations-table');
  // an interface name known from the exporter's device (snmp_interface sensor if_name): suggested (API and bar),
  // and picked it gives the ifIndex-4 conversation only (10.0.0.7 → 10.0.0.11)
  const sug = await api.get(`/api/flows/search/suggest?source=device&${qs({ field: 'interface', q: 'qa122' })}`);
  expect((sug.items as any[]).filter((x) => x.value === IF_NAME).map((x) => ({ field: x.field, value: x.value, label: x.label })))
    .toEqual([{ field: 'interface', value: IF_NAME, label: IF_NAME }]);
  await page.goto(devUrl(''));
  await expect(bar(page)).toBeVisible();
  const input2 = bar(page).getByTestId('filter-input');
  await input2.click();
  await input2.pressSequentially('qa122-up');
  const ifItem = bar(page).getByTestId('filter-suggest').locator(`[data-suggest="interface=${IF_NAME}"]`);
  await expect(ifItem.getByTestId('suggest-label')).toHaveText(IF_NAME);
  await ifItem.dispatchEvent('mousedown');
  await expect.poll(() => urlQ(page)).toBe(`interface = ${IF_NAME}`);
  await expect(chip(page, `interface = ${IF_NAME}`)).toBeVisible();
  await expect(recRows(page)).toHaveCount(1, { timeout: 30_000 });
  await expect(recRows(page).first().getByTestId('rec-src')).toHaveText('10.0.0.7');
  await expect(recRows(page).first().getByTestId('rec-dst')).toHaveText('10.0.0.11');
});

test('click adds, Alt-click excludes; a free expression; tcp_flags is marked field_unavailable', async ({ page }) => {
  const q0 = `exporter = ${NF_NAME}`;
  await open(page, q0);
  await expect(recRows(page)).toHaveCount(e.conversations.length, { timeout: 30_000 });
  // click an address in Top talkers (side both) → ip = …
  await page.getByTestId('chart-talkers').locator('[data-filter-value="ip=10.0.0.7"]').click();
  await expect.poll(() => urlQ(page)).toBe(`${q0} AND ip = 10.0.0.7`);
  await expect(chip(page, 'ip = 10.0.0.7')).toBeVisible();
  await expect(recRows(page)).toHaveCount(1);
  // back; Alt-click a service port in the table → NOT port = 445 (red chip)
  await page.goto(devUrl(q0));
  await expect(recRows(page)).toHaveCount(e.conversations.length, { timeout: 30_000 });
  await recRows(page).locator('[data-testid="rec-port"][data-filter-value="port=445"]').first().click({ modifiers: ['Alt'] });
  await expect.poll(() => urlQ(page)).toBe(`${q0} AND NOT port = 445`);
  const neg = bar(page).locator('li[data-chip="NOT port = 445"]');
  await expect(neg).toBeVisible();
  await expect(neg).toHaveClass(/text-status-down/);
  await expect(recRows(page)).toHaveCount(e.conversations.length - 1);
  // a free expression
  const expr = `exporter = ${NF_NAME} AND (dst_port = 3389 OR dst_port = 22) AND NOT src_ip = 10.0.0.6`;
  const input = bar(page).getByTestId('filter-input');
  await page.getByTestId('filter-clear').click();
  await input.fill(expr);
  await input.press('Enter');
  await expect.poll(() => urlQ(page)).toBe(expr);
  await expect(recRows(page)).toHaveCount(1);
  await expect(recRows(page).first().getByTestId('rec-src')).toHaveText('10.0.0.5');
  // an error with its position
  await page.getByTestId('filter-clear').click();
  await input.fill('tcp_flags = syn');
  await input.press('Enter');
  const err = page.getByTestId('filter-error');
  await expect(err.locator('li[data-code]')).toHaveAttribute('data-code', 'field_unavailable');
  await expect(err.getByTestId('filter-error-mark')).toHaveText('tcp_flags');
  await shot3b(page, '122-error');
});

test('the "other" bytes are reported (unsearched notice) and the limits panel tells the on-prem limits', async ({ page }) => {
  await open(page, `exporter = ${FLOOD_NAME} AND port = 443`);
  await expect(page.getByTestId('device-search-basis')).toHaveText(tr('flows.search.conversations'), { timeout: 30_000 });
  await expect(page.getByTestId('device-unsearched')).toHaveText(`· ${tr('flows.search.unsearched', { bytes: '10 kB' })}`);
  await expect(recRows(page)).toHaveCount(TOP_N);
  await page.getByTestId('device-search-notices').scrollIntoViewIfNeeded();
  await shot3b(page, '122-unsearched');
  await page.getByTestId('limits-link').click();
  const lim = page.getByTestId('flow-limits');
  await expect(lim).toHaveAttribute('data-scope', 'device');
  await expect(lim.locator('li[data-limit="topN"]')).toHaveText(tr('flows.search.limits.topN', { n: TOP_N }));
  await expect(lim.locator('li[data-limit="servicePort"]')).toHaveText(tr('flows.search.limits.servicePort'));
  await lim.scrollIntoViewIfNeeded();
  await shot3b(page, '122-limits-panel');
});

test('saved filters carry the scope: device entries only in the device scope, old entries without scope stay cloud', async ({ page }) => {
  const q = `exporter = ${NF_NAME} AND port = 445`;
  await open(page, q);
  await page.getByTestId('saved-open').click();
  const dlg = page.getByTestId('saved-filters');
  await dlg.getByTestId('saved-name').fill('onprem smb');
  await dlg.getByTestId('saved-save').click();
  await expect(dlg.locator('[data-saved="onprem smb"]')).toBeVisible();
  await expect.poll(async () => (await api.get('/api/auth/me')).user.preferences?.flows_saved_filters ?? null)
    .toEqual([{ name: 'onprem smb', expr: q, scope: 'device' }]);
  await shot3b(page, '122-saved-filters');
  // an entry saved before the scope marker existed (no scope) = cloud
  await setPrefs(page, { flows_saved_filters: [{ name: 'onprem smb', expr: q, scope: 'device' }, { name: 'legacy cloud', expr: 'port = 443' }] });
  await setFeatures(api, { cloud_traffic: true });
  try {
    await page.goto(devUrl('', { scope: 'device' }));
    await page.getByTestId('saved-open').click();
    await expect(dlg.locator('[data-saved]')).toHaveCount(1);
    await expect(dlg.locator('[data-saved="onprem smb"]')).toBeVisible();
    await page.keyboard.press('Escape');
    await page.goto('/flows?scope=cloud');
    await page.getByTestId('saved-open').click();
    await expect(dlg.locator('[data-saved]')).toHaveCount(1);
    await expect(dlg.locator('[data-saved="legacy cloud"]')).toBeVisible();
  } finally {
    await setFeatures(api, { cloud_traffic: wasCloud });
    await setPrefs(page, { flows_saved_filters: null });
  }
});

test('Copy link opens the same filter; CSV export direct and in the background (finish toast) give the same file', async ({ page, browser }) => {
  test.setTimeout(180_000);
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const q = `exporter = ${NF_NAME} AND dst_ip = 10.0.0.10`;
  await open(page, q);
  await expect(recRows(page)).toHaveCount(2, { timeout: 30_000 });
  await page.getByTestId('copy-link').click();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const cur = new URL(page.url());
  expect(copied).toBe(`${cur.origin}/flows${cur.search}`);
  expect(new URL(copied).searchParams.get('q')).toBe(q);
  const ctx = await browser.newContext({ baseURL: cur.origin, locale: 'en-US', timezoneId: 'UTC' });
  try {
    const p2 = await ctx.newPage();
    await loginViaApi(p2, undefined, `${new URL(copied).pathname}${new URL(copied).search}`, { keepPrefs: true });
    await expect(p2.getByTestId('device-records').locator('tbody tr')).toHaveCount(2, { timeout: 30_000 });
  } finally {
    await ctx.close();
  }
  // direct
  await page.getByTestId('records-export-menu').click();
  const [direct] = await Promise.all([page.waitForEvent('download'), page.getByTestId('records-export-direct').click()]);
  expect(direct.suggestedFilename()).toMatch(/^flow-conversations-\d{8}T\d{4}Z-\d{8}T\d{4}Z\.csv$/);
  const dText = readFileSync(await direct.path(), 'utf8').replace(/^﻿/, '');
  const lines = dText.trim().split(/\r?\n/);
  expect(lines[0]).toBe(CSV_HEADER);
  expect(lines).toHaveLength(3);
  for (const l of lines.slice(1)) expect(l).toContain(`,${NF},${NF_NAME},`);
  // background: the finish toast's Download
  await page.getByTestId('records-export-menu').click();
  const [started] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === '/api/operations' && r.request().method() === 'POST'),
    page.getByTestId('records-export-background').click(),
  ]);
  expect(started.status()).toBe(202);
  expect((await started.json()).operation.kind).toBe('export.flow_conversations_csv');
  const done = page.getByRole('status').filter({ hasText: tr('operations.download') });
  await expect(done.getByTestId('toast-action')).toBeVisible({ timeout: 120_000 });
  const [bg] = await Promise.all([page.waitForEvent('download'), done.getByTestId('toast-action').click()]);
  expect(readFileSync(await bg.path(), 'utf8').replace(/^﻿/, '').trim().split(/\r?\n/)).toEqual(lines);
});

test('Hebrew, RTL, 390 px: bar, notices and the conversations table without horizontal overflow', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: 'he' } });
  await page.addInitScript(() => localStorage.setItem('netmon.lang', 'he'));
  try {
    await page.goto(devUrl(`exporter = ${FLOOD_NAME} AND port = 443`));
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    await expect(bar(page)).toBeVisible();
    await expect(bar(page).getByTestId('filter-input')).toHaveAttribute('dir', 'ltr');
    await expect(page.getByTestId('device-unsearched')).toBeVisible({ timeout: 30_000 });
    await expect(recRows(page).first()).toBeVisible();
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'Flows (device search) at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, '122-he-390-bar');
    await page.getByTestId('device-records').scrollIntoViewIfNeeded();
    await shot3b(page, '122-he-390-table');
  } finally {
    await page.request.patch('/api/auth/me', { data: { language: 'en' } });
  }
});
