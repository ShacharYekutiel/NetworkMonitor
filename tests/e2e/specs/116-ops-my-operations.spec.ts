// [ops] 116 — "My operations" (architecture § 18.8 / § 18.12 UI): a discovery scan started and left (badge,
// ring, panel, finish toast with "Open"), no toast on the scan's own screen (marked seen there), seen / dismiss /
// clear across two browsers of the same user, a second user sees nothing (foreign id 404, detail page "not
// yours"), the bulk delete dialog's "Continue in background", a background audit export with "Download", the
// history page filters, the Account preference "Completion messages: Off", and the panel in Hebrew RTL on a
// 390 px phone in dark mode. Screenshots go to $OPS_SHOTS.
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { spawn, type ChildProcess } from 'node:child_process';
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';
import { ADMIN, SCREENSHOT_DIR, VIEWER, apiAs, getPrefs, loginViaApi, setPrefs, uid, type Api } from '../lib/helpers';
import { ensureViewer, raw } from '../lib/lab';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.OPS_SHOTS ?? join(SCREENSHOT_DIR, 'ops');
let admin: Api;
let groupId: number;
const profile: Record<'left' | 'own', { id: number; name: string }> = {} as any;
const ran: { opId?: number; scanId?: number; ownOpId?: number } = {};

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

/** A scan that takes some seconds: 254 loopback hosts, SNMP to a closed port, nothing else. */
async function makeProfile(name: string): Promise<{ id: number; name: string }> {
  const p = await admin.post('/api/discovery/profiles', {
    name,
    targets: ['127.0.88.0/24'],
    group_id: groupId,
    options: { ping: false, tcp: false, dns: false, fingerprint: false, snmp_port: 1, snmp_timeout_s: 2 },
  });
  return { id: p.id, name };
}

async function op(api: Api | Page, id: number): Promise<any> {
  if ('ctx' in api) return api.get(`/api/operations/${id}`);
  const r = await api.request.get(`/api/operations/${id}`);
  return r.json();
}

async function waitFinished(api: Api, id: number, timeout = 120_000): Promise<any> {
  await expect
    .poll(async () => (await op(api, id)).state, { timeout, intervals: [250, 500, 1000] })
    .not.toMatch(/^(queued|running)$/);
  return op(api, id);
}

const toastWith = (page: Page, text: string | RegExp) => page.getByRole('status').filter({ hasText: text });

async function adminContext(browser: Browser, path = '/'): Promise<{ ctx: BrowserContext; page: Page }> {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, path, { keepPrefs: true });
  return { ctx, page };
}

test.beforeAll(async () => {
  admin = await apiAs();
  await ensureViewer(admin);
  groupId = (await admin.get('/api/groups?parent_id=root')).items[0].id;
  profile.left = await makeProfile(uid('qa116-left'));
  profile.own = await makeProfile(uid('qa116-own'));
  // a clean panel for this spec: earlier specs' finished operations cleared
  await admin.post('/api/operations/dismiss', { finished_before: '2999-01-01T00:00:00Z' });
});

test.afterAll(async () => {
  for (const p of Object.values(profile)) if (p?.id) await raw(admin, 'DELETE', `/api/discovery/profiles/${p.id}`);
});

