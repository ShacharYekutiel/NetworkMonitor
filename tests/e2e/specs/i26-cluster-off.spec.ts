// [infra-S4] i26 — Windows failover clusters: network-only is today (plan S4-Q2; architecture § IT.9 "Feature toggle";
// api.md § [infra-S4] Endpoints). [1.11 stage D] There is no area toggle any more (api.md § [1.11 stage D] "What is
// removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure not in use". Then nothing of S4 is
// visible, he / en at 1280 / 390:
// - a service device's page shows no "Failover cluster" card (and no Templates tab with a bind dialog); the event
//   list shows no cluster-node tag;
// - no page makes an /api/infra/clusters request.
// [1.11 stage D] removed: the 409 / not-listed / not-bindable checks (see API below), the "virtualization ON,
// servers OFF" case, and "the Templates page does not list the cluster template" (service templates are listed on
// every install, i01 STAGE_D_ADDITIONS templates-service).
// Real backend, no simulator. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// the shipped cluster template's name (templates/library/microsoft/windows_failover_cluster.yaml), both languages
const CLUSTER_TEMPLATE = /Failover cluster|אשכול Failover/i;

let admin: Api;
let state: AccountState | null = null;
let clu = 0;
let seed = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
  const g = await defaultGroupId(admin);
  clu = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i26-cluster'), host: '192.0.2.80', auto_sensors: [], infra_kind: 'service' })).id;
  seed = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i26-node'), host: '192.0.2.81', auto_sensors: [], infra_kind: 'server' })).id;
});

test.afterAll(async ({ browser }) => {
  for (const d of [clu, seed]) if (d) await admin.call('DELETE', `/api/devices/${d}`, undefined, [204, 404]);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

// ------------------------------------------------------------------------------------------------ API
// [1.11 stage D] removed (behaviour that no longer exists by decision, api.md § [1.11 stage D] "What is removed"):
// "every [infra-S4] endpoint 409 (infra_servers), the cluster template neither listed nor bindable" with every area OFF
// / with virtualization ON — no endpoint answers 409 with a removed area toggle; the schema-2 templates are always
// listed and bindable. Kept: a network-only install has no cluster and the devices no link.
test('API: network-only — no cluster, the devices have no link and no card', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  expect((await admin.get('/api/infra/clusters')).items ?? []).toEqual([]);
  for (const d of [clu, seed]) {
    expect((await admin.get(`/api/devices/${d}/bindings`)).items ?? [], `device ${d}: no link`).toEqual([]);
    const sec = await admin.get(`/api/devices/${d}/sections`);
    expect(sec.cards, `device ${d}: no server card`).toEqual([]);
  }
});

// ------------------------------------------------------------------------------------------------ UI
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; s4: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const s4: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/clusters')) s4.push(`${r.method()} ${u.pathname}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, s4, errors };
}

async function noClusterAnywhere(page: Page, lang: Lang): Promise<void> {
  // the service device's page: no cluster card
  await page.goto(`/devices/${clu}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('cluster-card')).toHaveCount(0);
  await expect(page.locator('main')).not.toContainText(tr('infra.s4.card.title', {}, lang));
  // the server device's page: no cluster strip / set-up banner
  await page.goto(`/devices/${seed}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('cluster-member-strip')).toHaveCount(0);
  await expect(page.getByTestId('cluster-setup-banner')).toHaveCount(0);
  // the bind dialog (when the bindings tab exists while not in use): no cluster template, no seed picker
  await page.goto(`/devices/${clu}?tab=bindings`);
  await page.waitForLoadState('networkidle');
  const open = page.getByTestId('bind-open');
  if (await open.count()) {
    await open.click();
    const dlg = page.getByRole('dialog');
    await expect(dlg.getByTestId('bind-template')).toBeVisible();
    await expect(dlg.getByTestId('bind-template')).not.toContainText(CLUSTER_TEMPLATE);
    await expect(dlg.getByTestId('cluster-seed')).toHaveCount(0);
    await page.keyboard.press('Escape');
  }
  // the event list: no cluster-node tag
  await page.goto('/events');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('event-cluster-node')).toHaveCount(0);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S4 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s4, errors } = await open(browser, lang, width);
    await noClusterAnywhere(page, lang);
    expect(s4, 'no cluster request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "virtualization ON, servers OFF: nothing of S4" — there is no per-area switch any more;
// once infrastructure is in use every area is shown.
