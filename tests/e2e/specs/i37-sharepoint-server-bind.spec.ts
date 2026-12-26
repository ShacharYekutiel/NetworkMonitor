// [infra-S7] i37 — binding a SharePoint server (plan S7-Q4; architecture § IT.12.6; api.md § [infra-S7]
// `POST /api/devices/{id}/bindings` (`sharepoint_server`, F0 body); S7-F3 server page sections). Real backend + the
// WS-Man sim with the synthetic SE farm's overlays on the HTTP mock's addresses (lib/sharepointSim.ts), he / en at
// 1280 / 390:
// - a server device with a `winrm` credential: the bind dialog offers `sharepoint_server`; its dry run reads the
//   version from the registry (catalog `registry.sharepoint_setup`), shows it with its support (SE: supported) and
//   every query's result; nothing is stored before apply; apply binds it and the first collection stores the `setup`
//   row (version, MinRole, the SE build's month, the farm identity);
// - the server page's SharePoint card (S7-F3): the setup facts, then services, application pools and IIS sites, each
//   with its row count and a link to the Views tab; on the failing server QA-SPSE-02 the stopped automatic
//   `SPTimerV4` and the pool `SP-intranet` (state 6) are on the page, the pool's status follows owner item 36
//   (`infra_sharepoint_app_pool_stopped_status`, default down; `SharePoint Web Services Root` ignored);
// - the farm identity behind a denied `Secure` key (`--sharepoint-acl secure_denied`): the setup row says
//   `farm_id_note: "unreadable"` and the page shows no identity;
// - the read-only proof: only read-only WS-Man operations, never the registry `dsn` value (the sim's violations), no
//   password in any API answer.
// No global-empty assertion. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, openServiceBind, isLinkPost } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { type WinrmSim } from '../lib/winrmSim';
import {
  SE,
  SE_BASE,
  bindSpServer,
  collectNow,
  deleteSpDevice,
  expectServerReadOnly,
  startSpLab,
  startSpServer,
  spServerDevice,
  viewPage,
  type SpLab,
} from '../lib/sharepointSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['infra_applications', 'infra_servers'] as const;
let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let root = 0;
let lab: SpLab | null = null;
let denied: WinrmSim | null = null;
const devices = new Set<number>();

