// [ops] 117 — My operations, the finer UI rules (architecture § 18.8): keyboard only (Enter opens, Esc closes and
// focus returns; the phone sheet traps focus), prefers-reduced-motion (a static ring instead of the turning arc),
// the export split button when the direct download is too big (estimate: "Download now" disabled, the main part
// prepares in the background), the Settings tab "Operations and exports" (ranges, owner defaults, save), and a
// finish toast in Hebrew. Screenshots go to $OPS_SHOTS.
import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { ADMIN, SCREENSHOT_DIR, apiAs, getPrefs, loginViaApi, uid, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.OPS_SHOTS ?? join(SCREENSHOT_DIR, 'ops');
let admin: Api;
let groupId: number;

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

/** Runs SQL on the backend's database (run.sh writes its URL into $WORK/backend.sh). */
function sql(statement: string): void {
  const sh = readFileSync(join(dirname(process.env.BACKEND_RESTART ?? ''), 'backend.sh'), 'utf8');
  const url = (/DATABASE_URL="([^"]+)"/.exec(sh)?.[1] ?? '').replace('postgresql+asyncpg://', 'postgresql://');
  const code = 'import asyncio,sys,asyncpg\nasync def m():\n c=await asyncpg.connect(sys.argv[1]); await c.execute(sys.argv[2]); await c.close()\nasyncio.run(m())';
  const r = spawnSync(process.env.PY ?? 'python3', ['-c', code, url, statement], { encoding: 'utf8', timeout: 60_000 });
  if (r.status !== 0) throw new Error(`sql failed: ${r.stderr}`);
}

const toastWith = (page: Page, text: string | RegExp) => page.getByRole('status').filter({ hasText: text });

/** A long-running operation of the admin: a profile scan of 254 loopback hosts (SNMP to a closed port). */
async function longScan(): Promise<{ profileId: number; opId: number }> {
  const p = await admin.post('/api/discovery/profiles', {
    name: uid('qa117'),
    targets: ['127.0.89.0/24'],
    group_id: groupId,
    options: { ping: false, tcp: false, dns: false, fingerprint: false, snmp_port: 1, snmp_timeout_s: 2 },
  });
  const r = await admin.post(`/api/discovery/profiles/${p.id}/run`);
  return { profileId: p.id, opId: r.operation_id };
}

async function stopScan(s: { profileId: number; opId: number }) {
  await raw(admin, 'POST', `/api/operations/${s.opId}/cancel`);
  await expect.poll(async () => (await admin.get(`/api/operations/${s.opId}`)).state, { timeout: 60_000 }).not.toMatch(/running/);
  await raw(admin, 'DELETE', `/api/discovery/profiles/${s.profileId}`);
}

test.beforeAll(async () => {
  admin = await apiAs();
  groupId = (await admin.get('/api/groups?parent_id=root')).items[0].id;
});

test('keyboard only: Enter opens the panel, Esc closes it and focus returns to the button', async ({ page }) => {
  await loginViaApi(page, ADMIN, '/', { prefs: {} });
  const button = page.getByTestId('ops-button');
  await button.focus();
  await page.keyboard.press('Enter');
  const panel = page.getByTestId('op-panel');
  await expect(panel).toBeVisible();
  await expect(panel).toHaveAttribute('role', 'dialog');
  await expect(button).toHaveAttribute('aria-controls', (await panel.getAttribute('id'))!);
  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(button).toBeFocused();
  await expect(button).toHaveAttribute('aria-expanded', 'false');
});

test('phone sheet: focus stays inside while it is open', async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
  const page = await ctx.newPage();
  const scan = await longScan();
  try {
    await loginViaApi(page, ADMIN, '/', { prefs: {} });
    await page.getByTestId('ops-button').click();
    const panel = page.getByTestId('op-panel');
    await expect(panel).toBeVisible();
    await expect(panel.locator('[data-testid="op-card"]').first()).toBeVisible();
    for (let i = 0; i < 12; i++) {
      await page.keyboard.press('Tab');
      expect(await panel.evaluate((el) => el.contains(document.activeElement)), `Tab ${i + 1}`).toBe(true);
    }
    for (let i = 0; i < 4; i++) {
      await page.keyboard.press('Shift+Tab');
      expect(await panel.evaluate((el) => el.contains(document.activeElement)), `Shift+Tab ${i + 1}`).toBe(true);
    }
    await page.keyboard.press('Escape');
    await expect(panel).toHaveCount(0);
    await expect(page.getByTestId('ops-button')).toBeFocused();
  } finally {
    await stopScan(scan);
    await ctx.close();
  }
});

test('reduced motion: a static ring instead of the turning arc', async ({ page }) => {
  const scan = await longScan();
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await loginViaApi(page, ADMIN, '/', { prefs: {} });
    await expect(page.getByTestId('ops-badge')).toHaveText(/\d/);
    await expect(page.getByTestId('ops-ring')).toBeHidden();
    const staticRing = page.getByTestId('ops-button').locator('span.motion-reduce\\:block');
    await expect(staticRing).toBeVisible();
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await expect(page.getByTestId('ops-ring')).toBeVisible();
    await expect(staticRing).toBeHidden();
  } finally {
    await stopScan(scan);
  }
});

