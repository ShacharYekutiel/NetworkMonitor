// [infra-S7] i36 — SharePoint OFF is today (plan S7-Q4; api.md § [infra-S7] "Feature: infra_applications (no new
// toggle); OFF → 409 feature_disabled"; architecture § IT.12 "OFF = exactly today"). Real backend, no simulator,
// he / en at 1280 / 390:
// - with `infra_applications` OFF (every other infra toggle OFF too, then with `infra_servers` ON): every [infra-S7]
//   endpoint answers 409 feature_disabled naming infra_applications; the SharePoint templates are neither listed nor
//   bindable (dry run or not, with a `sharepoint` seed body); the S7 settings keys keep their defaults; nothing of a
//   farm is stored;
// - the UI: Settings › Features shows no S7 limit row (web application / health score / certificate / member request /
//   pool / content-database settings, the pools list, the pool status, the member switch); the farm (service) device's
//   page has no farm card, the server device's page no SharePoint section; the bind dialogs and the Templates page list
//   no SharePoint template; no page makes an /api/infra/sharepoint request or asks for `sharepoint_*` bindings.
// Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// architecture § IT.12.12 (owner items 30-36), every one a top-level Settings key
const S7_SETTINGS: Record<string, unknown> = {
  infra_sharepoint_member_auto: false,
  infra_sharepoint_web_app_warning_ms: 2000,
  infra_sharepoint_web_app_down_ms: 10_000,
  infra_sharepoint_health_score_warning: 6,
  infra_sharepoint_health_score_down: 9,
  infra_sharepoint_cert_warning_days: 60,
  infra_sharepoint_cert_down_days: 14,
  infra_each_member_requests_max: 400,
  infra_sharepoint_app_pool_sensor_max: 100,
  infra_sharepoint_content_db_warning_gb: 200,
  infra_sharepoint_content_db_down_gb: 0,
  infra_sharepoint_app_pools_ignore: ['SharePoint Web Services Root'],
  infra_sharepoint_app_pool_stopped_status: 'down',
};
const TEMPLATES = ['sharepoint_server', 'sharepoint_farm'];
// the shipped SharePoint templates' names (templates/library/microsoft/sharepoint_*.yaml), both languages
const SHAREPOINT_TEMPLATES = /SharePoint server|SharePoint farm|שרת SharePoint|חוות SharePoint/;
const S7_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/sharepoint'],
  ['GET', '/api/infra/sharepoint/999999'],
  ['GET', '/api/infra/sharepoint/999999/members/preview'],
  ['POST', '/api/infra/sharepoint/999999/members', { items: [] }],
  ['DELETE', '/api/infra/sharepoint/999999/members/999998'],
];

let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let farm = 0;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = Object.fromEntries([...INFRA_FEATURES, 'infra_mgmt_cmdlets'].filter((n) => n in f).map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_mgmt_cmdlets: false });
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
  const g = await defaultGroupId(admin);
  farm = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i36-farm'), host: '192.0.2.95', auto_sensors: [], infra_kind: 'service' })).id;
  srv = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i36-sp'), host: '192.0.2.96', auto_sensors: [], infra_kind: 'server' })).id;
});

test.afterAll(async ({ browser }) => {
  for (const d of [farm, srv]) if (d) await admin.call('DELETE', `/api/devices/${d}`, undefined, [204, 404]);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  if (Object.keys(was).length) {
    const { infra_mgmt_cmdlets: cmdlets, ...rest } = was;
    await setFeatures(admin, { infra_mgmt_cmdlets: false });
    await setFeatures(admin, rest);
    if (cmdlets) await setFeatures(admin, { infra_mgmt_cmdlets: true });
  }
});