test('a scan started and left: badge, ring, panel card, finish toast with Open', async ({ page }) => {
  test.setTimeout(240_000);
  await loginViaApi(page, ADMIN, '/', { prefs: {} });
  const button = page.getByTestId('ops-button');
  await expect(button).toBeVisible();
  const r = await page.request.post(`/api/discovery/profiles/${profile.left.id}/run`);
  expect(r.status(), await r.text()).toBe(202);
  const body = await r.json();
  ran.opId = body.operation_id;
  ran.scanId = body.id;
  expect(typeof ran.opId).toBe('number');
  // live: the badge counts it, the ring turns, the accessible name says so
  await expect(page.getByTestId('ops-badge')).toHaveText('1');
  await expect(page.getByTestId('ops-ring')).toBeVisible();
  await expect(button).toHaveAttribute('aria-label', /1 running/);
  await button.click();
  const panel = page.getByTestId('op-panel');
  await expect(panel).toBeVisible();
  await expect(button).toHaveAttribute('aria-expanded', 'true');
  const card = panel.locator(`[data-testid="op-card"][data-op-id="${ran.opId}"]`);
  await expect(card).toContainText(T('operations.kind.discoveryScanNamed', { name: profile.left.name }));
  await expect(card.getByRole('progressbar')).toBeVisible();
  await expect(card.getByTestId('op-cancel')).toBeVisible();
  await shot(page, '116-panel-running-en');
  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(button).toBeFocused();
  // the finish: a toast with "Open", which opens the scan
  const toast = toastWith(page, T('operations.kind.discoveryScanNamed', { name: profile.left.name }));
  await expect(toast).toBeVisible({ timeout: 180_000 });
  await shot(page, '116-finish-toast-en');
  await toast.getByTestId('toast-action').filter({ hasText: T('operations.open') }).click();
  await expect(page).toHaveURL(new RegExp(`/discovery/scans/${ran.scanId}$`));
  await expect(page.getByTestId('ops-badge')).toHaveCount(0);
  expect((await op(page, ran.opId!)).state).toBe('succeeded');
});

test('no toast on the operation own screen; it is marked seen there', async ({ page }) => {
  test.setTimeout(240_000);
  await loginViaApi(page, ADMIN, '/', { prefs: {} });
  const r = await page.request.post(`/api/discovery/profiles/${profile.own.id}/run`);
  expect(r.status(), await r.text()).toBe(202);
  const { operation_id: opId, id: scanId } = await r.json();
  ran.ownOpId = opId;
  await page.goto(`/discovery/scans/${scanId}`);
  await waitFinished(admin, opId);
  await page.waitForTimeout(2_000); // a toast would be up by now
  await expect(toastWith(page, T('operations.kind.discoveryScanNamed', { name: profile.own.name }))).toHaveCount(0);
  await expect.poll(async () => (await op(admin, opId)).seen).toBe(true);
});

test('seen / dismiss / clear finished follow across two browsers of the same user', async ({ browser }) => {
  const a = await adminContext(browser);
  const b = await adminContext(browser);
  try {
    for (const x of [a, b]) {
      await x.page.getByTestId('ops-button').click();
      await expect(x.page.getByTestId('op-panel')).toBeVisible();
    }
    const cardA = a.page.locator(`[data-testid="op-card"][data-op-id="${ran.opId}"]`);
    const cardB = b.page.locator(`[data-testid="op-card"][data-op-id="${ran.opId}"]`);
    await expect(cardA).toBeVisible();
    await expect(cardB).toBeVisible();
    // opening the panel marked everything shown as seen: no dot left in either browser
    await expect.poll(async () => (await admin.get('/api/operations/summary')).unseen).toBe(0);
    await expect(a.page.getByTestId('ops-dot')).toHaveCount(0);
    await expect(b.page.getByTestId('ops-dot')).toHaveCount(0);
    // dismiss in A: gone in B without a reload
    await cardA.getByTestId('op-dismiss').click();
    await expect(cardA).toHaveCount(0);
    await expect(cardB).toHaveCount(0);
    expect((await op(admin, ran.opId!)).dismissed).toBe(true);
    // "Clear finished" in B: A's panel is empty too
    await expect(b.page.locator('[data-testid="op-card"]').first()).toBeVisible();
    await b.page.getByTestId('op-clear').click();
    await expect(b.page.getByTestId('op-empty')).toBeVisible();
    await expect(a.page.getByTestId('op-empty')).toBeVisible();
    await shot(a.page, '116-panel-empty-en');
    // still in the history (dismissed)
    const hist = await admin.get('/api/operations/history?dismissed=only');
    expect(hist.items.map((i: any) => i.id)).toEqual(expect.arrayContaining([ran.opId, ran.ownOpId]));
  } finally {
    await a.ctx.close();
    await b.ctx.close();
  }
});

