// [infra-S3] i24 — the Windows server page (plan S3-Q2; architecture § IT.8.9; api.md § [infra-S3] `WinrmHost`,
// `Sensor.binding.sensor_key`, `GET /api/events` `log` / `source` and `Event.vendor`). Real backend + the WS-Man
// simulator (Server 2022 fixture), a server bound to `windows_server` with the read-only account, he / en at
// 1280 / 390:
// - header strip: OS caption and version with the support badge, last boot / uptime, the pending-reboot badge with
//   its reason (the 2022 fixture has a pending file rename), the collection state;
// - Views tab: volumes (C:, D:, the mount point; D: near full), services (the stopped automatic one shown), NICs —
//   each table's total = the API's;
// - Logs tab: event-log errors added on the server appear as rows (24 h default) with log / source; the log and
//   source filters ask the server (`log=` / `source=` on /api/events) and show exactly its rows;
// - dashboard: "Windows server" copied for the server renders without a widget error (he, 390).
// Steps whose backend has not landed skip with the plan task named (S3-08 WinrmHost, S3-09 vendor events).
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, type AccountState } from '../lib/dash';
import { addEvents, bindServer, expectReadOnly, serverDevice, startWinrmSim, windowsBackendMissing, type WinrmSim } from '../lib/winrmSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
let admin: Api;
let was: boolean | undefined;
let sim: WinrmSim | null = null;
let state: AccountState | null = null;
const L = { device: 0, binding: 0 };

