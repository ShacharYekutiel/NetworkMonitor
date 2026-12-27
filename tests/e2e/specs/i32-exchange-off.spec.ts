// [infra-S6] i32 — Exchange: network-only is today (plan S6-Q2; data-model § [infra-S6] / api.md § [infra-S6];
// architecture § IT.11 "OFF = exactly today"). [1.11 stage D] There is no area toggle and no cmdlets switch any more,
// and H1 removed the Exchange card (api.md § [1.11 stage D] "What is removed"): the 1.10 "every infra toggle OFF"
// state is now "infrastructure not in use". Real backend, no simulator, he / en at 1280 / 390:
// - the H1 card reads and the cmdlets opt-in answer 404, the kept setup routes never answer feature_disabled, the
//   retired `feature_infra_mgmt_cmdlets_enabled` is ignored by PUT /api/settings;
// - the UI: Settings › Features has no applications / cmdlets switch, no S6 protection / limit / status row;
//   Connection profiles offer no LDAP / Exchange PowerShell kind; the organisation device's editor has no directory /
//   PowerShell credential section and its page no organisation card; no page makes an /api/infra/exchange or ldap /
//   psrp node-credential request.
// [1.11 stage D] removed: the 409 / credential-kind / template / feature_dependency refusals (see API below), the
// "servers ON" and "cmdlets inactive" cases, and "the Templates page lists no Exchange template" (service templates
// are listed on every install, i01 STAGE_D_ADDITIONS templates-service).
// Restores every preference it changes and deletes what it creates.
import { randomBytes } from 'node:crypto';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { infraInUse, publicFeatures, restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// [1.11 stage D] the merged protections (were infra_mgmt_cmdlets_block_excess, infra_exchange_psrp_https_only)
const S6_PROTECTIONS = ['infra_block_excess_privileges', 'infra_encrypted_transport_only'];
const S6_LIMITS = [
  'infra_ldap_page_size',
  'infra_ldap_timeout_s',
  'infra_probe_timeout_s',
  'infra_psrp_operation_timeout_s',
  'infra_psrp_max_objects',
  'infra_exchange_privilege_check_interval_s',
  'infra_exchange_psrp_server_retry_s',
  'infra_exchange_queue_warning',
  'infra_exchange_queue_down',
  'infra_exchange_poison_warning',
  'infra_exchange_cert_warning_days',
  'infra_exchange_cert_down_days',
  'infra_exchange_db_not_preferred_status',
  'infra_exchange_maintenance_status',
];
// f6edc6b: the first-run cap of new bindings is not Exchange-only; [1.11 stage D] absent while not in use
const FIRST_RUN = '[data-limit="infra_first_run_concurrency"]';
// the shipped Exchange templates' names (templates/library/*/exchange_*.yaml), both languages
const EXCHANGE_TEMPLATES = /Exchange server|Exchange endpoints|Exchange organisation|שרת Exchange|נקודות קצה של Exchange|ארגון Exchange/;
const S6_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/exchange'],
  ['GET', '/api/infra/exchange/999999'],
  ['GET', '/api/infra/exchange/999999/members/preview'],
  ['POST', '/api/infra/exchange/999999/members', { items: [] }],
  ['PUT', '/api/infra/exchange/999999/server-order', { device_ids: [] }],
  ['PUT', '/api/infra/exchange/999999/cmdlets', { enabled: true, confirm: 'enable_cmdlets' }],
  ['POST', '/api/infra/exchange/999999/privileges/check'],
  ['POST', '/api/infra/exchange/999999/privileges/accept', { digest: 'a'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', '/api/infra/exchange/999999/privileges/accept'],
];
// [1.11 stage D] H1: the card reads and the cmdlets opt-in are removed (404); the rest is kept (setup actions)
const H1_REMOVED = new Set(['GET /api/infra/exchange', 'GET /api/infra/exchange/999999', 'PUT /api/infra/exchange/999999/cmdlets']);

let admin: Api;
let state: AccountState | null = null;
let org = 0;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
  const g = await defaultGroupId(admin);
  org = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i32-org'), host: '192.0.2.91', auto_sensors: [], infra_kind: 'service' })).id;
  srv = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i32-ex'), host: '192.0.2.92', auto_sensors: [], infra_kind: 'server' })).id;
});

