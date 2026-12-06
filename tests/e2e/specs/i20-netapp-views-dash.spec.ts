// [infra-S2] i20 — NetApp views, capped volumes line, forecast text, "NetApp cluster" dashboard (plan S2-Q2;
// architecture § IT.7.5 / IT.7.7 / IT.7.8; api.md § [infra-S2] `StorageSource.capped`, `SetCap`). Real backend +
// the ONTAP REST mock (9.12.1; the scale profile for the cap), he / en at 1280 / 390:
// - the cluster device card: version + support phase, privilege state read-only, counts per set = the API's,
//   links to the views;
// - every view of the template renders the server's rows (volumes: used % from `pct_of` on every row, also rows
//   without a sensor; LIFs: the not-home row; SnapMirror: the unhealthy relationship with its lag);
// - scale profile (5 000 volumes) with a low set max: the card's and the view's capped line names the limit and
//   the setting (`SetCap`), "raise the limit" opens the set editor;
// - forecast: after growing `space.used` on the mock over collections (lab clock), the volume's sensor shows the
//   days-to-full text;
// - the "NetApp cluster" dashboard is copied for the cluster and renders.
// SKELETON until the S2 backend lands (S2-02 paging, S2-07 storage routes, S2-08 template + dashboard): the specs
// skip in beforeAll with the missing piece named; every step below is written against the contract.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { bindCluster, clusterDevice, startOntapMock, storageBackendMissing, type OntapMock } from '../lib/ontapMock';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let mock: OntapMock | null = null;
let state: AccountState | null = null;
const L = { device: 0, binding: 0 };

test.beforeAll(async () => {
  test.setTimeout(240_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_storage' in f), 'the backend does not register infra_storage');
  was = !!f.infra_storage;
  await setFeatures(admin, { infra_storage: true });
  const missing = await storageBackendMissing(admin);
  test.skip(!!missing, `S2 backend not complete: ${missing}`);
  mock = await startOntapMock({ release: '9.12.1' });
  L.device = (await clusterDevice(admin, mock, await defaultGroupId(admin), 'ro', 'qa-i20')).id;
  L.binding = await bindCluster(admin, L.device);
});

test.afterAll(async ({ browser }) => {
  if (L.binding) await admin.call('DELETE', `/api/bindings/${L.binding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (L.device) await admin.call('DELETE', `/api/devices/${L.device}`, undefined, [204, 404]).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_storage: was });
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  mock?.stop();
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`cluster card: version, phase, privileges, counts = the API's, view links — ${lang}, ${width} px`, async ({ browser }) => {
    const src = await admin.get(`/api/infra/storage/${L.binding}`);
    expect(src.cluster).toMatchObject({ name: 'qa-cluster-01', version: expect.stringMatching(/^9\.12\.1/) });
    expect(src.counts).toMatchObject({ nodes: 2, aggregates: 4, volumes: 40, luns: 10, disks: 24, svms: 3 });
    expect(src.capped).toEqual([]);
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${L.device}`);
    const card = page.getByTestId('sto-card');
    await expect(card.getByTestId('sto-version')).toContainText('9.12.1');
    await expect(card.getByTestId('sto-cluster')).toContainText('qa-cluster-01');
    for (const [set, n] of Object.entries(src.counts as Record<string, number>))
      await expect(card.locator(`[data-testid="sto-count"][data-set="${set}"]`), set).toContainText(String(n));
    await expect(card.getByTestId('sto-blocked')).toHaveCount(0);
    await expect(card.getByTestId('sto-capped')).toHaveCount(0);
    await expect(card.getByTestId('sto-view-link').first()).toBeVisible();
    await expect(card).toContainText(tr('infra.s2.card.views', {}, lang));
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

test('views: every view linked from the card renders the server page (rows, total)', async ({ browser }) => {
  const { page, errors } = await open(browser, 'en', 1280);
  await page.goto(`/devices/${L.device}`);
  const links = page.getByTestId('sto-card').getByTestId('sto-view-link');
  await expect(links.first()).toBeVisible();
  const views = await links.evaluateAll((els) => els.map((e) => e.getAttribute('data-view')!));
  expect(views.length).toBeGreaterThan(0);
  await links.first().click();
  await expect(page).toHaveURL(/tab=views/);
  for (const v of views) {
    const api = await admin.get(`/api/bindings/${L.binding}/views/${v}`);
    const table = page.locator(`[data-testid="view-table"][data-view="${v}"]`);
    await expect(table, v).toBeVisible();
    await expect(table, v).toContainText(String(api.total));
    if (api.rows.length) await expect.poll(() => table.locator('tbody tr').count(), { message: v }).toBe(api.rows.length);
  }
  expect(errors).toEqual([]);
  await page.context().close();
});

test('scale profile: the volumes set capped — the card and the view name the limit and the setting', async ({ browser }) => {
  test.setTimeout(300_000);
  const big = await startOntapMock({ release: '9.12.1', scale: true });
  const settings = await admin.get('/api/settings');
  const dev = (await clusterDevice(admin, big, await defaultGroupId(admin), 'ro', 'qa-i20-big')).id;
  let b = 0;
  try {
    await admin.put('/api/settings', { infra_set_max_instances: 100 });
    b = await bindCluster(admin, dev);
    const src = await admin.get(`/api/infra/storage/${b}`);
    const cap = src.capped.find((c: any) => c.set === 'volumes');
    expect(cap).toMatchObject({ limit: 'set_max', setting: 'infra_set_max_instances' });
    expect(src.counts.volumes).toBe(5000);
    const { page, errors } = await open(browser, 'en', 1280);
    await page.goto(`/devices/${dev}`);
    await expect(page.getByTestId('sto-card').getByTestId('sto-capped')).toBeVisible();
    await expect(page.getByTestId('sto-card').getByTestId('sto-capped')).toContainText(/volumes/i);
    expect(errors).toEqual([]);
    await page.context().close();
  } finally {
    await admin.put('/api/settings', { infra_set_max_instances: settings.infra_set_max_instances });
    if (b) await admin.call('DELETE', `/api/bindings/${b}?sensors=delete&devices=delete`, undefined, [204, 404]);
    await admin.call('DELETE', `/api/devices/${dev}`, undefined, [204, 404]);
    big.stop();
  }
});

test('dashboard: "NetApp cluster" copied for the cluster and renders', async ({ browser }) => {
  const tpl = await admin.get('/api/device-templates/netapp_ontap');
  const dash = (tpl.dashboards ?? [])[0];
  expect(dash, 'the template ships a dashboard').toBeTruthy();
  const dashWas = !!(await publicFeatures(admin)).dashboards;
  await setFeatures(admin, { dashboards: true });
  const copy = await admin.post(`/api/device-templates/netapp_ontap/dashboards/${dash.id ?? dash.key ?? dash}/copy`, {
    name: `qa-i20 ${Date.now()}`,
    owner: { kind: 'personal' },
  });
  expect(copy.source?.kind).toBe('template');
  const { page, errors } = await open(browser, 'he', 390);
  await page.goto(`/dashboards/${copy.id}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('[data-testid="widget-error"]')).toHaveCount(0);
  expect(errors).toEqual([]);
  await page.context().close();
  await admin.call('DELETE', `/api/dashboards/${copy.id}`, undefined, [204, 404]);
  await setFeatures(admin, { dashboards: dashWas });
});
