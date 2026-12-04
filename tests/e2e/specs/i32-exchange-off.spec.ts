// [infra-S6] i32 — Exchange OFF is today (plan S6-Q2; data-model § [infra-S6] / api.md § [infra-S6] "Features",
// the feature dependency `infra_mgmt_cmdlets` → `infra_applications`; architecture § IT.11 "OFF = exactly today").
// Real backend, no simulator, he / en at 1280 / 390:
// - with `infra_applications` OFF (every other infra toggle OFF too, then with `infra_servers` ON): every [infra-S6]
//   endpoint answers 409 feature_disabled naming infra_applications; the `ldap` / `psrp` credential kinds and their
//   connection tests are refused; the Exchange templates are neither listed nor bindable;
// - the UI: Settings › Features has the applications switch OFF, the cmdlets switch disabled under it ("needs
//   Applications"), no S6 protection / limit / status row; Connection profiles offer no LDAP / Exchange PowerShell
//   kind; the organisation device's editor has no directory / PowerShell credential section and its page no
//   organisation card; the bind dialog and the Templates page list no Exchange template; no page makes an
//   /api/infra/exchange or ldap / psrp node-credential request;
// - `infra_mgmt_cmdlets` stored ON while `infra_applications` is OFF: the cmdlets row says "Inactive — requires
//   Applications monitoring" (turning Applications off in the UI first confirms that the cmdlets will resume), and
//   still nothing of S6 is visible or requested.
// Restores every toggle / preference it changes and deletes what it creates.
import { randomBytes } from 'node:crypto';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
const S6_PROTECTIONS = ['infra_mgmt_cmdlets_block_excess', 'infra_exchange_psrp_https_only'];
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
// f6edc6b: the first-run cap of new bindings is not Exchange-only — it shows with any area whose flows create
// bindings (servers / virtualization / applications), so it is absent with every area OFF and present with servers ON
const FIRST_RUN = '[data-limit="infra_first_run_concurrency"]';
const TEMPLATES = ['exchange_server', 'exchange_endpoints', 'exchange_org'];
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

let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let org = 0;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_mgmt_cmdlets' in f), 'the backend does not register infra_mgmt_cmdlets');
  was = Object.fromEntries([...INFRA_FEATURES, 'infra_mgmt_cmdlets'].filter((n) => n in f).map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_mgmt_cmdlets: false });
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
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
  if (Object.keys(was).length) {
    const { infra_mgmt_cmdlets: cmdlets, ...rest } = was;
    await setFeatures(admin, { infra_mgmt_cmdlets: false });
    await setFeatures(admin, rest);
    if (cmdlets) await setFeatures(admin, { infra_mgmt_cmdlets: true });
  }
});