test('a second user sees nothing of it; the foreign id is 404', async ({ page }) => {
  await loginViaApi(page, VIEWER, '/');
  await page.getByTestId('ops-button').click();
  await expect(page.getByTestId('op-empty')).toBeVisible();
  for (const path of ['', '/failures', '/results', '/file']) {
    const r = await page.request.get(`/api/operations/${ran.opId}${path}`);
    expect(r.status(), path).toBe(404);
  }
  for (const path of ['/cancel', '/rerun']) {
    const r = await page.request.post(`/api/operations/${ran.opId}${path}`);
    expect(r.status(), path).toBe(404);
  }
  expect((await (await page.request.get('/api/operations/history')).json()).total).toBe(0);
  await page.goto(`/operations/${ran.opId}`);
  await expect(page.getByTestId('ops-detail-missing')).toBeVisible();
});

/** Holds a row lock on the sensor (FOR UPDATE, as the bulk kinds take them) for `seconds`, so an operation
 * over it waits at that batch: a deterministic "still running" window. Resolves once the lock is held. */
async function holdSensorLock(sensorId: number, seconds: number): Promise<ChildProcess> {
  // the backend's database (run.sh writes it into $WORK/backend.sh next to $BACKEND_RESTART)
  const sh = readFileSync(join(dirname(process.env.BACKEND_RESTART ?? ''), 'backend.sh'), 'utf8');
  const url = (/DATABASE_URL="([^"]+)"/.exec(sh)?.[1] ?? '').replace('postgresql+asyncpg://', 'postgresql://');
  const code = [
    'import asyncio, sys, asyncpg',
    'async def main():',
    '    c = await asyncpg.connect(sys.argv[1])',
    '    tr = c.transaction(); await tr.start()',
    '    await c.execute("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", int(sys.argv[2]))',
    '    print("locked", flush=True)',
    '    await asyncio.sleep(float(sys.argv[3])); await tr.rollback(); await c.close()',
    'asyncio.run(main())',
  ].join('\n');
  const child = spawn(process.env.PY ?? 'python3', ['-c', code, url, String(sensorId), String(seconds)], {
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  await new Promise<void>((resolve, reject) => {
    child.stdout!.on('data', (d) => String(d).includes('locked') && resolve());
    child.on('exit', (c) => reject(new Error(`lock helper exited ${c}`)));
  });
  return child;
}

test('bulk delete dialog: Continue in background, then the panel and the toast take over', async ({ page }) => {
  test.setTimeout(180_000);
  const N = 30;
  const prevBatch = (await admin.get('/api/settings')).operations_sensor_batch_size;
  const dev = await admin.post('/api/devices', { group_id: groupId, name: uid('qa116-bulk'), host: '127.0.0.1', auto_sensors: [] });
  let lock: ChildProcess | undefined;
  try {
    const items = Array.from({ length: N }, (_, i) => ({
      type: 'snmp_interface',
      name: `qa116 if${i + 1}`,
      enabled: false,
      config: { if_index: i + 1, if_name: `if${i + 1}` },
    }));
    const c = await admin.post('/api/operations', {
      kind: 'sensors.create_many',
      request_id: randomUUID(),
      params: { device_id: dev.id, items },
    });
    const made = await waitFinished(admin, c.operation.id);
    expect(made.counters.created).toBe(N);
    const ids = (await admin.get(`/api/sensors?device_id=${dev.id}&page_size=1000`)).items
      .map((s: any) => s.id)
      .sort((a: number, b: number) => a - b);
    await admin.put('/api/settings', { operations_sensor_batch_size: 10 });
    await loginViaApi(page, ADMIN, `/devices/${dev.id}`, { prefs: {} });
    await page.getByTestId('sensor-select-all').check();
    await page.getByTestId('sensor-bulk-delete').click();
    // the second batch waits for a lock held for 12 s
    lock = await holdSensorLock(ids[15], 12);
    await page.getByTestId('bulk-delete-confirm').click();
    const bg = page.getByTestId('op-background');
    await expect(bg).toBeVisible();
    await expect(page.getByTestId('op-progress')).toHaveAttribute('data-op-state', 'running');
    await expect(page.getByTestId('op-progress-text')).toContainText(`10 of ${N}`);
    await shot(page, '116-bulk-dialog-en');
    await bg.click();
    await expect(bg).toHaveCount(0);
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByTestId('ops-badge')).toHaveText('1');
    await page.getByTestId('ops-button').click();
    await expect(page.getByTestId('op-panel').locator('[data-testid="op-card"][data-op-state="running"]')).toHaveCount(1);
    await page.keyboard.press('Escape');
    // the dialog is closed, so the finish toasts (its own screen is gone)
    await expect(toastWith(page, new RegExp(`${N} sensors`))).toBeVisible({ timeout: 60_000 });
    const left = await admin.get(`/api/sensors?device_id=${dev.id}&page_size=10`);
    expect(left.total).toBe(0);
  } finally {
    lock?.kill();
    await admin.put('/api/settings', { operations_sensor_batch_size: prevBatch });
    await raw(admin, 'DELETE', `/api/devices/${dev.id}`);
  }
});