test.afterAll(async ({ browser }) => {
  for (const d of [org, srv]) if (d) await admin.call('DELETE', `/api/devices/${d}`, undefined, [204, 404]);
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
// "every [infra-S6] endpoint 409 (infra_applications), ldap / psrp refused, templates not listed / bindable" with
// every area OFF / with servers ON, and "the cmdlets cannot be turned on while Applications is OFF (422
// feature_dependency)" — no endpoint answers 409 with a removed area toggle, the credential kinds and the schema-2
// templates are always available, and the cmdlets are a per-sensor risk acceptance (i34) instead of a switch.
test('API: H1 card reads and the cmdlets opt-in 404; kept setup routes without feature_disabled; the retired switch is ignored', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  for (const [method, path, data] of S6_ENDPOINTS) {
    const r = await admin.ctx.fetch(path, { method, data });
    const body = await r.text();
    if (H1_REMOVED.has(`${method} ${path}`)) expect.soft(r.status(), `${method} ${path} (removed by H1)`).toBe(404);
    else expect.soft(r.status(), `${method} ${path}`).not.toBe(409);
    expect.soft(body, `${method} ${path}`).not.toContain('feature_disabled');
  }
  // the retired cmdlets switch: PUT ignores it (no 422 feature_dependency, nothing stored), not a settings key
  const d = await admin.ctx.fetch('/api/settings', { method: 'PUT', data: { feature_infra_mgmt_cmdlets_enabled: true } });
  expect(d.status(), await d.text()).toBe(200);
  expect(await admin.get('/api/settings')).not.toHaveProperty('feature_infra_mgmt_cmdlets_enabled');
  expect(await publicFeatures(admin)).not.toHaveProperty('infra_mgmt_cmdlets');
  expect(await admin.get(`/api/devices/${org}/bindings`).then((x) => x.items ?? x).catch(() => [])).toEqual([]);
});

// ------------------------------------------------------------------------------------------------ UI
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; s6: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const s6: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/exchange') || /node-credentials\/(ldap|psrp)$/.test(u.pathname)) s6.push(`${r.method()} ${u.pathname}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, s6, errors };
}

async function noExchangeAnywhere(page: Page, lang: Lang): Promise<void> {
  // Settings › Features: no applications / cmdlets switch ([1.11 stage D] removed), no S6 rows
  await page.goto('/settings?tab=features');
  await expect(page.getByTestId('infra-features')).toBeVisible();
  for (const n of ['infra_applications', 'infra_mgmt_cmdlets']) await expect(page.locator(`[data-feature="${n}"]`), n).toHaveCount(0);
  await expect(page.getByTestId('infra-protections')).toHaveCount(0);
  for (const k of S6_PROTECTIONS) await expect(page.locator(`[data-protection="${k}"]`), k).toHaveCount(0);
  for (const k of S6_LIMITS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  await expect(page.getByTestId('exchange-settings')).toHaveCount(0);
  // Connection profiles: no LDAP / Exchange PowerShell kind
  await page.goto('/settings?tab=connectionProfiles');
  await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
  const kinds = page.getByTestId('profile-kind');
  await expect(kinds).toBeVisible();
  await expect(kinds).not.toContainText(tr('profiles.kind.ldap', {}, lang));
  await expect(kinds).not.toContainText(tr('profiles.kind.psrp', {}, lang));
  await expect(page.getByTestId('ldap-fields')).toHaveCount(0);
  await expect(page.getByTestId('psrp-fields')).toHaveCount(0);
  await page.keyboard.press('Escape');
  // the organisation (service) device: no card; its editor has no directory / PowerShell credential section
  await page.goto(`/devices/${org}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('ex-card')).toHaveCount(0);
  await expect(page.getByTestId('ex-cmdlets')).toHaveCount(0);
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg.getByTestId('ldap-fields')).toHaveCount(0);
  await expect(dlg.getByTestId('psrp-fields')).toHaveCount(0);
  await expect(dlg).not.toContainText(tr('infra.s6.ldap.title', {}, lang));
  await expect(dlg).not.toContainText(tr('infra.s6.psrp.title', {}, lang));
  await page.keyboard.press('Escape');
  // the bind dialogs (when the bindings tab exists): no Exchange template, no exchange block
  for (const dev of [org, srv]) {
    await page.goto(`/devices/${dev}?tab=bindings`);
    await page.waitForLoadState('networkidle');
    const bindOpen = page.getByTestId('bind-open');
    if (await bindOpen.count()) {
      await bindOpen.click();
      const d = page.getByRole('dialog');
      await expect(d.getByTestId('bind-template')).toBeVisible();
      await expect(d.getByTestId('bind-template')).not.toContainText(EXCHANGE_TEMPLATES);
      await expect(d.getByTestId('exchange-bind')).toHaveCount(0);
      await page.keyboard.press('Escape');
    }
  }
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S6 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s6, errors } = await open(browser, lang, width);
    await noExchangeAnywhere(page, lang);
    await page.goto('/settings?tab=features');
    await expect(page.getByTestId('infra-features')).toBeVisible();
    await expect(page.locator(FIRST_RUN), 'not in use: no first-run row').toHaveCount(0);
    expect(s6, 'no Exchange request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "servers ON, applications OFF: S3 visible, nothing of S6" (no per-area switch any more; once
// infrastructure is in use every area is shown) and the four 'cmdlets ON, applications OFF: "Inactive — requires
// Applications"' cases (the cmdlets switch and its dependency on the Applications switch are gone; the cmdlets are a
// risk accepted on the organisation's PowerShell collection sensor, i34).
