// [infra-S3] i22 — Windows servers OFF is today (plan S3-Q2; data-model § [infra-S3] "OFF is today"; api.md § [infra-S3]
// "Feature", Endpoints, `GET /api/events` `log` / `source`). With `infra_servers` OFF (the default; every other infra
// toggle OFF too, then with `infra_virtualization` ON) nothing of S3 is visible or reachable, he / en at 1280 / 390:
// - every [infra-S3] endpoint answers 409 feature_disabled naming infra_servers (routes whose task has not landed yet
//   may still be 404 / 405 — listed as "not built yet" in the annotations, emptied when the backend is complete);
// - the `winrm` credential kind is refused (409 naming infra_servers) once the kind exists (S3-06);
// - `GET /api/events` ignores `log` / `source` while infra_servers and infra_storage are both OFF (no 422, the same
//   rows as without them);
// - Settings › Features: the servers switch OFF, no S3 protection / limit rows (also with another area ON);
// - Connection profiles offer no "WinRM" kind; the device editor has no WinRM credential section;
// - Discovery has no "Import from Active Directory" entry; /infra/servers says the feature is off;
// - the Templates page lists neither "Windows server" nor "Service on Windows";
// - no page makes an /api/infra/servers or /api/discovery/ad-import request.
// Real backend, no simulator. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import {
  INFRA_FEATURES,
  fixtureInventory,
  publicFeatures,
  restoreAccount,
  saveAccount,
  setFeatures,
  setLook,
  tr,
  type AccountState,
  type Fixture,
} from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
const S3_PROTECTIONS = ['infra_winrm_https_only', 'infra_ntlm_allowed', 'infra_winrm_block_excess_privileges'];
const S3_LIMITS = [
  'infra_collect_threads_winrm',
  'infra_winrm_max_envelope_bytes',
  'infra_winrm_max_elements',
  'infra_winrm_privilege_check_interval_s',
  'infra_eventlog_lookback_s',
  'infra_winrm_perf_timeout_s', // [win-preview]
  'infra_ad_import_page_size',
  'infra_ad_import_max',
  'infra_param_list_max_items',
];
// the shipped Windows templates' names (templates/library/microsoft/*.yaml), both languages
const WINDOWS_TEMPLATES = /Windows server|Service on Windows|שרת Windows|שירות על Windows/i;

let admin: Api;
let was: Record<string, boolean> = {};
let fx: Fixture | null = null;
// vendor events already stored before this spec (other specs share the database, e.g. i21's NetApp EMS events: history
// is kept while an area is OFF) — i22 proves that none is added while infra_servers is OFF
let vendorBefore: number[] = [];
const vendorIds = async (): Promise<number[]> =>
  (await admin.get('/api/events?kind=infra_vendor_event&page_size=200')).items.map((e: any) => e.id);
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_servers' in f), 'the backend does not register infra_servers');
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
  fx = await fixtureInventory(admin, 'qa-i22');
  vendorBefore = await vendorIds();
});

test.afterAll(async ({ browser }) => {
  await fx?.cleanup();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  if (Object.keys(was).length) await setFeatures(admin, was);
});

/** An admin page in `lang` at `width`; records every S3 request the SPA makes. */
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; s3: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const s3: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/servers') || u.pathname.startsWith('/api/discovery/ad-import') || /node-credentials\/winrm/.test(u.pathname)) {
      s3.push(`${r.method()} ${u.pathname}`);
    }
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, s3, errors };
}

