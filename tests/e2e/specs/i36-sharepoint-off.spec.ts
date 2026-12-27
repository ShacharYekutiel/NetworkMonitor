// [infra-S7] i36 — SharePoint: network-only is today (plan S7-Q4; api.md § [infra-S7]; architecture § IT.12 "OFF =
// exactly today"). [1.11 stage D] There is no area toggle any more and H1 removed the SharePoint card and server
// sections (api.md § [1.11 stage D] "What is removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure
// not in use". Real backend, no simulator, he / en at 1280 / 390:
// - the H1 card reads answer 404, the kept member routes never answer feature_disabled; the S7 settings keys keep
//   their defaults; nothing of a farm is stored;
// - the UI: Settings › Features shows no applications switch and no S7 limit row (web application / health score /
//   certificate / member request / pool / content-database settings, the pools list, the pool status, the member
//   switch); the farm (service) device's page has no farm card, the server device's page no SharePoint section; no
//   page makes an /api/infra/sharepoint request or asks for `sharepoint_*` bindings.
// [1.11 stage D] removed: the 409 / template refusals (see API below), the "servers ON" case, and "the Templates page
// lists no SharePoint template" (service templates are listed on every install, i01 STAGE_D_ADDITIONS
// templates-service).
// Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { infraInUse, restoreAccount, saveAccount, setLook, type AccountState } from '../lib/dash';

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
// the shipped SharePoint templates' names (templates/library/microsoft/sharepoint_*.yaml), both languages
const SHAREPOINT_TEMPLATES = /SharePoint server|SharePoint farm|שרת SharePoint|חוות SharePoint/;
const S7_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/sharepoint'],
  ['GET', '/api/infra/sharepoint/999999'],
  ['GET', '/api/infra/sharepoint/999999/members/preview'],
  ['POST', '/api/infra/sharepoint/999999/members', { items: [] }],
  ['DELETE', '/api/infra/sharepoint/999999/members/999998'],
];
// [1.11 stage D] H1: the card reads are removed (404); the member routes are kept (setup actions on the link)
const H1_REMOVED = new Set(['GET /api/infra/sharepoint', 'GET /api/infra/sharepoint/999999']);

let admin: Api;
let state: AccountState | null = null;
let farm = 0;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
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
});

// ------------------------------------------------------------------------------------------------ API
// [1.11 stage D] removed (behaviour that no longer exists by decision, api.md § [1.11 stage D] "What is removed"):
// "every [infra-S7] endpoint 409 (infra_applications), templates not listed / bindable" with every area OFF / with
// servers ON — no endpoint answers 409 with a removed area toggle; the schema-2 templates are always available. Kept:
// the S7 settings at their defaults, nothing of a farm stored; H1: the card reads answer 404, the kept member routes
// never answer feature_disabled.
test('API: H1 card reads 404, kept routes without feature_disabled; settings at their defaults; nothing stored', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  for (const [method, path, data] of S7_ENDPOINTS) {
    const r = await admin.ctx.fetch(path, { method, data });
    const body = await r.text();
    if (H1_REMOVED.has(`${method} ${path}`)) expect.soft(r.status(), `${method} ${path} (removed by H1)`).toBe(404);
    else expect.soft(r.status(), `${method} ${path}`).not.toBe(409);
    expect.soft(body, `${method} ${path}`).not.toContain('feature_disabled');
  }
  // the S7 settings: present at their defaults (data-model § [infra-S7] Settings; the backend OFF golden)
  const s = await admin.get('/api/settings');
  for (const [k, v] of Object.entries(S7_SETTINGS)) expect.soft(s[k], k).toEqual(v);
  for (const dev of [farm, srv]) expect(await admin.get(`/api/devices/${dev}/bindings`).then((x) => x.items ?? x).catch(() => [])).toEqual([]);
  // the bindings list asked for a SharePoint template: empty
  const bl = await admin.ctx.fetch('/api/bindings?template=sharepoint_server');
  if (bl.status() === 200) expect((await bl.json()).items ?? []).toEqual([]);
});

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
  // Settings › Features: no applications switch ([1.11 stage D] removed), no S7 limit row
  await page.goto('/settings?tab=features');
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.locator('[data-feature="infra_applications"]')).toHaveCount(0);
  for (const k of Object.keys(S7_SETTINGS)) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  await expect(page.locator('[data-limit*="sharepoint"], [data-limit*="each_member"], [id^="infra-limit-infra_sharepoint"]')).toHaveCount(0);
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
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S7 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s7, errors } = await open(browser, lang, width);
    await noSharePointAnywhere(page);
    expect(s7, 'no SharePoint request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "servers ON, applications OFF: S3 visible, nothing of S7" — there is no per-area switch any
// more; once infrastructure is in use every area is shown.
