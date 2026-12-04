// [infra-S2] i18 — NetApp OFF is today (plan S2-Q2; data-model § [infra-S2] "OFF is today"; api.md § [infra-S2]
// "Feature" and Endpoints). With `infra_storage` OFF (the default; every other infra toggle OFF too, then with
// `infra_virtualization` ON) nothing of S2 is visible or reachable, in he / en at 1280 and 390 px:
// - every [infra-S2] endpoint answers 409 feature_disabled naming infra_storage (routes whose task has not landed
//   yet may still be 404 / 405 — PENDING, which S2-Q2 empties when the backend is complete);
// - the storage_api credential kind is refused while every infra area is OFF;
// - the event list offers no "Vendor event" filter and `?kind=infra_vendor_event` shows nothing;
// - Settings › Features: the storage switch OFF, no S2 protection / limit rows (also with another area ON);
// - Connection profiles offer no "Storage API" kind; the device editor has no storage credential section;
// - the Templates page lists nothing NetApp / ONTAP; no page makes an /api/infra/storage request.
// Real backend, no ONTAP mock. Restores every toggle / preference it changes and deletes what it creates.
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
const S2_PROTECTIONS = ['infra_storage_block_excess_privileges'];
const S2_LIMITS = [
  'infra_storage_privilege_check_interval_s',
  'infra_rest_page_size',
  'infra_rest_server_timeout_s',
  'infra_rest_cursor_lookback_s',
  'infra_vendor_events_max_per_poll',
];

let admin: Api;
let was: Record<string, boolean> = {};
let fx: Fixture | null = null;
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_storage' in f), 'the backend does not register infra_storage');
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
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
  if (Object.keys(was).length) await setFeatures(admin, was);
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
const B = 999_999;
const S2_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/storage'],
  ['GET', `/api/infra/storage/${B}`],
  ['POST', `/api/infra/storage/${B}/privileges/check`],
  ['POST', `/api/infra/storage/${B}/privileges/accept`, { digest: '0'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', `/api/infra/storage/${B}/privileges/accept`],
];
// routes whose task has not landed when this spec was written (S2-07); a 404 / 405 there means "not built yet"
const PENDING = new Set(S2_ENDPOINTS.map(([m, p]) => `${m} ${p}`));

for (const othersOn of [false, true]) {
  test(`API: every [infra-S2] endpoint 409 (infra_storage) — ${othersOn ? 'virtualization ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_virtualization: true });
    try {
      const notBuilt: string[] = [];
      for (const [method, path, data] of S2_ENDPOINTS) {
        const key = `${method} ${path}`;
        const r = await admin.ctx.fetch(path, { method, data });
        if ((r.status() === 404 || r.status() === 405) && PENDING.has(key)) {
          notBuilt.push(`${key} → ${r.status()}`);
          continue;
        }
        expect.soft(r.status(), key).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, key).toBe('feature_disabled');
          expect.soft(e.details, key).toEqual([{ feature: 'infra_storage' }]);
        }
      }
      test.info().annotations.push({ type: 'not built yet (404 / 405)', description: notBuilt.join('; ') || 'none' });
      const ev = await admin.get('/api/events?kind=infra_vendor_event');
      expect(ev.items).toEqual([]);
      // the storage_api kind is written only while infra_storage is ON (lead ruling, 0f3ddbb)
      const dev = fx!.deviceIds[0];
      const cred = { credentials: { auth: 'basic', username: 'qa-i18', password: `qa-${uid('p')}` } };
      const r = await admin.ctx.fetch(`/api/devices/${dev}/node-credentials/storage_api`, { method: 'PUT', data: cred });
      expect(r.status()).toBe(409);
      expect((await r.json()).error.details).toContainEqual({ feature: 'infra_storage' });
      const p = await admin.ctx.fetch('/api/connection-profiles', { method: 'POST', data: { kind: 'storage_api', name: uid('qa-i18'), ...cred } });
      expect(p.status()).toBe(409);
      expect((await p.json()).error.details).toContainEqual({ feature: 'infra_storage' });
    } finally {
      if (othersOn) await setFeatures(admin, { infra_virtualization: false });
    }
  });
}

// ------------------------------------------------------------------------------------------------ UI
async function noStorageAnywhere(page: Page, lang: Lang): Promise<void> {
  // event list: no "Vendor event" kind chip
  await page.goto('/events');
  await expect(page.getByTestId('event-kind-chips')).toBeVisible();
  await expect(page.getByTestId('event-kind-chips')).not.toContainText(tr('eventKind.infra_vendor_event', {}, lang));
  // Settings › Features: the storage switch OFF, no S2 rows
  await page.goto('/settings?tab=features');
  const row = page.getByTestId('infra-features').locator('[data-feature="infra_storage"]');
  await expect(row.getByRole('switch')).not.toBeChecked();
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
  // Templates: nothing NetApp / ONTAP
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(/netapp|ontap/i);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S2 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, storage, errors } = await open(browser, lang, width);
    await noStorageAnywhere(page, lang);
    expect(storage, 'no storage request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`virtualization ON, storage OFF: S1 visible, nothing of S2 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: true });
    try {
      const { page, storage, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.locator('[data-protection="infra_vsphere_block_excess_privileges"]')).toHaveCount(1);
      await noStorageAnywhere(page, lang);
      expect(storage).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_virtualization: false });
    }
  });
}