// ------------------------------------------------------------------------------------------------ API
const D = 999_999;
const AD_BODY = { dc_host: 'dc.example.test', tls: 'ldaps', credential: { device_id: D }, filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null } };
const S3_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/servers'],
  ['GET', `/api/infra/servers/${D}`],
  ['POST', `/api/infra/servers/${D}/privileges/check`],
  ['POST', `/api/infra/servers/${D}/privileges/accept`, { digest: '0'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', `/api/infra/servers/${D}/privileges/accept`],
  ['POST', '/api/infra/servers/privileges/accept-bulk', { items: [{ device_id: D, digest: '0'.repeat(64) }], confirm: 'accept_risk' }],
  ['GET', '/api/discovery/ad-import/sources'],
  ['POST', '/api/discovery/ad-import/ou-tree', AD_BODY],
  ['POST', '/api/discovery/ad-import/preview', AD_BODY],
  ['POST', '/api/discovery/ad-import', { ...AD_BODY, group_id: 1, templates: [] }],
];

for (const othersOn of [false, true]) {
  test(`API: every [infra-S3] endpoint 409 (infra_servers) — ${othersOn ? 'virtualization ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_virtualization: true });
    try {
      const notBuilt: string[] = [];
      for (const [method, path, data] of S3_ENDPOINTS) {
        const key = `${method} ${path}`;
        const r = await admin.ctx.fetch(path, { method, data });
        if (r.status() === 404 || r.status() === 405) {
          notBuilt.push(`${key} → ${r.status()}`);
          continue;
        }
        expect.soft(r.status(), key).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, key).toBe('feature_disabled');
          expect.soft(e.details, key).toEqual([{ feature: 'infra_servers' }]);
        }
      }
      test.info().annotations.push({ type: 'not built yet (404 / 405)', description: notBuilt.join('; ') || 'none' });

      // the winrm credential kind is written only while infra_servers is ON (per-kind area gate, 0f3ddbb)
      const dev = fx!.deviceIds[0];
      const cred = { credentials: { auth: 'basic', username: 'qa-i22', password: `qa-${uid('p')}`, transport: 'https' } };
      const r = await admin.ctx.fetch(`/api/devices/${dev}/node-credentials/winrm`, { method: 'PUT', data: cred });
      const kindExists = !(r.status() === 422 && /kind/i.test(await r.text())) && r.status() !== 404;
      if (!kindExists) {
        test.info().annotations.push({ type: 'not built yet', description: `credential kind winrm (S3-06): PUT → ${r.status()}` });
      } else {
        expect(r.status()).toBe(409);
        expect((await r.json()).error.details).toContainEqual({ feature: 'infra_servers' });
        const p = await admin.ctx.fetch('/api/connection-profiles', { method: 'POST', data: { kind: 'winrm', name: uid('qa-i22'), ...cred } });
        expect(p.status()).toBe(409);
        expect((await p.json()).error.details).toContainEqual({ feature: 'infra_servers' });
      }

      // GET /api/events: `log` / `source` are ignored while infra_servers and infra_storage are both OFF
      const plain = await admin.get('/api/events?page_size=20');
      for (const qs of ['log=System', 'source=Service%20Control%20Manager', 'log=System&log=Application&source=x']) {
        const ev = await admin.ctx.fetch(`/api/events?page_size=20&${qs}`);
        expect(ev.status(), qs).toBe(200);
        expect((await ev.json()).items.map((e: any) => e.id), qs).toEqual(plain.items.map((e: any) => e.id));
      }
      expect(await vendorIds(), 'no vendor event added while infra_servers is OFF').toEqual(vendorBefore);
      // the Windows templates are neither listed nor bindable
      const tl = await admin.get('/api/device-templates').catch(() => null);
      if (tl) expect(JSON.stringify(tl.items ?? tl)).not.toMatch(/"windows_server"|"windows_app_generic"/);
      const b = await admin.ctx.fetch(`/api/devices/${dev}/bindings`, { method: 'POST', data: { template_id: 'windows_server', dry_run: true } });
      expect([404, 409, 422], `bind windows_server while OFF → ${b.status()}`).toContain(b.status());
      expect(b.status()).not.toBe(200);
    } finally {
      if (othersOn) await setFeatures(admin, { infra_virtualization: false });
    }
  });
}

// ------------------------------------------------------------------------------------------------ UI
async function noServersAnywhere(page: Page, lang: Lang): Promise<void> {
  // Settings › Features: the servers switch OFF, no S3 rows
  await page.goto('/settings?tab=features');
  const row = page.getByTestId('infra-features').locator('[data-feature="infra_servers"]');
  await expect(row.getByRole('switch')).not.toBeChecked();
  for (const k of S3_PROTECTIONS) await expect(page.locator(`[data-protection="${k}"]`), k).toHaveCount(0);
  for (const k of S3_LIMITS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  // Connection profiles: no WinRM kind, neither as a filter nor in the form
  await page.goto('/settings?tab=connectionProfiles');
  await expect(page.getByRole('button', { name: tr('profiles.add', {}, lang) })).toBeVisible();
  await expect(page.locator('main')).not.toContainText(tr('profiles.kind.winrm', {}, lang));
  await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
  await expect(page.getByTestId('profile-kind')).not.toContainText(tr('profiles.kind.winrm', {}, lang));
  await page.keyboard.press('Escape');
  // the device editor: no WinRM credential section
  await page.goto(`/devices/${fx!.deviceIds[0]}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg).not.toContainText(tr('profiles.kind.winrm', {}, lang));
  await expect(dlg.getByTestId('winrm-fields')).toHaveCount(0);
  await page.keyboard.press('Escape');
  // Discovery: no "Import from Active Directory"
  await page.goto('/discovery');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('ad-import-entry')).toHaveCount(0);
  await expect(page.getByTestId('ad-import-open')).toHaveCount(0);
  // /infra/servers (the bulk-accept page): says the feature is off, lists nothing
  await page.goto('/infra/servers');
  await expect(page.getByTestId('servers-feature-off')).toBeVisible();
  await expect(page.getByTestId('srv-list')).toHaveCount(0);
  // Templates: no Windows template
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(WINDOWS_TEMPLATES);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S3 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s3, errors } = await open(browser, lang, width);
    await noServersAnywhere(page, lang);
    expect(s3, 'no Windows-servers request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`virtualization ON, servers OFF: S1 visible, nothing of S3 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: true });
    try {
      const { page, s3, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.locator('[data-protection="infra_vsphere_block_excess_privileges"]')).toHaveCount(1);
      await noServersAnywhere(page, lang);
      expect(s3).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_virtualization: false });
    }
  });
}