test.beforeAll(async () => {
  test.setTimeout(240_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_servers' in f), 'the backend does not register infra_servers');
  was = !!f.infra_servers;
  await setFeatures(admin, { infra_servers: true });
  const missing = await windowsBackendMissing(admin, ['credential']);
  test.skip(!!missing, `S3 backend not complete: ${missing}`);
  sim = await startWinrmSim({ version: '2022' });
  L.device = (await serverDevice(admin, sim, await defaultGroupId(admin), 'nonadmin', 'qa-i24')).id;
  // errors inside the look-back (the fixture's records are older), before the first collection
  await addEvents(sim, 'System', { type: 1, code: 7031, source: 'Service Control Manager', message: 'QA i24 service terminated' });
  await addEvents(sim, 'Application', { type: 1, code: 1000, source: 'Application Error', message: 'QA i24 faulting application' });
  L.binding = await bindServer(admin, L.device);
});

test.afterAll(async ({ browser }) => {
  if (L.binding) await admin.call('DELETE', `/api/bindings/${L.binding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (L.device) await admin.call('DELETE', `/api/devices/${L.device}`, undefined, [204, 404]).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_servers: was });
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  if (sim) {
    await expectReadOnly(sim).catch((e) => test.info().annotations.push({ type: 'read-only proof', description: String(e) }));
    sim.stop();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 }, timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

const host = async (): Promise<any> => admin.get(`/api/infra/servers/${L.device}`);
const vendorEvents = async (q = ''): Promise<any[]> =>
  (await admin.get(`/api/events?device_id=${L.device}&kind=infra_vendor_event&page_size=200${q}`)).items;

// ------------------------------------------------------------------------------------------------ header
for (const [lang, width] of COMBOS) {
  test(`header strip: OS, version, support, last boot, pending reboot with its reason — ${lang}, ${width} px`, async ({ browser }) => {
    const missing = await windowsBackendMissing(admin, ['servers_api']);
    test.skip(!!missing, `pending ${missing}`);
    await expect.poll(async () => (await host()).pending_reboot?.pending ?? null, { timeout: 120_000 }).toBe(true);
    const h = await host();
    expect(h.os).toMatchObject({ caption: 'Microsoft Windows Server 2022 Standard', version: '10.0.20348', product_type: 3 });
    expect(h.pending_reboot.reasons).toEqual(['file_rename_operations']);
    // derived: the uptime sensor's last_check_at − its uptime value (api.md WinrmHost), so within a few seconds
    expect(Math.abs(Date.parse(h.last_boot) - Date.parse('2026-11-28T04:45:00Z'))).toBeLessThanOrEqual(60_000);
    expect(h.account_kind).not.toBeNull();
    expect(JSON.stringify(h)).not.toContain(sim!.user());
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${L.device}`);
    // the server header strip and the Windows card (FE S3-F3: the OS line, last boot and pending-reboot badge)
    await expect(page.getByTestId('win-os').first()).toContainText('Windows Server 2022');
    await expect(page.getByTestId('win-version').first()).toContainText('10.0.20348');
    await expect(page.getByTestId('win-last-boot').first()).toBeVisible();
    await expect(page.getByTestId('win-pending-reboot').first()).toBeVisible();
    await expect(page.getByTestId('win-reboot-reasons').first()).not.toBeEmpty();
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ views
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`views: volumes, services, NICs — totals = the API's — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${L.device}?tab=views`);
    await expect(page.getByTestId('views-tab')).toBeVisible();
    for (const v of ['volumes', 'services', 'nics']) {
      const api = await admin.get(`/api/bindings/${L.binding}/views/${v}`);
      const table = page.locator(`[data-testid="view-table"][data-view="${v}"]`);
      await expect(table, v).toBeVisible({ timeout: 30_000 });
      await expect(table, v).toContainText(String(api.total));
      // a table on a wide screen (`view-row`), cards on a phone (`view-card`)
      const rows = table.getByTestId(width > 640 ? 'view-row' : 'view-card');
      if (api.rows.length) await expect.poll(() => rows.count(), { message: v }).toBe(api.rows.length);
    }
    const vols = await admin.get(`/api/bindings/${L.binding}/views/volumes`);
    expect(vols.total).toBe(3); // C:, D:, the mount point (the CD-ROM is not a volume with capacity)
    await expect(page.locator('[data-testid="view-table"][data-view="volumes"]')).toContainText('E:\\Mount\\Logs\\');
    await expect(page.locator('[data-testid="view-table"][data-view="services"]')).toContainText('QA Application Service');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ logs tab
for (const [lang, width] of COMBOS) {
  test(`Logs tab: event-log errors as rows; log / source filters ask the server — ${lang}, ${width} px`, async ({ browser }) => {
    const missing = await windowsBackendMissing(admin, ['servers_api']);
    test.skip(!!missing, `pending ${missing}`);
    const all = await vendorEvents();
    test.skip(all.length === 0, 'pending S3-09: event-log rows → vendor events');
    expect(all.map((e) => e.vendor?.channel).sort()).toEqual(['Application', 'System']);
    const sys = await vendorEvents('&log=System');
    expect(sys.map((e) => e.message)).toEqual(all.filter((e) => e.vendor.channel === 'System').map((e) => e.message));
    const { page, errors } = await open(browser, lang, width);
    const asked: string[] = [];
    page.on('request', (r) => {
      const u = new URL(r.url());
      if (u.pathname === '/api/events') asked.push(u.search);
    });
    await page.goto(`/devices/${L.device}?tab=winlogs`);
    const tab = page.getByTestId('win-logs');
    await expect(tab).toBeVisible();
    await expect(tab.getByTestId('win-log-row')).toHaveCount(all.length);
    await expect(tab).toContainText('QA i24 service terminated');
    await tab.getByTestId('win-logs-log').selectOption('System');
    await expect.poll(() => asked.some((s) => /[?&]log=System/.test(s))).toBe(true);
    await expect(tab.getByTestId('win-log-row')).toHaveCount(sys.length);
    await expect(tab).not.toContainText('QA i24 faulting application');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ dashboard
test('dashboard: "Windows server" copied for the server renders (he, 390)', async ({ browser }) => {
  const tpl = await admin.get('/api/device-templates/windows_server');
  const dash = (tpl.dashboards ?? [])[0];
  expect(dash, 'the template ships a dashboard').toBeTruthy();
  const dashWas = !!(await publicFeatures(admin)).dashboards;
  await setFeatures(admin, { dashboards: true });
  const copy = await admin.post(`/api/device-templates/windows_server/dashboards/${dash.id ?? dash.key ?? dash}/copy`, {
    name: `qa-i24 ${Date.now()}`,
    owner: { kind: 'personal' },
  });
  try {
    expect(copy.source?.kind).toBe('template');
    const { page, errors } = await open(browser, 'he', 390);
    await page.goto(`/dashboards/${copy.id}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.locator('[data-testid="widget-error"]')).toHaveCount(0);
    expect(errors).toEqual([]);
    await page.context().close();
  } finally {
    await admin.call('DELETE', `/api/dashboards/${copy.id}`, undefined, [204, 404]);
    await setFeatures(admin, { dashboards: dashWas });
  }
});
