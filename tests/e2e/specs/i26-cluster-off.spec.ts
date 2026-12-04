// [infra-S4] i26 — Windows failover clusters OFF is today (plan S4-Q2; architecture § IT.9 "Feature toggle"; api.md
// § [infra-S4] Endpoints). With `infra_servers` OFF (the default; every other infra toggle OFF too, then with
// `infra_virtualization` ON) nothing of S4 is visible or reachable, he / en at 1280 / 390:
// - every [infra-S4] endpoint answers 409 feature_disabled naming infra_servers; `windows_failover_cluster` can be
//   neither listed nor bound (with or without the `cluster` body); the S4 servers-list filter / sort are refused
//   with the list;
// - a service device's page shows no "Failover cluster" card and its bind dialog does not offer the cluster
//   template; the Templates page does not list it; the event list shows no cluster-node tag;
// - no page makes an /api/infra/clusters request.
// Real backend, no simulator. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// the shipped cluster template's name (templates/library/microsoft/windows_failover_cluster.yaml), both languages
const CLUSTER_TEMPLATE = /Failover cluster|אשכול Failover/i;

let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let clu = 0;
let seed = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_servers' in f), 'the backend does not register infra_servers');
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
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
  if (Object.keys(was).length) await setFeatures(admin, was);
});

// ------------------------------------------------------------------------------------------------ API
const S4_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/clusters'],
  ['GET', '/api/infra/clusters/999999'],
  ['GET', '/api/infra/clusters/999999/nodes/preview'],
  ['POST', '/api/infra/clusters/999999/nodes/confirm', { group_id: 1 }],
  ['POST', '/api/infra/clusters/999999/nodes/999998/unlink'],
  ['PUT', '/api/infra/clusters/999999/node-order', { device_ids: [] }],
  ['GET', '/api/infra/servers?cluster_member=true'],
  ['GET', '/api/infra/servers?sort=cluster_member'],
];

for (const othersOn of [false, true]) {
  test(`API: every [infra-S4] endpoint 409 (infra_servers), the cluster template not bindable — ${othersOn ? 'virtualization ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_virtualization: true });
    try {
      for (const [method, path, data] of S4_ENDPOINTS) {
        const r = await admin.ctx.fetch(path, { method, data });
        expect.soft(r.status(), `${method} ${path}`).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, path).toBe('feature_disabled');
          expect.soft(e.details, path).toEqual([{ feature: 'infra_servers' }]);
        }
      }
      const tl = await admin.get('/api/device-templates');
      expect(JSON.stringify(tl.items ?? tl)).not.toContain('"windows_failover_cluster"');
      for (const dry of [true, false]) {
        for (const extra of [{ cluster: { seed_device_id: seed } }, {}]) {
          const b = await admin.ctx.fetch(`/api/devices/${clu}/bindings`, {
            method: 'POST',
            data: { template_id: 'windows_failover_cluster', dry_run: dry, ...extra },
          });
          expect([404, 409, 422], `bind (dry_run ${dry}) → ${b.status()}`).toContain(b.status());
        }
      }
      // nothing bound (the bindings list itself is refused while every area is OFF)
      const bl = await admin.ctx.fetch(`/api/devices/${clu}/bindings`);
      if (bl.status() === 200) expect((await bl.json()).items ?? []).toEqual([]);
      else expect(bl.status()).toBe(409);
    } finally {
      if (othersOn) await setFeatures(admin, { infra_virtualization: false });
    }
  });
}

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
  // the bind dialog (when the bindings tab exists while every area is OFF): no cluster template, no seed picker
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
  // Templates: no cluster template
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(CLUSTER_TEMPLATE);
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
    expect(s4, 'no cluster request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`virtualization ON, servers OFF: nothing of S4 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: true });
    try {
      const { page, s4, errors } = await open(browser, lang, width);
      await noClusterAnywhere(page, lang);
      expect(s4).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_virtualization: false });
    }
  });
}
