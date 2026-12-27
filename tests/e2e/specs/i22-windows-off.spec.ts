// [infra-S3] i22 — Windows servers: network-only is today (plan S3-Q2; data-model § [infra-S3] "OFF is today"; api.md
// § [infra-S3] "Feature", Endpoints, `GET /api/events` `log` / `source`). [1.11 stage D] There is no area toggle any
// more (api.md § [1.11 stage D] "What is removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure not
// in use". Then nothing of S3 is visible, he / en at 1280 / 390:
// - `GET /api/events` ignores `log` / `source` while not in use (no 422, the same rows as without them);
// - Settings › Features: no servers switch (removed), no S3 protection / limit rows;
// - Connection profiles offer no "WinRM" kind; the device editor has no WinRM credential section;
// - Discovery has no "Import from Active Directory" entry; /infra/servers says the feature is off;
// - no page makes an /api/infra/servers or /api/discovery/ad-import request.
// [1.11 stage D] removed: the 409 / credential-kind / template refusals (see API below), the "virtualization ON,
// servers OFF" case, and "the Templates page lists neither Windows template" (service templates are listed on every
// install, i01 STAGE_D_ADDITIONS templates-service).
// Real backend, no simulator. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import { fixtureInventory, infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// [1.11 stage D] the merged protections (were infra_winrm_https_only, infra_winrm_block_excess_privileges)
const S3_PROTECTIONS = ['infra_encrypted_transport_only', 'infra_ntlm_allowed', 'infra_block_excess_privileges'];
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

let admin: Api;
let fx: Fixture | null = null;
// vendor events already stored before this spec (other specs share the database, e.g. i21's NetApp EMS events: history
// is kept) — i22 proves that none is added while not in use
let vendorBefore: number[] = [];
const vendorIds = async (): Promise<number[]> =>
  (await admin.get('/api/events?kind=infra_vendor_event&page_size=200')).items.map((e: any) => e.id);
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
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
// [1.11 stage D] removed (behaviour that no longer exists by decision, api.md § [1.11 stage D] "What is removed"):
// "every [infra-S3] endpoint 409 (infra_servers)" with every area OFF / with virtualization ON, "the winrm credential
// kind is refused (409)", and "the Windows templates are neither listed nor bindable" — no endpoint answers 409 with
// a removed area toggle; the credential kinds and the schema-2 templates are always available. Kept: the event
// filters of a network-only install (api.md § [1.11 stage D]: `log` / `source` only while in use).
test('API: network-only — `GET /api/events` ignores `log` / `source`; no vendor event added', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  const plain = await admin.get('/api/events?page_size=20');
  for (const qs of ['log=System', 'source=Service%20Control%20Manager', 'log=System&log=Application&source=x']) {
    const ev = await admin.ctx.fetch(`/api/events?page_size=20&${qs}`);
    expect(ev.status(), qs).toBe(200);
    expect((await ev.json()).items.map((e: any) => e.id), qs).toEqual(plain.items.map((e: any) => e.id));
  }
  expect(await vendorIds(), 'no vendor event added while not in use').toEqual(vendorBefore);
});

// ------------------------------------------------------------------------------------------------ UI
async function noServersAnywhere(page: Page, lang: Lang): Promise<void> {
  // Settings › Features: no servers switch ([1.11 stage D] removed), no S3 rows
  await page.goto('/settings?tab=features');
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.locator('[data-feature="infra_servers"]')).toHaveCount(0);
  await expect(page.getByTestId('infra-protections')).toHaveCount(0);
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
  // /infra/servers (the bulk-accept page): says it is not in use yet (how it starts), lists nothing
  await page.goto('/infra/servers');
  await expect(page.getByTestId('servers-feature-off')).toBeVisible();
  await expect(page.getByTestId('srv-list')).toHaveCount(0);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S3 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s3, errors } = await open(browser, lang, width);
    await noServersAnywhere(page, lang);
    expect(s3, 'no Windows-servers request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "virtualization ON, servers OFF: S1 visible, nothing of S3" — there is no per-area switch
// any more; once infrastructure is in use every area is shown.