test.beforeAll(async () => {
  test.setTimeout(180_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_applications: true, infra_servers: true });
  root = await defaultGroupId(admin);
  lab = await startSpLab();
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSpDevice(admin, d).catch(() => undefined);
  lab?.stop();
  denied?.stop();
  if (Object.keys(was).length) await setFeatures(admin, was);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[]; answers: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const answers: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('response', async (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/')) answers.push(await r.text().catch(() => ''));
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors, answers };
}

const bindings = async (dev: number): Promise<any[]> => (await admin.get(`/api/devices/${dev}/bindings`)).items ?? [];
const spBinding = async (dev: number): Promise<number> => (await bindings(dev)).find((b) => b.template_id === 'sharepoint_server')!.id;

/** The server page's SharePoint card and its sections. */
async function serverCard(page: Page, dev: number) {
  await page.goto(`/devices/${dev}`);
  const card = page.getByTestId('sp-server-card');
  await expect(card).toBeVisible({ timeout: 30_000 });
  return card;
}

// ------------------------------------------------------------------------------------------------ bind in the UI
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`sharepoint_server: dry run (version, support, queries), nothing stored, apply → setup row and the page's card — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const sim = lab!.servers['QA-SPSE-01'];
    const dev = await spServerDevice(admin, lab!, 'QA-SPSE-01', root);
    devices.add(dev);
    const { page, errors, answers } = await open(browser, lang, width);
    await page.goto(`/devices/${dev}?tab=bindings`);
    await openServiceBind(page, 'sharepoint_server'); // [1.11 stage B] the one Templates entry point
    const dlg = page.getByRole('dialog');
    await expect(dlg.getByTestId('bind-template')).toContainText(lang === 'en' ? 'SharePoint server' : 'שרת SharePoint');
    await dlg.getByTestId('bind-template').selectOption('sharepoint_server');
    // the farm's seed picker belongs to the farm template only
    await expect(dlg.getByTestId('sp-seed')).toHaveCount(0);
    // [1.11 stage B] the dialog links through POST /api/devices/{id}/template-links (the preview is its `result`)
    const sent = page.waitForResponse((r) => isLinkPost(dev)(r.request()));
    await dlg.getByTestId('bind-preview-run').click();
    const pv = (await (await sent).json()).result;
    expect(pv.detected_version).toBe(SE.build);
    expect(pv.version_status).toBe('supported');
    const preview = dlg.getByTestId('bind-preview');
    await expect(preview).toBeVisible({ timeout: 90_000 });
    await expect(preview).toContainText(SE.build);
    await expect(preview.getByTestId('version-badge').first()).toHaveAttribute('data-status', 'supported');
    // every query of the template ran once and answered (the setup read: one row)
    const qs = preview.getByTestId('preview-query');
    await expect(qs).toHaveCount(pv.queries.length);
    for (const q of pv.queries) expect.soft(q.status, `${q.id}: ${q.message}`).toMatch(/^(ok|not_present)$/);
    expect(pv.queries.find((q: any) => q.id === 'sp_setup')).toMatchObject({ status: 'ok', rows: 1 });
    expect(await bindings(dev)).toEqual([]);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    expect((await bindings(dev)).map((b) => b.template_id)).toEqual(['sharepoint_server']);
    const b = await spBinding(dev);
    await expect
      .poll(async () => (await viewPage(admin, b, 'setup')).rows.length, { timeout: 180_000, intervals: [2000], message: 'the setup row' })
      .toBe(1);
    const setup = (await viewPage(admin, b, 'setup')).rows[0].cells;
    expect(setup).toMatchObject({
      'attr.version': SE.build,
      'attr.server_role': 'WebFrontEndWithDistributedCache',
      'attr.farm_id': SE.farmId,
    });
    expect(setup['attr.build_month']).toMatch(/^\d{4}-\d{2}$/);

    // the page: the setup facts, then services / pools / sites with their counts and a link to the Views tab
    const card = await serverCard(page, dev);
    const facts = card.getByTestId('sp-server-setup');
    await expect(facts.locator('[data-field="attr.version"]')).toContainText(SE.build);
    await expect(facts.locator('[data-field="attr.server_role"]')).toContainText('WebFrontEndWithDistributedCache');
    await expect(facts.locator('[data-field="attr.farm_id"]')).toContainText(SE.farmId);
    await expect(facts.locator('[data-field="attr.build_month"]')).toContainText(setup['attr.build_month']);
    for (const v of ['services', 'app_pools', 'iis_sites']) {
      const sec = card.locator(`[data-testid="sp-server-section"][data-view="${v}"]`);
      await expect(sec, v).toBeVisible();
      const total = (await viewPage(admin, b, v)).total;
      expect(total, v).toBeGreaterThan(0);
      await expect(sec.getByTestId('sp-server-more')).toContainText(tr('infra.f0.views.rows', { count: total }, lang));
      await expect(sec.getByTestId('sp-server-more').getByRole('link')).toHaveAttribute('href', new RegExp(`tab=views#`));
    }
    await expect(card.locator('[data-view="services"]')).toContainText('SharePoint Timer Service');
    await expect(card.locator('[data-view="app_pools"]')).toContainText('SP-intranet');
    await expect(card.locator('[data-view="iis_sites"]')).toContainText('SharePoint - intranet.example.test');

    await expectServerReadOnly(sim);
    for (const a of answers) expect(a).not.toContain(sim.password);
    expect(errors).toEqual([]);
    await page.context().close();
    await deleteSpDevice(admin, dev);
    devices.delete(dev);
  });
}