// ------------------------------------------------------------------------------------------------ API
const pw = () => `qa-${uid('pw')}-${randomBytes(9).toString('base64url')}`; // node:crypto (CodeQL insecure randomness)
for (const othersOn of [false, true]) {
  test(`API: every [infra-S6] endpoint 409 (infra_applications), ldap / psrp refused, templates not bindable — ${othersOn ? 'servers ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_servers: true });
    try {
      for (const [method, path, data] of S6_ENDPOINTS) {
        const r = await admin.ctx.fetch(path, { method, data });
        expect.soft(r.status(), `${method} ${path}`).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, path).toBe('feature_disabled');
          expect.soft(e.details, path).toEqual([{ feature: 'infra_applications' }]);
        }
      }
      const creds: Record<string, unknown> = {
        ldap: { source: 'credential', hosts: ['dc1.example.test'], security: 'ldaps', username: 'svc@example.test', password: pw(), verify_tls: true },
        psrp: { username: 'svc@EXAMPLE.TEST', password: pw(), realm: 'EXAMPLE.TEST', transport: 'https', verify_tls: true },
      };
      for (const kind of ['ldap', 'psrp']) {
        const c = await admin.ctx.fetch(`/api/devices/${org}/node-credentials/${kind}`, { method: 'PUT', data: { credentials: creds[kind] } });
        expect(c.status(), `PUT node-credentials/${kind}`).toBe(409);
        expect(JSON.stringify(await c.json())).toContain('infra_applications');
        const t = await admin.ctx.fetch('/api/connection-profiles/test', { method: 'POST', data: { kind, device_id: org, credentials: creds[kind] } });
        expect(t.status(), `${kind} connection test`).toBe(409);
      }
      const tl = await admin.get('/api/device-templates');
      const ids = (tl.items ?? []).map((t: any) => t.id);
      for (const t of TEMPLATES) expect(ids).not.toContain(t);
      for (const [tpl, dev] of [['exchange_org', org], ['exchange_server', srv], ['exchange_endpoints', srv]] as const) {
        for (const dry of [true, false]) {
          const b = await admin.ctx.fetch(`/api/devices/${dev}/bindings`, { method: 'POST', data: { template_id: tpl, dry_run: dry } });
          expect([404, 409, 422], `bind ${tpl} (dry_run ${dry}) → ${b.status()}`).toContain(b.status());
        }
      }
      // the cmdlets cannot be turned on while Applications is OFF (nothing applied)
      const d = await admin.ctx.fetch('/api/settings', { method: 'PUT', data: { feature_infra_mgmt_cmdlets_enabled: true } });
      expect(d.status()).toBe(422);
      expect((await d.json()).error).toMatchObject({ code: 'feature_dependency', details: [{ feature: 'infra_mgmt_cmdlets', requires: 'infra_applications' }] });
      expect((await publicFeatures(admin)).infra_mgmt_cmdlets).toBe(false);
      expect(await admin.get(`/api/devices/${org}/bindings`).then((x) => x.items ?? x).catch(() => [])).toEqual([]);
    } finally {
      if (othersOn) await setFeatures(admin, { infra_servers: false });
    }
  });
}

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

/** The cmdlets row: under Applications, its switch OFF and disabled while Applications is OFF; "inactive" when stored ON. */
async function cmdletsRow(page: Page, lang: Lang, inactive: boolean): Promise<void> {
  const row = page.getByTestId('infra-features').locator('[data-feature="infra_mgmt_cmdlets"]');
  await expect(row).toHaveAttribute('data-parent', 'infra_applications');
  // the switch shows the effective state (OFF, disabled) even while stored ON; the line under it says which
  await expect(row.getByRole('switch')).toBeDisabled();
  await expect(row.getByRole('switch')).not.toBeChecked();
  const needs = row.getByTestId('feature-needs');
  await expect(needs).toHaveAttribute('data-inactive', String(inactive));
  const apps = tr('infra.features.name.infra_applications', {}, lang);
  await expect(needs).toHaveText(tr(inactive ? 'infra.features.inactive' : 'infra.features.needs', { name: apps }, lang));
}

async function noExchangeAnywhere(page: Page, lang: Lang, inactive = false): Promise<void> {
  // Settings › Features: Applications OFF, the cmdlets under it, no S6 rows
  await page.goto('/settings?tab=features');
  const apps = page.getByTestId('infra-features').locator('[data-feature="infra_applications"]');
  await expect(apps.getByRole('switch')).not.toBeChecked();
  await cmdletsRow(page, lang, inactive);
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
  // Templates: no Exchange template
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(EXCHANGE_TEMPLATES);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S6 entry point anywhere, the cmdlets switch needs Applications — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s6, errors } = await open(browser, lang, width);
    await noExchangeAnywhere(page, lang);
    await page.goto('/settings?tab=features');
    await expect(page.getByTestId('infra-features')).toBeVisible();
    await expect(page.locator(FIRST_RUN), 'every area OFF: no first-run row').toHaveCount(0);
    expect(s6, 'no Exchange request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 390], ['he', 1280]] as const) {
  test(`servers ON, applications OFF: S3 visible, nothing of S6 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_servers: true });
    try {
      const { page, s6, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.locator('[data-protection="infra_winrm_block_excess_privileges"]')).toHaveCount(1);
      await noExchangeAnywhere(page, lang);
      // the first-run cap covers the AD import / cluster nodes confirm too: shown with servers ON
      await page.goto('/settings?tab=features');
      await expect(page.locator(FIRST_RUN)).toHaveCount(1);
      await expect(page.locator(FIRST_RUN)).toContainText(tr('infra.limits.name.infra_first_run_concurrency', {}, lang));
      expect(s6).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_servers: false });
    }
  });
}

// ------------------------------------------------------------------------------------------------ inactive
for (const [lang, width, viaUi] of [['en', 1280, true], ['he', 390, true], ['he', 1280, false], ['en', 390, false]] as const) {
  test(`cmdlets ON, applications OFF: "Inactive — requires Applications", nothing of S6 — ${lang}, ${width} px${viaUi ? ' (turned off in the UI)' : ''}`, async ({ browser }) => {
    await setFeatures(admin, { infra_applications: true });
    await setFeatures(admin, { infra_mgmt_cmdlets: true });
    try {
      const { page, s6, errors } = await open(browser, lang, width);
      if (viaUi) {
        // turning Applications off says that the cmdlets stay stored on and resume
        await page.goto('/settings?tab=features');
        const apps = page.getByTestId('infra-features').locator('[data-feature="infra_applications"]');
        await expect(apps.getByRole('switch')).toBeChecked();
        await apps.getByRole('switch').click();
        const dlg = page.getByRole('dialog');
        const appsName = tr('infra.features.name.infra_applications', {}, lang);
        await expect(dlg).toContainText(
          tr('infra.features.offResume', { name: appsName, list: tr('infra.features.name.infra_mgmt_cmdlets', {}, lang) }, lang),
        );
        await dlg.getByRole('button', { name: tr('infra.features.offDo', {}, lang) }).click();
        await expect(apps.getByRole('switch')).not.toBeChecked();
      } else {
        await setFeatures(admin, { infra_applications: false });
      }
      const f = await publicFeatures(admin);
      expect({ apps: f.infra_applications, cmdlets: f.infra_mgmt_cmdlets }).toEqual({ apps: false, cmdlets: true });
      await noExchangeAnywhere(page, lang, true);
      expect(s6, 'no Exchange request while Applications is OFF').toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
      // the endpoints still name Applications
      const r = await admin.ctx.fetch('/api/infra/exchange');
      expect(r.status()).toBe(409);
      expect((await r.json()).error.details).toEqual([{ feature: 'infra_applications' }]);
    } finally {
      await setFeatures(admin, { infra_mgmt_cmdlets: false });
      await setFeatures(admin, { infra_applications: false });
    }
  });
}