test('audit export in the background: toast, then Download from the finish toast and the panel', async ({ page }) => {
  test.setTimeout(180_000);
  const before = (await admin.get('/api/settings')).feature_audit_enabled;
  await admin.put('/api/settings', { feature_audit_enabled: true });
  try {
    await loginViaApi(page, ADMIN, '/audit', { prefs: {} });
    const exp = page.getByTestId('audit-export');
    await expect(exp).toBeVisible();
    await page.getByTestId('audit-export-menu').click();
    await page.getByTestId('audit-export-background').click();
    await expect(toastWith(page, /My operations/)).toBeVisible();
    // the choice is remembered in the account
    await expect.poll(async () => (await getPrefs(page))['exports.mode']).toBe('background');
    const done = toastWith(page, new RegExp(T('operations.download')));
    await expect(done.getByTestId('toast-action')).toBeVisible({ timeout: 120_000 });
    const [dl] = await Promise.all([page.waitForEvent('download'), done.getByTestId('toast-action').click()]);
    expect(dl.suggestedFilename()).toMatch(/\.csv$/);
    // the panel card offers it again
    await page.getByTestId('ops-button').click();
    const card = page.getByTestId('op-panel').locator('[data-testid="op-card"]').first();
    await expect(card.getByTestId('op-download')).toBeVisible();
    await shot(page, '116-export-card-en');
  } finally {
    await admin.put('/api/settings', { feature_audit_enabled: before });
  }
});

test('history page: state, text and dismissed filters', async ({ page }) => {
  await loginViaApi(page, ADMIN, '/operations', { prefs: {} });
  const filters = page.getByTestId('ops-filters');
  await expect(filters).toBeVisible();
  await page.getByTestId('ops-filter-q').fill(profile.left.name);
  await expect(page.getByText(T('opsHistory.total_one', { count: 1 }), { exact: true })).toBeVisible();
  await expect(page.getByRole('row').filter({ hasText: profile.left.name })).toHaveCount(1);
  await page.getByTestId('ops-filter-state').getByText(T('operations.state.failed'), { exact: true }).click();
  await expect(page.getByTestId('ops-empty')).toBeVisible();
  await page.getByTestId('ops-clear').click();
  await expect(page.getByTestId('ops-filter-q')).toHaveValue('');
  await page.getByTestId('ops-filter-dismissed').getByText(T('opsHistory.dismissed.exclude'), { exact: true }).click();
  await expect(page.getByRole('row').filter({ hasText: profile.left.name })).toHaveCount(0);
  await shot(page, '116-history-en');
});