// ------------------------------------------------------------------------------------------------ the failing server
for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
  test(`QA-SPSE-02 (failing): the stopped automatic timer service and the pool in state 6 on the page — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const sim = lab!.servers['QA-SPSE-02'];
    const dev = await spServerDevice(admin, lab!, 'QA-SPSE-02', root);
    devices.add(dev);
    const b = await bindSpServer(admin, dev);
    // the pools' instance sensors read their values from the second pass on; a pool's down state shows from the third
    for (let i = 0; i < 2; i++) await collectNow(admin, dev, 'winrm');
    const services = await viewPage(admin, b, 'services');
    const timer = services.rows.find((r: any) => r.cells.key === 'SPTimerV4');
    expect(timer?.cells).toMatchObject({ 'attr.State': 'Stopped', 'attr.StartMode': 'Auto' });
    const pools = await viewPage(admin, b, 'app_pools');
    const sp = pools.rows.find((r: any) => r.cells.label === 'SP-intranet');
    expect(sp?.cells['attr.CurrentApplicationPoolState']).toBe(6);
    const wsRoot = pools.rows.find((r: any) => r.cells.label === 'SharePoint Web Services Root');
    expect.soft(sp?.status, 'SP-intranet (state 6): the setting infra_sharepoint_app_pool_stopped_status').toBe('down');
    expect.soft(wsRoot?.status, 'SharePoint Web Services Root is ignored (infra_sharepoint_app_pools_ignore)').not.toBe('down');

    const { page, errors, answers } = await open(browser, lang, width);
    const card = await serverCard(page, dev);
    await expect(card.getByTestId('sp-server-setup').locator('[data-field="attr.version"]')).toContainText(SE.build);
    const svc = card.locator('[data-testid="sp-server-section"][data-view="services"]');
    await expect(svc).toContainText('SharePoint Timer Service');
    await expect(svc).toContainText('Stopped');
    const pl = card.locator('[data-testid="sp-server-section"][data-view="app_pools"]');
    await expect(pl).toContainText('SP-intranet');
    await expectServerReadOnly(sim);
    for (const a of answers) expect(a).not.toContain(sim.password);
    expect(errors).toEqual([]);
    await page.context().close();
    await deleteSpDevice(admin, dev);
    devices.delete(dev);
  });
}

// ------------------------------------------------------------------------------------------------ farm identity denied
test('Secure key denied: the setup row has no farm identity ("unreadable"), the page shows none (he, 390)', async ({ browser }) => {
  test.setTimeout(240_000);
  // the third SE server once more, on an address of its own, behind the Secure-key ACL (IT.12.15-1)
  const host = SE_BASE.replace(/\.\d+$/, '.199');
  denied = await startSpServer('QA-SPSE-03', host, 'secure_denied');
  const d = await admin.post('/api/devices', { group_id: root, name: 'qa-i37-denied', host, auto_sensors: [], infra_kind: 'server' });
  devices.add(d.id);
  const { winrmCredentials } = await import('../lib/winrmSim');
  await admin.put(`/api/devices/${d.id}/node-credentials/winrm`, { credentials: winrmCredentials(denied) });
  const b = await bindSpServer(admin, d.id);
  const row = (await viewPage(admin, b, 'setup')).rows[0].cells;
  expect(row['attr.version']).toBe(SE.build);
  expect(row['attr.farm_id'] ?? null).toBeNull();
  const { page, errors } = await open(browser, 'he', 390);
  const card = await serverCard(page, d.id);
  await expect(card.getByTestId('sp-server-setup').locator('[data-field="attr.farm_id"]')).toContainText('—');
  await expectServerReadOnly(denied);
  expect(errors).toEqual([]);
  await page.context().close();
  await deleteSpDevice(admin, d.id);
  devices.delete(d.id);
});
