// [infra-S2] i18 — NetApp: network-only is today (plan S2-Q2; data-model § [infra-S2] "OFF is today"; api.md
// § [infra-S2] "Feature" and Endpoints). [1.11 stage D] There is no area toggle any more (api.md § [1.11 stage D]
// "What is removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure not in use". Then nothing of S2
// is visible, in he / en at 1280 and 390 px:
// - the event list offers no "Vendor event" filter and `?kind=infra_vendor_event` shows nothing;
// - Settings › Features: no storage switch (removed), no S2 protection / limit rows;
// - Connection profiles offer no "Storage API" kind; the device editor has no storage credential section;
// - no page makes an /api/infra/storage request.
// [1.11 stage D] removed: the 409 / credential-kind refusals (see API below), the "virtualization ON, storage OFF"
// case, and "the Templates page lists nothing NetApp / ONTAP" (service templates are listed on every install, i01
// STAGE_D_ADDITIONS templates-service).
// Real backend, no ONTAP mock. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import { fixtureInventory, infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// [1.11 stage D] the merged protection (was infra_storage_block_excess_privileges)
const S2_PROTECTIONS = ['infra_block_excess_privileges'];
const S2_LIMITS = [
  'infra_storage_privilege_check_interval_s',
  'infra_rest_page_size',
  'infra_rest_server_timeout_s',
  'infra_rest_cursor_lookback_s',
  'infra_vendor_events_max_per_poll',
];

let admin: Api;
let fx: Fixture | null = null;
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
  fx = await fixtureInventory(admin, 'qa-i18');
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

/** An admin page in `lang` at `width`; records every storage request the SPA makes. */
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; storage: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const storage: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/storage') || /storage_api/.test(u.pathname + u.search)) storage.push(`${r.method()} ${u.pathname}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, storage, errors };
}

// ------------------------------------------------------------------------------------------------ API
// [1.11 stage D] removed (behaviour that no longer exists by decision, api.md § [1.11 stage D] "What is removed"):
// "every [infra-S2] endpoint 409 (infra_storage)" with every area OFF / with virtualization ON, and "the storage_api
// credential kind is refused while infra_storage is OFF" — no endpoint answers 409 with a removed area toggle, the
// credential kinds are always available. Kept: no vendor event on a network-only install.
test('API: network-only — no vendor event stored', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  const ev = await admin.get('/api/events?kind=infra_vendor_event');
  expect(ev.items).toEqual([]);
});

// ------------------------------------------------------------------------------------------------ UI
async function noStorageAnywhere(page: Page, lang: Lang): Promise<void> {
  // event list: no "Vendor event" kind chip
  await page.goto('/events');
  await expect(page.getByTestId('event-kind-chips')).toBeVisible();
  await expect(page.getByTestId('event-kind-chips')).not.toContainText(tr('eventKind.infra_vendor_event', {}, lang));
  // Settings › Features: no storage switch ([1.11 stage D] removed), no S2 rows
  await page.goto('/settings?tab=features');
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.locator('[data-feature="infra_storage"]')).toHaveCount(0);
  await expect(page.getByTestId('infra-protections')).toHaveCount(0);
  for (const k of S2_PROTECTIONS) await expect(page.locator(`[data-protection="${k}"]`), k).toHaveCount(0);
  for (const k of S2_LIMITS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  // Connection profiles: no Storage API kind, neither as a filter nor in the form
  await page.goto('/settings?tab=connectionProfiles');
  await expect(page.getByRole('button', { name: tr('profiles.add', {}, lang) })).toBeVisible();
  await expect(page.locator('main')).not.toContainText(tr('profiles.kind.storage_api', {}, lang));
  await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
  await expect(page.getByTestId('profile-kind')).not.toContainText(tr('profiles.kind.storage_api', {}, lang));
  await page.keyboard.press('Escape');
  // the device editor: no storage credential section
  await page.goto(`/devices/${fx!.deviceIds[0]}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg).not.toContainText(tr('profiles.kind.storage_api', {}, lang));
  await page.keyboard.press('Escape');
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S2 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, storage, errors } = await open(browser, lang, width);
    await noStorageAnywhere(page, lang);
    expect(storage, 'no storage request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "virtualization ON, storage OFF: S1 visible, nothing of S2" — there is no per-area switch
// any more; once infrastructure is in use every area is shown.