test('Account: completion messages Off — a finish does not toast', async ({ page }) => {
  await loginViaApi(page, ADMIN, '/account', { prefs: {} });
  const section = page.getByTestId('account-operations');
  await expect(section).toBeVisible();
  await section.getByRole('tab', { name: T('operations.prefs.toastValue.off') }).click();
  await expect.poll(async () => (await getPrefs(page))['operations.toast']).toBe('off');
  await page.goto('/');
  const dev = await admin.post('/api/devices', { group_id: groupId, name: uid('qa116-pref'), host: '127.0.0.1', auto_sensors: [] });
  try {
    const s = await admin.post('/api/sensors', { device_id: dev.id, type: 'ping', config: {}, name: 'p' });
    const r = await page.request.post('/api/operations', {
      data: { kind: 'sensors.bulk_impact', request_id: randomUUID(), params: { sensor_ids: [s.id], impact: 'warning' } },
    });
    expect(r.status(), await r.text()).toBe(202);
    await waitFinished(admin, (await r.json()).operation.id);
    await page.waitForTimeout(1_500);
    await expect(toastWith(page, /1 sensor/)).toHaveCount(0);
  } finally {
    await setPrefs(page, { 'operations.toast': null });
    await raw(admin, 'DELETE', `/api/devices/${dev.id}`);
  }
});

test('Hebrew RTL on a 390 px phone in dark mode: the panel is a sheet', async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, colorScheme: 'dark', hasTouch: true });
  const page = await ctx.newPage();
  try {
    await loginViaApi(page, ADMIN, '/', { prefs: { theme: 'dark' } });
    await page.request.patch('/api/auth/me', { data: { language: 'he' } });
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    await expect(page.locator('html')).toHaveClass(/dark/);
    const button = page.getByTestId('ops-button');
    await expect(button).toHaveAttribute('aria-label', new RegExp(T('operations.title', {}, 'he')));
    await button.click();
    const panel = page.getByTestId('op-panel');
    await expect(panel).toBeVisible();
    await page.waitForTimeout(1_000); // the slide-in is over
    const box = (await panel.boundingBox())!;
    // a full-width sheet under the top bar, inside the viewport (not shifted off either edge)
    expect(box.width).toBeGreaterThanOrEqual(380);
    expect(Math.round(box.x)).toBeGreaterThanOrEqual(0);
    expect(Math.round(box.x + box.width)).toBeLessThanOrEqual(390);
    const card = panel.locator('[data-testid="op-card"]').first();
    if (await card.count()) {
      const cb = (await card.boundingBox())!;
      expect(Math.round(cb.x)).toBeGreaterThanOrEqual(0);
      expect(Math.round(cb.x + cb.width)).toBeLessThanOrEqual(390);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await expect(panel.getByTestId('op-close')).toBeVisible();
    await shot(page, '116-panel-he-390-dark');
    await panel.getByTestId('op-close').click();
    await expect(panel).toHaveCount(0);
    await expect(button).toBeFocused();
  } finally {
    await page.request.patch('/api/auth/me', { data: { language: 'en', preferences: { theme: null } } });
    await ctx.close();
  }
});

test('bulk delete dialog keeps its title after the sensors are gone', async ({ page }) => {
  test.fail(true, 'defects.md D4: the finished dialog says "Delete 0 sensors"');
  const dev = await admin.post('/api/devices', { group_id: groupId, name: uid('qa116-title'), host: '127.0.0.1', auto_sensors: [] });
  try {
    for (let i = 0; i < 3; i++) await admin.post('/api/sensors', { device_id: dev.id, type: 'ping', config: {}, name: `p${i}` });
    await loginViaApi(page, ADMIN, `/devices/${dev.id}`, { prefs: {} });
    await page.getByTestId('sensor-select-all').check();
    await page.getByTestId('sensor-bulk-delete').click();
    await page.getByTestId('bulk-delete-confirm').click();
    await expect(page.getByTestId('op-progress')).toHaveAttribute('data-op-state', 'succeeded');
    await expect(page.getByRole('dialog').getByRole('heading')).toHaveText(T('sensorBulk.deleteTitle_other', { count: 3 }));
  } finally {
    await raw(admin, 'DELETE', `/api/devices/${dev.id}`);
  }
});