test('export split button: above the direct limit only "in the background" is offered', async ({ page }) => {
  const s = await admin.get('/api/settings');
  await admin.put('/api/settings', { feature_audit_enabled: true, audit_export_direct_max_rows: 1000 });
  sql(
    "INSERT INTO audit_log (actor_type, actor_name, action, entity_type, entity_id, entity_name) " +
      "SELECT 'user', 'qa117', 'device.update', 'device', g, 'dev-' || g FROM generate_series(1, 1500) g",
  );
  try {
    await loginViaApi(page, ADMIN, '/audit', { prefs: { 'exports.mode': 'direct' } });
    const exp = page.getByTestId('audit-export');
    await expect(exp).toHaveAttribute('data-mode', 'background');
    await expect(page.getByTestId('audit-export-main')).toContainText(T('exports.inBackgroundShort'));
    await page.getByTestId('audit-export-menu').click();
    const direct = page.getByTestId('audit-export-direct');
    await expect(direct).toBeDisabled();
    await expect(direct).toContainText('1,000');
    await shot(page, '117-export-too-big-en');
    await page.keyboard.press('Escape');
    // the main part starts the background export without changing the saved choice
    await page.getByTestId('audit-export-main').click();
    await expect(toastWith(page, /My operations/)).toBeVisible();
    expect((await getPrefs(page))['exports.mode']).toBe('direct');
    await expect(toastWith(page, new RegExp(T('operations.download')))).toBeVisible({ timeout: 60_000 });
  } finally {
    await admin.put('/api/settings', {
      feature_audit_enabled: s.feature_audit_enabled,
      audit_export_direct_max_rows: s.audit_export_direct_max_rows,
    });
  }
});

test('Settings tab "Operations and exports": ranges and defaults as documented, save', async ({ page }) => {
  await loginViaApi(page, ADMIN, '/settings?tab=operations', { prefs: {} });
  const field = page.getByTestId('ops-exports_retention_hours');
  await expect(field).toBeVisible();
  await expect(page.getByTestId('range-exports_retention_hours')).toContainText('1–8,760');
  await expect(page.getByTestId('ops-export-usage')).toBeVisible();
  // out of range: Save disabled, the range turns red
  await field.fill('0');
  const form = page.getByTestId('ops-settings-exports');
  await expect(form.getByRole('button', { name: T('common.save') })).toBeDisabled();
  await field.fill('48');
  await form.getByRole('button', { name: T('common.save') }).click();
  await expect.poll(async () => (await admin.get('/api/settings')).exports_retention_hours).toBe(48);
  await admin.put('/api/settings', { exports_retention_hours: 72 });
  await shot(page, '117-settings-tab-en');
});

test('Settings tab: the owner default of discovery_keep_scans (200) is the one shown', async ({ page }) => {
  test.fail(true, 'defects.md D5: the help text says "Default 20"');
  await loginViaApi(page, ADMIN, '/settings?tab=operations', { prefs: {} });
  await expect(page.getByTestId('range-discovery_keep_scans')).toContainText(/default\s*200\b/i);
});

test('Settings tab: every operations setting of this release is editable', async ({ page }) => {
  test.fail(true, 'defects.md D6: operations_result_details_max has no field');
  await loginViaApi(page, ADMIN, '/settings?tab=operations', { prefs: {} });
  await expect(page.getByTestId('ops-operations_failure_details_max')).toBeVisible();
  await expect(page.getByTestId('ops-operations_result_details_max')).toBeVisible({ timeout: 3_000 });
});

test('Hebrew: the finish toast reads in Hebrew with the kind title', async ({ page }) => {
  const dev = await admin.post('/api/devices', { group_id: groupId, name: uid('qa117-he'), host: '127.0.0.1', auto_sensors: [] });
  try {
    const sids: number[] = [];
    for (let i = 0; i < 2; i++) sids.push((await admin.post('/api/sensors', { device_id: dev.id, type: 'ping', config: {}, name: `p${i}` })).id);
    await loginViaApi(page, ADMIN, '/', { prefs: {} });
    await page.request.patch('/api/auth/me', { data: { language: 'he' } });
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const r = await page.request.post('/api/operations', {
      data: { kind: 'sensors.bulk_impact', request_id: randomUUID(), params: { sensor_ids: sids, impact: 'warning' } },
    });
    expect(r.status(), await r.text()).toBe(202);
    const title = T('operations.kind.bulkImpact_two', {}, 'he');
    const toast = page.getByRole('status').filter({ hasText: title.split('{{')[0].trim() });
    await expect(toast).toBeVisible({ timeout: 30_000 });
    await shot(page, '117-toast-he');
  } finally {
    await page.request.patch('/api/auth/me', { data: { language: 'en' } });
    await raw(admin, 'DELETE', `/api/devices/${dev.id}`);
  }
});