// ------------------------------------------------------------------------------------------------ API
for (const othersOn of [false, true]) {
  test(`API: every [infra-S7] endpoint 409 (infra_applications), templates not bindable, settings at their defaults — ${othersOn ? 'servers ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_servers: true });
    try {
      for (const [method, path, data] of S7_ENDPOINTS) {
        const r = await admin.ctx.fetch(path, { method, data });
        expect.soft(r.status(), `${method} ${path}`).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, path).toBe('feature_disabled');
          expect.soft(e.details, path).toEqual([{ feature: 'infra_applications' }]);
        }
      }
      const tl = await admin.get('/api/device-templates');
      const ids = (tl.items ?? []).map((t: any) => t.id);
      for (const t of TEMPLATES) expect(ids).not.toContain(t);
      const bodies: [number, Record<string, unknown>][] = [
        [srv, { template_id: 'sharepoint_server' }],
        [farm, {
          template_id: 'sharepoint_farm',
          params: { web_apps: [{ id: 'intranet', host: 'intranet.example.test' }] },
          sharepoint: { seed_device_id: srv },
        }],
      ];
      for (const [dev, body] of bodies) {
        for (const dry of [true, false]) {
          const b = await admin.ctx.fetch(`/api/devices/${dev}/bindings`, { method: 'POST', data: { ...body, dry_run: dry } });
          expect([404, 409, 422], `bind ${body.template_id} (dry_run ${dry}) → ${b.status()}`).toContain(b.status());
        }
      }
      // the S7 settings: present at their defaults (data-model § [infra-S7] Settings; the backend OFF golden)
      const s = await admin.get('/api/settings');
      for (const [k, v] of Object.entries(S7_SETTINGS)) expect.soft(s[k], k).toEqual(v);
      for (const dev of [farm, srv]) expect(await admin.get(`/api/devices/${dev}/bindings`).then((x) => x.items ?? x).catch(() => [])).toEqual([]);
      // the bindings list asked for a SharePoint template: empty (no row of a template that is not listed)
      const bl = await admin.ctx.fetch('/api/bindings?template=sharepoint_server');
      if (bl.status() === 200) expect((await bl.json()).items ?? []).toEqual([]);
    } finally {
      if (othersOn) await setFeatures(admin, { infra_servers: false });
    }
  });
}

// ------------------------------------------------------------------------------------------------ UI
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; s7: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const s7: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/sharepoint') || /sharepoint_/.test(u.search)) s7.push(`${r.method()} ${u.pathname}${u.search}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, s7, errors };
}

async function noSharePointAnywhere(page: Page): Promise<void> {
  // Settings › Features: Applications OFF, no S7 limit row
  await page.goto('/settings?tab=features');
  const apps = page.getByTestId('infra-features').locator('[data-feature="infra_applications"]');
  await expect(apps.getByRole('switch')).not.toBeChecked();
  for (const k of Object.keys(S7_SETTINGS)) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  await expect(page.locator('[data-limit*="sharepoint"], [data-limit*="each_member"], [id^="infra-limit-infra_sharepoint"]')).toHaveCount(0);
  // (the Applications switch's own description names SharePoint among its templates: that text is today's)
  // the farm (service) device: no card; the server device: no SharePoint section
  for (const dev of [farm, srv]) {
    await page.goto(`/devices/${dev}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('sp-card')).toHaveCount(0);
    await expect(page.getByTestId('sp-server-card')).toHaveCount(0);
    await expect(page.locator('main')).not.toContainText('SharePoint');
  }
  // the bind dialogs (when the bindings tab exists): no SharePoint template, no seed picker, no farm block
  for (const dev of [farm, srv]) {
    await page.goto(`/devices/${dev}?tab=bindings`);
    await page.waitForLoadState('networkidle');
    const bindOpen = page.getByTestId('bind-open');
    if (await bindOpen.count()) {
      await bindOpen.click();
      const d = page.getByRole('dialog');
      await expect(d.getByTestId('bind-template')).toBeVisible();
      await expect(d.getByTestId('bind-template')).not.toContainText(SHAREPOINT_TEMPLATES);
      await expect(d.getByTestId('sp-seed')).toHaveCount(0);
      await expect(d.getByTestId('sp-bind')).toHaveCount(0);
      await page.keyboard.press('Escape');
    }
  }
  // Templates: no SharePoint template
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(SHAREPOINT_TEMPLATES);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S7 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s7, errors } = await open(browser, lang, width);
    await noSharePointAnywhere(page);
    expect(s7, 'no SharePoint request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 390], ['he', 1280]] as const) {
  test(`servers ON, applications OFF: S3 visible, nothing of S7 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_servers: true });
    try {
      const { page, s7, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.locator('[data-protection="infra_winrm_block_excess_privileges"]')).toHaveCount(1);
      await noSharePointAnywhere(page);
      expect(s7).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_servers: false });
    }
  });
}
